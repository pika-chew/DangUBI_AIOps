import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from app.analysis import Analysis, Command
from app.bedrock import BedrockResult
from app.holmes_client import HolmesResult
from app.models import Alert
from app.slack import (
    Chart,
    ChartSeries,
    SlackMessage,
    build_message,
    command_kind,
    post_message,
    to_kst,
    update_message,
    with_repeat_footer,
)

POST_URL = "https://slack.com/api/chat.postMessage"
UPDATE_URL = "https://slack.com/api/chat.update"
GRAFANA = "http://grafana.test:3000"
STARTS = datetime(2026, 12, 9, 1, 53, tzinfo=UTC)  # KST 12/09 10:53


def make_alert(instance="os-cmp2", status="firing", **labels):
    return Alert(
        status=status,
        labels={"alertname": "NodeMemoryHigh", "instance": instance, "severity": "warning", **labels},
        annotations={"summary": "메모리 사용률 90% 초과"},
        starts_at=STARTS,
    )


ANALYSIS = Analysis(
    cause="조회 범위에서는 조건을 넘지 않음",
    confidence="보통",
    evidence=["메모리 사용률 28.5%로 안정"],
    commands=[Command(description="컨테이너 상태", command="docker ps --filter name=neutron_openvswitch_agent")],
    missing=["로그: 에이전트 조회 실패"],
)
BEDROCK = BedrockResult(text="{}", model_id="global.amazon.nova-2-lite-v1:0", input_tokens=13890, output_tokens=346)
HOLMES = HolmesResult(text="{}", tool_calls=8, input_tokens=69986, output_tokens=2130)


def top_texts(message: SlackMessage) -> list[str]:
    """맨 위 두 블록의 글 (제목, 원인 요약)."""
    return [block["text"]["text"] for block in message.blocks[:2]]


def inner(message: SlackMessage) -> list[dict]:
    """제목·요약 아래 블록."""
    return message.blocks[2:]


def of_type(message: SlackMessage, kind: str) -> list[dict]:
    return [block for block in inner(message) if block["type"] == kind]


def fields(message: SlackMessage) -> dict[str, str]:
    cells = [field["text"] for field in inner(message)[0]["fields"]]
    return {cell.split("\n", 1)[0].strip("*"): cell.split("\n", 1)[1] for cell in cells}


def reference(message: SlackMessage) -> list[str]:
    """구분선 아래 context의 글."""
    contexts = of_type(message, "context")
    return [element["text"] for element in contexts[0]["elements"]] if contexts else []


def check_sections(message: SlackMessage) -> list[dict]:
    """"먼저 확인할 것" 아래 항목 줄."""
    sections = [block for block in inner(message) if block["type"] == "section" and "text" in block]
    titles = [index for index, block in enumerate(sections) if block["text"]["text"] == "*먼저 확인할 것*"]
    return sections[titles[0] + 1 :] if titles else []


# ---------- 위쪽: 판단용 ----------


KSM = {"instance": "kube-state-metrics.monitoring.svc:8080", "job": "kube-state-metrics"}


@pytest.mark.parametrize(
    ("labels", "target"),
    [
        # K8s 알람은 수집기 주소(instance) 대신 namespace/객체 이름
        ({**KSM, "namespace": "dangubi", "pod": "sync-785f", "container": "dangubi-sync"}, "dangubi/sync-785f"),
        ({**KSM, "namespace": "dangubi", "deployment": "collector"}, "dangubi/collector"),
        ({**KSM, "namespace": "dangubi-data", "persistentvolumeclaim": "pg-data"}, "dangubi-data/pg-data"),
        # 노드 알람은 node 라벨 (instance는 수집기 주소)
        ({**KSM, "node": "k8s-worker-4"}, "k8s-worker-4"),
        # VM·서버 알람은 instance
        ({"instance": "os-cmp1", "job": "integrations/unix"}, "os-cmp1"),
        ({"job": "vault"}, "vault"),
        ({"namespace": "dangubi"}, "dangubi"),
        ({}, "-"),
    ],
    ids=["pod", "deployment", "pvc", "k8s-node", "vm", "job-only", "namespace-only", "none"],
)
def test_title_target(labels, target):
    alert = Alert(status="firing", labels={"alertname": "A", **labels}, starts_at=STARTS)

    message = build_message([alert], ANALYSIS, None, None)

    assert message.blocks[0]["type"] == "header"
    assert top_texts(message)[0].endswith(f" A · {target}")


