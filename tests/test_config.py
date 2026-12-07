import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings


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
