"""HolmesGPT에 알람 조사를 1회 요청한다 (2단계).

에이전트는 요청 1번을 보내고 최종 답을 기다린다. 그 사이 Holmes가 모델(LiteLLM → Bedrock)과 여러 번
주고받으며 Prometheus·Loki를 조회한다. 에이전트는 그 중간 과정에 끼지 않는다.

- additional_system_prompt: 조사 지시문(holmes_investigation.md) + 인프라 환경 설명(environment.md)
- ask: 알람 내용(이름, 라벨, 설명, 발생 시각, 규칙 식) + 대상 알람의 사전 조회 자료 + 대상 환경 사실 카드 + 런북

실패해도 예외를 던지지 않고 error에 사유를 담아 돌려준다. pipeline은 이 사유로 1단계 방식으로 전환한다.
"""

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

# 1단계 시스템 프롬프트와 같은 규칙으로 읽는다 (없거나 비어 있으면 SystemPromptError)
from app.analysis import Analysis
from app.bedrock import _read_prompt
from app.config import Settings, get_settings
from app.context.disk import DISK_ALERTS, disk_evidence
from app.context.facts import load_cards, select_cards
from app.context.memory import MEMORY_ALERT, memory_evidence
from app.context.pod_scheduling import POD_NOT_READY_ALERT, pod_scheduling_evidence
from app.context.runbook import load_runbook
from app.context.workload import WORKLOAD_ALERTS, workload_evidence
from app.models import Alert

# Holmes에 지시문으로 보낼 파일 (순서대로)
PROMPT_FILES = ("holmes_investigation.md", "environment.md")
ERROR_MAX_CHARS = 200
MAX_ANNOTATION_CHARS = 500
# 질문 글에서 뺄 라벨 (에이전트 내부용)
HIDDEN_LABELS = {"ai_analyze"}
# Holmes 내부의 "조사 할 일 목록" 메모 도구. 데이터를 조회하지 않으므로 조회 횟수에서 뺀다
NON_DATA_TOOLS = {"TodoWrite"}


@dataclass
class ToolQuery:
    tool: str
    status: str  # success, no_data, error ...
    start: str | None = None  # 도구에 넘긴 그대로 (RFC3339 또는 상대 초). 없으면 None
    end: str | None = None


@dataclass
class HolmesResult:
    text: str | None  # Holmes가 쓴 최종 답 (실패면 None)
    tool_calls: int = 0  # 데이터 조회 도구 호출 수 (TodoWrite 제외)
    tool_names: list[str] = field(default_factory=list)  # 호출 순서대로, TodoWrite 포함
    tool_errors: int = 0  # 실패한 도구 호출 수 (연결 오류, 쿼리 오류 등)
    # 데이터 조회 도구의 조회 시각 (평가에서 분석 시각 이후를 조회했는지 채점하려고 남긴다)
    tool_queries: list[ToolQuery] = field(default_factory=list)
    input_tokens: int = 0  # 조사 전체(모델 호출 여러 번)의 합
    output_tokens: int = 0
    cached_tokens: int = 0
    latency_ms: int = 0
    error: str | None = None


@lru_cache
def get_holmes_prompt() -> str:
    """조사 지시문과 인프라 환경 설명을 한 번 읽어 합친다. 없거나 비어 있으면 앱이 시작하지 않는다."""
    prompts_dir = get_settings().prompts_dir
    return "\n\n".join(_read_prompt(prompts_dir / name) for name in PROMPT_FILES)


@lru_cache
def get_holmes_client() -> httpx.Client:
    # 한 번 만들어 재사용한다 (여러 스레드에서 같이 써도 안전하다). 시간 한도는 요청마다 설정 값으로 준다
    return httpx.Client()


