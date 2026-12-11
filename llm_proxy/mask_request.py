"""LiteLLM 프록시로 들어온 모델 요청을 Bedrock에 보내기 전에 마스킹한다 (지시서 4.2, 2-2).

Holmes는 Bedrock을 직접 부르지 않고 LiteLLM 프록시를 거친다. 프록시의 hook(masking_hook.py)이
이 파일의 mask_request()를 불러 요청 속 모든 글자를 에이전트와 같은 규칙(config/masking.yaml)으로 가린다.

이 파일은 LiteLLM 패키지를 쓰지 않는다. 그래서 CI의 pytest에서 LiteLLM 없이 테스트할 수 있다.
마스킹 규칙과 동작은 에이전트의 app/masking.py(Masker)를 그대로 쓴다 (코드를 복사하지 않음).
"""

import os
from pathlib import Path

from app.masking import Masker

# 레포에서는 config/masking.yaml, 이미지에서는 MASKING_RULES_FILE로 위치를 알려 준다
DEFAULT_RULES_FILE = Path(__file__).resolve().parent.parent / "config" / "masking.yaml"

# 마스킹할 수 있는 요청 종류. LiteLLM은 채팅 요청을 completion / acompletion으로 부른다.
# 그 밖의 종류(임베딩, 이미지, 응답 API 등)는 글자가 어디에 들어 있는지 확인하지 않았으므로 막는다
ALLOWED_CALL_TYPES = frozenset({"completion", "acompletion"})


class RequestBlocked(Exception):
    """마스킹을 보장할 수 없는 요청. 프록시가 Bedrock으로 보내지 않고 오류로 돌려준다."""


def load_masker() -> Masker:
    """규칙 파일을 읽는다. 파일이 없거나 틀리면 MaskingConfigError가 나서 프록시가 시작하지 않는다."""
    return Masker.from_file(Path(os.environ.get("MASKING_RULES_FILE", DEFAULT_RULES_FILE)))


def mask_request(data: dict, call_type: str, masker: Masker) -> dict[str, int]:
    """data["messages"]를 마스킹한 값으로 바꾸고, 규칙별로 몇 군데 가렸는지 돌려준다.

    messages 안의 모든 글자가 대상이다: 시스템 지시문, 사용자 글, 도구 결과(role=tool),
    모델이 만든 도구 호출 인자(tool_calls[].function.arguments), 여러 조각으로 된 content.
    """
    if call_type not in ALLOWED_CALL_TYPES:
        raise RequestBlocked(f"지원하지 않는 요청 종류: {call_type}")
    messages = data.get("messages")
    if not isinstance(messages, list):
        raise RequestBlocked("messages가 없거나 목록이 아님")

    counts: dict[str, int] = {}
    data["messages"] = _mask_value(messages, masker, counts)
    return counts


def _mask_value(value, masker: Masker, counts: dict[str, int]):
    """dict·list 안쪽까지 내려가 글자 값만 마스킹한다. 키 이름과 숫자·None 등은 그대로 둔다."""
    if isinstance(value, str):
        masked, found = masker.mask(value)
        for name, count in found.items():
            counts[name] = counts.get(name, 0) + count
        return masked
    if isinstance(value, list):
        return [_mask_value(item, masker, counts) for item in value]
    if isinstance(value, dict):
        return {key: _mask_value(item, masker, counts) for key, item in value.items()}
    return value
