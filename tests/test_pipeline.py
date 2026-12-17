import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
import pytest
import respx
from botocore.exceptions import ReadTimeoutError

from app import pipeline
from app.models import Alert, WebhookPayload
from app.slack import SlackResult

T0 = 1_765_245_000.0  # 2025-12-09 01:50 UTC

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

    def fake_post(client, token, channel, message):
        # text: 저장·비교하기 쉬운 JSON 문자열 (블록 안의 글이 모두 들어 있다)
        posts.append({"token": token, "channel": channel, "text": message.dumps(), "payload": message.payload()})
        return SlackResult(ok=True, ts="1765245000.000100")

    monkeypatch.setattr(pipeline, "post_message", fake_post)
    return posts


@pytest.fixture(autouse=True)
def no_chart(monkeypatch):
    """메시지 차트용 Prometheus 조회는 기본으로 끈다 (조회 횟수를 세는 테스트에 끼어들지 않게)."""
    monkeypatch.setattr(pipeline, "fetch_chart", lambda *args, **kwargs: None)


def footer_of(payload: dict) -> str:
    """마지막 context(참고용)의 마지막 글: 분석 메타 또는 반복 표시."""
    return payload["blocks"][-1]["elements"][-1]["text"]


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


def run(alerts, now=None):
    return pipeline.analyze_group(WebhookPayload(group_key="g1", status="firing", alerts=alerts), alerts, now=now)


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


def test_format_error_logs_answer_snippet(required_env, mock_sources, monkeypatch, caplog):
    text = "가" * 300 + " 끝"
    monkeypatch.setattr(pipeline, "get_bedrock_client", lambda: FakeBedrock(text=text))
    caplog.set_level(logging.INFO)

    run([make_alert("os-cmp1")])

    # 원문 전체가 아니라 앞뒤 일부만 남긴다
    fields = fields_of(caplog, "analysis unparsed")[0]
    assert fields["method"] == "basic"
    assert fields["detail"] == "중괄호 없음"
    assert fields["answer_chars"] == 302
    assert fields["head"] == "가" * pipeline.UNPARSED_SNIPPET_CHARS
    assert fields["tail"].endswith(" 끝") and len(fields["tail"]) == pipeline.UNPARSED_SNIPPET_CHARS


def test_success_is_posted_to_slack(required_env, mock_sources, bedrock, slack_posts):
    outcome = run([make_alert("os-cmp1")])

    assert len(slack_posts) == 1
    post = slack_posts[0]
    assert (post["token"], post["channel"]) == ("xoxb-test-token", "C0TEST")
    assert post["payload"]["blocks"][0]["text"]["text"].endswith("NodeMemoryHigh · os-cmp1")
    assert "os-cmp1 메모리 부족 가능성" in post["text"]
    assert "systemctl restart" not in post["text"]  # 걸러진 명령어는 Slack에도 안 나간다
    # 마스킹 전 원문이 Slack에도 나가지 않는다
    assert "hunter2" not in post["text"] and "010-1234-5678" not in post["text"]
    assert outcome.slack.ts == "1765245000.000100"


def test_failure_is_also_posted_to_slack(required_env, mock_sources, monkeypatch, slack_posts):
    fake = FakeBedrock(error=ReadTimeoutError(endpoint_url="https://bedrock"))
    monkeypatch.setattr(pipeline, "get_bedrock_client", lambda: fake)

    run([make_alert("os-cmp1")])

    assert "*AI 분석 실패* · 시간 초과" in slack_posts[0]["text"]
    assert "ReadTimeoutError" in slack_posts[0]["text"]  # 원문은 참고용에 남는다


def test_crash_is_also_posted_to_slack(required_env, monkeypatch, slack_posts):
    monkeypatch.setattr(pipeline, "collect_context", lambda *a, **k: 1 / 0)

    run([make_alert("os-cmp1")])

    assert "*AI 분석 실패* · 내부 오류: ZeroDivisionError" in slack_posts[0]["text"]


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


# ---------- 중복 방지 ----------


@pytest.fixture
def slack_updates(monkeypatch):
    updates = []

    def fake_update(client, token, channel, ts, payload):
        updates.append({"channel": channel, "ts": ts, "payload": payload})
        return SlackResult(ok=True, ts=ts)

    monkeypatch.setattr(pipeline, "update_message", fake_update)
    return updates


