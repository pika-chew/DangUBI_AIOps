"""Alertmanager 웹훅 본문의 모양.

형식: https://prometheus.io/docs/alerting/latest/configuration/#webhook_config
여기 정의한 모양과 다른 요청은 FastAPI가 422로 거부하므로, 이후 코드는 형식이 맞다고 믿고 쓸 수 있다.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# 에이전트가 분석할 알람에 붙이는 라벨. Alertmanager route도 이 라벨로 에이전트에 보낸다
AI_ANALYZE_LABEL = "ai_analyze"


class Alert(BaseModel):
    # JSON은 camelCase(startsAt), 코드에서는 snake_case(starts_at)로 쓴다
    model_config = ConfigDict(populate_by_name=True)

    status: Literal["firing", "resolved"]
    labels: dict[str, str]
    annotations: dict[str, str] = Field(default_factory=dict)
    starts_at: datetime = Field(alias="startsAt")
    # firing 알람은 "0001-01-01T00:00:00Z"(아직 안 끝남)로 온다
    ends_at: datetime | None = Field(default=None, alias="endsAt")
    # 알람을 만든 PromQL이 쿼리 파라미터(g0.expr)로 들어 있다. 3번 커밋에서 메트릭 조회에 쓴다
    generator_url: str = Field(default="", alias="generatorURL")
    fingerprint: str = ""

    @property
    def name(self) -> str:
        return self.labels.get("alertname", "")

    @property
    def wants_ai_analysis(self) -> bool:
        return self.labels.get(AI_ANALYZE_LABEL) == "true"


class WebhookPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    version: str = "4"
    # Alertmanager가 묶음(group)마다 붙이는 고유 키. 중복 방지(7번 커밋)에 쓴다
    group_key: str = Field(alias="groupKey")
    status: Literal["firing", "resolved"]
    receiver: str = ""
    group_labels: dict[str, str] = Field(default_factory=dict, alias="groupLabels")
    common_labels: dict[str, str] = Field(default_factory=dict, alias="commonLabels")
    common_annotations: dict[str, str] = Field(default_factory=dict, alias="commonAnnotations")
    external_url: str = Field(default="", alias="externalURL")
    alerts: list[Alert]
    # max_alerts 설정으로 잘려서 빠진 알람 수
    truncated_alerts: int = Field(default=0, alias="truncatedAlerts")
