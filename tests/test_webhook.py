import pytest
from fastapi.testclient import TestClient

from app import pipeline
from app.main import app


def make_alert(status="firing", alertname="HighCPU", ai_analyze=True, **labels):
    alert_labels = {"alertname": alertname, "severity": "warning", **labels}
    if ai_analyze:
        alert_labels["ai_analyze"] = "true"
    return {
        "status": status,
        "labels": alert_labels,
        "annotations": {"summary": "CPU 사용률 높음"},
        "startsAt": "2026-12-07T01:23:45Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "http://prometheus:9090/graph?g0.expr=up+%3D%3D+0&g0.tab=1",
        "fingerprint": "abc123",
    }


def make_payload(alerts, status="firing"):
    return {
        "version": "4",
        "groupKey": '{}:{alertname="HighCPU"}',
        "status": status,
        "receiver": "ai-analyzer",
        "groupLabels": {"alertname": "HighCPU"},
        "commonLabels": {},
        "commonAnnotations": {},
        "externalURL": "http://alertmanager:9093",
        "alerts": alerts,
        "truncatedAlerts": 0,
    }


@pytest.fixture
def analyze_calls(monkeypatch):
    """실제 분석 대신 호출 기록만 남긴다."""
    calls = []
    monkeypatch.setattr(pipeline, "analyze_group", lambda payload, alerts: calls.append((payload, alerts)))
    return calls


@pytest.fixture
def client(required_env):
    # with 블록 안에서 앱 시작(lifespan)이 실행된다
    with TestClient(app) as test_client:
        yield test_client


def test_healthz(client):
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_firing_alert_is_sent_to_analysis(client, analyze_calls):
    response = client.post("/webhook", json=make_payload([make_alert(instance="node-1")]))

    assert response.status_code == 200
    assert response.json() == {"status": "accepted", "alerts": 1}
    assert len(analyze_calls) == 1
    payload, alerts = analyze_calls[0]
    assert payload.group_key == '{}:{alertname="HighCPU"}'
    assert [alert.labels["instance"] for alert in alerts] == ["node-1"]


def test_resolved_only_is_not_analyzed(client, analyze_calls):
    response = client.post("/webhook", json=make_payload([make_alert(status="resolved")], status="resolved"))

    assert response.status_code == 200
    assert response.json() == {"status": "skipped", "alerts": 0}
    assert analyze_calls == []


def test_only_firing_alerts_in_mixed_group_are_analyzed(client, analyze_calls):
    alerts = [
        make_alert(status="firing", instance="node-1"),
        make_alert(status="resolved", instance="node-2"),
        make_alert(status="firing", instance="node-3"),
    ]

    response = client.post("/webhook", json=make_payload(alerts))

    assert response.json() == {"status": "accepted", "alerts": 2}
    _, analyzed = analyze_calls[0]
    assert [alert.labels["instance"] for alert in analyzed] == ["node-1", "node-3"]


def test_alert_without_ai_analyze_label_is_ignored(client, analyze_calls):
    response = client.post("/webhook", json=make_payload([make_alert(ai_analyze=False)]))

    assert response.json() == {"status": "skipped", "alerts": 0}
    assert analyze_calls == []


def test_malformed_payload_is_rejected(client, analyze_calls):
    response = client.post("/webhook", json={"status": "firing"})

    assert response.status_code == 422
    assert analyze_calls == []


def test_alert_fields_are_parsed(client, analyze_calls):
    client.post("/webhook", json=make_payload([make_alert()]))

    _, alerts = analyze_calls[0]
    alert = alerts[0]
    assert alert.name == "HighCPU"
    assert alert.starts_at.isoformat() == "2026-12-07T01:23:45+00:00"
    assert alert.generator_url.startswith("http://prometheus:9090/graph")
