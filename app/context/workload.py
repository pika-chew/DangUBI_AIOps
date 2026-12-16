"""Holmes에 전달할 쿠버네티스 워크로드의 알림 전후 관측값."""

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from app.context.loki import query_logs
from app.context.prometheus import STEP_SECONDS, PrometheusQueryError, metric_selector, query_range
from app.models import Alert

CRASH_LOOP = "KubePodCrashLooping"
RUNNING_NOT_READY = "KubePodRunningNotReady"
WORKLOAD_ALERTS = {CRASH_LOOP, RUNNING_NOT_READY}
_ERRORS = r"(?i)error|fail|fatal|panic|exception|required|missing|denied|timeout|oom"
_SCOPE = ("cluster", "env", "job", "instance")
_POD_KEY = "cluster, env, namespace, pod, uid"
_TIMEOUT = 3.0


@dataclass
class Sample:
    labels: dict[str, str]
    time: float
    value: float


def workload_evidence(
    client: httpx.Client, prometheus_url: str, loki_url: str | None,
    alert: Alert, start: datetime, end: datetime,
) -> str:
    alert_time = alert.starts_at
    if alert_time.tzinfo is None:
        alert_time = alert_time.replace(tzinfo=UTC)
    anchor = min(alert_time, end)
    start = max(start, anchor - timedelta(minutes=30))
    end = min(end, anchor + timedelta(minutes=30))
    labels = alert.labels
    required = ["cluster", "namespace", "pod"]
    if alert.name == CRASH_LOOP:
        required.append("container")
    if any(not labels.get(key) for key in required):
        return "부족한 자료: 워크로드 조회에 필요한 알림 대상 라벨."

    scope = {key: labels[key] for key in _SCOPE if labels.get(key)}
    namespace = {**scope, "namespace": labels["namespace"]}
    pod = {**namespace, "pod": labels["pod"]}
    if labels.get("uid"):
        pod["uid"] = labels["uid"]
    if alert.name == RUNNING_NOT_READY:
        return "\n".join(_running_not_ready(client, prometheus_url, pod, scope, start, end, anchor.timestamp()))

    lines, log_start = _crash_loop(client, prometheus_url, {**pod, "container": labels["container"]}, start, end)
    lines.extend(_logs(client, loki_url, labels, [labels["pod"]], log_start, end, container=labels["container"]))
    return "\n".join(lines)


def _crash_loop(client, url, container, start, end) -> tuple[list[str], datetime]:
    waiting = "kube_pod_container_status_waiting_reason"
    restarts = "kube_pod_container_status_restarts_total"
    terminated = "kube_pod_container_status_last_terminated_reason"
    termination_time = "kube_pod_container_status_last_terminated_timestamp"
    metrics = _metric_group(container, waiting, restarts, terminated, termination_time)
    data = _read(client, url, metrics, start, end)
    uids = {sample.labels["uid"] for rows in data.values() for sample in rows if sample.labels.get("uid")}
    if len(uids) > 1:
        return ["부족한 자료: 재시작 표본에서 대상 파드 UID를 하나로 확인할 수 없음."], start
    lines = []
    active = [sample.time for sample in data.get(waiting, [])
              if sample.value == 1 and sample.labels.get("reason") == "CrashLoopBackOff"]
    if active:
        lines.append(f"CrashLoopBackOff 첫 관측 표본: {_time(min(active))}.")
    counts = _timeline(data.get(restarts, []))
    if counts:
        points = sorted(counts)
        last = points[-1]
        lines.append(f"재시작 카운터 마지막 표본: {_time(last)} {counts[last]:g}회.")
        increases = [ts for ts in points if ts - STEP_SECONDS in counts and counts[ts] > counts[ts - STEP_SECONDS]]
        if increases:
            lines.append(f"재시작 카운터 증가 관측: {_time(increases[0])}~{_time(increases[-1])}.")
    reasons = [sample for sample in data.get(terminated, []) if sample.value == 1 and sample.labels.get("reason")]
    if reasons:
        last = max(sample.time for sample in reasons)
        reason_set = {sample.labels["reason"] for sample in reasons if sample.time == last}
        if len(reason_set) == 1:
            reason = next(iter(reason_set))
            terminated_at = _timeline(data.get(termination_time, [])).get(last)
            event = ""
            if terminated_at is not None and start.timestamp() <= terminated_at <= last:
                event = f", 종료 시각 {_time(terminated_at)}"
            lines.append(f"마지막 종료 사유 표본: {reason} ({_time(last)} 관측{event}).")
    if not lines:
        lines.append("부족한 자료: 대상 컨테이너의 CrashLoopBackOff·재시작·종료 표본.")
    observed = [sample.time for rows in data.values() for sample in rows]
    if observed:
        start = datetime.fromtimestamp(min(observed), UTC)
    return lines, start


