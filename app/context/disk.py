"""Holmes 조사 전에 대상 파일시스템의 용량 변화를 확인한다."""

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise

import httpx

from app.context.prometheus import STEP_SECONDS, PrometheusQueryError, query_range

# Critical이 뜨면 AlmostFull은 억제되므로 두 알람 모두 같은 사전 조회를 받는다
DISK_ALERTS = frozenset({"NodeDiskAlmostFull", "NodeDiskCritical"})
_FILESYSTEM_LABELS = ("env", "cluster", "job", "instance", "mountpoint", "device", "fstype")
_AVAIL = "node_filesystem_avail_bytes"
_SIZE = "node_filesystem_size_bytes"
_CHANGE_WINDOW_SECONDS = 600
_MAX_INTERVALS = 1800
_QUERY_TIMEOUT_SECONDS = 3.0


@dataclass(frozen=True)
class _Sample:
    timestamp: float
    available: float
    size: float


def disk_evidence(
    client: httpx.Client,
    prometheus_url: str,
    labels: dict[str, str],
    start: datetime,
    end: datetime,
    alert_start: datetime,
) -> str:
    """알람 이전의 최대 단기 감소와 이후의 회복을 조회한 표본으로 요약한다."""
    if not labels.get("instance") or not labels.get("mountpoint"):
        return "부족한 자료: 대상 파일시스템의 instance 또는 mountpoint 라벨."

    target = {name: labels[name] for name in _FILESYSTEM_LABELS if labels.get(name)}
    matchers = ",".join(f"{name}={json.dumps(value, ensure_ascii=False)}" for name, value in target.items())
    expr = f'{{__name__=~"{_AVAIL}|{_SIZE}",{matchers}}}'
    start_ts, end_ts = start.timestamp(), end.timestamp()
    # 기본 1분 간격을 쓰고, 긴 재현 평가도 요청당 표본 수를 제한한다.
    step = max(1, math.ceil((end_ts - start_ts) / (_MAX_INTERVALS * STEP_SECONDS))) * STEP_SECONDS
    try:
        results = query_range(client, prometheus_url, expr, start, end, step=step, timeout=_QUERY_TIMEOUT_SECONDS)
        samples = _matched_samples(results, target, start_ts, end_ts)
    except (httpx.HTTPError, PrometheusQueryError, ValueError, KeyError, TypeError):
        return "부족한 자료: Prometheus 사전 조회에서 대상 파일시스템의 용량을 확인하지 못함."
    if not samples:
        return "부족한 자료: 대상 파일시스템의 가용·전체 바이트 시계열 쌍을 하나로 확인하지 못함."

    latest = samples[-1]
    lines = [f"Prometheus 조회 표본 간격: {step}초. 마지막 표본: {_describe(latest)}."]
    if alert_start.tzinfo is None:
        alert_start = alert_start.replace(tzinfo=UTC)
    alert_ts = alert_start.timestamp()
    before = [sample for sample in samples if sample.timestamp <= alert_ts]
    if step > _CHANGE_WINDOW_SECONDS or not any(
        right.timestamp - left.timestamp <= step and left.size == right.size for left, right in pairwise(before)
    ):
        lines.append("부족한 자료: 알람 시작까지 10분 이내 감소를 비교할 연속 표본.")
        return "\n".join(lines)

    drop = _largest_change(before, step, direction=-1)
    if drop is None:
        lines.append("알람 시작까지 비교 가능한 표본에서 10분 이내 가용 공간 감소가 관측되지 않음.")
        return "\n".join(lines)

    high, low = drop
    lines.append(f"알람 시작까지 10분 이내 최대 감소: {_change(high, low)}.")
    following = []
    for sample in samples:
        if sample.timestamp < low.timestamp:
            continue
        if sample.size != low.size:
            lines.append("부족한 자료: 전체 용량이 바뀐 뒤의 표본은 이전 파일시스템과 직접 비교하기 어려움.")
            break
        following.append(sample)

    if len(following) < 2:
        lines.append("부족한 자료: 하락 뒤 회복을 비교할 표본.")
        return "\n".join(lines)

    rebound = _largest_change(following, step, direction=1)
    if rebound:
        lines.append(f"하락 뒤 10분 이내 최대 증가: {_change(*rebound)}.")
    recovered = next((sample for sample in following[1:] if sample.available >= high.available), None)
    if recovered:
        lines.append(f"하락 전 가용 바이트 수준에 처음 다시 도달한 관측 표본: {_describe(recovered)}.")
    else:
        lines.append("하락 전 가용 바이트 수준에 다시 도달한 표본은 하락 뒤 같은 용량의 조회 결과에서 관측되지 않음.")
    return "\n".join(lines)


def _matched_samples(results: list[dict], target: dict[str, str], start: float, end: float) -> list[_Sample]:
    series = {}
    for item in results:
        labels = item["metric"]
        if not isinstance(labels, dict):
            raise ValueError("시계열 라벨을 읽을 수 없음")
        name = labels.get("__name__")
        if name not in (_AVAIL, _SIZE) or any(labels.get(key) != value for key, value in target.items()):
            continue
        if name in series:
            return []
        series[name] = item
    if len(series) != 2:
        return []

    available, size = series[_AVAIL], series[_SIZE]
    if {**available["metric"], "__name__": _SIZE} != size["metric"]:
        return []
    available_points = {float(ts): float(value) for ts, value in available["values"]}
    sizes = {float(ts): float(value) for ts, value in size["values"]}
    return [
        _Sample(ts, available_points[ts], sizes[ts])
        for ts in sorted(available_points.keys() & sizes.keys())
        if start <= ts <= end and 0 <= available_points[ts] <= sizes[ts] and 0 < sizes[ts] < math.inf
    ]


def _largest_change(samples: list[_Sample], step: int, *, direction: int) -> tuple[_Sample, _Sample] | None:
    best = None
    magnitude = 0.0
    for index, current in enumerate(samples):
        next_timestamp = current.timestamp
        for prior_index in range(index - 1, -1, -1):
            previous = samples[prior_index]
            if (
                current.timestamp - previous.timestamp > _CHANGE_WINDOW_SECONDS
                or next_timestamp - previous.timestamp > step
                or previous.size != current.size
            ):
                break
            changed = direction * (current.available - previous.available)
            if changed > magnitude:
                magnitude = changed
                best = previous, current
            next_timestamp = previous.timestamp
    return best


def _describe(sample: _Sample) -> str:
    when = datetime.fromtimestamp(sample.timestamp, UTC).strftime("%m-%d %H:%M UTC")
    return f"{when} {sample.available / 1e9:.2f}GB ({sample.available / sample.size:.2%})"


def _change(before: _Sample, after: _Sample) -> str:
    byte_change = (after.available - before.available) / 1e9
    points = 100 * (after.available - before.available) / before.size
    return f"{_describe(before)} → {_describe(after)}, {byte_change:+.2f}GB ({points:+.2f}%p)"
