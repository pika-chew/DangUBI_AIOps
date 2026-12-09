from datetime import UTC, datetime, timedelta

from app.context import AlertContext, GroupContext
from app.context.loki import LogContext, LogLine
from app.context.prometheus import MetricContext, SeriesSummary
from app.context.runbook import Runbook
from app.models import Alert
from app.prompt import build_user_message

STARTS_AT = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)  # KST 12:00


def make_ctx(
    instance="os-cmp1",
    alertname="NodeMemoryHigh",
    metrics=None,
    logs=None,
    runbook=None,
    log_count=3,
):
    alert = Alert(
        status="firing",
        labels={"alertname": alertname, "instance": instance, "severity": "warning", "ai_analyze": "true"},
        annotations={"summary": "메모리 사용률 90% 초과"},
        starts_at=STARTS_AT,
    )
    if metrics is None:
        metrics = MetricContext(
            expr="node_memory_used_percent > 90",
            series=[
                SeriesSummary({"instance": instance}, True, 72.0, 94.1234, 93.0, [72.0, 80.5, 94.1234, 93.0]),
                SeriesSummary({"instance": "os-ctl1"}, False, 91.0, 92.0, 91.5, [91.0, 92.0]),
            ],
            total_series=4,
        )
    if logs is None:
        logs = LogContext(
            selector=f'{{node="{instance}"}}',
            lines=[
                LogLine(STARTS_AT + timedelta(seconds=i), {"unit": "nova-compute.service"}, f"log line {i}")
                for i in range(log_count)
            ],
        )
    if runbook is None:
        runbook = Runbook(source="_default.md", content="# 기본 런북\n순서대로 확인")
    return AlertContext(
        alert=alert,
        start=STARTS_AT - timedelta(minutes=10),
        end=STARTS_AT + timedelta(minutes=2),
        metrics=metrics,
        logs=logs,
        runbook=runbook,
    )


def test_alert_section_has_basic_facts():
    text = build_user_message(GroupContext(alerts=[make_ctx()], omitted=0))

    assert "# 알람 1: NodeMemoryHigh" in text
    assert "- 발생: 2026-12-09 12:00:00 KST" in text
    assert "- 라벨: instance=os-cmp1, severity=warning" in text
    assert "ai_analyze" not in text  # 에이전트 내부용 라벨은 숨긴다
    assert "- summary: 메모리 사용률 90% 초과" in text
    assert "- 자료 조회 범위: 2026-12-09 11:50:00 KST ~ 2026-12-09 12:02:00 KST" in text


def test_metrics_are_rendered_with_target_marks():
    text = build_user_message(GroupContext(alerts=[make_ctx()], omitted=0))

    assert "PromQL: node_memory_used_percent > 90" in text
    assert '- [알람 대상] {instance="os-cmp1"} 최소 72 / 최대 94.1234 / 마지막 93' in text
    assert "흐름(오래된 → 최근): 72, 80.5, 94.1234, 93" in text
    assert '[다른 대상] {instance="os-ctl1"}' in text
    assert "시계열 2개 생략" in text


def test_logs_are_rendered_in_kst_with_stream():
    text = build_user_message(GroupContext(alerts=[make_ctx()], omitted=0))

    assert '셀렉터: {node="os-cmp1"}' in text
    assert "12:00:00 [unit=nova-compute.service] log line 0" in text
    assert "12:00:02 [unit=nova-compute.service] log line 2" in text


def test_multiline_log_is_kept_on_one_line():
    logs = LogContext(selector="{x}", lines=[LogLine(STARTS_AT, {}, "Traceback\n  File x\nError")])

    text = build_user_message(GroupContext(alerts=[make_ctx(logs=logs)], omitted=0))

    assert "12:00:00 Traceback ⏎   File x ⏎ Error" in text


def test_collection_failures_are_explained():
    ctx = make_ctx(
        metrics=MetricContext(expr="up == 0", error="ConnectError: refused"),
        logs=LogContext(selector=None, skipped_reason="알람 라벨로 로그 대상을 좁힐 수 없음"),
        runbook=Runbook(source=None, content=None, error="런북 파일 없음"),
    )

    text = build_user_message(GroupContext(alerts=[ctx], omitted=0))

    # 누구의 문제인지 분명히 적는다 (모델이 에이전트 조회 실패를 대상 장애로 착각한 적이 있다)
    assert "PromQL: up == 0\n에이전트가 가져오지 못함 (분석 에이전트의 조회 문제이며 알람 대상의 상태와 무관): ConnectError" in text
    assert "에이전트가 조회하지 않음: 알람 라벨로 로그 대상을 좁힐 수 없음" in text
    assert "# 런북 없음\nNodeMemoryHigh: 런북 파일 없음" in text


def test_empty_results_are_explained():
    ctx = make_ctx(metrics=MetricContext(expr="up == 0"), logs=LogContext(selector='{node="a"}'))

    text = build_user_message(GroupContext(alerts=[ctx], omitted=0))

    assert "결과 없음" in text
    assert "조회 범위에 로그 없음" in text


def test_same_runbook_is_included_once():
    group = GroupContext(alerts=[make_ctx("os-cmp1"), make_ctx("os-cmp2")], omitted=2)

    text = build_user_message(group)

    assert text.count("# 기본 런북") == 1
    assert "# 런북: _default.md (해당 알람: NodeMemoryHigh)" in text
    assert "알람이 4건 있으며, 앞의 2건만" in text
    assert "# 알람 2: NodeMemoryHigh" in text


def test_oldest_logs_are_dropped_when_too_long():
    group = GroupContext(alerts=[make_ctx(log_count=200)], omitted=0)
    full = build_user_message(group, max_chars=1_000_000)

    text = build_user_message(group, max_chars=3_000)

    assert len(text) <= 3_000
    assert len(full) > 3_000
    assert "오래된 로그" in text and "줄 생략" in text
    # 가장 최근 로그는 남고 가장 오래된 로그는 빠진다
    assert "log line 199" in text
    assert "log line 0\n" not in text
    # 메트릭과 런북은 그대로 남는다
    assert "[알람 대상]" in text and "# 기본 런북" in text


def test_logs_are_cut_from_alert_with_most_lines_first():
    group = GroupContext(alerts=[make_ctx("a", log_count=5), make_ctx("b", log_count=300)], omitted=0)

    text = build_user_message(group, max_chars=4_000)

    # 줄이 적은 알람 a의 로그는 모두 남는다
    assert text.count("log line 4") >= 1
    first_alert = text.split("# 알람 2")[0]
    assert "줄 생략" not in first_alert


def test_hard_cut_when_logs_alone_are_not_enough():
    huge_runbook = Runbook(source="Big.md", content="가" * 10_000)

    text = build_user_message(GroupContext(alerts=[make_ctx(runbook=huge_runbook)], omitted=0), max_chars=2_000)

    assert len(text) <= 2_000
    assert text.endswith("(이하 생략)")