def test_repeat_in_window_updates_message_without_bedrock(
    required_env, mock_sources, bedrock, slack_posts, slack_updates
):
    run([make_alert("os-cmp1")], now=T0)
    outcome = run([make_alert("os-cmp1")], now=T0 + 5 * 60)

    assert len(bedrock.requests) == 1  # 두 번째는 Bedrock을 부르지 않는다
    assert len(slack_posts) == 1  # 새 메시지도 올리지 않는다
    assert outcome.repeat_count == 2 and outcome.analysis is None
    update = slack_updates[0]
    assert (update["channel"], update["ts"]) == ("C0TEST", "1765245000.000100")
    # 처음 메시지는 그대로 두고 끝에 반복 표시만 붙는다 (T0+5분 = 10:55 KST)
    original = slack_posts[0]["payload"]
    assert update["payload"]["blocks"][:-1] == original["blocks"]
    assert footer_of(update["payload"]).startswith("🔁 반복 2회 · 마지막 12/09 10:55")


def test_after_window_analyzes_again(required_env, mock_sources, bedrock, slack_posts, slack_updates):
    run([make_alert("os-cmp1")], now=T0)
    outcome = run([make_alert("os-cmp1")], now=T0 + 30 * 60)

    assert len(bedrock.requests) == 2 and len(slack_posts) == 2
    assert outcome.repeat_count == 1 and not slack_updates


def test_slack_failure_releases_record(required_env, mock_sources, bedrock, monkeypatch, slack_updates):
    monkeypatch.setattr(pipeline, "post_message", lambda *a: SlackResult(ok=False, error="not_in_channel"))
    run([make_alert("os-cmp1")], now=T0)

    # 올린 메시지가 없으니 다음 웹훅 때 다시 분석한다
    run([make_alert("os-cmp1")], now=T0 + 60)

    assert len(bedrock.requests) == 2 and not slack_updates


def test_failed_analysis_message_is_also_deduplicated(
    required_env, mock_sources, monkeypatch, slack_posts, slack_updates
):
    monkeypatch.setattr(pipeline, "collect_context", lambda *a, **k: 1 / 0)
    run([make_alert("os-cmp1")], now=T0)
    run([make_alert("os-cmp1")], now=T0 + 60)

    assert len(slack_posts) == 1 and len(slack_updates) == 1


def test_repeat_during_first_analysis_is_shown_when_posted(
    required_env, mock_sources, bedrock, monkeypatch, slack_posts, slack_updates
):
    # 첫 분석이 Bedrock을 기다리는 동안 같은 알람이 또 들어온 상황
    real_converse = pipeline.converse
    repeats = []

    def converse_with_repeat(*args, **kwargs):
        repeats.append(run([make_alert("os-cmp1")], now=T0 + 10))
        return real_converse(*args, **kwargs)

    monkeypatch.setattr(pipeline, "converse", converse_with_repeat)

    outcome = run([make_alert("os-cmp1")], now=T0)

    assert repeats[0].repeat_count == 2 and repeats[0].slack is None  # 횟수만 셌다
    assert len(bedrock.requests) == 1 and len(slack_posts) == 1
    assert outcome.repeat_count == 2
    assert footer_of(slack_updates[0]["payload"]).startswith("🔁 반복 2회 · 마지막 12/09 10:50")


def test_dedup_store_error_still_analyzes(required_env, mock_sources, bedrock, monkeypatch, slack_posts, caplog):
    def broken_store():
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(pipeline, "get_dedup_store", broken_store)

    outcome = run([make_alert("os-cmp1")], now=T0)

    # 중복 방지가 안 돼도 알람 분석은 한다
    assert outcome.analysis is not None and len(slack_posts) == 1
    assert any(record.getMessage() == "dedup unavailable" for record in caplog.records)


# ---------- 2단계: Holmes 조사와 1단계 방식 전환 ----------

