from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx
import pytest
import respx

from app.chart import chart_window, fetch_chart, value_expr
from app.models import Alert

PROM = "http://prometheus.test:9090"
PROM_RANGE = f"{PROM}/api/v1/query_range"
STARTS = datetime(2026, 12, 17, 10, 22, 10, tzinfo=UTC)
WAL_EXPR = (
    'label_replace(100 * cnpg_collector_pg_wal{job="cnpg", value="size"}'
    ' / ignoring (value) cnpg_collector_pg_wal{job="cnpg", value="volume_size"} > 50, "pod", "$1", "instance", "(.*)")'
)


def make_alert(expr=WAL_EXPR, name="PostgresWalVolumeHigh", **annotations):
    return Alert(
        status="firing",
        labels={"alertname": name, "namespace": "dangubi-data", "instance": "dangubi-postgresql-1", "pod": "dangubi-postgresql-1"},
        annotations=annotations,
        startsAt=STARTS,
        generatorURL=f"http://prometheus:9090/graph?g0.expr={quote(expr, safe='')}&g0.tab=1",
    )


@pytest.mark.parametrize(
    ("expr", "value"),
    [
        ("kube_job_failed{condition=\"true\"} == 1", 'kube_job_failed{condition="true"}'),
        ("rate(x_total[5m]) > 0.9", "rate(x_total[5m])"),
        ("(a == 0) and on (n) (b == 1)", "(a) and on (n) (b)"),
        ("metric > 1e9", "metric"),
        ('up{job="node-1"} < 5', 'up{job="node-1"}'),
    ],
)
def test_value_expr_drops_threshold(expr, value):
    assert value_expr(expr) == value


def test_window_starts_30_minutes_before_alert_and_is_capped():
    # 막 뜬 알람: 30분 전 ~ 지금 (상승 구간과 이후가 같이 담긴다)
    now = STARTS + timedelta(minutes=27)
    assert chart_window(make_alert(), now) == (STARTS - timedelta(minutes=30), now)
    # 오래된 알람: 3시간으로 자른다
    start, end = chart_window(make_alert(), STARTS + timedelta(days=2))
    assert (start, end - start) == (STARTS - timedelta(minutes=30), timedelta(hours=3))


def series(labels, values):
    return {"metric": labels, "values": [[(STARTS + timedelta(minutes=5 * i)).timestamp(), str(v)] for i, v in enumerate(values)]}


@respx.mock
def test_fetch_keeps_alert_series_with_default_label():
    route = respx.get(PROM_RANGE).respond(
        json={
            "status": "success",
            "data": {
                "result": [
                    series({"instance": "dangubi-postgresql-3", "pod": "dangubi-postgresql-3"}, [20, 21]),
                    series({"instance": "dangubi-postgresql-1", "pod": "dangubi-postgresql-1"}, [26, 58.4, "NaN", 31]),
                ]
            },
        }
    )
    now = STARTS + timedelta(minutes=27)

    with httpx.Client() as client:
        chart = fetch_chart(client, PROM, make_alert(), now)

    params = route.calls.last.request.url.params
    assert "> 50" not in params["query"]
    assert float(params["start"]) == (STARTS - timedelta(minutes=30)).timestamp()
    # 57분 구간을 11칸으로 (올림) → 점 12개
    assert int(params["step"]) == 311
    assert (chart.title, chart.unit) == ("pg_wal 볼륨 사용률", "%")
    assert [s.name for s in chart.series] == ["dangubi-postgresql-1"]
    assert [v for _, v in chart.series[0].points] == [26.0, 58.4, 31.0]  # NaN은 뺀다


@respx.mock
def test_annotation_label_overrides_default_and_bytes_become_gb():
    respx.get(PROM_RANGE).respond(
        json={"status": "success", "data": {"result": [series({"pod": "dangubi-postgresql-1"}, [3.2e9, 1e9])]}}
    )

    with httpx.Client() as client:
        chart = fetch_chart(client, PROM, make_alert(value_label="적용 대기", value_unit="B"), STARTS)

    assert (chart.title, chart.unit) == ("적용 대기", "GB")
    assert [v for _, v in chart.series[0].points] == [3.2, 1.0]


@respx.mock
def test_unknown_alert_uses_generic_label():
    respx.get(PROM_RANGE).respond(json={"status": "success", "data": {"result": [series({}, [1, 2])]}})

    with httpx.Client() as client:
        chart = fetch_chart(client, PROM, make_alert(expr="up == 0", name="SomethingNew"), STARTS)

    assert (chart.title, chart.unit) == ("알람 값", "")


@respx.mock
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"status": "error", "error": "parse error"}),
        httpx.Response(200, json={"status": "success", "data": {"result": []}}),
    ],
    ids=["query-error", "no-series"],
)
def test_no_chart_when_query_fails_or_empty(response):
    respx.get(PROM_RANGE).mock(return_value=response)

    with httpx.Client() as client:
        assert fetch_chart(client, PROM, make_alert(), STARTS) is None


@respx.mock
def test_no_chart_on_network_error():
    respx.get(PROM_RANGE).mock(side_effect=httpx.ConnectError("down"))

    with httpx.Client() as client:
        assert fetch_chart(client, PROM, make_alert(), STARTS) is None


def test_no_chart_without_expr():
    alert = make_alert().model_copy(update={"generator_url": ""})
    with httpx.Client() as client:
        assert fetch_chart(client, PROM, alert, STARTS) is None