def test_header_and_summary_come_first_in_full_width_blocks():
    # blocks가 있어야 대체 글(text)이 본문에 겹쳐 보이지 않는다. 폭이 좁은 attachment(색 막대)는 쓰지 않는다
    message = build_message([make_alert()], ANALYSIS, None, BEDROCK)

    assert top_texts(message) == ["⚠️ NodeMemoryHigh · os-cmp2", "*조회 범위에서는 조건을 넘지 않음*"]
    assert message.text == "⚠️ [AI 분석] NodeMemoryHigh · os-cmp2 — 조회 범위에서는 조건을 넘지 않음"
    assert message.payload() == {"text": message.text, "blocks": message.blocks}


@pytest.mark.parametrize(
    ("severity", "icon"), [("critical", "🚨"), ("warning", "⚠️"), ("info", "📢"), ("none", "⚪")]
)
def test_severity_icon(severity, icon):
    message = build_message([make_alert(severity=severity)], ANALYSIS, None, None)

    assert top_texts(message)[0].startswith(f"{icon} ")
    assert fields(message)["심각도"] == severity.upper()


def test_resolved_alert_is_marked():
    message = build_message([make_alert(status="resolved")], ANALYSIS, None, None)

    assert top_texts(message)[0].startswith("✅ ")
    assert fields(message)["심각도"] == "RESOLVED · WARNING"


def test_fields_show_severity_confidence_start_and_summary():
    assert fields(build_message([make_alert()], ANALYSIS, None, None)) == {
        "심각도": "WARNING",
        "확신도": "보통",
        "발생": "12/09 10:53:00",
        "주요 수치": "메모리 사용률 90% 초과",
    }


def test_cause_summary_is_bold_and_utc_converted():
    analysis = ANALYSIS.model_copy(update={"cause": "replica 복제가 끊겨 WAL이 쌓이는 중. 10:02 UTC에 수신이 끊겼다."})

    message = build_message([make_alert()], analysis, None, None)

    assert top_texts(message)[1] == "*replica 복제가 끊겨 WAL이 쌓이는 중.*\n12/09 19:02에 수신이 끊겼다."


def test_several_alerts_show_count():
    alerts = [make_alert("os-cmp1"), make_alert("os-cmp2"), make_alert("os-cmp3")]

    assert top_texts(build_message(alerts, ANALYSIS, None, None))[0] == "⚠️ NodeMemoryHigh · os-cmp1 외 2건"


def test_special_characters_are_escaped():
    analysis = ANALYSIS.model_copy(
        update={"cause": "<!channel> 경보 & 확인", "evidence": ["a < b > c"], "missing": ["<@U123>"]}
    )

    message = build_message([make_alert()], analysis, None, None)

    assert top_texts(message)[1] == "*&lt;!channel&gt; 경보 &amp; 확인*"
    assert "• a &lt; b &gt; c" in reference(message)[0]
    assert "• &lt;@U123&gt;" in reference(message)[1]


# ---------- 차트 ----------


def chart(points: list[float], unit: str = "%", names=("dangubi-postgresql-1",)) -> Chart:
    times = [STARTS + timedelta(minutes=3 * index) for index in range(len(points))]
    return Chart(
        title="pg_wal 볼륨 사용률",
        unit=unit,
        series=[ChartSeries(name=name, points=list(zip(times, points, strict=True))) for name in names],
    )


def test_chart_block_uses_kst_minutes_title_and_unit():
    message = build_message([make_alert()], ANALYSIS, None, None, chart=chart([26.0, 58.4, 31.2]))

    block = of_type(message, "data_visualization")[0]
    assert block["title"] == "pg_wal 볼륨 사용률 (%)"
    assert block["chart"]["type"] == "line"
    assert block["chart"]["axis_config"] == {"categories": ["10:53", "10:56", "10:59"], "x_label": "KST", "y_label": "%"}
    assert block["chart"]["series"] == [
        {
            "name": "dangubi-postgresql-1",
            "data": [{"label": "10:53", "value": 26.0}, {"label": "10:56", "value": 58.4}, {"label": "10:59", "value": 31.2}],
        }
    ]


def test_trend_shows_current_and_peak():
    message = build_message([make_alert()], ANALYSIS, None, None, chart=chart([26.0, 58.4, 31.2]))

    assert fields(message)["주요 수치"] == "메모리 사용률 90% 초과\n현재 31.2% · 최고 58.4%"


def test_trend_when_current_is_peak():
    message = build_message([make_alert()], ANALYSIS, None, None, chart=chart([1.0, 2.5], unit="ms"))

    assert fields(message)["주요 수치"].endswith("현재 2.5 ms (구간 최고)")