HOLMES_ANSWER = {
    "cause": "VAULT_ADDR 환경 변수가 없어 시작 시 설정 로드 실패",
    "confidence": "높음",
    "evidence": ["로그: load config: VAULT_ADDR: required 반복"],
    "commands": [
        {"description": "파드 상태", "command": "kubectl describe pod sync-1 -n dangubi"},
        {"description": "삭제", "command": "kubectl delete pod sync-1 -n dangubi"},
    ],
    "missing": [],
}


class FakeHolmes:
    """holmes_client.investigate 대신 쓴다. 받은 질문을 기록하고 정해 둔 결과를 돌려준다."""

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error  # 지정하면 예외를 던진다 (예상 못 한 오류)
        self.calls = []

    def __call__(self, client, settings, system_prompt, ask):
        self.calls.append({"system_prompt": system_prompt, "ask": ask})
        if self.error:
            raise self.error
        return self.result


def holmes_result(**overrides):
    values = {
        "text": "조사 결과입니다.\n```json\n" + json.dumps(HOLMES_ANSWER, ensure_ascii=False) + "\n```",
        "tool_calls": 5,
        "tool_names": ["list_prometheus_rules", "grafana_loki_query"],
        "input_tokens": 69986,
        "output_tokens": 2130,
        "latency_ms": 20500,
    }
    values.update(overrides)
    return pipeline.HolmesResult(**values)


@pytest.fixture
def holmes_mode(required_env, monkeypatch):
    monkeypatch.setenv("ANALYSIS_MODE", "holmes")
    monkeypatch.setenv("HOLMES_API_KEY", "test-holmes-key")


@pytest.fixture
def holmes(monkeypatch):
    fake = FakeHolmes(result=holmes_result())
    monkeypatch.setattr(pipeline, "investigate", fake)
    return fake


def test_holmes_answer_is_used_without_basic_analysis(holmes_mode, holmes, bedrock, caplog):
    caplog.set_level(logging.INFO)

    analyzed_at = datetime(2026, 12, 10, 6, 45, tzinfo=UTC)
    outcome = run([make_alert("os-cmp1")], now=analyzed_at.timestamp())

    assert outcome.error is None and outcome.method == "holmes"
    assert outcome.analysis.cause.startswith("VAULT_ADDR")
    assert outcome.analysis.confidence == "높음"
    assert outcome.holmes.tool_calls == 5 and outcome.fallback_reason is None
    # 1단계 방식(자료 수집·Bedrock)은 부르지 않는다
    assert bedrock.requests == []
    # 지시문은 Holmes용, 질문에는 알람 내용이 들어간다
    call = holmes.calls[-1]
    assert call["system_prompt"].startswith("당신은 하이브리드 관측 환경의 알람을 조사하는")
    assert "# 알람 1: NodeMemoryHigh" in call["ask"] and "instance=os-cmp1" in call["ask"]
    assert "분석 기준 시각(UTC): 2026-12-10T06:45:00+00:00" in call["ask"]

    called = fields_of(caplog, "holmes called")[-1]
    assert (called["tool_calls"], called["input_tokens"], called["error"]) == (5, 69986, None)
    assert fields_of(caplog, "analysis parsed")[-1]["method"] == "holmes"


@pytest.mark.parametrize("alertname", ["NodeDiskAlmostFull", "NodeDiskCritical"])
def test_holmes_gets_disk_drop_and_recovery_for_the_alert_mount(holmes_mode, holmes, bedrock, alertname):
    event = datetime(2026, 12, 12, 12, 18, tzinfo=UTC)
    now = event + timedelta(minutes=20)
    labels = {"cluster": "openstack", "instance": "os-cmp1", "mountpoint": "/", "device": "/dev/vda2", "fstype": "ext4"}
    alert = Alert(status="firing", labels={"alertname": alertname, **labels}, starts_at=event)
    points = [(-2, 60), (-1, 60), (0, 57), (17, 57), (18, 71), (21, 98)]
    metrics = {"node_filesystem_avail_bytes": points, "node_filesystem_size_bytes": [(m, 500) for m, _ in points]}
    rows = [
        {
            "metric": {"__name__": name, **labels},
            "values": [[(event + timedelta(minutes=minutes)).timestamp(), str(value * 10**9)] for minutes, value in values],
        }
        for name, values in metrics.items()
    ]
    with respx.mock:
        route = respx.get(PROM_RANGE).respond(json={"status": "success", "data": {"result": rows}})
        outcome = run([alert], now=now.timestamp())

    assert outcome.method == "holmes" and outcome.error is None and bedrock.requests == []
    assert route.call_count == 1
    params = route.calls.last.request.url.params
    assert float(params["end"]) == now.timestamp()
    assert 'instance="os-cmp1",mountpoint="/",device="/dev/vda2"' in params["query"]
    ask = holmes.calls[-1]["ask"]
    assert "알람 1의 디스크 사전 조회" in ask
    assert "12:17 UTC 60.00GB (12.00%) → 12-12 12:18 UTC 57.00GB (11.40%), -3.00GB (-0.60%p)" in ask
    assert "하락 전 가용 바이트 수준에 처음 다시 도달한 관측 표본: 12-12 12:36 UTC 71.00GB" in ask
    assert "98.00GB" not in ask


