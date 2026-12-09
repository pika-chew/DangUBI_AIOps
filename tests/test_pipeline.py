import logging
from datetime import UTC, datetime, timedelta

import respx

from app import pipeline
from app.models import Alert, WebhookPayload

PROM_RANGE = "http://prometheus:9090/api/v1/query_range"
LOKI_RANGE = "http://loki:3100/loki/api/v1/query_range"
SECRET_LOG_LINE = "password=hunter2 login failed"


def make_alert(instance):
    return Alert(
        status="firing",
        labels={"alertname": "NodeMemoryHigh", "instance": instance, "ai_analyze": "true"},
        starts_at=datetime.now(UTC) - timedelta(minutes=2),
        generator_url="http://prometheus:9090/graph?g0.expr=up",
    )


def make_payload(alerts):
    return WebhookPayload(group_key="g1", status="firing", alerts=alerts)


def summaries(caplog, message):
    return [record.fields for record in caplog.records if record.getMessage() == message]


@respx.mock
def test_context_summary_is_logged_without_raw_logs(required_env, caplog):
    respx.get(PROM_RANGE).respond(json={"status": "success", "data": {"result": []}})
    respx.get(LOKI_RANGE).respond(
        json={"status": "success", "data": {"result": [{"stream": {}, "values": [["1000000000", SECRET_LOG_LINE]]}]}}
    )
    alerts = [make_alert(f"node-{i}") for i in range(4)]
    caplog.set_level(logging.INFO)

    pipeline.analyze_group(make_payload(alerts), alerts)

    collected = summaries(caplog, "context collected")
    assert len(collected) == 3
    assert collected[0]["log_lines"] == 1
    assert collected[0]["runbook"] == "_default.md"
    assert summaries(caplog, "context omitted") == [{"group_key": "g1", "omitted": 1}]
    # 마스킹 전 로그 원문은 에이전트 로그에 남지 않는다
    assert SECRET_LOG_LINE not in caplog.text
    assert all(SECRET_LOG_LINE not in str(record.__dict__) for record in caplog.records)


def test_unexpected_error_is_logged_not_raised(required_env, caplog, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(pipeline, "collect_context", boom)

    pipeline.analyze_group(make_payload([make_alert("node-1")]), [make_alert("node-1")])

    assert any(record.getMessage() == "context collection failed" for record in caplog.records)
