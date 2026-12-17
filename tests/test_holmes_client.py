import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from app.bedrock import SystemPromptError
from app.config import get_settings
from app.holmes_client import HolmesResult, ToolQuery, _fill_tool_calls, alert_expr, build_ask, get_holmes_prompt, investigate
from app.models import Alert

CHAT_URL = "http://holmes.test:5050/api/chat"

# Holmes 0.49.0 /api/chat 응답 모양 (2-3 로컬 시험의 실제 응답을 줄여서 옮김)
HOLMES_RESPONSE = {
    "analysis": '설명 문장\n```json\n{"cause": "원인", "confidence": "높음"}\n```',
    "conversation_history": [],
    "tool_calls": [
        {"tool_call_id": "1", "tool_name": "TodoWrite", "description": "Update investigation tasks", "result": {"status": "success"}},
        {"tool_call_id": "2", "tool_name": "list_prometheus_rules", "description": "Prometheus: Fetch Rules", "result": {"status": "success"}},
        {"tool_call_id": "3", "tool_name": "grafana_loki_query", "description": "Grafana: loki query", "result": {"status": "no_data"}},
        {"tool_call_id": "4", "tool_name": "execute_prometheus_range_query", "description": "Prometheus: Query", "result": {"status": "error"}},
    ],
    "metadata": {
        # usage는 마지막 모델 호출 1회분, costs는 조사 전체 합계
        "usage": {"prompt_tokens": 20391, "completion_tokens": 500, "cached_tokens": 18547},
        "costs": {"prompt_tokens": 69986, "completion_tokens": 2130, "cached_tokens": 49578, "total_cost": 0.04},
    },
}


@pytest.fixture
def settings(required_env, monkeypatch):
    monkeypatch.setenv("ANALYSIS_MODE", "holmes")
    monkeypatch.setenv("HOLMES_URL", "http://holmes.test:5050/")
    monkeypatch.setenv("HOLMES_API_KEY", "test-holmes-key")
    monkeypatch.setenv("HOLMES_TIMEOUT_SECONDS", "30")
    return get_settings()


@pytest.fixture
def client():
    with httpx.Client() as c:
        yield c


def make_alert(name="NodeMemoryHigh", labels=None, annotations=None, generator_url=""):
    return Alert(
        status="firing",
        labels={"alertname": name, "ai_analyze": "true", **(labels or {})},
        annotations=annotations or {},
        startsAt=datetime(2026, 12, 10, 6, 41, 27, tzinfo=UTC),
        generatorURL=generator_url,
    )


# ---------- 질문 글 ----------


def test_ask_has_alert_fields_and_runbook(tmp_path):
    (tmp_path / "_default.md").write_text("기본 런북 내용", encoding="utf-8")
    alert = make_alert(
        labels={"instance": "os-cmp2", "cluster": "openstack"},
        annotations={"summary": "메모리 부족"},
        generator_url="http://prometheus:9090/graph?g0.expr=node_memory_MemAvailable_bytes+%3C+10&g0.tab=1",
    )

    ask = build_ask([alert], tmp_path, max_alerts=3)

    assert "# 알람 1: NodeMemoryHigh" in ask
    assert "- 발생 시각(UTC): 2026-12-10T06:41:27+00:00" in ask
    assert "cluster=openstack" in ask and "instance=os-cmp2" in ask
    assert "ai_analyze" not in ask  # 에이전트 내부용 라벨
    assert "- summary: 메모리 부족" in ask
    assert "- 알람 규칙 식(PromQL): node_memory_MemAvailable_bytes < 10" in ask
    assert "# 런북: NodeMemoryHigh\n기본 런북 내용" in ask


def test_ask_uses_replay_reference_past_live_window(tmp_path):
    alert = make_alert()
    analyzed_at = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)

    live = build_ask([alert], tmp_path, max_alerts=3, analyzed_at=analyzed_at)
    replay = build_ask([alert], tmp_path, max_alerts=3, analyzed_at=analyzed_at, replay=True)

    assert "분석 기준 시각(UTC): 2026-12-10T10:00:00+00:00" in replay
    assert "- 발생 시각(UTC): 2026-12-10T06:41:27+00:00" in replay
    assert "- 조회 시작(UTC): 2026-12-10T00:41:27+00:00" in replay
    assert "- 조회 종료(UTC): 2026-12-10T10:00:00+00:00" in replay
    assert "- 조회 종료(UTC): 2026-12-10T07:11:27+00:00" in live