def test_chart_is_left_out_without_data():
    assert not of_type(build_message([make_alert()], ANALYSIS, None, None, chart=None), "data_visualization")
    one_point = chart([10.0])
    assert not of_type(build_message([make_alert()], ANALYSIS, None, None, chart=one_point), "data_visualization")


def test_chart_series_names_are_unique_and_short():
    names = ("a-very-long-pod-name-number-1", "a-very-long-pod-name-number-1")

    block = of_type(build_message([make_alert()], ANALYSIS, None, None, chart=chart([1, 2], names=names)), "data_visualization")[0]

    shown = [series["name"] for series in block["chart"]["series"]]
    assert len(set(shown)) == 2 and all(len(name) <= 20 for name in shown)


# ---------- 먼저 확인할 것 ----------


def test_shell_command_is_a_code_line_without_button():
    lines = check_sections(build_message([make_alert()], ANALYSIS, None, None, grafana_url=GRAFANA))

    assert lines == [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*1.* 컨테이너 상태\n```docker ps --filter name=neutron_openvswitch_agent```"},
        }
    ]


def test_queries_get_grafana_buttons_beside_each_item():
    commands = [
        Command(description="WAL 수신 로그 확인.", command='LogQL: {namespace="dangubi-data"} |= "restartpoint"'),
        Command(
            description="primary 확인",
            command="cnpg_pg_replication_in_recovery (현재 primary는 dangubi-postgresql-2)",
        ),
        Command(description="파드 상태", command="kubectl get pod -n dangubi-data -o wide"),
    ]
    analyzed_at = STARTS + timedelta(minutes=20)

    message = build_message(
        [make_alert()], ANALYSIS.model_copy(update={"commands": commands}), None, None, grafana_url=GRAFANA, analyzed_at=analyzed_at
    )

    logql, promql, kubectl = check_sections(message)
    # 끝 마침표는 떼고, 버튼은 그 항목 오른쪽에. 첫 버튼만 primary
    assert logql["text"]["text"] == "*1.* WAL 수신 로그 확인"
    assert logql["accessory"]["text"]["text"] == "Grafana에서 보기"
    assert logql["accessory"]["style"] == "primary"
    # 쿼리 뒤 메모는 쿼리에서 떼어 설명에 붙인다
    assert promql["text"]["text"] == "*2.* primary 확인 (현재 primary는 dangubi-postgresql-2)"
    assert "style" not in promql["accessory"]
    assert kubectl["text"]["text"] == "*3.* 파드 상태\n```kubectl get pod -n dangubi-data -o wide```"
    assert "accessory" not in kubectl
    # 도구 호출 형식은 어디에도 나오지 않는다
    assert "LogQL:" not in json.dumps(message.payload(), ensure_ascii=False)

    panes = json.loads(parse_qs(urlparse(promql["accessory"]["url"]).query)["panes"][0])
    assert panes["a"]["queries"][0]["expr"] == "cnpg_pg_replication_in_recovery"
    assert panes["a"]["queries"][0]["datasource"] == {"type": "prometheus", "uid": "prometheus"}
    # 기간: 알람 30분 전 ~ 분석 시각
    assert panes["a"]["range"] == {
        "from": str(int((STARTS - timedelta(minutes=30)).timestamp() * 1000)),
        "to": str(int(analyzed_at.timestamp() * 1000)),
    }
    loki = json.loads(parse_qs(urlparse(logql["accessory"]["url"]).query)["panes"][0])
    assert loki["a"]["queries"][0] == {
        "refId": "A",
        "expr": '{namespace="dangubi-data"} |= "restartpoint"',
        "datasource": {"type": "loki", "uid": "loki"},
    }


def test_queries_are_code_without_grafana_url():
    commands = [Command(description="수신 로그", command='{namespace="dangubi-data"} |= "x"')]

    lines = check_sections(build_message([make_alert()], ANALYSIS.model_copy(update={"commands": commands}), None, None))

    assert lines[0]["text"]["text"] == '*1.* 수신 로그\n```{namespace="dangubi-data"} |= "x"```'
    assert "accessory" not in lines[0]