@pytest.mark.parametrize("failure", ["network", "ambiguous"])
def test_disk_prefetch_failure_still_calls_holmes(holmes_mode, holmes, bedrock, failure):
    event = datetime(2026, 12, 12, 12, 18, tzinfo=UTC)
    labels = {"instance": "os-cmp1", "mountpoint": "/"}
    alert = Alert(status="firing", labels={"alertname": "NodeDiskAlmostFull", **labels}, starts_at=event)
    with respx.mock:
        route = respx.get(PROM_RANGE)
        if failure == "network":
            route.mock(side_effect=httpx.ConnectError("connection refused"))
        else:
            rows = [
                {"metric": {"__name__": metric, "device": device, **labels}, "values": [[event.timestamp(), "10"]]}
                for metric in ("node_filesystem_avail_bytes", "node_filesystem_size_bytes")
                for device in ("/dev/vda2", "/dev/vdb2")
            ]
            route.respond(json={"status": "success", "data": {"result": rows}})
        outcome = run([alert], now=event.timestamp())

    assert outcome.method == "holmes" and outcome.error is None and bedrock.requests == []
    assert "부족한 자료:" in holmes.calls[-1]["ask"]
    assert "최대 감소:" not in holmes.calls[-1]["ask"]


def test_holmes_gets_pod_scheduling_and_bound_volume_evidence(holmes_mode, holmes, bedrock):
    event = datetime(2026, 12, 11, 9, 42, tzinfo=UTC)
    now = event + timedelta(minutes=15)
    labels = {"cluster": "k8s", "namespace": "dangubi-data", "pod": "db-1", "uid": "current"}
    alert = Alert(status="firing", labels={**labels, "alertname": "KubePodNotReady"}, starts_at=event)

    def series(name, labels, points):
        return {
            "metric": {"__name__": name, **labels},
            "values": [[(event + timedelta(minutes=minute)).timestamp(), str(value)] for minute, value in points],
        }

    node = {"node": "k8s-worker-4"}
    pod_rows = [
        series("kube_pod_status_phase", {"uid": "current", "phase": "Pending"}, [(0, 1), (1, 1), (15, 1)]),
        series("kube_pod_status_phase", {"uid": "current", "phase": "Running"}, [(16, 1)]),
        series("kube_pod_info", {"uid": "previous", **node}, [(-1, 1)]),
    ]
    node_rows = [
        series("kube_node_status_condition", {**node, "status": "true"}, [(0, 1)]),
        series("kube_node_spec_unschedulable", node, [(-3, 0), (-2, 1), (-1, 1), (0, 1)]),
    ]
    volume_rows = [
        series("kube_persistentvolumeclaim_info", {
            "persistentvolumeclaim": "db-1-wal", "volumename": "postgresql-wal-local-worker-4",
            "storageclass": "local-postgresql-wal",
        }, [(0, 1)]),
    ]

    def respond(request):
        params = request.url.params
        assert float(params["end"]) == now.timestamp()
        query = params["query"]
        if "kube_pod_status_phase" in query:
            assert 'cluster="k8s",namespace="dangubi-data",pod="db-1"' in query
            rows = pod_rows
        elif "kube_node_spec_unschedulable" in query:
            assert 'node="k8s-worker-4"' in query
            rows = node_rows
        else:
            assert 'uid="current"' in query and 'phase="Bound"' in query
            rows = volume_rows
        return httpx.Response(200, json={"status": "success", "data": {"result": rows}})

    with respx.mock:
        route = respx.get(PROM_RANGE).mock(side_effect=respond)
        outcome = run([alert], now=now.timestamp())

    assert outcome.method == "holmes" and outcome.error is None and bedrock.requests == []
    assert route.call_count == 3
    ask = holmes.calls[-1]["ask"].split("# 런북", 1)[0]
    assert "09:42 UTC" in ask and "09:57 UTC Pending" in ask and "09:58 UTC" not in ask
    assert "09:41 UTC k8s-worker-4 (동일 이름의 이전 UID)" in ask
    assert "Ready=true, unschedulable=1" in ask and "09:40 UTC" in ask
    assert "db-1-wal → postgresql-wal-local-worker-4" in ask
    assert "당시 PV nodeAffinity 원문" in ask


