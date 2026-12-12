"""웹훅을 받는 FastAPI 앱.

실행: uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

import logging
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI

from app import pipeline
from app.bedrock import get_system_prompt
from app.config import get_settings
from app.dedup import get_dedup_store
from app.holmes_client import get_holmes_prompt
from app.logging_setup import configure_logging
from app.masking import get_masker
from app.models import WebhookPayload

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 시작할 때 설정을 읽는다. 필수 값이 빠졌으면 여기서 실패해 컨테이너가 바로 멈춘다
    settings = get_settings()
    configure_logging(settings.log_level)
    # 마스킹 규칙이 틀리면 여기서 멈춘다. 마스킹 없이 Bedrock에 보내는 일을 막기 위해서다
    masker = get_masker()
    # 시스템 프롬프트 파일이 없거나 비어 있어도 여기서 멈춘다
    get_system_prompt()
    # holmes 모드면 Holmes 조사 지시문도 확인한다 (1단계 방식은 비상용으로 함께 쓰므로 위 프롬프트도 필요하다)
    if settings.analysis_mode == "holmes":
        get_holmes_prompt()
    # 중복 방지 DB를 만든다. 데이터 폴더(DATA_DIR)에 쓸 수 없으면 여기서 멈춘다 (볼륨 권한 문제를 바로 알 수 있게)
    dedup = get_dedup_store()
    logger.info(
        "ai-analyzer started",
        extra={
            "fields": {
                "analysis_mode": settings.analysis_mode,
                "model": settings.bedrock_model_id,
                "masking_rules": len(masker.rules),
                "dedup_db": str(dedup.path),
            }
        },
    )
    yield


app = FastAPI(title="DangUBI AIOps", lifespan=lifespan)


@app.get("/healthz")
def healthz() -> dict:
    # 에이전트 프로세스가 살아 있는지만 답한다. Prometheus·Bedrock 상태는 보지 않는다
    # (외부 서비스가 잠깐 죽었다고 에이전트를 재시작·롤백하지 않기 위해)
    return {"status": "ok"}


@app.post("/webhook")
def webhook(payload: WebhookPayload, background_tasks: BackgroundTasks) -> dict:
    """Alertmanager 웹훅. 분석은 응답을 보낸 뒤 백그라운드에서 한다.

    Bedrock 호출은 몇 초 걸린다. 끝날 때까지 응답을 미루면 Alertmanager가 시간 초과로 보고 다시 보낼 수 있다.
    """
    # resolved는 분석하지 않는다. ai_analyze 라벨은 Alertmanager route에서도 거르지만,
    # 설정 실수로 다른 알람이 들어와도 Bedrock 비용·채널 소음이 생기지 않도록 한 번 더 확인한다
    targets = [alert for alert in payload.alerts if alert.status == "firing" and alert.wants_ai_analysis]

    log_fields = {
        "group_key": payload.group_key,
        "received": len(payload.alerts),
        "targets": len(targets),
    }

    if not targets:
        logger.info("webhook skipped: no firing alerts to analyze", extra={"fields": log_fields})
        return {"status": "skipped", "alerts": 0}

    logger.info("webhook accepted", extra={"fields": log_fields})
    background_tasks.add_task(pipeline.analyze_group, payload, targets)
    return {"status": "accepted", "alerts": len(targets)}