@pytest.mark.parametrize(
    ("command", "kind", "shown"),
    [
        ("kubectl get pod -n dangubi-data -o wide", "kubectl", "kubectl get pod -n dangubi-data -o wide"),
        ('LogQL: {namespace="dangubi-data"} |= "restartpoint"', "LogQL", '{namespace="dangubi-data"} |= "restartpoint"'),
        ('execute_prometheus_range_query: cnpg_collector_pg_wal{job="cnpg"}', "PromQL", 'cnpg_collector_pg_wal{job="cnpg"}'),
        ("execute_prometheus_range_query(query='up{job=\"node\"}', start='x')", "PromQL", 'up{job="node"}'),
        ("rate(node_disk_io_time_seconds_total[5m])", "PromQL", "rate(node_disk_io_time_seconds_total[5m])"),
        ("cnpg_pg_replication_in_recovery (현재 primary는 pg-2)", "PromQL", "cnpg_pg_replication_in_recovery"),
        ("df -hT /", "셸", "df -hT /"),
        ("openstack server list", "셸", "openstack server list"),
        ("echo hi", "", "echo hi"),
    ],
)
def test_command_kind_and_prefix_removed(command, kind, shown):
    assert command_kind(command) == (kind, shown)


def test_empty_sections_are_left_out():
    analysis = ANALYSIS.model_copy(update={"evidence": [], "commands": [], "missing": []})

    message = build_message([make_alert()], analysis, None, None)

    assert not check_sections(message)
    assert not of_type(message, "divider") and not of_type(message, "context")


# ---------- 구분선 아래: 참고용 ----------


def test_reference_holds_evidence_missing_and_meta():
    message = build_message([make_alert()], ANALYSIS, None, BEDROCK)

    assert reference(message) == [
        "*근거*\n• 메모리 사용률 28.5%로 안정",
        "*추가 확인 필요*\n• 로그: 에이전트 조회 실패",
        "global.amazon.nova-2-lite-v1:0 · 입력 13,890 / 출력 346 토큰",
    ]
    assert inner(message)[-2]["type"] == "divider"


def test_holmes_footer_shows_tool_calls_and_tokens():
    message = build_message([make_alert()], ANALYSIS, None, None, holmes=HOLMES)

    assert reference(message)[-1] == "Holmes 조사 · 도구 8회 · 입력 69,986 / 출력 2,130 토큰"


def test_holmes_footer_without_tokens():
    message = build_message([make_alert()], ANALYSIS, None, None, holmes=HolmesResult(text="{}", tool_calls=0))

    assert reference(message)[-1] == "Holmes 조사 · 도구 0회"


def test_fallback_footer_shows_reason_and_basic_model():
    failed = HolmesResult(text=None, error="시간 초과 (180초)")

    message = build_message([make_alert()], ANALYSIS, None, BEDROCK, holmes=failed, fallback_reason="시간 초과 (180초)")

    assert reference(message)[-1] == (
        "Holmes 실패(시간 초과 (180초)) → 기본 분석 · global.amazon.nova-2-lite-v1:0 · 입력 13,890 / 출력 346 토큰"
    )


def test_fallback_footer_shortens_and_escapes_reason():
    reason = "HTTP 500: <litellm> " + "x" * 100

    message = build_message([make_alert()], None, "내부 오류: RuntimeError", None, fallback_reason=reason)

    footer = reference(message)[-1]
    assert footer.startswith("Holmes 실패(HTTP 500: &lt;litellm&gt; xxx")
    assert footer.endswith("…) → 기본 분석")
    assert "x" * 60 not in footer


# ---------- 분석 실패 ----------


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        ("UnrecognizedClientException: The security token included in the request is invalid.", "AWS 인증 실패"),
        ("ThrottlingException: Rate exceeded", "요청 한도 초과"),
        ("ReadTimeoutError: Read timeout on endpoint URL", "시간 초과"),
        ("연결 실패: ConnectError", "연결 실패"),
        ("내부 오류: ZeroDivisionError", "내부 오류: ZeroDivisionError"),
    ],
)
def test_failure_reason_is_short_and_original_kept_below(error, reason):
    message = build_message([make_alert()], None, error, None)

    assert top_texts(message)[1] == f"*AI 분석 실패* · {reason}"
    assert reference(message)[0] == f"*실패 사유 원문*\n{error}"
    assert message.text.endswith(f"AI 분석 실패 ({reason})")


def test_failure_message_keeps_alert_summary_without_confidence():
    message = build_message([make_alert()], None, "Bedrock 오류: ThrottlingException", None)

    assert fields(message) == {"심각도": "WARNING", "발생": "12/09 10:53:00", "주요 수치": "메모리 사용률 90% 초과"}
    assert not check_sections(message)


