"""KubePodNotReady에 배치 상태와 당시 볼륨 바인딩을 제공한다."""

import json
from datetime import UTC, datetime, timedelta

import httpx

from app.context.prometheus import STEP_SECONDS, PrometheusQueryError, query_range

POD_NOT_READY_ALERT = "KubePodNotReady"
_TIMEOUT = 3.0
_CONTEXT = timedelta(minutes=30)
_BAD_PHASES = {"Pending", "Unknown"}
_SCOPE = ("cluster", "env", "job", "instance")


def pod_scheduling_evidence(
    client: httpx.Client,
    prometheus_url: str,
    labels: dict[str, str],
    start: datetime,
    end: datetime,
    alert_start: datetime,
) -> str:
    if not all(labels.get(key) for key in ("cluster", "namespace", "pod")):
        return "부족한 자료: 대상 클러스터·네임스페이스·파드를 식별할 라벨."

    if alert_start.tzinfo is None:
        alert_start = alert_start.replace(tzinfo=UTC)
    anchor = min(alert_start, end)
    start = max(start, anchor - _CONTEXT)
    end = min(end, anchor + _CONTEXT)
    scope = {key: labels[key] for key in _SCOPE if labels.get(key)}
    pod = {**scope, "namespace": labels["namespace"], "pod": labels["pod"]}
    query = f"{_metric('kube_pod_status_phase', pod)} or {_metric('kube_pod_info', pod)}"
    observations = _query(client, prometheus_url, query, start, end)
    phases = observations.get("kube_pod_status_phase", {})
    uid = labels.get("uid") or _only(
        {row.get("uid") for rows in phases.values() for row in rows if row.get("uid")}
    )
    if not uid:
        return "부족한 자료: 대상 파드의 UID가 없거나 조회 구간에 여러 UID가 관측됨."

    phase_at = {
        ts: _only({row["phase"] for row in rows if row.get("uid") == uid and row.get("phase")})
        for ts, rows in phases.items()
    }
    phase_at = {ts: phase for ts, phase in phase_at.items() if phase}
    if not phase_at:
        return "부족한 자료: 대상 UID의 파드 상태 표본."

    latest = max(phase_at)
    incident = [ts for ts, phase in phase_at.items() if phase in _BAD_PHASES and ts <= anchor.timestamp()]
    if not incident:
        incident = [ts for ts, phase in phase_at.items() if phase in _BAD_PHASES]
        if incident:
            incident = [min(incident)]
    lines = [f"대상 UID의 마지막 상태 표본: {_time(latest)} {phase_at[latest]}."]
    if not incident:
        return "\n".join([*lines, "부족한 자료: 대상 UID의 Pending 또는 Unknown 관측 표본."])

    bad = max(incident)
    onset = _continuous_start(phase_at, bad)
    lines.insert(0, f"대상 UID의 {phase_at[bad]} 연속 구간 첫 관측 표본: {_time(onset)}.")
    placement = observations.get("kube_pod_info", {})
    assigned = {
        ts: {(row["node"], row.get("uid")) for row in rows if row.get("node")}
        for ts, rows in placement.items() if ts <= onset
    }
    previous = max((ts for ts, rows in assigned.items() if rows), default=None)
    node = _only({name for name, _ in assigned[previous]}) if previous is not None else None
    if node:
        previous_uid = _only({item_uid for _, item_uid in assigned[previous]})
        relation = "UID 미확인"
        if previous_uid:
            relation = "대상 UID" if previous_uid == uid else "동일 이름의 이전 UID"
        lines.append(f"상태 전환 시각까지의 마지막 배치 표본: {_time(previous)} {node} ({relation}).")
        node_scope = {**scope, "node": node}
        conditions = _metric("kube_node_status_condition", {**node_scope, "condition": "Ready"})
        unschedulable = _metric("kube_node_spec_unschedulable", node_scope)
        node_observations = _query(client, prometheus_url, f"{conditions} or {unschedulable}", start, end)
        lines.extend(_node_evidence(node_observations, node, onset))
    else:
        lines.append("부족한 자료: 상태 전환 직전의 배치 노드를 하나로 확인할 표본.")

    claims = _metric("kube_persistentvolumeclaim_info", {**scope, "namespace": labels["namespace"]}, 'volumename!=""')
    bound = _metric("kube_persistentvolumeclaim_status_phase", {**scope, "namespace": labels["namespace"], "phase": "Bound"})
    mounts = _metric("kube_pod_spec_volumes_persistentvolumeclaims_info", {**pod, "uid": uid})
    join = "and on (cluster, env, namespace, persistentvolumeclaim)"
    query = f"{claims} {join} ({bound} == 1) {join} ({mounts} == 1)"
    bindings = _query(client, prometheus_url, query, start, end).get("kube_persistentvolumeclaim_info", {})
    rows = bindings.get(onset, [])
    pairs = {
        (row["persistentvolumeclaim"], row["volumename"], row.get("storageclass") or "미확인")
        for row in rows if row.get("persistentvolumeclaim") and row.get("volumename")
    }
    if pairs:
        lines.append("상태 전환 표본의 대상 UID에 연결된 Bound PVC → PV:")
        lines.extend(f"- {pvc} → {pv} (StorageClass {storageclass})" for pvc, pv, storageclass in sorted(pairs)[:4])
        if len(pairs) > 4:
            lines.append(f"- 외 {len(pairs) - 4}건")
        lines.append("부족한 자료: 당시 PV nodeAffinity 원문과 스케줄러 Events. GitOps 선언과 관측값을 구분할 것.")
    else:
        lines.append("부족한 자료: 상태 전환 표본의 대상 UID에 연결된 Bound PVC·PV와 당시 스케줄러 Events.")
    return "\n".join(lines)