@pytest.mark.parametrize("kind", ["crash", "readiness", "deployment"])
def test_holmes_receives_scoped_workload_evidence(holmes_mode, holmes, bedrock, kind):
    event = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
    cutoff = event + timedelta(minutes=2)
    namespace = {"cluster": "k8s", "namespace": "dangubi"}
    pod = {**namespace, "pod": "target", "uid": "current"}
    peer = {"namespace": "monitoring", "pod": "alloy-1", "uid": "peer"}
    container = {**pod, "container": "app"}

    def series(metric, labels, *points):
        return {
            "metric": {"__name__": metric, **labels},
            "values": [[(event + timedelta(minutes=minute)).timestamp(), str(value)] for minute, value in points],
        }

    def prom_reply(request):
        params = request.url.params
        query = params["query"]
        assert float(params["end"]) == cutoff.timestamp()
        assert 'cluster="k8s"' in query
        if kind == "crash":
            assert '__name__=~' in query and 'uid="current"' in query and 'container="app"' in query
            rows = [
                series("kube_pod_container_status_waiting_reason", {**container, "reason": "CrashLoopBackOff"}, (0, 1)),
                series("kube_pod_container_status_restarts_total", container, (-1, 2), (0, 3), (3, 99)),
                series("kube_pod_container_status_last_terminated_reason", {**container, "reason": "Error"}, (0, 1)),
                series("kube_pod_container_status_last_terminated_timestamp", container, (0, event.timestamp())),
            ]
        elif kind == "readiness" and "kube_node_status_condition" in query:
            assert 'node="worker-4"' in query and 'namespace="dangubi"' not in query
            rows = [
                series("kube_node_status_condition", {"node": "worker-4", "status": "unknown"}, (0, 1)),
                series("kube_pod_status_ready", peer, (-1, 1), (0, 0)),
            ]
        elif kind == "readiness":
            assert 'uid="current"' in query and 'phase="Running"' in query
            rows = [
                series("kube_pod_status_ready", pod, (-1, 1), (0, 0)),
                series("kube_pod_info", {**pod, "node": "worker-4"}, (0, 1)),
            ]
        else:
            assert 'kube_deployment_spec_replicas|kube_deployment_status_replicas_available' in query
            assert 'owner_name="collector"' in query and 'owner_is_controller="true"' in query
            rows = [
                series("kube_deployment_spec_replicas", {"deployment": "collector"}, (-1, 2), (0, 2)),
                series("kube_deployment_status_replicas_available", {"deployment": "collector"}, (-1, 2), (0, 0)),
                series("kube_pod_owner", {"pod": "collector-abc"}, (0, 1)),
            ]
        return httpx.Response(200, json={"status": "success", "data": {"result": rows}})

    def loki_reply(request):
        assert int(request.url.params["end"]) == int(cutoff.timestamp()) * 10**9
        if kind == "crash":
            assert 'pod="target"' in request.url.params["query"] and 'container="app"' in request.url.params["query"]
            stream = {"pod": "target", "container": "app"}
            line = f"load config: VAULT_ADDR: required. {SECRET_LOG_LINE}"
        else:
            assert 'pod="collector-abc"' in request.url.params["query"]
            stream = {"pod": "collector-abc"}
            line = f"write Swift object: PUT http://internal/{'x' * 350}, but got 503 instead"
        values = [[str(int(event.timestamp()) * 10**9), line],
                  [str(int((cutoff + timedelta(minutes=1)).timestamp()) * 10**9), "future error"]]
        return httpx.Response(200, json={"data": {"result": [{"stream": stream, "values": values}]}})

    names = {"crash": "KubePodCrashLooping", "readiness": "KubePodRunningNotReady",
             "deployment": "KubeDeploymentReplicasMismatch"}
    labels = {"crash": container, "readiness": pod, "deployment": {**namespace, "deployment": "collector"}}
    alert = Alert(status="firing", labels={**labels[kind], "alertname": names[kind]}, starts_at=event)
    with respx.mock:
        prom = respx.get(PROM_RANGE).mock(side_effect=prom_reply)
        loki = respx.get(LOKI_RANGE).mock(side_effect=loki_reply)
        outcome = run([alert], now=cutoff.timestamp())

    assert outcome.method == "holmes" and bedrock.requests == []
    assert prom.call_count == (2 if kind == "readiness" else 1)
    assert loki.call_count == (0 if kind == "readiness" else 1)
    ask = holmes.calls[-1]["ask"].split("# 런북", 1)[0]
    assert "워크로드 사전 조회" in ask and "future error" not in ask
    if kind == "crash":
        assert "VAULT_ADDR: required" in ask and "3회" in ask and "99회" not in ask
        assert "마지막 종료 사유 표본: Error" in ask and "종료 시각" in ask
        assert "hunter2" not in ask and "010-1234-5678" not in ask
    elif kind == "readiness":
        assert "worker-4의 Ready 조건: Unknown" in ask and "monitoring/alloy-1" in ask
    else:
        assert "목표 2개, 가용 0개" in ask and "write Swift object: HTTP 503" in ask and "http://internal" not in ask