def build_ask(
    alerts: list[Alert],
    runbooks_dir: Path,
    max_alerts: int,
    *,
    analyzed_at: datetime | None = None,
    replay: bool = False,
    prometheus_url: str | None = None,
    loki_url: str | None = None,
    facts_dir: Path | None = None,
) -> str:
    """시간 범위와 런북을 담고, 지원하는 알람의 근거를 사전 조회한다.

    facts_dir를 주지 않으면 runbooks_dir 옆의 facts/를 쓴다 (평가 실행도 같은 카드를 읽게).
    """
    reference_time = (analyzed_at or datetime.now(UTC)).astimezone(UTC)
    shown = alerts[:max_alerts]
    parts = [f"분석 기준 시각(UTC): {reference_time.isoformat()}"]
    if len(alerts) > len(shown):
        parts.append(f"이 묶음에는 알람이 {len(alerts)}건 있으며, 앞의 {len(shown)}건만 적었습니다.")

    runbooks: dict[str, str] = {}  # 같은 알람 이름이면 런북을 한 번만 넣는다
    for index, alert in enumerate(shown, start=1):
        start, end = investigation_window(alert.starts_at, reference_time, replay=replay)
        parts.append(_render_alert(index, alert, start, end))
        if prometheus_url and alert.name in DISK_ALERTS:
            evidence = disk_evidence(get_holmes_client(), prometheus_url, alert.labels, start, end, alert.starts_at)
            parts.append(f"## 알람 {index}의 디스크 사전 조회\n{evidence}")
        if prometheus_url and alert.name == MEMORY_ALERT:
            evidence = memory_evidence(get_holmes_client(), prometheus_url, alert, start, end)
            parts.append(f"## 알람 {index}의 노드 메모리 사전 조회\n{evidence}")
        if prometheus_url and alert.name == POD_NOT_READY_ALERT:
            evidence = pod_scheduling_evidence(get_holmes_client(), prometheus_url, alert.labels, start, end, alert.starts_at)
            parts.append(f"## 알람 {index}의 파드 배치 사전 조회\n{evidence}")
        if prometheus_url and alert.name in WORKLOAD_ALERTS:
            evidence = workload_evidence(get_holmes_client(), prometheus_url, loki_url, alert, start, end)
            parts.append(f"## 알람 {index}의 워크로드 사전 조회\n{evidence}")
        if alert.name not in runbooks:
            runbook = load_runbook(runbooks_dir, alert.name)
            runbooks[alert.name] = runbook.content or f"(런북 없음: {runbook.error})"

    # 대상 환경 사실 카드: 알람 이름이 아니라 대상 라벨로 고른다. 같은 카드는 한 번만 넣는다
    cards = select_cards(load_cards(facts_dir or runbooks_dir.parent / "facts"), [a.labels for a in shown])
    if cards:
        parts.append("# 대상 환경 사실\n" + "\n\n".join(f"## {card.name}\n{card.body}" for card in cards))

    for name, content in runbooks.items():
        parts.append(f"# 런북: {name}\n{content}")
    parts.append("위 알람을 조사하고, 지시된 JSON 형식으로만 답하십시오.")
    return "\n\n".join(parts)


def investigation_window(starts_at: datetime, analyzed_at: datetime, *, replay: bool) -> tuple[datetime, datetime]:
    """Holmes 질문과 평가 채점에 같은 조회 범위를 적용한다."""
    if starts_at.tzinfo is None:
        starts_at = starts_at.replace(tzinfo=UTC)
    end = analyzed_at if replay else min(analyzed_at, starts_at + timedelta(minutes=30))
    return min(starts_at, end) - timedelta(hours=6), end


def _render_alert(index: int, alert: Alert, start: datetime, end: datetime) -> str:
    labels = ", ".join(f"{k}={v}" for k, v in sorted(alert.labels.items()) if k not in HIDDEN_LABELS)
    lines = [
        f"# 알람 {index}: {alert.name}",
        # 도구의 시간 인자가 RFC3339(UTC)라서 UTC로 준다
        f"- 발생 시각(UTC): {alert.starts_at.isoformat()}",
        f"- 조회 시작(UTC): {start.astimezone(UTC).isoformat()}",
        f"- 조회 종료(UTC): {end.astimezone(UTC).isoformat()}",
        f"- 라벨: {labels or '(없음)'}",
    ]
    for key, value in sorted(alert.annotations.items()):
        lines.append(f"- {key}: {value[:MAX_ANNOTATION_CHARS]}")
    expr = alert_expr(alert)
    if expr:
        lines.append(f"- 알람 규칙 식(PromQL): {expr}")
    return "\n".join(lines)


def alert_expr(alert: Alert) -> str | None:
    """generatorURL의 g0.expr(알람을 만든 PromQL). 없으면 None."""
    values = parse_qs(urlparse(alert.generator_url).query).get("g0.expr")
    return values[0] if values else None


def _response_format() -> dict:
    schema = Analysis.model_json_schema()
    for obj in (schema, *schema.get("$defs", {}).values()):
        properties = obj["properties"]
        obj["required"] = list(properties)
        obj["additionalProperties"] = False
        for field in properties.values():
            # Bedrock은 minLength를 지원하지 않는다. 문자열은 운영 파서에서 검증한다.
            field.pop("minLength", None)
    return {
        "type": "json_schema",
        "json_schema": {"name": "AlertAnalysis", "strict": True, "schema": schema},
    }


