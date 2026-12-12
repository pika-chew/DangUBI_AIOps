import pytest

from app.bedrock import get_bedrock_client, get_system_prompt
from app.config import get_settings
from app.dedup import get_dedup_store
from app.holmes_client import get_holmes_client, get_holmes_prompt
from app.masking import get_masker
from app.slack import get_slack_client

# 테스트가 개발자 PC의 실제 환경 변수나 .env에 영향을 받지 않도록 모든 설정 키를 지운다
SETTING_KEYS = [
    "SLACK_BOT_TOKEN",
    "AWS_REGION",
    "BEDROCK_MODEL_ID",
    "BEDROCK_MAX_TOKENS",
    "BEDROCK_TEMPERATURE",
    "SLACK_CHANNEL_ID",
    "PROMETHEUS_URL",
    "LOKI_URL",
    "GRAFANA_EXTERNAL_URL",
    "CONTEXT_MINUTES",
    "LOG_MAX_LINES",
    "CONTEXT_MAX_ALERTS",
    "DEDUP_WINDOW_MINUTES",
    "DATA_DIR",
    "LOG_LEVEL",
    "ANALYSIS_MODE",
    "HOLMES_URL",
    "HOLMES_TIMEOUT_SECONDS",
    "HOLMES_API_KEY",
    # 테스트가 개발자 PC의 실제 AWS 자격 증명으로 Bedrock을 부르는 일이 없게 한다
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_PROFILE",
]


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    for key in SETTING_KEYS:
        monkeypatch.delenv(key, raising=False)
    # .env를 찾지 못하도록 작업 폴더를 빈 임시 폴더로 옮긴다
    monkeypatch.chdir(tmp_path)
    # 중복 방지 DB는 테스트마다 새 임시 폴더에 만든다 (이전 테스트의 기록이 남지 않게)
    caches = (
        get_settings,
        get_masker,
        get_system_prompt,
        get_bedrock_client,
        get_dedup_store,
        get_slack_client,
        get_holmes_prompt,
        get_holmes_client,
    )
    for cached in caches:
        cached.cache_clear()
    yield
    for cached in caches:
        cached.cache_clear()


@pytest.fixture
def required_env(monkeypatch, tmp_path):
    """필수 값만 가짜로 채운다. 실제 토큰이 아니다."""
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test-token")
    monkeypatch.setenv("SLACK_CHANNEL_ID", "C0TEST")
    monkeypatch.setenv("GRAFANA_EXTERNAL_URL", "http://grafana.test:3000")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
