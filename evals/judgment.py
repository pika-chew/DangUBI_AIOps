"""원인 판정 파일(evals/results/<결과 이름>.judgments.yaml).

자동 채점이 못 보는 "원인이 맞나"를 사람(또는 사람이 맡긴 검토자)이 실행마다 1/0과 이유로 적는다.
결과 표(md)는 --rescore 때 새로 쓰이므로, 판정은 이 파일에 두고 표를 만들 때 읽어 온다.

형식:
    judged_by: 판정한 사람과 날짜
    items:
      - {case: pending-pg1, attempt: 1, cause: 0, note: "cordon·local PV 대신 API 연결 끊김으로 판단"}
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case: str
    attempt: int = Field(ge=1)
    cause: Literal[0, 1]  # 1: 원인 설명이 정답(truth.summary)과 맞음, 0: 틀림
    note: str = Field(min_length=1)  # 왜 그렇게 판정했는지 (다른 사람이 검토할 수 있게)


class JudgmentFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    judged_by: str
    items: list[Item]


@dataclass
class Judgments:
    judged_by: str
    items: dict[tuple[str, int], Item]


def load_judgments(path: Path) -> Judgments | None:
    """판정 파일이 없으면 None. 같은 실행이 두 번 적혀 있으면 실패시킨다."""
    if not path.is_file():
        return None
    data = JudgmentFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    items: dict[tuple[str, int], Item] = {}
    for item in data.items:
        key = (item.case, item.attempt)
        if key in items:
            raise ValueError(f"{path.name}: {item.case} #{item.attempt} 판정이 두 번 있음")
        items[key] = item
    return Judgments(judged_by=data.judged_by, items=items)
