import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from botocore.exceptions import ReadTimeoutError

from app import pipeline
from app.models import Alert, WebhookPayload
from app.slack import SlackResult

PROM_RANGE = "http://prometheus:9090/api/v1/query_range"
LOKI_RANGE = "http://loki:3100/loki/api/v1/query_range"
# 마스킹 전 원문. Bedrock에도, 에이전트 로그에도 나가면 안 된다
SECRET_LOG_LINE = "login failed password=hunter2 phone 010-1234-5678"

GOOD_ANSWER = {
    "cause": "os-cmp1 메모리 부족 가능성",
    "confidence": "보통",
    "evidence": ["로그인 실패 로그 반복"],
    "commands": [
        {"description": "메모리", "command": "free -m"},
        {"description": "재시작", "command": "systemctl restart nova-compute"},
    ],
    "missing": [],
}


class FakeBedrock:
    """boto3 bedrock-runtime 클라이언트 대신 쓴다. 받은 요청을 기록하고 정해 둔 답을 돌려준다."""

    def __init__(self, text=None, error=None):
        self.text = json.dumps(GOOD_ANSWER, ensure_ascii=False) if text is None else text
        self.error = error
        self.requests = []

    def converse(self, **kwargs):
        self.requests.append(kwargs)
        if self.error:
            raise self.error
        return {
            "output": {"message": {"role": "assistant", "content": [{"text": self.text}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": 900, "outputTokens": 120, "totalTokens": 1020},
            "metrics": {"latencyMs": 1800},
        }

    def sent_text(self):
        return self.requests[-1]["messages"][0]["content"][0]["text"]


@pytest.fixture
def mock_sources():
    with respx.mock:
        respx.get(PROM_RANGE).respond(json={"status": "success", "data": {"result": []}})
        respx.get(LOKI_RANGE).respond(
            json={"status": "success", "data": {"result": [{"stream": {}, "values": [["1000000000", SECRET_LOG_LINE]]}]}}
        )
        yield


@pytest.fixture(autouse=True)
def slack_posts(monkeypatch):
    """Slack 전송 대신 보낸 글을 기록한다 (모든 테스트에 자동 적용)."""
    posts = []

    def fake_post(client, token, channel, text):
        posts.append({"token": token, "channel": channel, "text": text})
        return SlackResult(ok=True, ts="1765245000.000100")

    monkeypatch.setattr(pipeline, "post_message", fake_post)
    return posts


@pytest.fixture
def bedrock(monkeypatch):
    fake = FakeBedrock()
    monkeypatch.setattr(pipeline, "get_bedrock_client", lambda: fake)
    return fake


def make_alert(instance):
    return Alert(
        status="firing",
        labels={"alertname": "NodeMemoryHigh", "instance": instance, "ai_analyze": "true"},
        starts_at=datetime.now(UTC) - timedelta(minutes=2),
        generator_url="http://prometheus:9090/graph?g0.expr=up",
    )


def run(alerts):
    return pipeline.analyze_group(WebhookPayload(group_key="g1", status="firing", alerts=alerts), alerts)


def fields_of(caplog, message):
    return [record.fields for record in caplog.records if record.getMessage() == message]


def test_full_flow_returns_safe_analysis(required_env, mock_sources, bedrock, caplog):
    caplog.set_level(logging.INFO)

    outcome = run([make_alert("os-cmp1")])

    assert outcome.error is None
    assert outcome.analysis.cause == "os-cmp1 메모리 부족 가능성"
    # 위험한 명령어는 걸러진다
    assert [c.command for c in outcome.analysis.commands] == ["free -m"]
    assert outcome.bedrock.input_tokens == 900
    assert fields_of(caplog, "analysis parsed")[0]["blocked_commands"] == 1


def test_bedrock_receives_masked_text_and_system_prompt(required_env, mock_sources, bedrock):
    outcome = run([make_alert("os-cmp1")])

    sent = bedrock.sent_text()
    assert "hunter2" not in sent and "010-1234-5678" not in sent
    assert "password=[SECRET]" in sent and "[PHONE]" in sent
    assert outcome.masked == {"secret_value": 1, "phone": 1}
    assert "읽기 전용" in bedrock.requests[-1]["system"][0]["text"]


def test_raw_logs_never_reach_agent_logs(required_env, mock_sources, bedrock, caplog):
    caplog.set_level(logging.INFO)

    run([make_alert(f"node-{i}") for i in range(4)])

    assert len(fields_of(caplog, "context collected")) == 3
    assert fields_of(caplog, "context omitted") == [{"group_key": "g1", "omitted": 1}]
    called = fields_of(caplog, "bedrock called")[0]
    assert called["output_tokens"] == 120 and called["masked"]["phone"] == 3
    for record in caplog.records:
        assert "hunter2" not in str(record.__dict__)
        assert "010-1234-5678" not in str(record.__dict__)


def high_confidence_bedrock(monkeypatch):
    fake = FakeBedrock(text=json.dumps({**GOOD_ANSWER, "confidence": "높음"}, ensure_ascii=False))
    monkeypatch.setattr(pipeline, "get_bedrock_client", lambda: fake)


@respx.mock
def test_confidence_is_capped_without_metrics_and_logs(required_env, monkeypatch, caplog):
    # 실제로 겪은 상황: Prometheus·Loki 연결 실패인데 모델이 "높음"으로 답했다
    respx.get(PROM_RANGE).mock(side_effect=httpx.ConnectError("getaddrinfo failed"))
    respx.get(LOKI_RANGE).mock(side_effect=httpx.ConnectError("getaddrinfo failed"))
    high_confidence_bedrock(monkeypatch)
    caplog.set_level(logging.INFO)

    outcome = run([make_alert("os-cmp1")])

    assert outcome.analysis.confidence == "낮음"
    assert fields_of(caplog, "analysis parsed")[0]["confidence_capped"] is True


@respx.mock
def test_missing_is_filled_by_code(required_env, monkeypatch):
    # 실제로 겪은 상황: 메트릭·로그가 다 실패했는데 모델이 missing을 빈 배열로 줬다
    respx.get(PROM_RANGE).mock(side_effect=httpx.ConnectError("getaddrinfo failed"))
    respx.get(LOKI_RANGE).mock(side_effect=httpx.ConnectError("getaddrinfo failed"))
    fake = FakeBedrock(text=json.dumps({**GOOD_ANSWER, "missing": ["알람 직전 배포 이력"]}, ensure_ascii=False))
    monkeypatch.setattr(pipeline, "get_bedrock_client", lambda: fake)

    outcome = run([make_alert("os-cmp1")])

    # 코드가 아는 수집 실패가 먼저, 모델이 적은 항목은 그 뒤에
    assert outcome.analysis.missing == ["메트릭: 에이전트 조회 실패", "로그: 에이전트 조회 실패", "알람 직전 배포 이력"]


@respx.mock
def test_missing_names_alert_when_several(required_env, bedrock):
    respx.get(PROM_RANGE).mock(side_effect=httpx.ConnectError("x"))
    respx.get(LOKI_RANGE).respond(json={"status": "success", "data": {"result": []}})

    outcome = run([make_alert("node-1"), make_alert("node-2")])

    assert outcome.analysis.missing == [
        "NodeMemoryHigh(node-1) 메트릭: 에이전트 조회 실패",
        "NodeMemoryHigh(node-2) 메트릭: 에이전트 조회 실패",
    ]


def test_confidence_is_kept_when_there_is_evidence(required_env, mock_sources, monkeypatch, caplog):
    high_confidence_bedrock(monkeypatch)  # mock_sources: 로그 1줄이 있다
    caplog.set_level(logging.INFO)

    outcome = run([make_alert("os-cmp1")])

    assert outcome.analysis.confidence == "높음"
    assert fields_of(caplog, "analysis parsed")[0]["confidence_capped"] is False


def test_bedrock_failure_becomes_outcome_error(required_env, mock_sources, monkeypatch, caplog):
    fake = FakeBedrock(error=ReadTimeoutError(endpoint_url="https://bedrock"))
    monkeypatch.setattr(pipeline, "get_bedrock_client", lambda: fake)

    outcome = run([make_alert("os-cmp1")])

    assert outcome.analysis is None
    assert outcome.error.startswith("ReadTimeoutError")
    assert outcome.group is not None  # Slack 실패 메시지에 알람 요약을 쓰기 위해 자료는 남긴다
    assert fields_of(caplog, "analysis failed")[0]["reason"] == outcome.error


def test_format_error_becomes_outcome_error(required_env, mock_sources, monkeypatch):
    fake = FakeBedrock(text="원인은 메모리 부족입니다. kubectl delete pod x 를 실행하세요.")
    monkeypatch.setattr(pipeline, "get_bedrock_client", lambda: fake)

    outcome = run([make_alert("os-cmp1")])

    assert outcome.analysis is None
    assert outcome.error.startswith("응답 형식 오류")
    assert outcome.bedrock.output_tokens == 120


def test_success_is_posted_to_slack(required_env, mock_sources, bedrock, slack_posts):
    outcome = run([make_alert("os-cmp1")])

    assert len(slack_posts) == 1
    post = slack_posts[0]
    assert (post["token"], post["channel"]) == ("xoxb-test-token", "C0TEST")
    assert "*[AI 분석] NodeMemoryHigh · os-cmp1*" in post["text"]
    assert "os-cmp1 메모리 부족 가능성" in post["text"]
    assert "systemctl restart" not in post["text"]  # 걸러진 명령어는 Slack에도 안 나간다
    # 마스킹 전 원문이 Slack에도 나가지 않는다
    assert "hunter2" not in post["text"] and "010-1234-5678" not in post["text"]
    assert outcome.slack.ts == "1765245000.000100"


def test_failure_is_also_posted_to_slack(required_env, mock_sources, monkeypatch, slack_posts):
    fake = FakeBedrock(error=ReadTimeoutError(endpoint_url="https://bedrock"))
    monkeypatch.setattr(pipeline, "get_bedrock_client", lambda: fake)

    run([make_alert("os-cmp1")])

    assert "*AI 분석 실패* (ReadTimeoutError" in slack_posts[0]["text"]


def test_crash_is_also_posted_to_slack(required_env, monkeypatch, slack_posts):
    monkeypatch.setattr(pipeline, "collect_context", lambda *a, **k: 1 / 0)

    run([make_alert("os-cmp1")])

    assert "*AI 분석 실패* (내부 오류: ZeroDivisionError)" in slack_posts[0]["text"]


def test_slack_failure_is_logged(required_env, mock_sources, bedrock, monkeypatch, caplog):
    monkeypatch.setattr(pipeline, "post_message", lambda *a: SlackResult(ok=False, error="not_in_channel"))

    outcome = run([make_alert("os-cmp1")])

    assert outcome.slack.error == "not_in_channel"
    assert fields_of(caplog, "slack post failed")[0]["error"] == "not_in_channel"


def test_unexpected_error_is_logged_not_raised(required_env, monkeypatch, caplog):
    def boom(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(pipeline, "collect_context", boom)

    outcome = run([make_alert("node-1")])

    assert outcome.error == "내부 오류: RuntimeError"
    assert any(record.getMessage() == "analysis crashed" for record in caplog.records)
