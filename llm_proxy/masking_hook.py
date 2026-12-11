"""LiteLLM 프록시에 끼우는 마스킹 hook (지시서 2-2).

config.yaml의 litellm_settings.callbacks에 등록한다. 프록시가 요청을 받으면 모델을 부르기 전에
async_pre_call_hook이 불린다. 여기서 mask_request.py로 요청 전체를 마스킹한다.

- 규칙 파일이 없거나 틀리면 이 파일을 불러오는 순간 오류가 나서 프록시가 시작하지 않는다
- 마스킹 중 어떤 오류든 나면 요청을 막는다. 마스킹 없이 Bedrock으로 나가는 일을 막기 위해서다
- 로그에는 요청 종류, 메시지 수, 규칙별로 가린 개수만 남긴다. 원문과 마스킹 결과는 남기지 않는다
"""

import json

from litellm.integrations.custom_logger import CustomLogger

# LiteLLM은 config.yaml이 있는 폴더를 기준으로 이 파일을 불러온다. 그래서 같은 폴더의 파일을 바로 import한다
from mask_request import load_masker, mask_request

MASKER = load_masker()


class MaskingHook(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data: dict, call_type):
        try:
            counts = mask_request(data, call_type, MASKER)
        except Exception as exc:
            # 오류 메시지에 요청 원문이 섞이지 않도록 종류만 남긴다 (from None: 원래 오류 내용도 붙이지 않음)
            _log({"event": "masking_blocked", "call_type": call_type, "error": type(exc).__name__})
            raise ValueError(f"masking failed, request blocked: {type(exc).__name__}") from None

        _log({"event": "masking_done", "call_type": call_type, "messages": len(data["messages"]), "masked": counts})
        return data


def _log(record: dict) -> None:
    # 에이전트처럼 JSON 한 줄로 stdout에 남긴다 (journald → Alloy → Loki)
    print(json.dumps(record, ensure_ascii=False), flush=True)


proxy_handler_instance = MaskingHook()
