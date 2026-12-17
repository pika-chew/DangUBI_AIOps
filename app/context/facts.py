"""대상 환경 사실 카드를 알람 라벨로 골라 읽는다.

런북은 알람 이름별(무엇을 어떤 순서로 볼지), 카드는 대상별(이 파드·서버는 원래 이렇다)이다.
같은 대상에 다른 알람이 울려도 그 대상의 카드가 함께 들어간다.

카드 파일: facts/<원본 레포>/<대상>.md

    ---
    match:                      # 목록 중 하나라도 맞으면 쓴다. 한 항목 안의 키는 모두 맞아야 한다
      - {namespace: dangubi, pod: "collector-*"}
      - {namespace: dangubi, deployment: collector}
    sources:                    # 원본 레포 안의 경로 (main 기준)
      - manifests/workloads/collector/deployment.yaml
    checked: 2026-12-17
    ---
    - 사실 한 줄

값은 glob(fnmatch)으로 비교한다. 형식이 깨진 카드는 건너뛰고 로그를 남긴다 (예외를 던지지 않는다).
"""

import logging
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

# 카드가 많이 맞아도 질문 글이 너무 길어지지 않게 한다
MAX_CARDS = 3
MAX_CHARS = 3000


@dataclass
class FactCard:
    name: str  # facts/ 아래 경로 (예: "DangUBI_Collector/collector.md")
    match: list[dict[str, str]]
    body: str

    def matches(self, labels: dict[str, str]) -> bool:
        return any(
            all(key in labels and fnmatchcase(labels[key], pattern) for key, pattern in rule.items())
            for rule in self.match
        )


def load_cards(facts_dir: Path) -> list[FactCard]:
    """facts_dir 아래의 카드를 모두 읽는다. 폴더가 없으면 빈 목록이다."""
    if not facts_dir.is_dir():
        return []
    cards = []
    for path in sorted(facts_dir.rglob("*.md")):
        name = path.relative_to(facts_dir).as_posix()
        try:
            card = _parse(name, path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
            logger.warning("fact card skipped", extra={"card": name, "reason": f"{type(exc).__name__}: {exc}"[:200]})
            continue
        cards.append(card)
    return cards


def select_cards(cards: list[FactCard], label_sets: list[dict[str, str]]) -> list[FactCard]:
    """알람 라벨 중 하나라도 맞는 카드를 순서대로, 한도 안에서 고른다. 같은 카드는 한 번만."""
    chosen: list[FactCard] = []
    used = 0
    for card in cards:
        if len(chosen) >= MAX_CARDS:
            break
        if not any(card.matches(labels) for labels in label_sets):
            continue
        if used + len(card.body) > MAX_CHARS:
            logger.warning("fact card cut by size limit", extra={"card": card.name})
            continue
        chosen.append(card)
        used += len(card.body)
    return chosen


def _parse(name: str, text: str) -> FactCard:
    if not text.startswith("---\n"):
        raise ValueError("앞머리(---)가 없음")
    head, sep, body = text[4:].partition("\n---\n")
    if not sep:
        raise ValueError("앞머리 끝(---)이 없음")
    meta = yaml.safe_load(head) or {}
    match = meta.get("match")
    if not isinstance(match, list) or not match:
        raise ValueError("match는 비어 있지 않은 목록이어야 함")
    rules = []
    for rule in match:
        if not isinstance(rule, dict) or not rule:
            raise ValueError("match의 각 항목은 비어 있지 않은 라벨 묶음이어야 함")
        rules.append({str(k): str(v) for k, v in rule.items()})
    body = body.strip()
    if not body:
        raise ValueError("본문이 비어 있음")
    return FactCard(name=name, match=rules, body=body)