def _running_not_ready(client, url, pod, scope, start, end, anchor) -> list[str]:
    ready = "kube_pod_status_ready"
    placement = "kube_pod_info"
    target_ready = _running_ready(pod)
    info = metric_selector(placement, pod, 'node!=""')
    data = _read(client, url, f"({target_ready}) or {info}", start, end)
    uids = {sample.labels["uid"] for sample in data.get(ready, []) if sample.labels.get("uid")}
    if len(uids) > 1:
        return ["부족한 자료: Running 상태의 대상 파드 UID를 하나로 확인할 수 없음."]
    target = _timeline(data.get(ready, []))
    nearby = {ts: value for ts, value in target.items() if abs(ts - anchor) <= 5 * STEP_SECONDS}
    not_ready = [ts for ts, value in nearby.items() if value == 0]
    if not not_ready:
        return ["부족한 자료: 알림 시각 주변에 Running이면서 Ready가 꺼진 대상 파드 표본."]
    onset = min(not_ready)
    while target.get(onset - STEP_SECONDS) == 0:
        onset -= STEP_SECONDS
    lines = [f"대상 파드 Running·NotReady 연속 구간 첫 표본: {_time(onset)}."]
    nodes = {sample.labels["node"] for sample in data.get(placement, []) if sample.time == onset and sample.labels.get("node")}
    if len(nodes) != 1:
        return [*lines, "부족한 자료: NotReady가 관측된 시각의 대상 배치 노드."]
    node = next(iter(nodes))
    members = metric_selector(placement, {**scope, "node": node})
    peers = f"({_running_ready(scope)}) and on ({_POD_KEY}) {members}"
    conditions = metric_selector("kube_node_status_condition", {**scope, "node": node, "condition": "Ready"})
    context = _read(client, url, f"({peers}) or {conditions}", start, end)
    statuses = {
        sample.labels.get("status") for sample in context.get("kube_node_status_condition", [])
        if sample.value == 1 and sample.time == onset
    } - {None}
    if len(statuses) == 1:
        status = next(iter(statuses))
        lines.append(f"같은 시각 {node}의 Ready 조건: {status.capitalize()}.")
    else:
        lines.append(f"부족한 자료: 같은 시각 {node}의 Ready 조건을 하나로 확인할 표본.")
    peer_samples = {}
    for sample in context.get(ready, []):
        namespace = sample.labels.get("namespace")
        name = sample.labels.get("pod")
        uid = sample.labels.get("uid")
        if all((namespace, name, uid)) and (namespace, name) != (pod["namespace"], pod["pod"]):
            peer_samples.setdefault((namespace, name, uid), []).append(sample)
    affected = set()
    for (namespace, name, _), samples in peer_samples.items():
        timeline = _timeline(samples)
        if any(value == 0 and abs(ts - onset) <= 5 * STEP_SECONDS and timeline.get(ts - STEP_SECONDS) == 1
               for ts, value in timeline.items()):
            affected.add(f"{namespace}/{name}")
    if affected:
        lines.append(f"±5분 이내 같은 노드에서 Ready→NotReady로 바뀐 다른 Running 파드 {len(affected)}개: {', '.join(sorted(affected)[:6])}.")
    else:
        lines.append("부족한 자료: 같은 노드의 다른 파드에서 같은 구간 Ready 전환을 확인할 표본.")
    return lines


def _running_ready(labels: dict[str, str]) -> str:
    readiness = metric_selector("kube_pod_status_ready", {**labels, "condition": "true"})
    running = metric_selector("kube_pod_status_phase", {**labels, "phase": "Running"})
    return f"{readiness} and on ({_POD_KEY}) ({running} == 1)"


def _logs(client, url, labels, pods, start, end, *, container) -> list[str]:
    missing = "부족한 자료: 대상 파드의 같은 구간 오류 로그."
    if not url:
        return [missing]
    matchers = [f"{key}={json.dumps(labels[key])}" for key in ("cluster", "env", "namespace") if labels.get(key)]
    matchers.append(f"pod={json.dumps(pods[0])}")
    matchers.append(f"container={json.dumps(container)}")
    selector = "{" + ",".join(matchers) + "}"
    result = query_logs(client, url, selector, start, end, 12, line_regex=_ERRORS, timeout=_TIMEOUT)
    lines = {}
    for item in result.lines:
        if (
            start <= item.time <= end and re.search(_ERRORS, item.line) and item.stream.get("pod") in pods
            and (not container or item.stream.get("container") == container)
        ):
            pod = item.stream["pod"]
            message = item.line[:300]
            snippets = f"- {_time(item.time.timestamp())} {pod}: {message}"
            lines[pod, message] = snippets
    if lines:
        snippets = list(lines.values())
        return ["같은 구간의 대상 파드 오류 로그 (Loki 발췌):", *snippets[-3:]]
    return [missing]


def _read(client, url, query, start, end) -> dict[str, list[Sample]]:
    try:
        series = query_range(client, url, query, start, end, timeout=_TIMEOUT)
        data: dict[str, list[Sample]] = {}
        for row in series:
            labels = row["metric"]
            points = data.setdefault(labels["__name__"], [])
            for ts, value in row["values"]:
                ts, value = float(ts), float(value)
                if start.timestamp() <= ts <= end.timestamp() and math.isfinite(value):
                    points.append(Sample(labels, ts, value))
        return data
    except (httpx.HTTPError, PrometheusQueryError, TypeError, KeyError, ValueError):
        return {}


def _timeline(samples: list[Sample]) -> dict[float, float]:
    by_time: dict[float, set[float]] = {}
    for sample in samples:
        by_time.setdefault(sample.time, set()).add(sample.value)
    return {ts: next(iter(values)) for ts, values in by_time.items() if len(values) == 1}


def _metric_group(labels: dict[str, str], *names: str) -> str:
    # or는 메트릭 이름만 다른 시계열 중 하나를 버릴 수 있다.
    matcher = f'__name__=~{json.dumps("|".join(names))}'
    return metric_selector("", labels, matcher)


def _time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%m-%d %H:%M UTC")
