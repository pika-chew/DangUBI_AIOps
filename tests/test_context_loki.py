from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from app.context.loki import MAX_LINE_CHARS, build_selector, fetch_logs, load_label_mapping

LOKI = "http://loki.test:3100"
QUERY_RANGE = f"{LOKI}/loki/api/v1/query_range"
END = datetime(2026, 12, 7, 1, 30, tzinfo=UTC)
START = END - timedelta(minutes=20)
# 레포의 실제 대응표로 테스트한다 (대응표를 고치면 여기서 바로 드러나게)
MAPPING_FILE = Path(__file__).resolve().parent.parent / "config" / "loki_labels.yaml"


@pytest.fixture
def mapping():
    return load_label_mapping(MAPPING_FILE)


@pytest.fixture
def client():
    with httpx.Client() as http_client:
        yield http_client


def ns(minute, second=0):
    """END 기준 몇 분 전 시각을 Loki 나노초 문자열로."""
    moment = END - timedelta(minutes=minute, seconds=second)
    return str(int(moment.timestamp()) * 1_000_000_000)


def streams(*items):
    return {"status": "success", "data": {"resultType": "streams", "result": list(items)}}


# ---------- 셀렉터 만들기 ----------


def test_pod_alert_uses_pod_labels(mapping):
    # KubePodCrashLooping: kube-state-metrics라 instance가 "파드IP:포트"
    labels = {
        "alertname": "KubePodCrashLooping",
        "namespace": "app",
        "pod": "api-7d9f",
        "container": "api",
        "instance": "10.244.1.5:8080",
        "env": "private",
        "cluster": "k8s",
    }

    assert build_selector(labels, mapping) == (
        '{namespace="app", pod="api-7d9f", container="api", env="private", cluster="k8s"}'
    )


def test_node_alert_maps_instance_to_node(mapping):
    labels = {"alertname": "NodeMemoryHigh", "instance": "os-cmp1", "env": "private", "cluster": "openstack"}

    assert build_selector(labels, mapping) == '{node="os-cmp1", env="private", cluster="openstack"}'


def test_node_label_wins_over_instance(mapping):
    # CoreDNS: instance는 파드 이름, node는 노드 이름
    labels = {"alertname": "CoreDNSErrorsHigh", "instance": "coredns-abc", "node": "k8s-w1", "cluster": "k8s"}

    assert build_selector(labels, mapping) == '{node="k8s-w1", cluster="k8s"}'


def test_host_port_only_alert_is_skipped(mapping):
    # TargetDown(loki): instance가 "loki:3100"이라 쓸 라벨이 env·cluster밖에 없다
    labels = {"alertname": "TargetDown", "instance": "loki:3100", "job": "loki", "env": "mgmt", "cluster": "monitoring"}

    assert build_selector(labels, mapping) is None


def test_quotes_in_values_are_escaped(mapping):
    assert build_selector({"pod": 'a"b\\c'}, mapping) == r'{pod="a\"b\\c"}'


# ---------- 조회 ----------


@respx.mock
def test_logs_are_merged_sorted_and_limited(client, mapping):
    # 스트림 2개가 섞여 온다. 최근 3줄만 시간 순서로 남아야 한다
    route = respx.get(QUERY_RANGE).respond(
        json=streams(
            {"stream": {"pod": "api-1"}, "values": [[ns(1), "a-1분전"], [ns(5), "a-5분전"]]},
            {"stream": {"pod": "api-2"}, "values": [[ns(2), "b-2분전"], [ns(9), "b-9분전"]]},
        )
    )

    result = fetch_logs(client, LOKI, {"pod": "api-1"}, mapping, START, END, max_lines=3)

    assert result.error is None
    assert [log.line for log in result.lines] == ["a-5분전", "b-2분전", "a-1분전"]
    assert result.lines[1].stream == {"pod": "api-2"}
    assert result.lines[-1].time == END - timedelta(minutes=1)

    params = route.calls.last.request.url.params
    assert params["query"] == '{pod="api-1"}'
    assert params["limit"] == "3"
    assert params["direction"] == "backward"
    assert params["start"] == str(int(START.timestamp()) * 1_000_000_000)


@respx.mock
def test_long_line_is_truncated(client, mapping):
    respx.get(QUERY_RANGE).respond(json=streams({"stream": {}, "values": [[ns(1), "x" * 2000]]}))

    result = fetch_logs(client, LOKI, {"pod": "api-1"}, mapping, START, END, max_lines=10)

    assert len(result.lines[0].line) == MAX_LINE_CHARS


def test_no_selector_skips_query(client, mapping):
    with respx.mock(assert_all_called=False) as router:
        route = router.get(QUERY_RANGE)
        result = fetch_logs(client, LOKI, {"env": "private"}, mapping, START, END, max_lines=10)

    assert not route.called
    assert result.selector is None
    assert result.skipped_reason is not None
    assert result.error is None


@respx.mock
def test_loki_error_text_is_reported(client, mapping):
    respx.get(QUERY_RANGE).respond(400, text="parse error at line 1")

    result = fetch_logs(client, LOKI, {"pod": "api-1"}, mapping, START, END, max_lines=10)

    assert result.lines == []
    assert result.error == "HTTP 400: parse error at line 1"


@respx.mock
def test_timeout_is_reported(client, mapping):
    respx.get(QUERY_RANGE).mock(side_effect=httpx.ReadTimeout("timed out"))

    result = fetch_logs(client, LOKI, {"pod": "api-1"}, mapping, START, END, max_lines=10)

    assert result.error.startswith("ReadTimeout")
