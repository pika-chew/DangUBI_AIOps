from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from app.config import get_settings
from app.context import collect_context, context_window
from app.models import Alert

NOW = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)
PROM_RANGE = "http://prometheus:9090/api/v1/query_range"
LOKI_RANGE = "http://loki:3100/loki/api/v1/query_range"


def make_alert(instance, alertname="NodeMemoryHigh", minutes_ago=2):
    return Alert(
        status="firing",
        labels={"alertname": alertname, "instance": instance, "env": "private", "ai_analyze": "true"},
        starts_at=NOW - timedelta(minutes=minutes_ago),
        generator_url="http://prometheus:9090/graph?g0.expr=node_memory_used+%3E+90",
    )


PROM_OK = {
    "status": "success",
    "data": {"resultType": "matrix", "result": [{"metric": {"instance": "os-cmp1"}, "values": [[1, "95"]]}]},
}
LOKI_OK = {
    "status": "success",
    "data": {"resultType": "streams", "result": [{"stream": {"node": "os-cmp1"}, "values": [["1000000000", "oom"]]}]},
}


@pytest.fixture
def settings(required_env, tmp_path):
    runbooks_dir = tmp_path / "runbooks"
    runbooks_dir.mkdir()
    (runbooks_dir / "_default.md").write_text("기본 런북", encoding="utf-8")
    (runbooks_dir / "NodeMemoryHigh.md").write_text("메모리 런북", encoding="utf-8")
    return get_settings().model_copy(update={"runbooks_dir": runbooks_dir})


# ---------- 시간 범위 ----------


def test_window_is_before_and_after_alert_start():
    starts_at = NOW - timedelta(hours=1)

    assert context_window(starts_at, 10, NOW) == (starts_at - timedelta(minutes=10), starts_at + timedelta(minutes=10))


def test_window_does_not_go_into_future():
    starts_at = NOW - timedelta(minutes=2)

    assert context_window(starts_at, 10, NOW) == (starts_at - timedelta(minutes=10), NOW)


def test_window_is_not_empty_when_clock_is_skewed():
    # 알람 시작이 "지금"보다 15분 늦게 찍힌 경우
    starts_at = NOW + timedelta(minutes=15)

    start, end = context_window(starts_at, 10, NOW)

    assert start < end


# ---------- 수집 ----------


@respx.mock
def test_collects_metrics_logs_and_runbook(settings):
    respx.get(PROM_RANGE).respond(json=PROM_OK)
    respx.get(LOKI_RANGE).respond(json=LOKI_OK)

    group = collect_context([make_alert("os-cmp1")], settings, now=NOW)

    assert group.omitted == 0
    ctx = group.alerts[0]
    assert ctx.end == NOW
    assert ctx.metrics.series[0].is_alert_target is True
    assert ctx.logs.selector == '{node="os-cmp1", env="private"}'
    assert [log.line for log in ctx.logs.lines] == ["oom"]
    assert ctx.runbook.source == "NodeMemoryHigh.md"
    assert ctx.runbook.content == "메모리 런북"


@respx.mock
def test_only_first_n_alerts_are_collected(settings):
    prom = respx.get(PROM_RANGE).respond(json=PROM_OK)
    respx.get(LOKI_RANGE).respond(json=LOKI_OK)
    alerts = [make_alert(f"node-{i}") for i in range(5)]

    group = collect_context(alerts, settings, now=NOW)

    assert [ctx.alert.labels["instance"] for ctx in group.alerts] == ["node-0", "node-1", "node-2"]
    assert group.omitted == 2
    assert prom.call_count == 3
    # 같은 알람 이름은 런북을 한 번만 읽어 같은 결과를 함께 쓴다
    assert group.alerts[0].runbook is group.alerts[2].runbook


@respx.mock
def test_prometheus_down_does_not_stop_logs(settings):
    respx.get(PROM_RANGE).mock(side_effect=httpx.ConnectError("connection refused"))
    respx.get(LOKI_RANGE).respond(json=LOKI_OK)

    ctx = collect_context([make_alert("os-cmp1")], settings, now=NOW).alerts[0]

    assert ctx.metrics.error.startswith("ConnectError")
    assert [log.line for log in ctx.logs.lines] == ["oom"]
    assert ctx.runbook.content


@respx.mock
def test_missing_label_mapping_does_not_stop_metrics(settings, tmp_path):
    respx.get(PROM_RANGE).respond(json=PROM_OK)
    loki = respx.get(LOKI_RANGE)
    broken = settings.model_copy(update={"config_dir": tmp_path / "no-such-dir"})

    ctx = collect_context([make_alert("os-cmp1")], broken, now=NOW).alerts[0]

    assert not loki.called
    assert ctx.logs.error is not None
    assert ctx.metrics.series
