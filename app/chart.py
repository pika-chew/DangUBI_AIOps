"""Slack 메시지의 메트릭 추이 차트에 쓸 표본을 조회한다.

알람 규칙의 PromQL(generatorURL의 g0.expr)에서 비교 조건("> 50", "== 0")을 떼어 값 자체를 조회한다.
구간은 알람 발생 30분 전부터 지금까지(최대 3시간)라서 알람 전의 상승과 이후의 회복이 한 그래프에 담긴다.
알람 대상 시계열(라벨이 같은 것)만 최대 3개, 점은 최대 12개(라벨이 눕지 않는 수). 조회에 실패하거나
맞는 시계열이 없으면 None을 돌려준다 (메시지는 차트 없이 나간다). 읽기 전용 query_range만 쓴다.
"""

import logging
import math
import re
from datetime import UTC, datetime, timedelta

import httpx

from app.context.prometheus import PrometheusQueryError, extract_expr, query_range
from app.models import Alert
from app.slack import Chart, ChartSeries

logger = logging.getLogger(__name__)

LEAD = timedelta(minutes=30)
MAX_WINDOW = timedelta(hours=3)
MAX_POINTS = 12
MIN_STEP_SECONDS = 15
MAX_SERIES = 3
QUERY_TIMEOUT_SECONDS = 3.0
# 시계열 이름으로 쓸 라벨 (앞에서부터 처음 있는 값)
NAME_LABELS = ("pod", "application_name", "slot_name", "device", "mountpoint", "instance", "node")
# 비교 조건: "> 1e9", "== 0", ">= bool 5". 값 자체를 보려고 뗀다
COMPARISON = re.compile(r"\s*(?:>=|<=|==|!=|>|<)\s*(?:bool\s+)?[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?(?![\w.])")
# 무엇을 재는지와 단위. 알람 규칙에 annotation(value_label, value_unit)이 있으면 그것을 쓰고,
# 없으면 아래 기본값(2026-12-17 DangUBI_Infra rules 기준), 그것도 없으면 "알람 값"
DEFAULT_LABELS = {
    "PostgresWalVolumeHigh": ("pg_wal 볼륨 사용률", "%"),
    "PostgresReplayLagHigh": ("replica 적용 대기량", "B"),
    "PostgresWalReceiverDown": ("WAL 수신 (1=정상, 0=끊김)", ""),
    "PostgresSyncNoStandby": ("스트리밍 중인 replica 수", "대"),
    "PostgresCommitBlocked": ("SyncRep 최대 대기", "초"),
    "PostgresReplicationSlotRetained": ("슬롯이 보관한 WAL", "B"),
    "PostgresLoopFlushSlow": ("loop flush 평균 지연", "ms"),
    "PostgresStandbyDiskSaturated": ("vdb busy 비율 (1=100%)", ""),
    "NodeDiskAlmostFull": ("남은 공간 비율", "%"),
    "NodeDiskCritical": ("남은 공간 비율", "%"),
    "KubeJobFailed": ("Job 실패 (1=실패)", ""),
}


def value_expr(expr: str) -> str:
    """알람 식에서 비교 조건을 떼어 값 식으로 만든다."""
    return COMPARISON.sub("", expr)


def chart_window(alert: Alert, now: datetime) -> tuple[datetime, datetime]:
    """알람 발생 30분 전부터 지금까지. 3시간을 넘으면 발생 전후 3시간으로 자른다 (오래된 알람)."""
    start = alert.starts_at - LEAD
    return start, min(now, start + MAX_WINDOW)


def fetch_chart(client: httpx.Client, prometheus_url: str, alert: Alert, now: datetime) -> Chart | None:
    expr = extract_expr(alert.generator_url)
    if not expr:
        return None
    start, end = chart_window(alert, now)
    step = max(MIN_STEP_SECONDS, math.ceil((end - start).total_seconds() / (MAX_POINTS - 1)))
    try:
        results = query_range(client, prometheus_url, value_expr(expr), start, end, step=step, timeout=QUERY_TIMEOUT_SECONDS)
    except (PrometheusQueryError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("chart query failed", extra={"fields": {"alert": alert.name, "error": str(exc)[:200]}})
        return None

    targets = [item for item in results if _is_target(item.get("metric", {}), alert.labels)][:MAX_SERIES]
    series = []
    for item in targets:
        points = []
        for timestamp, value in item.get("values", [])[-MAX_POINTS:]:
            number = float(value)
            if math.isfinite(number):
                points.append((datetime.fromtimestamp(float(timestamp), tz=UTC), number))
        if points:
            series.append(ChartSeries(name=_name(item.get("metric", {}), alert.name), points=points))
    if not series:
        return None
    default_label, default_unit = DEFAULT_LABELS.get(alert.name, ("알람 값", ""))
    label = alert.annotations.get("value_label") or default_label
    unit = alert.annotations.get("value_unit", default_unit)
    if unit == "B":
        # 바이트는 그대로 그리면 축 숫자가 10자리가 넘는다. GB로 바꿔 그린다
        series = [ChartSeries(s.name, [(when, value / 1e9) for when, value in s.points]) for s in series]
        unit = "GB"
    return Chart(title=label, unit=unit, series=series)


def _is_target(series_labels: dict[str, str], alert_labels: dict[str, str]) -> bool:
    """양쪽에 다 있는 라벨 값이 모두 같으면 이 알람의 시계열이다. 겹치는 라벨이 없으면(집계식) 대상으로 본다."""
    shared = (series_labels.keys() & alert_labels.keys()) - {"__name__"}
    return all(series_labels[name] == alert_labels[name] for name in shared)


def _name(labels: dict[str, str], fallback: str) -> str:
    return next((labels[name] for name in NAME_LABELS if labels.get(name)), fallback)
