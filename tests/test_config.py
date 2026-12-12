import pytest
from pydantic import ValidationError

from app.config import Settings, SettingsError, get_settings


def test_defaults_follow_implementation_guide(required_env):
    settings = get_settings()

    assert settings.aws_region == "ap-northeast-2"
    assert settings.bedrock_model_id == "global.amazon.nova-2-lite-v1:0"
    assert settings.bedrock_max_tokens == 1500
    assert settings.bedrock_temperature == 0.1
    assert settings.prometheus_url == "http://prometheus:9090"
    assert settings.loki_url == "http://loki:3100"
    assert settings.context_minutes == 10
    assert settings.log_max_lines == 100
    assert settings.dedup_window_minutes == 30


def test_missing_required_value_fails_at_startup(required_env, monkeypatch):
    monkeypatch.delenv("SLACK_BOT_TOKEN")

    with pytest.raises(ValidationError) as exc_info:
        Settings()

    assert "slack_bot_token" in str(exc_info.value)


def test_settings_error_does_not_leak_secret_values(required_env, monkeypatch):
    # 실제 사고: 필수 값이 빠지자 pydantic 오류 메시지에 다른 시크릿 값이 함께 찍혔다
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-very-secret-value")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret-should-not-appear")
    monkeypatch.delenv("SLACK_CHANNEL_ID")
    monkeypatch.setenv("BEDROCK_MAX_TOKENS", "-1")

    with pytest.raises(SettingsError) as exc_info:
        get_settings()

    message = str(exc_info.value)
    assert "slack_channel_id(missing)" in message
    assert "bedrock_max_tokens(greater_than)" in message
    assert "very-secret" not in message and "aws-secret" not in message
    # 원래 오류(값이 든 메시지)가 이어 붙지 않아야 traceback에도 안 남는다
    assert exc_info.value.__cause__ is None and exc_info.value.__suppress_context__


def test_aws_keys_are_optional_and_empty_means_not_set(required_env, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "")

    settings = get_settings()

    assert settings.aws_access_key_id is None and settings.aws_secret_access_key is None


def test_aws_keys_are_hidden_when_printed(required_env, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access-id")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret-value")

    settings = get_settings()

    assert settings.aws_secret_access_key.get_secret_value() == "test-secret-value"
    assert "test-secret-value" not in repr(settings)


def test_only_one_aws_key_is_error(required_env, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access-id")

    with pytest.raises(SettingsError, match="둘 다") as exc_info:
        get_settings()

    assert "test-access-id" not in str(exc_info.value)


def test_empty_temperature_means_not_set(required_env, monkeypatch):
    monkeypatch.setenv("BEDROCK_TEMPERATURE", "")

    assert get_settings().bedrock_temperature is None


def test_out_of_range_temperature_is_rejected(required_env, monkeypatch):
    monkeypatch.setenv("BEDROCK_TEMPERATURE", "1.5")

    with pytest.raises(ValidationError):
        Settings()


def test_slack_token_is_hidden_when_printed(required_env):
    settings = get_settings()

    assert "xoxb-test-token" not in repr(settings)
    assert "xoxb-test-token" not in str(settings.slack_bot_token)
    assert settings.slack_bot_token.get_secret_value() == "xoxb-test-token"


def test_env_file_is_read(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text(
        "SLACK_BOT_TOKEN=xoxb-from-file\n"
        "SLACK_CHANNEL_ID=C0FILE\n"
        "GRAFANA_EXTERNAL_URL=http://grafana.file:3000\n"
        "CONTEXT_MINUTES=5\n",
        encoding="utf-8",
    )

    settings = get_settings()

    assert settings.slack_channel_id == "C0FILE"
    assert settings.context_minutes == 5


def test_analysis_mode_defaults_to_basic(required_env):
    # Holmes 배포(2-6) 전에 이미지가 올라가도 동작이 바뀌지 않아야 한다
    settings = get_settings()

    assert settings.analysis_mode == "basic"
    assert settings.holmes_url == "http://holmes:5050"
    assert settings.holmes_timeout_seconds == 180
    assert settings.holmes_api_key is None


def test_holmes_mode_needs_api_key(required_env, monkeypatch):
    monkeypatch.setenv("ANALYSIS_MODE", "holmes")
    monkeypatch.setenv("HOLMES_API_KEY", "")  # 비워 두면 없는 것과 같다

    with pytest.raises(SettingsError) as exc_info:
        get_settings()

    assert "HOLMES_API_KEY" in str(exc_info.value)


def test_holmes_mode_with_api_key(required_env, monkeypatch):
    monkeypatch.setenv("ANALYSIS_MODE", "holmes")
    monkeypatch.setenv("HOLMES_API_KEY", "test-holmes-key")

    settings = get_settings()

    assert settings.analysis_mode == "holmes"
    assert settings.holmes_api_key.get_secret_value() == "test-holmes-key"
    assert "test-holmes-key" not in repr(settings)


def test_unknown_analysis_mode_fails_at_startup(required_env, monkeypatch):
    monkeypatch.setenv("ANALYSIS_MODE", "agent")

    with pytest.raises(SettingsError) as exc_info:
        get_settings()

    assert "analysis_mode(literal_error)" in str(exc_info.value)