def test_holmes_gets_failed_job_steps_and_next_cronjob_result(holmes_mode, holmes):
    event = datetime(2026, 12, 15, 18, 59, tzinfo=UTC)
    cutoff = event + timedelta(minutes=10)
    labels = {"alertname": "KubeJobFailed", "cluster": "k8s", "namespace": "app", "job_name": "daily-1"}
    alert = Alert(status="firing", labels=labels, starts_at=event)

    def series(metric, labels, min_delta, value=1):
        return {
            "metric": {"__name__": metric, **labels},
            "values": [[(event + timedelta(minutes=min_delta)).timestamp(), str(value)]],
        }

    def prometheus(request):
        query = request.url.params["query"]
        assert float(request.url.params["end"]) == cutoff.timestamp()
        if 'owner_kind="Job"' in query:
            assert 'owner_name="daily-1"' in query and 'job_name="daily-1"' in query
            rows = [
                series("kube_job_failed", {"condition": "true"}, 0),
                series("kube_job_status_failed", {"reason": "BackoffLimitExceeded"}, 0),
                series("kube_job_owner", {"owner_kind": "CronJob", "owner_name": "daily"}, 0),
                series("kube_pod_owner", {"pod": "daily-1-abc"}, -1),
            ]
        else:
            assert 'owner_kind="CronJob"' in query and 'owner_name="daily"' in query
            next_start = (event + timedelta(minutes=2)).timestamp()
            rows = [
                series("kube_job_status_start_time", {"job_name": "daily-2"}, 2, next_start),
                series("kube_job_complete", {"job_name": "daily-2", "condition": "true"}, 4),
                series("kube_job_failed", {"job_name": "daily-2", "condition": "true"}, 11),
            ]
        return httpx.Response(200, json={"status": "success", "data": {"result": rows}})

    def loki(request):
        assert 'pod="daily-1-abc"' in request.url.params["query"]
        message = "DailyResultDecider: 실패한 Step이 있어 Job을 FAILED로 끝냄: [reconcileStep, dailyRequeueWaitStep]"
        return httpx.Response(200, json={"data": {"result": [{
            "stream": {"pod": "daily-1-abc"},
            "values": [[str(int(event.timestamp()) * 10**9), message]],
        }]}})

    with respx.mock:
        respx.get(PROM_RANGE).mock(side_effect=prometheus)
        respx.get(LOKI_RANGE).mock(side_effect=loki)
        outcome = run([alert], now=cutoff.timestamp())

    assert outcome.method == "holmes"
    ask = holmes.calls[-1]["ask"].split("# 런북", 1)[0]
    assert "BackoffLimitExceeded" in ask and "reconcileStep, dailyRequeueWaitStep" in ask
    assert "daily-2, 12-15 19:01 UTC 시작, Complete" in ask


