from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from app.context.prometheus import MAX_SERIES, MAX_TREND_POINTS, extract_expr, fetch_metrics

PROM = "http://prometheus.test:9090"
QUERY_RANGE = f"{PROM}/api/v1/query_range"
GENERATOR_URL = "http://prometheus:9090/graph?g0.expr=node_load1+%3E+4&g0.tab=1"
END = datetime(2026, 12, 7, 1, 30, tzinfo=UTC)
START = END - timedelta(minutes=20)
ALERT_LABELS = {"alertname": "NodeLoadHigh", "instance": "node-1", "severity": "warning", "ai_analyze": "true"}


def matrix(*series):
    return {"status": "success", "data": {"resultType": "matrix", "result": list(series)}}


def series(instance, values):
    return {
        "metric": {"instance": instance},
        "values": [[1765000000 + i * 60, str(v)] for i, v in enumerate(values)],
    }


@pytest.fixture
def client():
    with httpx.Client() as http_client:
        yield http_client


def test_extract_expr_decodes_url():
    assert extract_expr(GENERATOR_URL) == "node_load1 > 4"


def test_extract_expr_returns_none_without_expr():
    assert extract_expr("http://prometheus:9090/graph") is None
    assert extract_expr("") is None


@respx.mock
def test_series_are_summarized(client):
    route = respx.get(QUERY_RANGE).respond(json=matrix(series("node-1", [5, 7.123456, 6])))

    result = fetch_metrics(client, PROM, GENERATOR_URL, ALERT_LABELS, START, END)

    assert result.error is None
    assert result.expr == "node_load1 > 4"
    assert result.total_series == 1
    summary = result.series[0]
    assert summary.labels == {"instance": "node-1"}
    assert summary.is_alert_target is True
    assert (summary.min, summary.max, summary.last) == (5, 7.1235, 6)
    assert summary.trend == [5, 7.1235, 6]

    # 조회 조건이 맞게 들어갔는지
    params = route.calls.last.request.url.params
    assert params["query"] == "node_load1 > 4"
    assert params["step"] == "60"
    assert float(params["start"]) == START.timestamp()
    assert float(params["end"]) == END.timestamp()


@respx.mock
def test_series_count_and_points_are_limited(client):
    many = [series(f"node-{i}", range(50)) for i in range(MAX_SERIES + 2)]
    respx.get(QUERY_RANGE).respond(json=matrix(*many))

    result = fetch_metrics(client, PROM, GENERATOR_URL, ALERT_LABELS, START, END)

    assert len(result.series) == MAX_SERIES
    assert result.total_series == MAX_SERIES + 2
    trend = result.series[0].trend
    assert len(trend) == MAX_TREND_POINTS
    # 처음과 마지막 값은 꼭 남긴다
    assert (trend[0], trend[-1]) == (0, 49)


@respx.mock
def test_default_window_keeps_every_point(client):
    # 기본 범위 ±10분 · 1분 간격 = 21개 점은 줄이지 않는다
    respx.get(QUERY_RANGE).respond(json=matrix(series("node-1", range(21))))

    result = fetch_metrics(client, PROM, GENERATOR_URL, ALERT_LABELS, START, END)

    assert result.series[0].trend == list(range(21))


@respx.mock
def test_alert_target_series_comes_first_even_if_last(client):
    # 조건을 넘은 다른 노드가 7개 먼저 오고, 알람 대상(node-1)이 맨 뒤에 온다
    others = [series(f"other-{i}", [1]) for i in range(MAX_SERIES + 2)]
    respx.get(QUERY_RANGE).respond(json=matrix(*others, series("node-1", [9])))

    result = fetch_metrics(client, PROM, GENERATOR_URL, ALERT_LABELS, START, END)

    assert len(result.series) == MAX_SERIES
    assert result.series[0].labels == {"instance": "node-1"}
    assert result.series[0].is_alert_target is True
    # 나머지는 원래 순서 그대로, 대상 아님으로 표시
    assert [s.labels["instance"] for s in result.series[1:]] == ["other-0", "other-1", "other-2", "other-3"]
    assert all(not s.is_alert_target for s in result.series[1:])


@respx.mock
def test_aggregated_series_without_alert_labels_is_not_target(client):
    # sum(...)처럼 라벨이 모두 사라진 식은 알람과 겹치는 라벨이 없어 대상으로 표시하지 않는다
    respx.get(QUERY_RANGE).respond(json=matrix({"metric": {}, "values": [[1765000000, "3"]]}))

    result = fetch_metrics(client, PROM, GENERATOR_URL, ALERT_LABELS, START, END)

    assert result.series[0].is_alert_target is False


@respx.mock
def test_empty_result_is_not_an_error(client):
    respx.get(QUERY_RANGE).respond(json=matrix())

    result = fetch_metrics(client, PROM, GENERATOR_URL, ALERT_LABELS, START, END)

    assert result.error is None
    assert result.series == []


def test_missing_expr_skips_query(client):
    with respx.mock(assert_all_called=False) as router:
        route = router.get(QUERY_RANGE)
        result = fetch_metrics(client, PROM, "", ALERT_LABELS, START, END)

    assert not route.called
    assert "g0.expr" in result.error


@respx.mock
def test_query_error_is_reported(client):
    respx.get(QUERY_RANGE).respond(400, json={"status": "error", "errorType": "bad_data", "error": "parse error"})

    result = fetch_metrics(client, PROM, GENERATOR_URL, ALERT_LABELS, START, END)

    assert result.series == []
    assert "HTTP 400" in result.error
    assert "parse error" in result.error


@respx.mock
def test_connection_failure_is_reported(client):
    respx.get(QUERY_RANGE).mock(side_effect=httpx.ConnectError("connection refused"))

    result = fetch_metrics(client, PROM, GENERATOR_URL, ALERT_LABELS, START, END)

    assert result.error.startswith("ConnectError")


@respx.mock
def test_non_json_response_is_reported(client):
    respx.get(QUERY_RANGE).respond(502, text="Bad Gateway")

    result = fetch_metrics(client, PROM, GENERATOR_URL, ALERT_LABELS, START, END)

    assert result.error is not None
