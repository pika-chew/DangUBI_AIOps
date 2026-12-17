"""평가용 시각 고정 프록시: 분석 시각 이후 자료가 Holmes에 가지 않는지 확인한다.

원본 Prometheus·Loki 대신 받은 요청을 그대로 돌려주는 가짜 서버를 띄운다 (외부 접속 없음).
"""

import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from evals.clamp_proxy import ClampProxy, clamp_params, parse_duration, parse_time

CUTOFF = datetime(2026, 12, 12, 4, 53, 7, tzinfo=UTC)
CUTOFF_S = f"{CUTOFF.timestamp():.3f}"
CUTOFF_NS = str(int(CUTOFF.timestamp()) * 1_000_000_000)
LATER = datetime(2026, 12, 14, 0, 0, tzinfo=UTC)
EARLIER = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)


# ---------- 시각 읽기 ----------


@pytest.mark.parametrize(
    "value",
    [
        f"{CUTOFF.timestamp()}",  # Prometheus 초(소수)
        str(int(CUTOFF.timestamp())),  # 초 정수
        str(int(CUTOFF.timestamp()) * 1000),  # 밀리초
        str(int(CUTOFF.timestamp()) * 1_000_000_000),  # Loki 나노초
        "2026-12-12T04:53:07Z",
        "2026-12-12T13:53:07+09:00",
    ],
)
def test_parse_time_reads_all_formats(value):
    assert parse_time(value) == CUTOFF


@pytest.mark.parametrize(("value", "seconds"), [("1h", 3600), ("30m", 1800), ("1h30m", 5400), ("90", 90), ("500ms", 0.5)])
def test_parse_duration(value, seconds):
    assert parse_duration(value).total_seconds() == seconds


def test_parse_duration_rejects_garbage():
    with pytest.raises(ValueError):
        parse_duration("1hour")


# ---------- 인자 고치기 ----------


def test_prometheus_instant_query_without_time_gets_cutoff():
    params, clamps, empty = clamp_params("/api/v1/query", [("query", "up")], CUTOFF, loki=False)
    assert dict(params) == {"query": "up", "time": CUTOFF_S}
    assert not empty
    assert clamps[0].param == "time" and clamps[0].before == ""


def test_prometheus_instant_query_in_past_is_untouched():
    past = f"{EARLIER.timestamp()}"
    params, clamps, _ = clamp_params("/api/v1/query", [("query", "up"), ("time", past)], CUTOFF, loki=False)
    assert dict(params)["time"] == past
    assert clamps == []


def test_prometheus_range_end_after_cutoff_is_cut():
    params, clamps, empty = clamp_params(
        "/api/v1/query_range",
        [("query", "up"), ("start", EARLIER.isoformat()), ("end", LATER.isoformat()), ("step", "60")],
        CUTOFF,
        loki=False,
    )
    assert dict(params)["end"] == CUTOFF_S
    assert dict(params)["start"] == EARLIER.isoformat()  # 시작은 그대로
    assert not empty
    assert [c.param for c in clamps] == ["end"]


def test_range_that_starts_after_cutoff_returns_empty():
    _, clamps, empty = clamp_params(
        "/api/v1/query_range", [("query", "up"), ("start", LATER.isoformat()), ("end", LATER.isoformat())], CUTOFF, loki=False
    )
    assert empty
    assert clamps[-1].after == "빈 결과"


def test_unreadable_end_is_replaced():
    params, clamps, _ = clamp_params("/api/v1/query_range", [("start", EARLIER.isoformat()), ("end", "now")], CUTOFF, loki=False)
    assert dict(params)["end"] == CUTOFF_S
    assert clamps[0].before == "now"


def test_prometheus_label_values_get_end():
    params, _, _ = clamp_params("/api/v1/label/job/values", [], CUTOFF, loki=False)
    assert dict(params) == {"end": CUTOFF_S}


def test_unknown_path_passes_through():
    params, clamps, empty = clamp_params("/api/v1/metadata", [("metric", "up")], CUTOFF, loki=False)
    assert params == [("metric", "up")]
    assert clamps == [] and not empty


def test_loki_range_end_is_written_in_nanoseconds():
    params, _, _ = clamp_params("/loki/api/v1/query_range", [("query", '{app="x"}'), ("end", str(int(LATER.timestamp()) * 10**9))], CUTOFF, loki=True)
    assert dict(params)["end"] == CUTOFF_NS


