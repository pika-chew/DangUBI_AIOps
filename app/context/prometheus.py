"""알람 전후의 메트릭을 Prometheus에서 조회한다.

알람의 generatorURL에는 알람 규칙의 PromQL 식이 `g0.expr` 파라미터로 들어 있다.
이 식을 그대로 query_range로 다시 조회해, 알람이 울리기 전후에 값이 어떻게 변했는지 본다.

주의: 규칙 식에 비교(`> 90`)가 들어 있으면 조건을 넘은 구간만 값이 나온다.
그래도 "언제부터 넘었는지, 얼마나 넘었는지"는 알 수 있어 1차 컨텍스트로는 충분하다.

조회는 읽기 전용(GET)만 한다. 실패해도 예외를 던지지 않고 error에 사유를 담아 돌려준다.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import httpx

# 토큰을 아끼기 위한 한도. 바꿀 일이 드물어 환경 변수로 빼지 않았다
STEP_SECONDS = 60  # 1분 간격으로 조회
MAX_SERIES = 5  # 시계열은 최대 5개 (알람 대상 시계열이 먼저)
# 흐름은 최대 30개 점. 기본 범위(±10분, 1분 간격)는 21개라 줄이지 않고 다 남는다
MAX_TREND_POINTS = 30
ERROR_MAX_CHARS = 200


class PrometheusQueryError(Exception):
    """Prometheus가 반환한 조회 오류."""


def metric_selector(name: str, labels: dict[str, str], *extra_matchers: str) -> str:
    matchers = [f"{key}={json.dumps(value, ensure_ascii=False)}" for key, value in labels.items()]
    return f"{name}{{{','.join([*matchers, *extra_matchers])}}}"


@dataclass
class SeriesSummary:
    """시계열 1개를 숫자 몇 개로 줄인 것."""

    labels: dict[str, str]
    # 이 알람의 대상인지. 규칙 식을 다시 조회하면 조건을 넘은 다른 대상도 함께 나오므로 구분해 준다
    is_alert_target: bool
    min: float
    max: float
    last: float
    trend: list[float]  # 시간 순서대로 고르게 뽑은 값


@dataclass
class MetricContext:
    expr: str | None
    series: list[SeriesSummary] = field(default_factory=list)
    total_series: int = 0  # 잘리기 전 시계열 수. series보다 많으면 "외 N개"로 표시한다
    error: str | None = None


def extract_expr(generator_url: str) -> str | None:
    """generatorURL에서 PromQL 식을 꺼낸다. 없으면 None."""
    # parse_qs가 URL 인코딩(%3D, +)을 풀어 준다
    values = parse_qs(urlparse(generator_url).query).get("g0.expr")
    return values[0] if values else None


def query_range(
    client: httpx.Client,
    prometheus_url: str,
    expr: str,
    start: datetime,
    end: datetime,
    *,
    step: int = STEP_SECONDS,
    timeout: float | None = None,
) -> list[dict]:
    """읽기 전용 범위 조회의 원본 표본을 반환한다."""
    options = {} if timeout is None else {"timeout": timeout}
    response = client.get(
        f"{prometheus_url.rstrip('/')}/api/v1/query_range",
        params={"query": expr, "start": start.timestamp(), "end": end.timestamp(), "step": step},
        **options,
    )
    # Prometheus는 쿼리 오류(400)일 때도 JSON 본문에 사유를 담아 준다.
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("Prometheus 응답이 객체가 아님")
    if body.get("status") != "success":
        raise PrometheusQueryError(_short(f"HTTP {response.status_code}: {body.get('error', body)}"))
    response.raise_for_status()
    results = body["data"]["result"]
    if not isinstance(results, list) or any(not isinstance(item, dict) for item in results):
        raise ValueError("Prometheus 시계열 목록을 읽을 수 없음")
    return results


def fetch_metrics(
    client: httpx.Client,
    prometheus_url: str,
    generator_url: str,
    alert_labels: dict[str, str],
    start: datetime,
    end: datetime,
) -> MetricContext:
    expr = extract_expr(generator_url)
    if not expr:
        return MetricContext(expr=None, error="generatorURL에 PromQL 식(g0.expr)이 없음")

    try:
        results = query_range(client, prometheus_url, expr, start, end)
        # 알람 대상 시계열을 앞으로 보낸 뒤 자른다. 그냥 앞에서 자르면 대상이 빠질 수 있다
        # sorted는 순서가 같은 것끼리는 원래 순서를 지킨다 (False=0이 True=1보다 앞)
        ordered = sorted(results, key=lambda item: not _is_alert_target(item.get("metric", {}), alert_labels))
        series = [_summarize(item, alert_labels) for item in ordered[:MAX_SERIES]]
    except PrometheusQueryError as exc:
        return MetricContext(expr=expr, error=str(exc))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        # 연결 실패·시간 초과(HTTPError), JSON이 아님(ValueError), 응답 모양이 다름(KeyError, TypeError)
        return MetricContext(expr=expr, error=_short(f"{type(exc).__name__}: {exc}"))

    return MetricContext(expr=expr, series=[s for s in series if s], total_series=len(results))


def _is_alert_target(series_labels: dict[str, str], alert_labels: dict[str, str]) -> bool:
    """시계열이 이 알람의 대상인지: 양쪽에 다 있는 라벨의 값이 모두 같으면 대상이다.

    예) 알람 {instance="os-cmp1", env="private"}
        시계열 {instance="os-cmp1", env="private"} → 대상
        시계열 {instance="os-ctl1", env="private"} → 대상 아님 (instance가 다름)
    """
    shared = series_labels.keys() & alert_labels.keys()
    return bool(shared) and all(series_labels[name] == alert_labels[name] for name in shared)


def _summarize(item: dict, alert_labels: dict[str, str]) -> SeriesSummary | None:
    # values: [[타임스탬프, "값"], ...]. 값은 문자열이며 "NaN", "+Inf"도 올 수 있다
    values = [float(value) for _, value in item.get("values", [])]
    if not values:
        return None
    labels = item.get("metric", {})
    return SeriesSummary(
        labels=labels,
        is_alert_target=_is_alert_target(labels, alert_labels),
        min=_round(min(values)),
        max=_round(max(values)),
        last=_round(values[-1]),
        trend=[_round(v) for v in _downsample(values, MAX_TREND_POINTS)],
    )


def _downsample(values: list[float], limit: int) -> list[float]:
    """처음과 마지막 값을 포함해 고르게 limit개만 고른다."""
    if len(values) <= limit:
        return values
    last_index = len(values) - 1
    indexes = [round(i * last_index / (limit - 1)) for i in range(limit)]
    return [values[i] for i in indexes]


def _round(value: float) -> float:
    return round(value, 4)


def _short(message: str) -> str:
    return message[:ERROR_MAX_CHARS]