def test_holmes_gets_memory_threshold_episode_and_oom_delta(holmes_mode, holmes):
    event = datetime(2026, 11, 30, 5, 47, tzinfo=UTC)
    cutoff = event + timedelta(minutes=4)
    labels = {"alertname": "NodeMemoryHigh", "cluster": "openstack", "instance": "os-ctl1"}
    expr = "node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes * 100 < 10"
    alert = Alert(
        status="firing", labels=labels, starts_at=event,
        generator_url="http://prometheus/graph?" + urlencode({"g0.expr": expr}),
    )
    identity = {"cluster": "openstack", "instance": "os-ctl1"}
    data = {
        "node_memory_MemAvailable_bytes": [9.9, 9.11, 9.4, 10.69, 10.82, 1],
        "node_memory_MemTotal_bytes": [100] * 6,
        "node_vmstat_oom_kill": [3, 3, 4, 4, 4, 10],
    }
    rows = [
        {"metric": {"__name__": name, **identity},
         "values": [[(event + timedelta(minutes=i)).timestamp(), str(value)] for i, value in enumerate(values)]}
        for name, values in data.items()
    ]
    with respx.mock:
        route = respx.get(PROM_RANGE).respond(json={"status": "success", "data": {"result": rows}})
        outcome = run([alert], now=cutoff.timestamp())

    assert outcome.method == "holmes" and route.call_count == 1
    assert float(route.calls.last.request.url.params["end"]) == cutoff.timestamp()
    ask = holmes.calls[-1]["ask"].split("# 런북", 1)[0]
    assert "최저 표본: 11-30 05:48 UTC 9.11%" in ask
    assert "회복 첫 표본: 11-30 05:50 UTC 10.69%" in ask
    assert "OOM kill 카운터 증가: 1회" in ask and "1.00%" not in ask


def test_holmes_write_command_is_filtered(holmes_mode, holmes, bedrock, caplog):
    caplog.set_level(logging.INFO)

    outcome = run([make_alert("os-cmp1")])

    assert [c.command for c in outcome.analysis.commands] == ["kubectl describe pod sync-1 -n dangubi"]
    assert fields_of(caplog, "analysis parsed")[-1]["blocked_commands"] == 1


def test_ask_to_holmes_is_masked_and_not_logged(holmes_mode, holmes, bedrock, caplog):
    caplog.set_level(logging.INFO)
    alert = make_alert("os-cmp1")
    alert.annotations["description"] = SECRET_LOG_LINE

    run([alert])

    ask = holmes.calls[-1]["ask"]
    assert "hunter2" not in ask and "010-1234-5678" not in ask
    assert "[PHONE]" in ask
    assert fields_of(caplog, "holmes called")[-1]["masked"]
    assert "hunter2" not in caplog.text and "010-1234-5678" not in caplog.text


@pytest.mark.parametrize(
    "result",
    [
        holmes_result(text=None, error="시간 초과 (180초)"),
        holmes_result(text=None, error="연결 실패: ConnectError", tool_calls=0),
        holmes_result(text="JSON이 아닌 답"),
    ],
    ids=["timeout", "connection", "format"],
)
def test_holmes_failure_falls_back_to_basic(holmes_mode, mock_sources, bedrock, monkeypatch, caplog, result):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(pipeline, "investigate", FakeHolmes(result=result))

    outcome = run([make_alert("os-cmp1")])

    # 1단계 방식의 답이 쓰이고, 전환 사유가 남는다
    assert outcome.error is None and outcome.method == "basic"
    assert outcome.analysis.cause == GOOD_ANSWER["cause"]
    assert len(bedrock.requests) == 1
    reason = result.error or "응답 형식 오류: JSON이 아님"
    assert outcome.fallback_reason == reason
    assert outcome.holmes is result
    assert fields_of(caplog, "analysis fallback")[-1]["reason"] == reason