def investigate(client: httpx.Client, settings: Settings, system_prompt: str, ask: str) -> HolmesResult:
    """POST /api/chat 1회. 스트리밍은 쓰지 않는다 (Bedrock ConverseStream 권한이 필요해지므로)."""
    api_key = settings.holmes_api_key.get_secret_value() if settings.holmes_api_key else ""
    timeout = settings.holmes_timeout_seconds
    started = time.monotonic()
    try:
        response = client.post(
            f"{settings.holmes_url.rstrip('/')}/api/chat",
            headers={"X-API-Key": api_key},
            json={
                "ask": ask,
                "additional_system_prompt": system_prompt,
                "response_format": _response_format(),
            },
            # 연결은 빨리 실패하게 하고(Holmes가 꺼져 있으면 바로 1단계 방식으로), 답은 조사 시간만큼 기다린다
            timeout=httpx.Timeout(timeout, connect=5),
        )
    except httpx.TimeoutException:
        return HolmesResult(text=None, latency_ms=_elapsed_ms(started), error=f"시간 초과 ({timeout}초)")
    except httpx.HTTPError as exc:
        # Holmes 컨테이너가 꺼졌거나 주소가 틀린 경우 등
        return HolmesResult(text=None, latency_ms=_elapsed_ms(started), error=_short(f"연결 실패: {type(exc).__name__}"))

    latency_ms = _elapsed_ms(started)
    if response.status_code == 401:
        return HolmesResult(text=None, latency_ms=latency_ms, error="인증 실패 (HOLMES_API_KEY 확인)")
    if response.status_code != 200:
        # 500은 대개 모델 호출 실패다 (LiteLLM·Bedrock 오류, 마스킹 차단). 사유 앞부분만 남긴다
        return HolmesResult(text=None, latency_ms=latency_ms, error=_short(f"HTTP {response.status_code}: {_detail(response)}"))

    try:
        body = response.json()
    except ValueError:
        return HolmesResult(text=None, latency_ms=latency_ms, error="응답 형식 오류: JSON이 아님")
    if not isinstance(body, dict):
        return HolmesResult(text=None, latency_ms=latency_ms, error="응답 형식 오류: 객체가 아님")

    result = HolmesResult(text=None, latency_ms=latency_ms)
    _fill_tool_calls(result, body.get("tool_calls"))
    _fill_tokens(result, body.get("metadata"))

    text = body.get("analysis")
    if not isinstance(text, str) or not text.strip():
        result.error = "빈 응답 (analysis 없음)"
    else:
        result.text = text.strip()
    return result


def _fill_tool_calls(result: HolmesResult, calls) -> None:
    for call in calls if isinstance(calls, list) else []:
        if not isinstance(call, dict):
            continue
        name = str(call.get("tool_name") or "unknown")
        result.tool_names.append(name)
        if name not in NON_DATA_TOOLS:
            result.tool_calls += 1
        tool_result = call.get("result") if isinstance(call.get("result"), dict) else {}
        status = str(tool_result.get("status") or "unknown")
        if status == "error":
            result.tool_errors += 1
        if name not in NON_DATA_TOOLS:
            params = tool_result.get("params") if isinstance(tool_result.get("params"), dict) else {}
            result.tool_queries.append(ToolQuery(name, status, _param(params, "start"), _param(params, "end")))


def _fill_tokens(result: HolmesResult, metadata) -> None:
    # costs: 조사 전체 합계, usage: 마지막 모델 호출 1회분. 합계를 우선 쓴다
    if not isinstance(metadata, dict):
        return
    totals = metadata.get("costs") if isinstance(metadata.get("costs"), dict) else None
    source = totals or (metadata.get("usage") if isinstance(metadata.get("usage"), dict) else {})
    result.input_tokens = _int(source.get("prompt_tokens"))
    result.output_tokens = _int(source.get("completion_tokens"))
    result.cached_tokens = _int(source.get("cached_tokens"))


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text
    return str(body.get("detail", body)) if isinstance(body, dict) else str(body)


def _param(params: dict, key: str) -> str | None:
    value = params.get(key)
    return None if value is None or str(value).strip() == "" else str(value).strip()


def _int(value) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _short(message: str) -> str:
    return message[:ERROR_MAX_CHARS]

