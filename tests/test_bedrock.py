import boto3
import pytest
from botocore.exceptions import EndpointConnectionError, ReadTimeoutError
from botocore.stub import Stubber

from app import bedrock as bedrock_module
from app.bedrock import SystemPromptError, converse, get_bedrock_client, get_system_prompt
from app.config import get_settings

MODEL = "global.amazon.nova-2-lite-v1:0"
SYSTEM = "당신은 운영 보조자입니다."
USER = "# 알람 1: NodeMemoryHigh"


@pytest.fixture
def settings(required_env):
    return get_settings()


@pytest.fixture
def client():
    # Stubber: 실제 AWS에 보내지 않고, 미리 정한 응답을 돌려주는 boto3 공식 테스트 도구.
    # 요청 모양이 Converse API 규격과 다르면 테스트가 실패하므로 요청 형식도 함께 검증된다
    return boto3.client(
        "bedrock-runtime",
        region_name="ap-northeast-2",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )


def ok_response(text='{"cause": "x"}', stop_reason="end_turn", extra_blocks=()):
    return {
        "output": {"message": {"role": "assistant", "content": [*extra_blocks, {"text": text}]}},
        "stopReason": stop_reason,
        "usage": {"inputTokens": 1200, "outputTokens": 150, "totalTokens": 1350},
        "metrics": {"latencyMs": 2300},
    }


def expected_request(inference_config):
    return {
        "modelId": MODEL,
        "system": [{"text": SYSTEM}],
        "messages": [{"role": "user", "content": [{"text": USER}]}],
        "inferenceConfig": inference_config,
    }


def test_successful_call(client, settings):
    with Stubber(client) as stub:
        stub.add_response("converse", ok_response(), expected_request({"maxTokens": 1500, "temperature": 0.1}))
        result = converse(client, settings, SYSTEM, USER)

    assert result.error is None
    assert result.text == '{"cause": "x"}'
    assert (result.input_tokens, result.output_tokens, result.latency_ms) == (1200, 150, 2300)
    assert result.model_id == MODEL
    assert result.stop_reason == "end_turn"


def test_empty_temperature_is_not_sent(client, monkeypatch, required_env):
    monkeypatch.setenv("BEDROCK_TEMPERATURE", "")
    settings = get_settings()

    with Stubber(client) as stub:
        # temperature가 요청에 들어가면 expected_params와 달라 테스트가 실패한다
        stub.add_response("converse", ok_response(), expected_request({"maxTokens": 1500}))
        result = converse(client, settings, SYSTEM, USER)

    assert result.error is None


def test_reasoning_blocks_are_ignored(client, settings):
    reasoning = {"reasoningContent": {"reasoningText": {"text": "생각 중..."}}}

    with Stubber(client) as stub:
        stub.add_response("converse", ok_response(extra_blocks=[reasoning]))
        result = converse(client, settings, SYSTEM, USER)

    assert result.text == '{"cause": "x"}'


def test_max_tokens_cut_is_error(client, settings):
    with Stubber(client) as stub:
        stub.add_response("converse", ok_response(text='{"cause": "잘린', stop_reason="max_tokens"))
        result = converse(client, settings, SYSTEM, USER)

    assert result.text is None
    assert "최대 토큰(1500)" in result.error
    assert result.output_tokens == 150  # 실패해도 토큰 수는 남긴다 (비용 추적)


def test_empty_answer_is_error(client, settings):
    with Stubber(client) as stub:
        stub.add_response("converse", ok_response(text="   "))
        result = converse(client, settings, SYSTEM, USER)

    assert result.text is None
    assert "빈 응답" in result.error


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("AccessDeniedException", "Model is not available for this account"),
        ("ThrottlingException", "Too many requests"),
        ("ValidationException", "Input is too long"),
    ],
)
def test_aws_errors_are_reported(client, settings, code, message):
    with Stubber(client) as stub:
        stub.add_client_error("converse", service_error_code=code, service_message=message, http_status_code=400)
        result = converse(client, settings, SYSTEM, USER)

    assert result.text is None
    assert result.error == f"{code}: {message}"


class FailingClient:
    def __init__(self, error):
        self.error = error

    def converse(self, **kwargs):
        raise self.error


@pytest.mark.parametrize(
    "error",
    [
        ReadTimeoutError(endpoint_url="https://bedrock-runtime.ap-northeast-2.amazonaws.com"),
        EndpointConnectionError(endpoint_url="https://bedrock-runtime.ap-northeast-2.amazonaws.com"),
    ],
    ids=["timeout", "connection"],
)
def test_network_errors_are_reported(settings, error):
    result = converse(FailingClient(error), settings, SYSTEM, USER)

    assert result.text is None
    assert result.error.startswith(type(error).__name__)


# ---------- 클라이언트 자격 증명 ----------


@pytest.fixture
def captured_client_args(monkeypatch):
    calls = []
    monkeypatch.setattr(bedrock_module.boto3, "client", lambda *args, **kwargs: calls.append(kwargs))
    return calls


def test_client_uses_keys_from_settings(required_env, monkeypatch, captured_client_args):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access-id")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret-value")

    get_bedrock_client()

    kwargs = captured_client_args[0]
    assert kwargs["aws_access_key_id"] == "test-access-id"
    assert kwargs["aws_secret_access_key"] == "test-secret-value"
    assert kwargs["region_name"] == "ap-northeast-2"


def test_client_falls_back_to_default_chain_without_keys(required_env, captured_client_args):
    get_bedrock_client()

    kwargs = captured_client_args[0]
    assert "aws_access_key_id" not in kwargs and "aws_secret_access_key" not in kwargs


# ---------- 시스템 프롬프트 ----------


def test_repo_system_prompt_includes_rules_and_environment(required_env):
    prompt = get_system_prompt()

    assert "읽기 전용" in prompt  # system.md
    assert '| openstack |' in prompt  # environment.md
    # 규칙이 먼저, 환경 설명이 뒤에 온다
    assert prompt.index("읽기 전용") < prompt.index("# 우리 인프라 환경")


def test_missing_system_prompt_is_error(required_env, monkeypatch, tmp_path):
    monkeypatch.setenv("PROMPTS_DIR", str(tmp_path))

    with pytest.raises(SystemPromptError):
        get_system_prompt()


def test_missing_environment_file_is_error(required_env, monkeypatch, tmp_path):
    (tmp_path / "system.md").write_text("규칙", encoding="utf-8")
    monkeypatch.setenv("PROMPTS_DIR", str(tmp_path))

    with pytest.raises(SystemPromptError, match="environment.md"):
        get_system_prompt()


def test_empty_system_prompt_is_error(required_env, monkeypatch, tmp_path):
    (tmp_path / "system.md").write_text("  \n", encoding="utf-8")
    (tmp_path / "environment.md").write_text("환경", encoding="utf-8")
    monkeypatch.setenv("PROMPTS_DIR", str(tmp_path))

    with pytest.raises(SystemPromptError, match="비어"):
        get_system_prompt()