def test_loki_since_becomes_absolute_start_before_cutoff():
    params, clamps, empty = clamp_params("/loki/api/v1/query_range", [("query", '{app="x"}'), ("since", "1h")], CUTOFF, loki=True)
    values = dict(params)
    assert "since" not in values
    assert values["end"] == CUTOFF_NS
    assert parse_time(values["start"]) == datetime(2026, 12, 12, 3, 53, 7, tzinfo=UTC)
    assert not empty
    assert {c.param for c in clamps} == {"end", "since"}


# ---------- 프록시 전체 (가짜 원본 서버) ----------


class _Echo(BaseHTTPRequestHandler):
    """받은 경로·인자를 JSON으로 돌려준다. /api/v1/rules는 상태가 들어 있는 규칙 목록을 돌려준다."""

    def do_GET(self):  # noqa: N802
        self._echo(dict(parse_qsl(urlsplit(self.path).query)))

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        self._echo({**dict(parse_qsl(urlsplit(self.path).query)), **dict(parse_qsl(body))})

    def _echo(self, params):
        path = urlsplit(self.path).path
        if path == "/api/v1/rules":
            payload = {"status": "success", "data": {"groups": [{"name": "g", "lastEvaluation": "x", "rules": [
                {"name": "NodeDiskCritical", "query": "expr", "state": "firing", "health": "ok", "alerts": [{"activeAt": "x"}]}
            ]}]}}  # fmt: skip
        else:
            payload = {"path": path, "params": params}
        content = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args):
        pass


@pytest.fixture
def proxy():
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{upstream.server_address[1]}"
    with ClampProxy(base, base, prometheus_port=0, loki_port=0) as running:
        running.begin(CUTOFF)
        prom, loki = running.ports
        yield running, f"http://127.0.0.1:{prom}", f"http://127.0.0.1:{loki}"
    upstream.shutdown()
    upstream.server_close()


def test_proxy_clamps_get_and_records(proxy):
    running, prom, _ = proxy
    body = httpx.get(f"{prom}/api/v1/query", params={"query": "up"}).json()
    assert body["params"] == {"query": "up", "time": CUTOFF_S}
    assert [c.param for c in running.take()] == ["time"]
    assert running.take() == []  # 가져가면 비운다


def test_proxy_clamps_form_post(proxy):
    _, prom, _ = proxy
    body = httpx.post(f"{prom}/api/v1/query_range", data={"query": "up", "start": EARLIER.isoformat(), "end": LATER.isoformat()}).json()
    assert body["params"]["end"] == CUTOFF_S
    assert body["params"]["start"] == EARLIER.isoformat()


def test_proxy_returns_empty_matrix_without_calling_upstream(proxy):
    _, prom, _ = proxy
    body = httpx.get(f"{prom}/api/v1/query_range", params={"query": "up", "start": LATER.isoformat(), "end": LATER.isoformat()}).json()
    assert body == {"status": "success", "data": {"resultType": "matrix", "result": []}}


def test_proxy_loki_range(proxy):
    _, _, loki = proxy
    body = httpx.get(f"{loki}/loki/api/v1/query_range", params={"query": '{app="x"}', "since": "30m"}).json()
    assert body["params"]["end"] == CUTOFF_NS
    assert "since" not in body["params"]


def test_proxy_hides_current_alerts_and_rule_state(proxy):
    running, prom, _ = proxy
    assert httpx.get(f"{prom}/api/v1/alerts").json() == {"status": "success", "data": {"alerts": []}}
    rule = httpx.get(f"{prom}/api/v1/rules").json()["data"]["groups"][0]["rules"][0]
    assert rule == {"name": "NodeDiskCritical", "query": "expr"}
    assert [c.after for c in running.take()] == ["빈 목록"]


def test_proxy_blocks_loki_tail(proxy):
    _, _, loki = proxy
    assert httpx.get(f"{loki}/loki/api/v1/tail", params={"query": '{app="x"}'}).status_code == 403


def test_proxy_refuses_without_cutoff():
    upstream = "http://127.0.0.1:9"  # 쓰지 않는다
    with ClampProxy(upstream, upstream, prometheus_port=0, loki_port=0) as running:
        prom = running.ports[0]
        assert httpx.get(f"http://127.0.0.1:{prom}/api/v1/query", params={"query": "up"}).status_code == 503
