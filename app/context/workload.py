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
REPLICA_MISMATCH = "KubeDeploymentReplicasMismatch"
JOB_FAILED = "KubeJobFailed"
WORKLOAD_ALERTS = {CRASH_LOOP, RUNNING_NOT_READY, REPLICA_MISMATCH, JOB_FAILED}
_ERRORS = r"(?i)error|fail|fatal|panic|exception|required|missing|denied|timeout|oom"
_SWIFT_ERRORS = r"(?i)swift.*503|503.*swift"
_SWIFT_WRITE_STATUS = re.compile(r"(?i)write Swift object:.*?\b(?:got|HTTP|status(?: code)?[:=]?)\s+([45]\d\d)\b")
_FAILED_STEPS = re.compile(r"실패한 Step.*?:\s*\[([\w, ]+)\]")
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
    if alert.name == JOB_FAILED:
        return "\n".join(_job_failed(client, prometheus_url, loki_url, alert.labels, start, end, anchor))
    start = max(start, anchor - timedelta(minutes=30))
    end = min(end, anchor + timedelta(minutes=30))
    labels = alert.labels
    required = ["cluster", "namespace", "deployment" if alert.name == REPLICA_MISMATCH else "pod"]
    if alert.name == CRASH_LOOP:
        required.append("container")
    if any(not labels.get(key) for key in required):
        return "부족한 자료: 워크로드 조회에 필요한 알림 대상 라벨."

    scope = {key: labels[key] for key in _SCOPE if labels.get(key)}
    namespace = {**scope, "namespace": labels["namespace"]}
    if alert.name == REPLICA_MISMATCH:
        lines, pods = _deployment(client, prometheus_url, namespace, labels["deployment"], start, end)
        if pods:
            swift_collector = labels["namespace"] == "dangubi" and labels["deployment"] == "collector"
            lines.extend(_logs(client, loki_url, labels, pods, start, end, prefer_swift=swift_collector))
        return "\n".join(lines)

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


def _deployment(client, url, namespace, deployment, start, end) -> tuple[list[str], list[str]]:
    labels = {**namespace, "deployment": deployment}
    wanted = "kube_deployment_spec_replicas"
    available = "kube_deployment_status_replicas_available"
    pod_owner = metric_selector("kube_pod_owner", {**namespace, "owner_kind": "ReplicaSet", "owner_is_controller": "true"})
    rs_owner = metric_selector("kube_replicaset_owner", {
        **namespace, "owner_kind": "Deployment", "owner_is_controller": "true", "owner_name": deployment,
    })
    pods = f'label_replace(({pod_owner} == 1), "replicaset", "$1", "owner_name", "(.+)")'
    ownership = f"{pods} and on (cluster, env, namespace, replicaset) ({rs_owner} == 1)"
    replicas = _metric_group(labels, wanted, available)
    query = f"{replicas} or ({ownership})"
    data = _read(client, url, query, start, end)
    target = _timeline(data.get(wanted, []))
    actual = _timeline(data.get(available, []))
    common = target.keys() & actual.keys()
    lines = []
    if common:
        last = max(common)
        lines.append(f"복제본 마지막 공통 표본: {_time(last)} 목표 {target[last]:g}개, 가용 {actual[last]:g}개.")
        changes = [ts for ts in common if ts - STEP_SECONDS in common and (
            target[ts], actual[ts]) != (target[ts - STEP_SECONDS], actual[ts - STEP_SECONDS])]
        if changes:
            change = max(changes)
            prev = change - STEP_SECONDS
            lines.append(f"복제본 수의 가장 최근 변화 표본: {_time(change)} 목표 {target[prev]:g}→{target[change]:g}개, 가용 {actual[prev]:g}→{actual[change]:g}개.")
    else:
        lines.append("부족한 자료: 목표·가용 복제본을 함께 확인할 표본.")
    owners = data.get("kube_pod_owner", [])
    last_seen = {}
    for sample in owners:
        if sample.labels.get("pod"):
            last_seen[sample.labels["pod"]] = max(sample.time, last_seen.get(sample.labels["pod"], sample.time))
    names = sorted(last_seen, key=lambda name: (-last_seen[name], name))[:4]
    if not names:
        lines.append("부족한 자료: 당시 Deployment → ReplicaSet → Pod 소유 관계.")
    return lines, names


