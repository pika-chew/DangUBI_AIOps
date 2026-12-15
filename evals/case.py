"""평가 사례 파일(evals/cases/*.yaml)의 모양과 읽기.

사례 1건 = 실제로 울린 알람 + 사람이 Grafana로 확인한 정답 + 자동 채점 기준.
형식이 틀린 사례 파일은 여기서 바로 실패시킨다 (실행 도중에 돈을 쓰고 나서 깨지지 않게).
"""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import Alert

CASES_DIR = Path(__file__).resolve().parent / "cases"
HH_MM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class CaseAlert(BaseModel):
    """웹훅 알람 1건. generatorURL 대신 규칙 식(expr)을 적고, 읽을 때 URL로 바꾼다."""

    model_config = ConfigDict(extra="forbid")

    labels: dict[str, str]
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime = Field(alias="startsAt")
    # 그 알람이 울렸을 때의 규칙 식. 규칙이 바뀌었어도 당시 식을 적는다 (지금 식이면 "조건 불만족"으로 읽힌다)
    expr: str

    def to_alert(self) -> Alert:
        return Alert.model_validate(
            {
                "status": "firing",
                "labels": self.labels,
                "annotations": self.annotations,
                "startsAt": self.starts_at,
                "endsAt": "0001-01-01T00:00:00Z",
                "generatorURL": "http://prometheus:9090/graph?" + urlencode({"g0.expr": self.expr, "g0.tab": "1"}),
                "fingerprint": "eval",
            }
        )


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")

    at: str  # KST HH:MM (리포트가 쓰는 표기와 같다)
    desc: str

    @field_validator("at")
    @classmethod
    def _check_at(cls, value: str) -> str:
        if not HH_MM.match(value):
            raise ValueError(f"HH:MM 형식이 아님: {value}")
        return value


class Truth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str  # 사람이 읽는 정답. 원인 문장 판정(⭕/❌)은 이것과 비교해 사람이 한다
    events: list[Event] = Field(default_factory=list)


class Checks(BaseModel):
    model_config = ConfigDict(extra="forbid")

    must_mention: list[str] = Field(default_factory=list)  # 정규식. 하나하나가 모두 나와야 한다
    must_not_mention: list[str] = Field(default_factory=list)  # 정규식. 하나라도 나오면 실패
    confidence_max: Literal["높음", "보통", "낮음"] | None = None
    # 답에 나온 용량(GB)은 이 범위 중 하나에 들어가야 한다. [하한, 상한, 설명]
    amounts_gb: list[tuple[float, float, str]] = Field(default_factory=list)
    extra_times: list[str] = Field(default_factory=list)  # events 말고도 써도 되는 시각 (KST HH:MM)
    time_tolerance_min: int = 10

    @field_validator("must_mention", "must_not_mention")
    @classmethod
    def _check_regex(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"정규식 오류 {pattern!r}: {exc}") from exc
        return patterns


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    # tune: 프롬프트·런북을 고칠 때 보는 사례 / holdout: 고칠 때 보지 않고 확인에만 쓰는 사례 (특정 사례에만 맞추는 것 방지)
    split: Literal["tune", "holdout"]
    source: str
    # 원래 리포트가 나온 시각. 아직 질문 글에 넣지 않는다 (2-9에서 build_ask에 추가)
    analyzed_at: datetime
    alerts: list[CaseAlert] = Field(min_length=1)
    truth: Truth
    checks: Checks = Field(default_factory=Checks)

    @model_validator(mode="after")
    def _check_times(self) -> "Case":
        for value in self.checks.extra_times:
            if not HH_MM.match(value):
                raise ValueError(f"extra_times HH:MM 형식이 아님: {value}")
        for when in [self.analyzed_at, *(alert.starts_at for alert in self.alerts)]:
            if when.tzinfo is None:
                raise ValueError("시각에는 시간대(Z)를 붙인다")
        return self

    def to_alerts(self) -> list[Alert]:
        return [alert.to_alert() for alert in self.alerts]

    @property
    def analyzed_at_utc(self) -> datetime:
        return self.analyzed_at.astimezone(UTC)


def load_case(path: Path) -> Case:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    case = Case.model_validate(data)
    if case.id != path.stem:
        raise ValueError(f"{path.name}: id({case.id})와 파일 이름이 다름")
    return case


def load_cases(paths: list[Path] | None = None) -> list[Case]:
    return [load_case(path) for path in (paths or sorted(CASES_DIR.glob("*.yaml")))]
