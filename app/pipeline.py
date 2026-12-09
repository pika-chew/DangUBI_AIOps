"""알람 묶음 1개를 분석하는 흐름.

지금은 컨텍스트를 모으고 요약을 로그로 남긴다. 다음 커밋에서 아래 순서로 채운다.
  3. 컨텍스트 수집 (Prometheus, Loki, 런북)  ← 완료
  4. 마스킹
  5. Bedrock 호출
  6. Slack 전송
  7. 중복 방지
"""

import logging

from app.config import get_settings
from app.context import GroupContext, collect_context
from app.models import Alert, WebhookPayload

logger = logging.getLogger(__name__)


def analyze_group(payload: WebhookPayload, alerts: list[Alert]) -> None:
    """웹훅 응답을 보낸 뒤 백그라운드에서 실행된다. 여기서 난 오류는 Alertmanager에 전달되지 않는다."""
    logger.info(
        "analysis started",
        extra={
            "fields": {
                "group_key": payload.group_key,
                "alertnames": sorted({alert.name for alert in alerts}),
                "alert_count": len(alerts),
            }
        },
    )

    # 백그라운드 작업의 예외는 아무도 받아 주지 않으므로 여기서 잡아 로그로 남긴다
    try:
        group = collect_context(alerts, get_settings())
    except Exception:
        logger.exception("context collection failed", extra={"fields": {"group_key": payload.group_key}})
        return

    _log_context_summary(payload.group_key, group)


def _log_context_summary(group_key: str, group: GroupContext) -> None:
    # 개수와 실패 사유만 남긴다. 로그 원문·라벨 값은 마스킹 전이라 남기지 않는다 (지시서 4.5)
    for ctx in group.alerts:
        logger.info(
            "context collected",
            extra={
                "fields": {
                    "group_key": group_key,
                    "alertname": ctx.alert.name,
                    "metric_series": len(ctx.metrics.series),
                    "metric_total_series": ctx.metrics.total_series,
                    "metric_error": ctx.metrics.error,
                    "log_lines": len(ctx.logs.lines),
                    "log_skipped": ctx.logs.skipped_reason,
                    "log_error": ctx.logs.error,
                    "runbook": ctx.runbook.source,
                }
            },
        )
    if group.omitted:
        logger.info("context omitted", extra={"fields": {"group_key": group_key, "omitted": group.omitted}})
