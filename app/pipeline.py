"""알람 묶음 1개를 분석하는 흐름.

지금은 받은 내용만 로그로 남긴다. 다음 커밋에서 아래 순서로 채운다.
  3. 컨텍스트 수집 (Prometheus, Loki, 런북)
  4. 마스킹
  5. Bedrock 호출
  6. Slack 전송
  7. 중복 방지
"""

import logging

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