def test_ask_limits_alerts_and_shares_runbook(tmp_path):
    (tmp_path / "_default.md").write_text("런북", encoding="utf-8")
    alerts = [make_alert(labels={"instance": f"os-cmp{i}"}) for i in range(5)]

    ask = build_ask(alerts, tmp_path, max_alerts=3)

    assert "알람이 5건 있으며, 앞의 3건만" in ask
    assert "# 알람 3:" in ask and "# 알람 4:" not in ask
    assert ask.count("# 런북:") == 1  # 같은 알람 이름이면 런북은 한 번만


def test_ask_cuts_long_annotation_and_reports_missing_runbook(tmp_path):
    alert = make_alert(annotations={"description": "가" * 600})

    ask = build_ask([alert], tmp_path, max_alerts=3)

    assert "가" * 500 in ask and "가" * 501 not in ask
    assert "(런북 없음:" in ask


def test_ask_adds_matching_fact_card_once_before_runbook(tmp_path):
    runbooks = tmp_path / "runbooks"
    runbooks.mkdir()
    (runbooks / "_default.md").write_text("런북", encoding="utf-8")
    facts = tmp_path / "facts" / "DangUBI_Collector"
    facts.mkdir(parents=True)
    (facts / "collector.md").write_text(
        "---\nmatch: [{namespace: dangubi, pod: \"collector-*\"}]\n---\n- readyz는 Swift 실패 시 503\n", encoding="utf-8"
    )
    alerts = [
        make_alert("KubePodRunningNotReady", labels={"namespace": "dangubi", "pod": f"collector-{i}"}) for i in range(2)
    ]

    ask = build_ask(alerts, runbooks, max_alerts=3)  # facts_dir 없이: runbooks 옆의 facts/

    assert ask.count("# 대상 환경 사실") == 1
    assert ask.count("## DangUBI_Collector/collector.md\n- readyz는 Swift 실패 시 503") == 1
    assert ask.index("# 대상 환경 사실") < ask.index("# 런북:")


def test_ask_without_matching_card_has_no_fact_section(tmp_path):
    facts = tmp_path / "facts"
    facts.mkdir()
    (facts / "c.md").write_text("---\nmatch: [{pod: \"collector-*\"}]\n---\n- 사실\n", encoding="utf-8")

    ask = build_ask([make_alert(labels={"pod": "sync-1"})], tmp_path, max_alerts=3, facts_dir=facts)

    assert "# 대상 환경 사실" not in ask


def test_tool_queries_keep_time_params():
    result = HolmesResult(text=None)
    _fill_tool_calls(
        result,
        [
            {"tool_name": "TodoWrite", "result": {"status": "success", "params": {}}},
            {"tool_name": "grafana_loki_query", "result": {"status": "success", "params": {"query": "{a=\"b\"}", "start": "2026-12-11T23:45:00Z", "end": "2026-12-12T00:30:00Z"}}},
            {"tool_name": "execute_prometheus_instant_query", "result": {"status": "error", "params": {"query": "up"}}},
            {"tool_name": "execute_prometheus_range_query", "result": {"status": "success"}},  # params 없음
        ],
    )

    assert result.tool_queries == [
        ToolQuery("grafana_loki_query", "success", "2026-12-11T23:45:00Z", "2026-12-12T00:30:00Z"),
        ToolQuery("execute_prometheus_instant_query", "error"),
        ToolQuery("execute_prometheus_range_query", "success"),
    ]
    assert result.tool_errors == 1 and result.tool_calls == 3


def test_alert_expr_without_generator_url():
    assert alert_expr(make_alert()) is None


# ---------- 지시문 ----------


def test_holmes_prompt_joins_investigation_and_environment(required_env):
    prompt = get_holmes_prompt()

    assert prompt.startswith("당신은 하이브리드 관측 환경의 알람을 조사하는")
    assert "# 우리 인프라 환경" in prompt


