"""환경 변수에서 설정을 읽는다.

값은 코드에 넣지 않고 모두 환경 변수(로컬은 .env, 운영은 infra 레포가 렌더링한 env 파일)로 받는다.
필수 값이 빠지면 앱이 시작할 때 바로 실패해서, 알람이 들어온 뒤에야 문제를 알게 되는 일을 막는다.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 레포 루트. 프롬프트·런북·설정 파일을 코드와 같은 이미지에 넣고 이 기준으로 찾는다
BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ===== 시크릿 =====
    # SecretStr: print나 로그에 찍혀도 '**********'로만 보인다
    # AWS 액세스 키는 boto3가 환경 변수에서 직접 읽으므로 여기서 다루지 않는다
    slack_bot_token: SecretStr

    # ===== Bedrock =====
    aws_region: str = "ap-northeast-2"
    bedrock_model_id: str = "global.amazon.nova-2-lite-v1:0"
    bedrock_max_tokens: int = Field(default=1500, gt=0)
    # None이면 요청에 넣지 않는다 (Claude Haiku 5.5는 기본값이 아닌 temperature를 거부)
    bedrock_temperature: float | None = Field(default=0.1, ge=0, le=1)

    # ===== Slack =====
    slack_channel_id: str

    # ===== 조회 대상 =====
    # 같은 Compose 네트워크 안에서는 서비스 이름으로 접근한다
    prometheus_url: str = "http://prometheus:9090"
    loki_url: str = "http://loki:3100"
    grafana_external_url: str

    # ===== 동작 설정 (지시서 4.1) =====
    context_minutes: int = Field(default=10, gt=0)
    log_max_lines: int = Field(default=100, gt=0)
    # 알람 묶음 1개에서 컨텍스트를 모을 알람 수. 나머지는 "외 N건"으로만 알린다
    context_max_alerts: int = Field(default=3, gt=0)
    dedup_window_minutes: int = Field(default=30, gt=0)

    # ===== 파일 위치 =====
    data_dir: Path = Path("/data")
    prompts_dir: Path = BASE_DIR / "prompts"
    runbooks_dir: Path = BASE_DIR / "runbooks"
    config_dir: Path = BASE_DIR / "config"

    log_level: str = "INFO"

    @field_validator("bedrock_temperature", mode="before")
    @classmethod
    def empty_temperature_to_none(cls, value):
        # 환경 변수를 비워 두면(BEDROCK_TEMPERATURE=) 빈 문자열이 들어오므로 "설정 안 함"으로 바꾼다
        if isinstance(value, str) and value.strip() == "":
            return None
        return value


@lru_cache
def get_settings() -> Settings:
    """설정을 한 번만 읽어 재사용한다. 테스트에서는 get_settings.cache_clear()로 다시 읽는다."""
    return Settings()
