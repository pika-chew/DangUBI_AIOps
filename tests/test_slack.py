import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from app.analysis import Analysis, Command
from app.bedrock import BedrockResult
from app.holmes_client import HolmesResult
from app.models import Alert
from app.slack import build_message, post_message, update_message, with_repeat_footer

POST_URL = "https://slack.com/api/chat.postMessage"
UPDATE_URL = "https://slack.com/api/chat.update"


def make_alert(instance="os-cmp2", **labels):
    return Alert(
        status="firing",
        labels={"alertname": "NodeMemoryHigh", "instance": instance, "severity": "warning", **labels},
        annotations={"summary": "메모리 사용률 90% 초과"},
        starts_at=datetime(2026, 12, 9, 1, 53, tzinfo=UTC),  # KST 10:53
    )


ANALYSIS = Analysis(
    cause="조회 범위에서는 조건을 넘지 않음",
    confidence="보통",
    evidence=["메모리 사용률 28.5%로 안정"],
    commands=[Command(description="컨테이너 상태", command="docker ps --filter name=neutron_openvswitch_agent")],
    missing=["로그: 에이전트 조회 실패"],
)
BEDROCK = BedrockResult(text="{}", model_id="global.amazon.nova-2-lite-v1:0", input_tokens=13890, output_tokens=346)


# ---------- 메시지 모양 ----------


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
    alert = Alert(status="firing", labels={"alertname": "A", **labels}, starts_at=datetime(2026, 12, 9, 1, 53, tzinfo=UTC))

    text = build_message([alert], ANALYSIS, None, None)

    assert text.splitlines()[0].endswith(f"[AI 분석] A · {target}*")


def test_success_message_follows_format():
    text = build_message([make_alert()], ANALYSIS, None, BEDROCK)

    # 결론(원인 후보) 먼저, 섹션은 인용(>)으로 묶고, 모델·토큰은 하단에 작게 (링크 없음)
    assert text == "\n".join(
        [
            "⚠️ *[AI 분석] NodeMemoryHigh · os-cmp2*",
            "발생 : 2026-12-09 10:53 KST / 심각도 : warning / 선별 : 기본 경로",
            "",
            "> *원인 후보* · 확신도 보통",
            "> 조회 범위에서는 조건을 넘지 않음",
            "",
            "> *근거*",
            "> • 메모리 사용률 28.5%로 안정",
            "",
            "> *확인 명령어*",
            "> • 컨테이너 상태",
            ">   `docker ps --filter name=neutron_openvswitch_agent`",
            "",
            "> *부족한 자료*",
            "> • 로그: 에이전트 조회 실패",
            "",
            "_global.amazon.nova-2-lite-v1:0 · 입력 13,890 / 출력 346 토큰_",
        ]
    )


@pytest.mark.parametrize(
    ("severity", "icon"), [("critical", "🚨"), ("warning", "⚠️"), ("info", "📢"), ("none", "⚪")]
)
def test_severity_icon(severity, icon):
    text = build_message([make_alert(severity=severity)], ANALYSIS, None, None)

    assert text.startswith(f"{icon} *[AI 분석]")


def test_empty_sections_are_left_out():
    analysis = ANALYSIS.model_copy(update={"evidence": [], "commands": [], "missing": []})

    text = build_message([make_alert()], analysis, None, None)

    assert "*근거*" not in text and "*확인 명령어*" not in text and "*부족한 자료*" not in text
    assert text.splitlines()[-1] == "> 조회 범위에서는 조건을 넘지 않음"


def test_trailing_period_in_description_is_removed():
    analysis = ANALYSIS.model_copy(update={"commands": [Command(description="메모리를 확인합니다.", command="free -m")]})

    text = build_message([make_alert()], analysis, None, None)

    assert "> • 메모리를 확인합니다\n>   `free -m`" in text


def test_failure_message_keeps_alert_summary():
    text = build_message([make_alert()], None, "ReadTimeoutError: timed out", BEDROCK)

    assert "*[AI 분석] NodeMemoryHigh · os-cmp2*" in text
    assert "> *AI 분석 실패* (ReadTimeoutError: timed out)\n> 알람 요약: 메모리 사용률 90% 초과" in text
    assert "원인 후보" not in text


def test_failure_before_bedrock_has_no_token_footer():
    text = build_message([make_alert()], None, "내부 오류: RuntimeError", None)

    assert "토큰" not in text


def test_several_alerts_show_count():
    text = build_message([make_alert("os-cmp1"), make_alert("os-cmp2"), make_alert("os-ctl1")], ANALYSIS, None, None)

    assert "*[AI 분석] NodeMemoryHigh · os-cmp1 외 2건*" in text


def test_k8s_alert_without_severity():
    alert = Alert(
        status="firing",
        labels={"alertname": "KubePodCrashLooping", "namespace": "dangubi", "pod": "collector-7d9f"},
        starts_at=datetime(2026, 12, 9, 1, 53, tzinfo=UTC),
    )

    text = build_message([alert], ANALYSIS, None, None)

    assert "· dangubi/collector-7d9f*" in text
    assert "심각도 : -" in text and text.startswith("⚪")