def test_holmes_format_error_logs_answer_snippet(holmes_mode, mock_sources, bedrock, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    text = '조사 결과입니다. {"cause": "grep a\\|b"}'
    monkeypatch.setattr(pipeline, "investigate", FakeHolmes(result=holmes_result(text=text)))

    run([make_alert("os-cmp1")])

    fields = fields_of(caplog, "analysis unparsed")[0]
    assert fields["method"] == "holmes"
    assert fields["detail"].startswith("Invalid \\escape")
    assert (fields["head"], fields["tail"]) == (text, "")  # 짧은 답은 앞부분에 전부 들어간다


def test_holmes_crash_falls_back_to_basic(holmes_mode, mock_sources, bedrock, monkeypatch, caplog):
    monkeypatch.setattr(pipeline, "investigate", FakeHolmes(error=RuntimeError("boom")))

    outcome = run([make_alert("os-cmp1")])

    assert outcome.method == "basic" and outcome.analysis is not None
    assert outcome.fallback_reason == "내부 오류: RuntimeError"
    assert len(bedrock.requests) == 1


@pytest.mark.parametrize(("tool_calls", "tool_errors"), [(0, 0), (3, 3)], ids=["no-tools", "all-tools-failed"])
def test_holmes_confidence_is_capped_without_data(holmes_mode, bedrock, monkeypatch, caplog, tool_calls, tool_errors):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(
        pipeline, "investigate", FakeHolmes(result=holmes_result(tool_calls=tool_calls, tool_errors=tool_errors))
    )

    outcome = run([make_alert("os-cmp1")])

    assert outcome.method == "holmes"
    assert outcome.analysis.confidence == "낮음"
    assert fields_of(caplog, "analysis parsed")[-1]["confidence_capped"] is True


def test_basic_mode_never_calls_holmes(required_env, mock_sources, bedrock, holmes, caplog):
    caplog.set_level(logging.INFO)

    outcome = run([make_alert("os-cmp1")])

    assert holmes.calls == []
    assert outcome.method == "basic" and outcome.holmes is None and outcome.fallback_reason is None
    assert len(bedrock.requests) == 1
    assert fields_of(caplog, "holmes called") == []


def test_both_paths_failing_still_posts_to_slack(holmes_mode, mock_sources, monkeypatch, slack_posts):
    monkeypatch.setattr(pipeline, "investigate", FakeHolmes(result=holmes_result(text=None, error="시간 초과 (180초)")))
    monkeypatch.setattr(pipeline, "get_bedrock_client", lambda: FakeBedrock(error=ReadTimeoutError(endpoint_url="x")))

    outcome = run([make_alert("os-cmp1")])

    assert outcome.analysis is None and outcome.error
    assert outcome.fallback_reason == "시간 초과 (180초)"
    assert len(slack_posts) == 1 and "AI 분석 실패" in slack_posts[0]["text"]


def test_slack_footer_shows_holmes_investigation(holmes_mode, holmes, bedrock, slack_posts):
    run([make_alert("os-cmp1")])

    assert footer_of(slack_posts[0]["payload"]) == "Holmes 조사 · 도구 5회 · 입력 69,986 / 출력 2,130 토큰"


def test_slack_footer_shows_fallback(holmes_mode, mock_sources, bedrock, monkeypatch, slack_posts):
    monkeypatch.setattr(pipeline, "investigate", FakeHolmes(result=holmes_result(text=None, error="시간 초과 (180초)")))

    run([make_alert("os-cmp1")])

    assert footer_of(slack_posts[0]["payload"]) == (
        "Holmes 실패(시간 초과 (180초)) → 기본 분석 · global.amazon.nova-2-lite-v1:0 · 입력 900 / 출력 120 토큰"
    )


def test_slack_footer_in_basic_mode_is_unchanged(required_env, mock_sources, bedrock, slack_posts):
    run([make_alert("os-cmp1")])

    assert footer_of(slack_posts[0]["payload"]) == "global.amazon.nova-2-lite-v1:0 · 입력 900 / 출력 120 토큰"
    assert "Holmes" not in slack_posts[0]["text"]
