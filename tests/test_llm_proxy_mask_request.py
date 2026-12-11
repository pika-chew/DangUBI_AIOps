import pytest

from app.masking import Masker, MaskingConfigError
from llm_proxy.mask_request import DEFAULT_RULES_FILE, RequestBlocked, load_masker, mask_request

# 가짜 값. 실제 차량·사람 정보가 아니다
FAKE_VIN = "FakeVehicle/Id+0000000000000000000000000000="
FAKE_AWS_KEY = "AKIA" + "Z" * 16  # 그대로 쓰면 Gitleaks가 진짜 키로 오인한다


@pytest.fixture(scope="module")
def masker():
    return Masker.from_file(DEFAULT_RULES_FILE)


def holmes_like_request():
    """Holmes가 프록시에 보내는 OpenAI 형식 요청 모양 (PoC에서 확인한 구조)."""
    return {
        "model": "haiku",
        "temperature": 0,
        "messages": [
            {"role": "system", "content": "운영자 admin@example.com 에게 보고"},
            {"role": "user", "content": [{"type": "text", "text": "차량 01012345678 알람"}]},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "query_loki", "arguments": '{"query": "{app=\\"api\\"} |= \\"lat\\""}'},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "content": f'{{"vehicleId":"{FAKE_VIN}","lat":37.509141,"lon":127.063228}} key={FAKE_AWS_KEY}',
            },
        ],
    }


def test_every_text_in_messages_is_masked(masker):
    data = holmes_like_request()

    counts = mask_request(data, "acompletion", masker)

    system, user, assistant, tool = data["messages"]
    assert system["content"] == "운영자 [EMAIL] 에게 보고"
    assert user["content"][0]["text"] == "차량 [PHONE] 알람"
    assert tool["content"] == '{"vehicleId":"[VEHICLE_ID]","lat":[COORD],"lon":[COORD]} key=[TOKEN]'
    assert counts == {"email": 1, "phone": 1, "vehicle_id": 1, "coordinate": 2, "aws_access_key": 1}


def test_structure_and_non_text_values_are_kept(masker):
    data = holmes_like_request()

    mask_request(data, "completion", masker)

    assistant = data["messages"][2]
    assert assistant["content"] is None
    assert assistant["tool_calls"][0]["id"] == "call_1"
    assert assistant["tool_calls"][0]["function"]["name"] == "query_loki"
    # 쿼리 속 "lat" 글자는 좌표 값이 아니라서 그대로다
    assert assistant["tool_calls"][0]["function"]["arguments"] == '{"query": "{app=\\"api\\"} |= \\"lat\\""}'
    # messages 밖(모델 이름, 파라미터)은 건드리지 않는다
    assert data["model"] == "haiku"
    assert data["temperature"] == 0


def test_tool_call_arguments_are_masked(masker):
    data = {
        "messages": [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"function": {"name": "query_loki", "arguments": '{"query": "|= \\"010-1234-5678\\""}'}}],
            }
        ]
    }

    counts = mask_request(data, "acompletion", masker)

    assert data["messages"][0]["tool_calls"][0]["function"]["arguments"] == '{"query": "|= \\"[PHONE]\\""}'
    assert counts == {"phone": 1}


def test_nothing_to_mask_gives_empty_counts(masker):
    data = {"messages": [{"role": "user", "content": "pod api-7d9f-x2k OOMKilled on k8s-w1"}]}

    assert mask_request(data, "acompletion", masker) == {}
    assert data["messages"][0]["content"] == "pod api-7d9f-x2k OOMKilled on k8s-w1"


@pytest.mark.parametrize("call_type", ["embeddings", "aimage_generation", "aresponses", "pass_through_endpoint"])
def test_other_call_types_are_blocked(masker, call_type):
    data = {"messages": [{"role": "user", "content": "hi"}]}

    with pytest.raises(RequestBlocked):
        mask_request(data, call_type, masker)


@pytest.mark.parametrize("data", [{}, {"messages": "text"}, {"messages": None}], ids=["missing", "string", "none"])
def test_request_without_message_list_is_blocked(masker, data):
    with pytest.raises(RequestBlocked):
        mask_request(data, "acompletion", masker)


def test_load_masker_uses_repo_rules_by_default():
    masker = load_masker()

    assert masker.mask("a@b.io")[0] == "[EMAIL]"


def test_load_masker_reads_path_from_env(monkeypatch, tmp_path):
    rules = tmp_path / "rules.yaml"
    rules.write_text("rules:\n  - name: word\n    pattern: 'secret'\n    replacement: '[X]'\n", encoding="utf-8")
    monkeypatch.setenv("MASKING_RULES_FILE", str(rules))

    assert load_masker().mask("a secret")[0] == "a [X]"


def test_load_masker_fails_when_rules_missing(monkeypatch, tmp_path):
    # 규칙을 못 읽으면 프록시가 시작하지 않아야 한다 (마스킹 없이 보내는 일을 막음)
    monkeypatch.setenv("MASKING_RULES_FILE", str(tmp_path / "none.yaml"))

    with pytest.raises(MaskingConfigError):
        load_masker()