def test_special_characters_are_escaped():
    analysis = ANALYSIS.model_copy(
        update={
            "cause": "<!channel> 경고 & 테스트",
            "commands": [Command(description="출력", command="kubectl get pods | grep `x` > /dev/null")],
        }
    )

    text = build_message([make_alert()], analysis, None, None)

    # <!channel> 같은 전체 알림 멘션이 동작하지 않아야 한다
    assert "&lt;!channel&gt; 경고 &amp; 테스트" in text
    assert "`kubectl get pods | grep 'x' &gt; /dev/null`" in text


# ---------- 전송 ----------


@pytest.fixture
def client():
    with httpx.Client() as http_client:
        yield http_client


@respx.mock
def test_post_sends_token_channel_and_text(client):
    route = respx.post(POST_URL).respond(json={"ok": True, "ts": "1765245000.000100"})

    result = post_message(client, "xoxb-test-token", "C0TEST", "hello")

    assert (result.ok, result.ts, result.error) == (True, "1765245000.000100", None)
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer xoxb-test-token"
    body = httpx.Request("POST", POST_URL, content=request.content).read()
    assert b'"channel":"C0TEST"' in body.replace(b" ", b"")
    assert b'"unfurl_links":false' in body.replace(b" ", b"")


@respx.mock
@pytest.mark.parametrize("error", ["not_in_channel", "invalid_auth", "channel_not_found"])
def test_slack_error_is_reported(client, error):
    respx.post(POST_URL).respond(json={"ok": False, "error": error})

    result = post_message(client, "xoxb-test-token", "C0TEST", "hello")

    assert (result.ok, result.error) == (False, error)


@respx.mock
def test_rate_limit_is_reported(client):
    respx.post(POST_URL).respond(429, headers={"Retry-After": "30"})

    result = post_message(client, "xoxb-test-token", "C0TEST", "hello")

    assert result.ok is False
    assert "ratelimited" in result.error and "30" in result.error


@respx.mock
def test_network_error_does_not_leak_token(client):
    respx.post(POST_URL).mock(side_effect=httpx.ConnectError("connection refused"))

    result = post_message(client, "xoxb-test-token", "C0TEST", "hello")

    assert result.error.startswith("ConnectError")
    assert "xoxb" not in result.error


# ---------- 반복 표시 ----------


def test_repeat_footer_is_appended_in_kst():
    text = with_repeat_footer("처음 글", 3, datetime(2026, 12, 9, 5, 30, tzinfo=UTC))
    assert text == "처음 글\n_🔁 반복 3회 · 마지막 14:30 KST_"


@respx.mock
def test_update_sends_channel_ts_and_text(client):
    route = respx.post(UPDATE_URL).respond(json={"ok": True, "ts": "111.222"})

    result = update_message(client, "xoxb-test-token", "C0TEST", "111.222", "고친 글")

    assert result.ok
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer xoxb-test-token"
    assert json.loads(request.content) == {"channel": "C0TEST", "ts": "111.222", "text": "고친 글"}


@respx.mock
def test_update_error_is_reported(client):
    respx.post(UPDATE_URL).respond(json={"ok": False, "error": "message_not_found"})
    assert update_message(client, "xoxb-test-token", "C0TEST", "111.222", "글").error == "message_not_found"


# ---------- 2단계: 하단의 분석 방식 표시 ----------

HOLMES = HolmesResult(text="{}", tool_calls=8, input_tokens=69986, output_tokens=2130)


def test_basic_mode_footer_is_unchanged():
    # holmes·fallback_reason이 없으면(basic 모드) 하단은 모델·토큰만 나온다 (Holmes 표시 없음)
    assert build_message([make_alert()], ANALYSIS, None, BEDROCK, holmes=None, fallback_reason=None) == build_message(
        [make_alert()], ANALYSIS, None, BEDROCK
    )


def test_holmes_footer_shows_tool_calls_and_tokens():
    text = build_message([make_alert()], ANALYSIS, None, None, holmes=HOLMES)

    assert text.endswith("_Holmes 조사 · 도구 8회 · 입력 69,986 / 출력 2,130 토큰_")


def test_holmes_footer_without_tokens():
    text = build_message([make_alert()], ANALYSIS, None, None, holmes=HolmesResult(text="{}", tool_calls=0))

    assert text.endswith("_Holmes 조사 · 도구 0회_")


def test_fallback_footer_shows_reason_and_basic_model():
    failed = HolmesResult(text=None, error="시간 초과 (180초)")

    text = build_message([make_alert()], ANALYSIS, None, BEDROCK, holmes=failed, fallback_reason="시간 초과 (180초)")

    assert text.endswith(
        "_Holmes 실패(시간 초과 (180초)) → 기본 분석 · global.amazon.nova-2-lite-v1:0 · 입력 13,890 / 출력 346 토큰_"
    )


def test_fallback_footer_shortens_and_escapes_reason():
    reason = "HTTP 500: <litellm> " + "x" * 100

    text = build_message([make_alert()], None, "내부 오류: RuntimeError", None, fallback_reason=reason)

    footer = text.splitlines()[-1]
    assert footer.startswith("_Holmes 실패(HTTP 500: &lt;litellm&gt; xxx")
    assert "…) → 기본 분석_" in footer
    assert "x" * 60 not in footer