def test_missing_holmes_prompt_fails(required_env, monkeypatch, tmp_path):
    (tmp_path / "environment.md").write_text("환경", encoding="utf-8")
    monkeypatch.setattr(get_settings(), "prompts_dir", tmp_path)

    with pytest.raises(SystemPromptError):
        get_holmes_prompt()


# ---------- 호출 ----------


@respx.mock
def test_success_extracts_answer_tools_and_tokens(settings, client):
    route = respx.post(CHAT_URL).respond(json=HOLMES_RESPONSE)

    result = investigate(client, settings, "지시문", "질문")

    assert result.error is None
    assert result.text == HOLMES_RESPONSE["analysis"]
    # TodoWrite는 데이터 조회가 아니라서 세지 않는다
    assert result.tool_calls == 3
    assert result.tool_names == ["TodoWrite", "list_prometheus_rules", "grafana_loki_query", "execute_prometheus_range_query"]
    assert result.tool_errors == 1
    # 마지막 호출(usage)이 아니라 조사 전체 합계(costs)
    assert (result.input_tokens, result.output_tokens, result.cached_tokens) == (69986, 2130, 49578)

    request = route.calls.last.request
    assert request.headers["X-API-Key"] == "test-holmes-key"
    body = json.loads(request.read())
    assert body["ask"] == "질문" and body["additional_system_prompt"] == "지시문"
    assert "stream" not in body
    response_format = body["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    schema = response_format["json_schema"]["schema"]
    assert set(schema["required"]) == {"cause", "confidence", "evidence", "commands", "missing"}
    assert schema["properties"]["confidence"]["enum"] == ["높음", "보통", "낮음"]
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["Command"]["additionalProperties"] is False
    assert "minLength" not in json.dumps(schema)


@respx.mock
def test_tokens_fall_back_to_usage(settings, client):
    respx.post(CHAT_URL).respond(json={**HOLMES_RESPONSE, "metadata": {"usage": {"prompt_tokens": 10, "completion_tokens": 2}}})

    result = investigate(client, settings, "지시문", "질문")

    assert (result.input_tokens, result.output_tokens, result.cached_tokens) == (10, 2, 0)


@respx.mock
def test_timeout_is_reported(settings, client):
    respx.post(CHAT_URL).mock(side_effect=httpx.ReadTimeout("timed out"))

    result = investigate(client, settings, "지시문", "질문")

    assert (result.text, result.error) == (None, "시간 초과 (30초)")


@respx.mock
def test_connection_failure_is_reported(settings, client):
    respx.post(CHAT_URL).mock(side_effect=httpx.ConnectError("refused"))

    result = investigate(client, settings, "지시문", "질문")

    assert result.error == "연결 실패: ConnectError"


@respx.mock
def test_unauthorized_is_reported(settings, client):
    respx.post(CHAT_URL).respond(status_code=401, json={"detail": "Invalid or missing API key"})

    result = investigate(client, settings, "지시문", "질문")

    assert result.error == "인증 실패 (HOLMES_API_KEY 확인)"


@respx.mock
def test_server_error_detail_is_shortened(settings, client):
    detail = "litellm.APIError: masking failed, request blocked " + "x" * 500
    respx.post(CHAT_URL).respond(status_code=500, json={"detail": detail})

    result = investigate(client, settings, "지시문", "질문")

    assert result.error.startswith("HTTP 500: litellm.APIError: masking failed")
    assert len(result.error) == 200


@respx.mock
@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(200, text="not json"), "응답 형식 오류: JSON이 아님"),
        (httpx.Response(200, json=["list"]), "응답 형식 오류: 객체가 아님"),
        (httpx.Response(200, json={"analysis": "  ", "tool_calls": []}), "빈 응답 (analysis 없음)"),
        (httpx.Response(200, json={"tool_calls": None, "metadata": "?"}), "빈 응답 (analysis 없음)"),
    ],
)
def test_malformed_response_is_reported(settings, client, response, error):
    respx.post(CHAT_URL).mock(return_value=response)

    result = investigate(client, settings, "지시문", "질문")

    assert (result.text, result.error) == (None, error)
    assert result.tool_calls == 0