def _job_failed(client, url, loki_url, labels, start, end, anchor) -> list[str]:
    if any(not labels.get(key) for key in ("cluster", "namespace", "job_name")):
        return ["부족한 자료: 실패한 Job의 클러스터·네임스페이스·이름."]
    start = max(start, anchor - timedelta(hours=2, minutes=15))
    end = min(end, anchor + timedelta(hours=26))
    namespace = {key: labels[key] for key in (*_SCOPE, "namespace") if labels.get(key)}
    job = labels["job_name"]
    target = {**namespace, "job_name": job}
    pod_owner = metric_selector("kube_pod_owner", {
        **namespace, "owner_kind": "Job", "owner_is_controller": "true", "owner_name": job,
    })
    metrics = _metric_group(target, "kube_job_failed", "kube_job_status_failed", "kube_job_owner", "kube_job_status_start_time")
    # 실패한 Job과 파드 증거는 TTL으로 삭제될 수 있어 알림에 가까운 구간에서 찾는다.
    job_end = min(end, anchor + timedelta(minutes=30))
    data = _read(client, url, f"{metrics} or ({pod_owner} == 1)", start, job_end)
    failed = [sample.time for sample in data.get("kube_job_failed", [])
              if sample.value == 1 and sample.labels.get("condition") == "true"]
    lines = []
    if failed:
        lines.append(f"Job Failed 조건 첫 관측: {_time(min(failed))}.")
    else:
        lines.append("부족한 자료: Job의 Failed 조건 표본.")
    reasons = sorted({sample.labels["reason"] for sample in data.get("kube_job_status_failed", [])
                      if sample.value > 0 and sample.labels.get("reason")})
    if reasons:
        lines.append(f"Kubernetes Job 실패 사유: {', '.join(reasons)}.")
    cronjobs = {sample.labels["owner_name"] for sample in data.get("kube_job_owner", [])
                if sample.value == 1 and sample.labels.get("owner_kind") == "CronJob" and sample.labels.get("owner_name")}
    if len(cronjobs) == 1:
        cronjob = next(iter(cronjobs))
        lines.append(f"Job 소유 CronJob: {cronjob}.")
        lines.extend(_next_cronjob_run(client, url, namespace, cronjob, job, anchor, end))
    pods = sorted({sample.labels["pod"] for sample in data.get("kube_pod_owner", []) if sample.labels.get("pod")})[:4]
    if pods:
        starts = {sample.value for sample in data.get("kube_job_status_start_time", []) if sample.value > 0}
        if len(starts) == 1:
            started = next(iter(starts))
            if start.timestamp() <= started <= anchor.timestamp():
                start = datetime.fromtimestamp(started, UTC)
        lines.extend(_logs(client, loki_url, labels, pods, start, job_end, job_failure=True))
    else:
        lines.append("부족한 자료: 해당 Job 소유 파드와 당시 로그.")
    return lines


def _next_cronjob_run(client, url, namespace, cronjob, failed_job, anchor, end) -> list[str]:
    if end == anchor:
        return ["후속 실행은 분석 기준 시각까지 확인할 수 있는 표본이 없음."]
    owner = metric_selector("kube_job_owner", {
        **namespace, "owner_kind": "CronJob", "owner_is_controller": "true", "owner_name": cronjob,
    })
    state = _metric_group(namespace, "kube_job_status_start_time", "kube_job_complete", "kube_job_failed")
    query = f"{state} and on (cluster, env, namespace, job_name) ({owner} == 1)"
    data = _read(client, url, query, anchor, end)
    newer = sorted({
        (sample.value, sample.labels["job_name"])
        for sample in data.get("kube_job_status_start_time", [])
        if anchor.timestamp() < sample.value <= sample.time and sample.labels.get("job_name")
        and sample.labels["job_name"] != failed_job
    })
    if not newer:
        return ["부족한 자료: 분석 범위 안에서 같은 CronJob의 후속 실행 시작을 확인할 표본."]
    started, job = newer[0]
    if sum(time == started for time, _ in newer) != 1:
        return ["부족한 자료: 같은 CronJob의 첫 후속 실행을 하나로 확인할 표본."]
    status = [
        label for metric, label in (("kube_job_complete", "Complete"), ("kube_job_failed", "Failed"))
        if any(sample.labels.get("job_name") == job and sample.labels.get("condition") == "true"
               and sample.value == 1 and sample.time >= started for sample in data.get(metric, []))
    ]
    observed = status[0] if len(status) == 1 else "최종 상태 미확인"
    return [f"같은 CronJob의 첫 후속 실행: {job}, {_time(started)} 시작, {observed}."]


def _logs(client, url, labels, pods, start, end, *, container=None, prefer_swift=False, job_failure=False) -> list[str]:
    missing = "부족한 자료: 대상 파드의 같은 구간 오류 로그."
    if not url:
        return [missing]
    matchers = [f"{key}={json.dumps(labels[key])}" for key in ("cluster", "env", "namespace") if labels.get(key)]
    if len(pods) == 1:
        matchers.append(f"pod={json.dumps(pods[0])}")
    else:
        names = "|".join(re.escape(pod) for pod in pods)
        matchers.append(f"pod=~{json.dumps(names)}")
    if container:
        matchers.append(f"container={json.dumps(container)}")
    selector = "{" + ",".join(matchers) + "}"
    pattern = f"{_ERRORS}|swift|503" if prefer_swift else _ERRORS
    if job_failure:
        pattern += "|DailyResultDecider|실패"
    result = query_logs(client, url, selector, start, end, 12, line_regex=pattern, timeout=_TIMEOUT)
    lines = {}
    for item in result.lines:
        if (
            start <= item.time <= end and re.search(pattern, item.line) and item.stream.get("pod") in pods
            and (not container or item.stream.get("container") == container)
        ):
            pod = item.stream["pod"]
            write_status = _SWIFT_WRITE_STATUS.search(item.line) if prefer_swift else None
            # 응답 코드를 보존하고 Swift 객체 URL 전체는 요청에 넣지 않는다.
            message = f"write Swift object: HTTP {write_status[1]}" if write_status else item.line[:300]
            steps = _FAILED_STEPS.search(item.line) if job_failure else None
            if steps:
                message = f"배치 종료 로그 FAILED. 실패 단계: {steps[1]}"
            snippets = f"- {_time(item.time.timestamp())} {pod}: {message}"
            lines[pod, message] = snippets
    if lines:
        snippets = sorted(lines.values(), key=lambda line: (
            bool(prefer_swift and re.search(_SWIFT_ERRORS, line)) or (job_failure and "배치 종료 로그 FAILED" in line)
        ))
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
