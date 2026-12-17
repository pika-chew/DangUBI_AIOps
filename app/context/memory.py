"""노드 메모리 알림의 임계값 이탈과 회복을 Prometheus 표본으로 확인한다."""

import math
import re
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import httpx

from app.context.prometheus import STEP_SECONDS, PrometheusQueryError, extract_expr, metric_selector, query_range
from app.models import Alert

MEMORY_ALERT = "NodeMemoryHigh"
_AVAILABLE = "node_memory_MemAvailable_bytes"
_TOTAL = "node_memory_MemTotal_bytes"
_OOM = "node_vmstat_oom_kill"
_THRESHOLD = re.compile(
    r"\s*node_memory_MemAvailable_bytes(?:\{[^}]*\})?\s*/\s*"
    r"node_memory_MemTotal_bytes(?:\{[^}]*\})?\s*\*\s*100\s*<\s*(\d+(?:\.\d+)?)\s*"
)


def memory_evidence(client: httpx.Client, url: str, alert: Alert, start: datetime, end: datetime) -> str:
    scope = {key: alert.labels[key] for key in ("cluster", "env", "instance", "job") if alert.labels.get(key)}
    if not scope.get("cluster") or not scope.get("instance"):
        return "부족한 자료: 노드 메모리 조회에 필요한 클러스터·호스트 라벨."

    alert_time = alert.starts_at
    if alert_time.tzinfo is None:
        alert_time = alert_time.replace(tzinfo=UTC)
    anchor = min(alert_time, end)
    start = max(start, anchor - timedelta(hours=2))
    end = min(end, anchor + timedelta(hours=6))
    query = metric_selector("", scope, f'__name__=~"{_AVAILABLE}|{_TOTAL}|{_OOM}"')
    try:
        rows = query_range(client, url, query, start, end, timeout=3.0)
        available, available_labels = _series(rows, _AVAILABLE, scope, start, end)
        total, total_labels = _series(rows, _TOTAL, scope, start, end)
        oom, oom_labels = _series(rows, _OOM, scope, start, end)
    except (httpx.HTTPError, PrometheusQueryError, KeyError, TypeError, ValueError):
        return "부족한 자료: Prometheus에서 노드 메모리·OOM 카운터 표본을 조회하지 못함."

    percentages = {
        ts: available[ts] / total[ts] * 100 for ts in sorted(available.keys() & total.keys())
        if 0 <= available[ts] <= total[ts] and total[ts] > 0
    }
    if not percentages or available_labels != total_labels:
        return "부족한 자료: 동일 노드의 가용·전체 메모리 표본 쌍."

    latest = max(percentages)
    lines = [f"가용 메모리 마지막 표본: {_time(latest)} {percentages[latest]:.2f}%."]
    threshold = _THRESHOLD.fullmatch(extract_expr(alert.generator_url) or "")
    if not threshold or not 0 < float(threshold[1]) <= 100:
        line = "부족한 자료: 당시 규칙 식의 가용 메모리 임계값."
        return "\n".join([*lines, line, _oom_evidence(oom if oom_labels == available_labels else {}, min(percentages), latest)])

    limit = float(threshold[1])
    near = [ts for ts, ratio in percentages.items() if ratio < limit and abs(ts - anchor.timestamp()) <= 10 * STEP_SECONDS]
    if not near:
        return "\n".join([*lines, f"부족한 자료: 알림 시각 주변의 가용 메모리 {limit:g}% 미만 표본."])

    closest = min(near, key=lambda ts: abs(ts - anchor.timestamp()))
    first = last = closest
    while percentages.get(first - STEP_SECONDS, limit) < limit:
        first -= STEP_SECONDS
    while percentages.get(last + STEP_SECONDS, limit) < limit:
        last += STEP_SECONDS
    minimum = min((ts for ts in percentages if first <= ts <= last), key=percentages.__getitem__)
    elapsed = int((last - first) / STEP_SECONDS)
    lines.append(f"가용 메모리 {limit:g}% 미만 연속 표본: {_time(first)} ~ {_time(last)} (첫 표본과 마지막 표본 사이 {elapsed}분).")
    lines.append(f"이 구간 가용 메모리 최저 표본: {_time(minimum)} {percentages[minimum]:.2f}%.")
    recovered = last + STEP_SECONDS
    if recovered in percentages:
        lines.append(f"{limit:g}% 이상 회복 첫 표본: {_time(recovered)} {percentages[recovered]:.2f}%.")
    elif last == latest and latest + STEP_SECONDS > end.timestamp():
        lines.append(f"조회 종료까지 관측된 마지막 표본도 {limit:g}% 미만.")
    else:
        lines.append("부족한 자료: 연속 저하 구간 직후의 회복 표본.")
    lines.append(_oom_evidence(oom if oom_labels == available_labels else {}, first, min(recovered, latest)))
    return "\n".join(lines)


def _series(rows: list[dict], metric: str, scope: dict, start: datetime, end: datetime) -> tuple[dict, dict]:
    matches = [row for row in rows if row["metric"].get("__name__") == metric
               and all(row["metric"].get(k) == v for k, v in scope.items())]
    if len(matches) != 1:
        return {}, {}
    series = matches[0]
    points = {
        float(ts): float(value) for ts, value in series["values"]
        if start.timestamp() <= float(ts) <= end.timestamp() and math.isfinite(float(value))
    }
    return points, {key: value for key, value in series["metric"].items() if key != "__name__"}


def _oom_evidence(oom: dict, first: float, last: float) -> str:
    points = sorted(ts for ts in oom if first <= ts <= last)
    if len(points) < 2 or points[0] != first or points[-1] != last:
        return "부족한 자료: 메모리 저하 구간을 덮는 OOM 카운터 표본."
    increments = [oom[right] - oom[left] for left, right in pairwise(points) if right - left == STEP_SECONDS]
    if len(increments) != len(points) - 1 or any(change < 0 for change in increments):
        return "부족한 자료: 표본 누락 또는 초기화로 OOM 카운터의 전체 증가량을 확정하기 어려움."
    return f"같은 구간 호스트 OOM kill 카운터 증가: {sum(increments):g}회."


def _time(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%m-%d %H:%M UTC")
