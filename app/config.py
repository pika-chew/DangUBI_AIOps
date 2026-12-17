"""환경 변수에서 설정을 읽는다.

값은 코드에 넣지 않고 모두 환경 변수(로컬은 .env, 운영은 infra 레포가 렌더링한 env 파일)로 받는다.
필수 값이 빠지면 앱이 시작할 때 바로 실패해서, 알람이 들어온 뒤에야 문제를 알게 되는 일을 막는다.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 레포 루트. 프롬프트·런북·설정 파일을 코드와 같은 이미지에 넣고 이 기준으로 찾는다
BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ===== 시크릿 =====
    # SecretStr: print나 로그에 찍혀도 '**********'로만 보인다
    slack_bot_token: SecretStr
    # IAM 사용자 ubi-aiops의 키. 설정되어 있으면 boto3에 직접 넘긴다 (app/bedrock.py).
    # boto3는 .env 파일을 읽지 않아서, 넘기지 않으면 로컬에서 ~/.aws/credentials의 다른 키가 쓰일 수 있다.
    # 둘 다 비어 있으면 boto3 기본 방식(환경 변수 → ~/.aws)으로 찾는다
    aws_access_key_id: SecretStr | None = None
    aws_secret_access_key: SecretStr | None = None

    # ===== Bedrock =====
    aws_region: str = "ap-northeast-2"
    bedrock_model_id: str = "global.amazon.nova-2-lite-v1:0"
    bedrock_max_tokens: int = Field(default=1500, gt=0)
    # None이면 요청에 넣지 않는다 (Claude Haiku 5.5는 기본값이 아닌 temperature를 거부)
    bedrock_temperature: float | None = Field(default=0.1, ge=0, le=1)

    # ===== Slack =====
    slack_channel_id: str
    # 운영자 브라우저가 여는 Grafana 주소. 비어 있으면 Explore 링크 버튼을 만들지 않고 쿼리를 코드로 보여 준다
    grafana_external_url: str = ""

    # ===== 조회 대상 =====
    # 같은 Compose 네트워크 안에서는 서비스 이름으로 접근한다
    prometheus_url: str = "http://prometheus:9090"
    loki_url: str = "http://loki:3100"

    # ===== 분석 방식 (2단계, 지시서 4.1) =====
    # holmes: Holmes 조사, 실패하면 1단계 방식(basic)으로 전환 / basic: 1단계 방식만
    # 기본값을 basic으로 둔 이유: Holmes가 배포되기 전(2-6)에 이 이미지가 VM에 올라가도 동작이 바뀌지 않게 한다.
    # 운영에서는 infra env 파일이 holmes로 켠다
    analysis_mode: Literal["holmes", "basic"] = "basic"
    holmes_url: str = "http://holmes:5050"
    # Holmes 조사 1회 최대 시간. 넘으면 1단계 방식으로 전환한다 (로컬 시험에서는 20초 안팎)
    holmes_timeout_seconds: int = Field(default=180, gt=0)
    # Holmes 서버의 HOLMES_API_KEY와 같은 값. holmes 모드에서만 필요하다
    holmes_api_key: SecretStr | None = None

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
    facts_dir: Path = BASE_DIR / "facts"
    config_dir: Path = BASE_DIR / "config"

    log_level: str = "INFO"

    @field_validator(
        "bedrock_temperature", "aws_access_key_id", "aws_secret_access_key", "holmes_api_key", mode="before"
    )
    @classmethod
    def empty_to_none(cls, value):
        # 환경 변수를 비워 두면(BEDROCK_TEMPERATURE=) 빈 문자열이 들어오므로 "설정 안 함"으로 바꾼다
        if isinstance(value, str) and value.strip() == "":
            return None
        return value

    @model_validator(mode="after")
    def aws_keys_come_in_pairs(self):
        # 하나만 있으면 boto3가 다른 곳의 키와 섞어 쓰거나 실패한다. 설정 실수이므로 시작할 때 막는다
        if (self.aws_access_key_id is None) != (self.aws_secret_access_key is None):
            raise ValueError("AWS_ACCESS_KEY_ID와 AWS_SECRET_ACCESS_KEY는 둘 다 넣거나 둘 다 비워야 함")
        return self

    @model_validator(mode="after")
    def holmes_mode_needs_api_key(self):
        # 키 없이 켜면 알람마다 Holmes가 401로 거절해 늘 1단계 방식으로 전환된다. 설정 실수이므로 시작할 때 막는다
        if self.analysis_mode == "holmes" and self.holmes_api_key is None:
            raise ValueError("ANALYSIS_MODE=holmes에는 HOLMES_API_KEY가 필요함")
        return self


class SettingsError(Exception):
    """설정 값이 빠졌거나 틀림. 메시지에는 항목 이름과 오류 종류만 담는다."""


@lru_cache
def get_settings() -> Settings:
    """설정을 한 번만 읽어 재사용한다. 테스트에서는 get_settings.cache_clear()로 다시 읽는다."""
    try:
        return Settings()
    except ValidationError as exc:
        # pydantic 오류 메시지에는 읽어 들인 값 전체(토큰·키 포함)가 들어간다.
        # 그대로 로그에 남으면 Loki까지 시크릿이 저장되므로, 항목 이름과 오류 종류만 남긴다.
        # from None: 원래 오류(값이 든 메시지)를 이어 붙이지 않는다
        problems = ", ".join(
            # 여러 항목을 함께 검사하는 규칙(예: AWS 키 짝)은 항목 이름이 없어 우리가 쓴 설명을 보여 준다
            f"{'.'.join(str(part) for part in error['loc'])}({error['type']})" if error["loc"] else error["msg"]
            for error in exc.errors(include_input=False, include_url=False)
        )
        raise SettingsError(f"설정 오류: {problems}") from None
