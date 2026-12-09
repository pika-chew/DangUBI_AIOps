"""Bedrock Converse API를 1회 호출한다 (1단계는 도구 없이).

AWS 키는 설정(AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY)에 있으면 그 값을 boto3에 직접 넘긴다.
실패해도 예외를 던지지 않고 error에 사유를 담아 돌려준다. pipeline은 이 사유로 "AI 분석 실패(사유)"를 만든다.
"""

import time
from dataclasses import dataclass
from functools import lru_cache

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings, get_settings

# 시스템 프롬프트로 합쳐 보낼 파일 (순서대로)
PROMPT_FILES = ("system.md", "environment.md")
ERROR_MAX_CHARS = 200

# 응답은 보통 몇 초지만 혼잡하면 길어진다. 60초를 넘으면 실패로 보고,
# 일시적 오류(스로틀링, 5xx)는 boto3가 1번 더 시도한다 (max_attempts는 처음 시도 포함)
CLIENT_CONFIG = Config(
    connect_timeout=5,
    read_timeout=60,
    retries={"max_attempts": 2, "mode": "standard"},
)


class SystemPromptError(Exception):
    pass


@dataclass
class BedrockResult:
    text: str | None  # 모델이 쓴 답 (실패면 None)
    model_id: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    stop_reason: str | None = None
    error: str | None = None


@lru_cache
def get_system_prompt() -> str:
    """시스템 프롬프트(역할·규칙)와 인프라 환경 설명을 한 번 읽어 합친다.

    둘 중 하나라도 없거나 비어 있으면 앱이 시작하지 않게 예외를 던진다.
    환경 설명을 따로 둔 이유: 인프라가 바뀌면 규칙은 그대로 두고 environment.md만 고치면 된다.
    """
    prompts_dir = get_settings().prompts_dir
    return "\n\n".join(_read_prompt(prompts_dir / name) for name in PROMPT_FILES)


def _read_prompt(path) -> str:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SystemPromptError(f"{path} 읽기 실패: {exc}") from exc
    if not text:
        raise SystemPromptError(f"{path}가 비어 있음")
    return text


@lru_cache
def get_bedrock_client():
    # 클라이언트는 만들 때 비용이 있어 한 번 만들어 재사용한다 (여러 스레드에서 같이 써도 안전하다)
    settings = get_settings()
    credentials = {}
    if settings.aws_access_key_id and settings.aws_secret_access_key:
        # 설정(.env 또는 환경 변수)에 키가 있으면 그 키만 쓴다. 없으면 boto3 기본 방식으로 찾는다
        credentials = {
            "aws_access_key_id": settings.aws_access_key_id.get_secret_value(),
            "aws_secret_access_key": settings.aws_secret_access_key.get_secret_value(),
        }
    return boto3.client("bedrock-runtime", region_name=settings.aws_region, config=CLIENT_CONFIG, **credentials)


def converse(client, settings: Settings, system_prompt: str, user_text: str) -> BedrockResult:
    model_id = settings.bedrock_model_id
    inference_config = {"maxTokens": settings.bedrock_max_tokens}
    # 값이 비어 있으면(None) 넣지 않는다. Claude Haiku 5.5는 기본값이 아닌 temperature를 거부한다
    if settings.bedrock_temperature is not None:
        inference_config["temperature"] = settings.bedrock_temperature

    started = time.monotonic()
    try:
        response = client.converse(
            modelId=model_id,
            system=[{"text": system_prompt}],
            messages=[{"role": "user", "content": [{"text": user_text}]}],
            inferenceConfig=inference_config,
        )
    except ClientError as exc:
        # AWS가 거절한 경우: 권한 없음(AccessDenied), 요청 과다(Throttling), 모델 사용 불가 등
        error = exc.response.get("Error", {})
        return BedrockResult(
            text=None,
            model_id=model_id,
            latency_ms=_elapsed_ms(started),
            error=_short(f"{error.get('Code', 'ClientError')}: {error.get('Message', '')}"),
        )
    except BotoCoreError as exc:
        # 요청이 AWS까지 가지 못했거나 답을 못 받은 경우: 시간 초과, 연결 실패, 자격 증명 없음 등
        return BedrockResult(
            text=None, model_id=model_id, latency_ms=_elapsed_ms(started), error=_short(f"{type(exc).__name__}: {exc}")
        )

    usage = response.get("usage", {})
    result = BedrockResult(
        text=None,
        model_id=model_id,
        input_tokens=usage.get("inputTokens", 0),
        output_tokens=usage.get("outputTokens", 0),
        latency_ms=response.get("metrics", {}).get("latencyMs", _elapsed_ms(started)),
        stop_reason=response.get("stopReason"),
    )

    # content에는 글(text) 말고 추론 과정(reasoningContent) 같은 블록이 섞일 수 있어 글만 모은다
    blocks = response.get("output", {}).get("message", {}).get("content", [])
    text = "".join(block["text"] for block in blocks if "text" in block).strip()

    if result.stop_reason == "max_tokens":
        # 답이 중간에 잘려 JSON이 깨졌을 가능성이 크다. BEDROCK_MAX_TOKENS를 늘려야 한다는 신호
        result.error = f"응답이 최대 토큰({settings.bedrock_max_tokens})에서 잘림"
    elif not text:
        result.error = f"빈 응답 (stopReason: {result.stop_reason})"
    else:
        result.text = text
    return result


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _short(message: str) -> str:
    return message[:ERROR_MAX_CHARS]
