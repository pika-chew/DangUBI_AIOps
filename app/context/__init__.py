"""1차 컨텍스트 수집: 메트릭(Prometheus), 로그(Loki), 런북을 알람마다 모은다.

pipeline에서는 이 파일의 collect_context()만 부르면 된다.
각 조회는 실패해도 멈추지 않고 결과 안에 사유를 남기므로, 여기서도 예외를 던지지 않는다.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from app.config import Settings
from app.context.loki import LabelMapping, LogContext, fetch_logs, load_label_mapping
from app.context.prometheus import MetricContext, fetch_metrics
from app.context.runbook import Runbook, load_runbook
from app.models import Alert

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 10  # Prometheus·Loki 조회 1번의 제한 시간
LABEL_MAPPING_FILE = "loki_labels.yaml"


@dataclass
class AlertContext:
    """알람 1개에 대해 모은 자료."""

    alert: Alert
    start: datetime  # 조회한 시간 범위
    end: datetime
    metrics: MetricContext
    logs: LogContext
    runbook: Runbook


@dataclass
class GroupContext:
    """알람 묶음 1개에 대해 모은 자료."""

    alerts: list[AlertContext]
    omitted: int  # CONTEXT_MAX_ALERTS를 넘어 자료를 모으지 않은 알람 수 ("외 N건")


def context_window(starts_at: datetime, minutes: int, now: datetime) -> tuple[datetime, datetime]:
    """알람 시작 전후 minutes분. 단 아직 오지 않은 미래는 조회하지 않는다."""
    start = starts_at - timedelta(minutes=minutes)
    end = min(starts_at + timedelta(minutes=minutes), now)
    # 서버 시계가 어긋나 알람 시작이 "지금"보다 늦게 찍힌 경우 범위가 비지 않게 한다
    if end <= start:
        end = starts_at + timedelta(minutes=minutes)
    return start, end


def collect_context(alerts: list[Alert], settings: Settings, now: datetime | None = None) -> GroupContext:
    now = now or datetime.now(UTC)
    targets = alerts[: settings.context_max_alerts]
    mapping = _load_mapping(settings)
    runbooks: dict[str, Runbook] = {}  # 같은 알람 이름이면 런북을 한 번만 읽는다

    # 연결을 하나 만들어 Prometheus·Loki 조회에 같이 쓴다. with가 끝나면 연결을 닫는다
    with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as client:
        contexts = []
        for alert in targets:
            start, end = context_window(alert.starts_at, settings.context_minutes, now)
            metrics = fetch_metrics(client, settings.prometheus_url, alert.generator_url, alert.labels, start, end)
            if mapping is None:
                logs = LogContext(selector=None, error="Loki 라벨 대응표를 읽지 못함")
            else:
                logs = fetch_logs(
                    client, settings.loki_url, alert.labels, mapping, start, end, settings.log_max_lines
                )
            if alert.name not in runbooks:
                runbooks[alert.name] = load_runbook(settings.runbooks_dir, alert.name)
            contexts.append(
                AlertContext(alert=alert, start=start, end=end, metrics=metrics, logs=logs, runbook=runbooks[alert.name])
            )

    return GroupContext(alerts=contexts, omitted=len(alerts) - len(targets))


def _load_mapping(settings: Settings) -> LabelMapping | None:
    # 알람마다가 아니라 묶음마다 한 번 읽는다. 파일을 고치면 재시작 없이 다음 알람부터 반영된다
    try:
        return load_label_mapping(settings.config_dir / LABEL_MAPPING_FILE)
    except Exception:
        # 파일이 없거나 YAML 문법이 틀려도 메트릭·런북은 계속 모은다
        logger.exception("failed to load loki label mapping")
        return None
