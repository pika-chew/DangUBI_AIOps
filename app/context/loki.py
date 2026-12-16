"""알람 전후의 로그를 Loki에서 조회한다.

알람 라벨을 config/loki_labels.yaml 대응표에 따라 Loki 셀렉터로 바꾼 뒤,
같은 시간 범위의 로그를 최근 것부터 최대 LOG_MAX_LINES줄 가져온다.

조회는 읽기 전용(GET)만 한다. 실패해도 예외를 던지지 않고 error에 사유를 담아 돌려준다.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
import yaml

MAX_LINE_CHARS = 500  # 한 줄이 아주 긴 로그(스택 트레이스 등)는 잘라서 토큰을 아낀다
ERROR_MAX_CHARS = 200

# "loki:3100", "10.0.0.5:8080"처럼 끝이 ":숫자"인 값
HOST_PORT = re.compile(r":\d+$")


@dataclass
class LabelMapping:
    labels: dict[str, str]  # 알람 라벨 → Loki 라벨 (순서가 우선순위)
    scope_labels: set[str]


@dataclass
class LogLine:
    time: datetime
    stream: dict[str, str]  # 이 줄이 속한 스트림의 라벨 (어느 파드·컨테이너 로그인지)
    line: str


@dataclass
class LogContext:
    selector: str | None
    lines: list[LogLine] = field(default_factory=list)  # 시간 순서 (오래된 것 → 최근)
    skipped_reason: str | None = None  # 일부러 조회하지 않은 이유
    error: str | None = None  # 조회하다 실패한 이유


def load_label_mapping(path: Path) -> LabelMapping:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return LabelMapping(
        labels=dict(data.get("labels") or {}),
        scope_labels=set(data.get("scope_labels") or []),
    )


def build_selector(alert_labels: dict[str, str], mapping: LabelMapping) -> str | None:
    """알람 라벨로 LogQL 셀렉터를 만든다. 대상을 좁힐 라벨이 없으면 None."""
    selector: dict[str, str] = {}
    for alert_label, loki_label in mapping.labels.items():
        value = alert_labels.get(alert_label)
        if not value or loki_label in selector or HOST_PORT.search(value):
            continue
        selector[loki_label] = value

    if not set(selector) - mapping.scope_labels:
        return None
    # json.dumps로 따옴표·역슬래시를 이스케이프한다 (LogQL 문자열 규칙과 같다)
    matchers = ", ".join(f"{name}={json.dumps(value, ensure_ascii=False)}" for name, value in selector.items())
    return "{" + matchers + "}"


def fetch_logs(
    client: httpx.Client,
    loki_url: str,
    alert_labels: dict[str, str],
    mapping: LabelMapping,
    start: datetime,
    end: datetime,
    max_lines: int,
) -> LogContext:
    selector = build_selector(alert_labels, mapping)
    if selector is None:
        return LogContext(selector=None, skipped_reason="알람 라벨로 로그 대상을 좁힐 수 없음")

    return query_logs(client, loki_url, selector, start, end, max_lines)


def query_logs(
    client: httpx.Client, loki_url: str, selector: str, start: datetime, end: datetime, max_lines: int,
    *, line_regex: str | None = None, timeout: float | None = None,
) -> LogContext:
    query = f"{selector} |~ {json.dumps(line_regex)}" if line_regex else selector
    options = {} if timeout is None else {"timeout": timeout}
    try:
        response = client.get(
            f"{loki_url.rstrip('/')}/loki/api/v1/query_range",
            params={
                "query": query,
                "start": _to_ns(start),
                "end": _to_ns(end),
                "limit": max_lines,
                "direction": "backward",  # 최근 로그부터
            },
            **options,
        )
        # Loki는 오류일 때 JSON이 아니라 일반 텍스트로 사유를 준다
        if response.status_code != 200:
            return LogContext(selector=selector, error=_short(f"HTTP {response.status_code}: {response.text}"))
        body = response.json()
        lines = [
            LogLine(time=_from_ns(ts), stream=stream.get("stream", {}), line=line[:MAX_LINE_CHARS])
            for stream in body["data"]["result"]
            for ts, line in stream.get("values", [])
        ]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        # 연결 실패·시간 초과(HTTPError), JSON이 아님(ValueError), 응답 모양이 다름(KeyError, TypeError)
        return LogContext(selector=selector, error=_short(f"{type(exc).__name__}: {exc}"))

    # 여러 스트림(파드·컨테이너)의 로그가 섞여 오므로 최근 max_lines줄만 골라 시간 순서로 정렬한다
    lines.sort(key=lambda log: log.time)
    return LogContext(selector=selector, lines=lines[-max_lines:])


def _to_ns(moment: datetime) -> str:
    return str(int(moment.timestamp()) * 1_000_000_000)


def _from_ns(value: str) -> datetime:
    return datetime.fromtimestamp(int(value) / 1_000_000_000, tz=UTC)


def _short(message: str) -> str:
    return message[:ERROR_MAX_CHARS]
