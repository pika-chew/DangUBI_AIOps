"""Bedrock에 보내기 전 민감정보를 가린다 (지시서 4.2).

규칙은 config/masking.yaml에 있다. 프롬프트를 다 만든 뒤 마지막에 글 전체에 한 번 적용한다
(필드마다 따로 가리면 새 필드를 추가할 때 빠뜨릴 수 있다).

규칙 파일이 없거나 틀리면 MaskingConfigError를 던진다. 앱 시작 때 get_masker()를 불러
문제가 있으면 바로 멈추게 한다 → 마스킹 없이 Bedrock에 보내는 일이 생기지 않는다.
"""

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

MASKING_FILE = "masking.yaml"
# replacement 안의 \g<1>, \1 같은 괄호 참조
GROUP_REFERENCE = re.compile(r"\\g<(\d+)>|\\(\d+)")


class MaskingConfigError(Exception):
    pass


@dataclass(frozen=True)
class MaskingRule:
    name: str
    pattern: re.Pattern
    replacement: str


class Masker:
    def __init__(self, rules: list[MaskingRule]):
        self.rules = rules

    @classmethod
    def from_file(cls, path: Path) -> "Masker":
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise MaskingConfigError(f"{path} 읽기 실패: {exc}") from exc

        items = (data or {}).get("rules")
        if not items:
            raise MaskingConfigError(f"{path}에 규칙(rules)이 없음")
        return cls([_parse_rule(index, item) for index, item in enumerate(items)])

    def mask(self, text: str) -> tuple[str, dict[str, int]]:
        """가린 글과, 규칙별로 몇 군데 가렸는지를 돌려준다 (가린 게 없는 규칙은 빠진다)."""
        counts: dict[str, int] = {}
        for rule in self.rules:
            # subn: 바꾼 글과 바꾼 횟수를 함께 돌려준다
            text, count = rule.pattern.subn(rule.replacement, text)
            if count:
                counts[rule.name] = counts.get(rule.name, 0) + count
        return text, counts


def _parse_rule(index: int, item) -> MaskingRule:
    where = f"rules[{index}]"
    if not isinstance(item, dict):
        raise MaskingConfigError(f"{where}: name·pattern·replacement가 있는 항목이어야 함")
    name, pattern, replacement = item.get("name"), item.get("pattern"), item.get("replacement")
    if not all(isinstance(value, str) and value for value in (name, pattern, replacement)):
        raise MaskingConfigError(f"{where}: name·pattern·replacement는 비어 있지 않은 글자여야 함")

    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise MaskingConfigError(f"{where} ({name}): 정규식 오류: {exc}") from exc

    # 없는 괄호를 참조하면 일치하는 글이 나왔을 때에야 오류가 난다. 미리 확인해 둔다
    for match in GROUP_REFERENCE.finditer(replacement):
        group = int(match.group(1) or match.group(2))
        if group > compiled.groups:
            raise MaskingConfigError(f"{where} ({name}): replacement가 없는 괄호 {group}번을 참조함")

    return MaskingRule(name=name, pattern=compiled, replacement=replacement)


@lru_cache
def get_masker() -> Masker:
    """규칙을 한 번만 읽어 재사용한다. 규칙을 바꾸면 앱을 재시작해야 반영된다."""
    # 에이전트 설정은 여기서만 불러온다. LiteLLM 프록시 이미지는 이 파일을 함께 쓰지만
    # 에이전트 설정(환경 변수, pydantic-settings)이 없으므로 Masker만 쓴다 (litellm/mask_request.py)
    from app.config import get_settings

    return Masker.from_file(get_settings().config_dir / MASKING_FILE)