# ---------- 시각 ----------


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("10:02~10:10 UTC 사이 끊김", "12/09 19:02~19:10 사이 끊김"),
        ("수신 오류(10:02:48 UTC)", "수신 오류(12/09 19:02:48)"),
        ("10:27, 10:37 UTC에 restartpoint", "12/09 19:27, 19:37에 restartpoint"),
        ("12-09 23:50 UTC 이후", "12/10 08:50 이후"),  # 자정을 넘으면 날짜도 넘긴다
        ("23:50~00:10 UTC", "12/10 08:50~09:10"),
        ("조회 범위(UTC): 06:00~07:00", "조회 범위(KST): 12/09 15:00~16:00"),
        ("2026-12-09T10:02:48Z 기록", "12/09 19:02:48 기록"),
        ("19:02 KST 그대로, 1.5GB", "19:02 KST 그대로, 1.5GB"),
    ],
)
def test_utc_times_are_shown_in_kst(text, shown):
    # 날짜가 없으면 알람 발생 날짜(UTC)를 기준으로 본다. 모델 답은 UTC 그대로 두고 표시만 바꾼다
    assert to_kst(text, STARTS) == shown


# ---------- 전송 ----------


@pytest.fixture
def client():
    with httpx.Client() as http_client:
        yield http_client


MESSAGE = SlackMessage(text="대체 글", blocks=[{"type": "header"}])


@respx.mock
def test_post_sends_token_channel_and_blocks(client):
    route = respx.post(POST_URL).respond(json={"ok": True, "ts": "1765245000.000100"})

    result = post_message(client, "xoxb-test-token", "C0TEST", MESSAGE)

    assert (result.ok, result.ts, result.error) == (True, "1765245000.000100", None)
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer xoxb-test-token"
    assert json.loads(request.content) == {
        "channel": "C0TEST",
        "text": "대체 글",
        "blocks": [{"type": "header"}],
        "unfurl_links": False,
        "unfurl_media": False,
    }


@respx.mock
@pytest.mark.parametrize("error", ["not_in_channel", "invalid_auth", "channel_not_found"])
def test_slack_error_is_reported(client, error):
    respx.post(POST_URL).respond(json={"ok": False, "error": error})

    assert post_message(client, "xoxb-test-token", "C0TEST", MESSAGE).error == error


@respx.mock
def test_invalid_blocks_detail_is_reported(client):
    respx.post(POST_URL).respond(
        json={"ok": False, "error": "invalid_blocks", "response_metadata": {"messages": ["[ERROR] bad title"]}}
    )

    assert post_message(client, "xoxb-test-token", "C0TEST", MESSAGE).error == "invalid_blocks ['[ERROR] bad title']"


@respx.mock
def test_rate_limit_is_reported(client):
    respx.post(POST_URL).respond(429, headers={"Retry-After": "30"})

    result = post_message(client, "xoxb-test-token", "C0TEST", MESSAGE)

    assert result.ok is False
    assert "ratelimited" in result.error and "30" in result.error


@respx.mock
def test_network_error_does_not_leak_token(client):
    respx.post(POST_URL).mock(side_effect=httpx.ConnectError("connection refused"))

    result = post_message(client, "xoxb-test-token", "C0TEST", MESSAGE)

    assert result.error.startswith("ConnectError")
    assert "xoxb" not in result.error


# ---------- 반복 표시 ----------


def test_repeat_footer_is_added_as_context_in_kst():
    saved = build_message([make_alert()], ANALYSIS, None, BEDROCK)

    payload = with_repeat_footer(saved.dumps(), 3, datetime(2026, 12, 9, 5, 30, tzinfo=UTC))

    assert payload["blocks"][:-1] == saved.blocks
    assert payload["blocks"][-1] == {
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": "🔁 반복 3회 · 마지막 12/09 14:30:00"}],
    }


def test_repeat_footer_reads_old_text_records():
    # 블록 메시지 이전에 저장한 기록(일반 글)
    payload = with_repeat_footer("처음 글", 2, datetime(2026, 12, 9, 5, 30, tzinfo=UTC))

    assert payload == {"text": "처음 글\n_🔁 반복 2회 · 마지막 12/09 14:30:00_"}


@respx.mock
def test_update_sends_channel_ts_and_payload(client):
    route = respx.post(UPDATE_URL).respond(json={"ok": True, "ts": "111.222"})

    result = update_message(client, "xoxb-test-token", "C0TEST", "111.222", {"text": "고친 글", "blocks": []})

    assert result.ok
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer xoxb-test-token"
    assert json.loads(request.content) == {"channel": "C0TEST", "ts": "111.222", "text": "고친 글", "blocks": []}


@respx.mock
def test_update_error_is_reported(client):
    respx.post(UPDATE_URL).respond(json={"ok": False, "error": "message_not_found"})
    assert update_message(client, "xoxb-test-token", "C0TEST", "111.222", {"text": "글"}).error == "message_not_found"