def _metric(name: str, labels: dict[str, str], extra: str = "") -> str:
    matchers = [f"{key}={json.dumps(value, ensure_ascii=False)}" for key, value in labels.items()]
    if extra:
        matchers.append(extra)
    return f"{name}{{{','.join(matchers)}}}"


def _query(client: httpx.Client, url: str, expr: str, start: datetime, end: datetime) -> dict:
    try:
        results = query_range(client, url, expr, start, end, timeout=_TIMEOUT)
        observations: dict[str, dict[float, list[dict]]] = {}
        for series in results:
            labels = series["metric"]
            timeline = observations.setdefault(labels["__name__"], {})
            for raw_ts, value in series["values"]:
                ts = float(raw_ts)
                number = float(value)
                if start.timestamp() <= ts <= end.timestamp() and (
                    number == 1 or (number == 0 and labels["__name__"] == "kube_node_spec_unschedulable")
                ):
                    timeline.setdefault(ts, []).append({**labels, "value": int(number)})
        return observations
    except (httpx.HTTPError, PrometheusQueryError, TypeError, KeyError, ValueError):
        return {}


def _node_evidence(observations: dict, node: str, onset: float) -> list[str]:
    readiness = observations.get("kube_node_status_condition", {})
    cordon = observations.get("kube_node_spec_unschedulable", {})
    ready = _only({row.get("status") for row in readiness.get(onset, []) if row.get("node") == node})
    blocked = {
        ts: _only({row["value"] for row in rows if row.get("node") == node})
        for ts, rows in cordon.items()
    }
    scheduled = blocked.get(onset)
    if ready is None and scheduled is None:
        return [f"부족한 자료: {node}의 같은 시각 Ready·스케줄 차단 표본."]
    markers = [
        f"Ready={ready}" if ready is not None else "Ready 미확인",
        f"unschedulable={scheduled}" if scheduled is not None else "unschedulable 미확인",
    ]
    lines = [f"파드 상태 전환과 같은 표본의 노드 {node}: {', '.join(markers)}."]
    if scheduled == 1:
        first = _continuous_start(blocked, onset)
        if blocked.get(first - STEP_SECONDS) == 0:
            lines.append(f"노드 배치 차단 전환(cordon, 0 → 1) 첫 관측 표본: {_time(first)}.")
    return lines


def _continuous_start(timeline: dict, end: float) -> float:
    state = timeline[end]
    while timeline.get(end - STEP_SECONDS) == state:
        end -= STEP_SECONDS
    return end


def _only(values: set):
    return next(iter(values)) if len(values) == 1 else None


def _time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).strftime("%m-%d %H:%M UTC")
