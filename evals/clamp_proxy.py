"""평가용 시각 고정 프록시: Holmes가 분석 시각 이후(미래)의 Prometheus·Loki 자료를 받지 못하게 한다.

재현 평가는 과거 알람을 다시 조사시키므로, 조회 끝을 "지금"으로 두면 당시에는 없던 자료(회복 등)를 보고
점수가 좋아진다. 지시문으로 막아도 즉시 조회·늦은 조회 끝이 반복되어, 조회 요청 자체를 고친다.

- 조회 끝(end)·즉시 조회 시각(time)이 분석 시각보다 늦거나 없으면 분석 시각으로 바꾼다
- 조회 시작까지 분석 시각보다 늦으면 빈 결과를 돌려준다
- Loki의 상대 범위(since)는 분석 시각 기준 절대 범위로 바꾼다
- 지금 울리는 알람 목록(/api/v1/alerts)은 빈 목록, 규칙 목록(/api/v1/rules)은 현재 상태를 지우고 돌려준다
- 실시간 로그(/loki/api/v1/tail)는 막는다

Holmes 설정(holmes/config.yaml)이 보는 주소(localhost:9090, localhost:3100)에 그대로 서므로 설정을 바꾸지 않는다.
평가 중에는 같은 포트의 SSH 터널·포워더를 끈다. 운영 코드에서는 쓰지 않는다.
"""

import json
import re
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

# Loki 시각은 나노초 정수, Prometheus 시각은 초(소수)로 다시 쓴다
_NS = 1_000_000_000
# 응답 헤더 중 다시 계산하거나 전달하면 안 되는 것 (httpx가 압축을 풀어 준다)
_SKIP_HEADERS = {"content-length", "content-encoding", "transfer-encoding", "connection", "keep-alive"}
# 시각 인자를 받는 경로 → 끝 시각을 넣을 인자 이름. 여기 없는 경로는 들어온 end/time만 고친다
_PROM_PATHS = {
    "/api/v1/query": "time",
    "/api/v1/query_range": "end",
    "/api/v1/series": "end",
    "/api/v1/labels": "end",
    "/api/v1/query_exemplars": "end",
}
_LOKI_PATHS = {
    "/loki/api/v1/query": "time",
    "/loki/api/v1/query_range": "end",
    "/loki/api/v1/series": "end",
    "/loki/api/v1/labels": "end",
    "/loki/api/v1/index/stats": "end",
    "/loki/api/v1/index/volume": "end",
    "/loki/api/v1/index/volume_range": "end",
    "/loki/api/v1/detected_fields": "end",
    "/loki/api/v1/detected_labels": "end",
    "/loki/api/v1/patterns": "end",
}
_LABEL_VALUES = re.compile(r"^(/loki)?/api/v1/label/[^/]+/values$")
_DURATION = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h|d|w|y)")
_DURATION_UNIT = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


@dataclass
class Clamp:
    """고친 요청 1건 (평가 결과에 남긴다)."""

    path: str
    param: str
    before: str  # 원래 값 ("" = 없었음)
    after: str  # 바꾼 값 ("빈 결과" = 시작도 미래라 조회하지 않음)


def parse_time(value: str) -> datetime:
    """Prometheus·Loki가 받는 시각 표기(초, 밀리·마이크로·나노초 정수, RFC3339)를 읽는다."""
    text = value.strip()
    try:
        number = float(text)
    except ValueError:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    # 정수 자릿수로 단위를 가린다 (Loki는 나노초, Prometheus는 초를 주로 쓴다)
    if "." not in text and abs(number) >= 1e17:
        number /= _NS
    elif "." not in text and abs(number) >= 1e14:
        number /= 1_000_000
    elif "." not in text and abs(number) >= 1e11:
        number /= 1000
    return datetime.fromtimestamp(number, UTC)


def parse_duration(value: str) -> timedelta:
    """Loki since 값(1h, 30m, 1h30m, 초 단위 숫자)을 읽는다."""
    text = value.strip()
    try:
        return timedelta(seconds=float(text))
    except ValueError:
        pass
    parts = _DURATION.findall(text)
    if not parts or "".join(number + unit for number, unit in parts) != text:
        raise ValueError(f"since 형식을 읽을 수 없음: {value}")
    return timedelta(seconds=sum(float(number) * _DURATION_UNIT[unit] for number, unit in parts))


def clamp_params(path: str, params: list[tuple[str, str]], cutoff: datetime, *, loki: bool) -> tuple[list[tuple[str, str]], list[Clamp], bool]:
    """(고친 인자, 고친 내역, 빈 결과를 돌려줄지)."""
    values = dict(params)
    clamps: list[Clamp] = []

    def fmt(moment: datetime) -> str:
        return str(int(moment.timestamp()) * _NS) if loki else f"{moment.timestamp():.3f}"

    known = _LOKI_PATHS if loki else _PROM_PATHS
    end_key = known.get(path) or ("end" if _LABEL_VALUES.match(path) else None)

    # Loki 상대 범위: since는 "끝에서 거꾸로" 잰다. 끝을 고친 뒤 절대 시작으로 바꾼다
    since = values.pop("since", None) if loki else None

    for key in ("end", "time"):
        if key not in values:
            continue
        try:
            moment = parse_time(values[key])
        except ValueError:
            moment = None  # 읽을 수 없으면 미래일 수 있으니 분석 시각으로 바꾼다
        if moment is None or moment > cutoff:
            clamps.append(Clamp(path, key, values[key], fmt(cutoff)))
            values[key] = fmt(cutoff)
    if end_key and end_key not in values:
        # 끝이 없으면 Prometheus·Loki는 "지금"으로 본다
        clamps.append(Clamp(path, end_key, "", fmt(cutoff)))
        values[end_key] = fmt(cutoff)

    if since is not None:
        end = parse_time(values["end"]) if "end" in values else cutoff
        start = end - parse_duration(since)
        if "start" not in values:
            values["start"] = fmt(start)
        clamps.append(Clamp(path, "since", since, f"start={values['start']}"))

    empty = False
    if "start" in values:
        try:
            empty = parse_time(values["start"]) > cutoff
        except ValueError:
            empty = False
        if empty:
            clamps.append(Clamp(path, "start", values["start"], "빈 결과"))
    return list(values.items()), clamps, empty


def _empty_result(path: str, *, loki: bool) -> dict:
    if path.endswith("query_range"):
        kind = "streams" if loki else "matrix"
        return {"status": "success", "data": {"resultType": kind, "result": []}}
    return {"status": "success", "data": []}


def _strip_rule_state(body: bytes) -> bytes:
    """규칙 목록에서 지금 상태(울리는 알람, 마지막 평가)를 지운다. 규칙 식·이름은 남긴다."""
    data = json.loads(body)
    for group in data.get("data", {}).get("groups", []):
        group.pop("lastEvaluation", None)
        for rule in group.get("rules", []):
            for key in ("alerts", "state", "health", "lastError", "lastEvaluation", "evaluationTime", "activeAt"):
                rule.pop(key, None)
    return json.dumps(data).encode()


class ClampProxy:
    """Prometheus·Loki 앞에 서는 프록시 두 개. cutoff를 사례마다 바꾼다."""

    def __init__(self, prometheus_url: str, loki_url: str | None, *, host: str = "127.0.0.1", prometheus_port: int = 9090, loki_port: int = 3100):
        self.cutoff: datetime | None = None
        self.clamps: list[Clamp] = []
        self._lock = threading.Lock()
        self._client = httpx.Client(timeout=60)
        self._servers = [self._server(host, prometheus_port, prometheus_url.rstrip("/"), loki=False)]
        if loki_url:
            self._servers.append(self._server(host, loki_port, loki_url.rstrip("/"), loki=True))
        self._threads: list[threading.Thread] = []

    @property
    def ports(self) -> list[int]:
        """실제로 연 포트 (테스트에서 0을 주면 빈 포트가 잡힌다). Prometheus, Loki 순서."""
        return [server.server_address[1] for server in self._servers]

    def start(self) -> "ClampProxy":
        for server in self._servers:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self._threads.append(thread)
        return self

    def stop(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()
        self._client.close()

    def __enter__(self) -> "ClampProxy":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    def begin(self, cutoff: datetime) -> None:
        """사례 1건을 시작한다. 고친 내역을 비운다."""
        with self._lock:
            self.cutoff = cutoff.astimezone(UTC)
            self.clamps = []

    def take(self) -> list[Clamp]:
        with self._lock:
            clamps, self.clamps = self.clamps, []
            return clamps

    def _record(self, clamps: list[Clamp]) -> None:
        with self._lock:
            self.clamps.extend(clamps)

    def _server(self, host: str, port: int, upstream: str, *, loki: bool) -> ThreadingHTTPServer:
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server 규칙)
                self._handle(None)

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                self._handle(self.rfile.read(length) if length else b"")

            def _handle(self, body: bytes | None) -> None:
                if proxy.cutoff is None:
                    self._reply(503, {"status": "error", "error": "평가 프록시: 분석 시각이 설정되지 않음"})
                    return
                parts = urlsplit(self.path)
                path = parts.path
                if path == "/loki/api/v1/tail":
                    proxy._record([Clamp(path, "-", "", "막음")])
                    self._reply(403, {"status": "error", "error": "평가 프록시: 실시간 로그는 재현 평가에서 쓸 수 없음"})
                    return
                if path == "/api/v1/alerts":
                    proxy._record([Clamp(path, "-", "", "빈 목록")])
                    self._reply(200, {"status": "success", "data": {"alerts": []}})
                    return

                form = body is not None and "application/x-www-form-urlencoded" in (self.headers.get("Content-Type") or "")
                query = parse_qsl(parts.query, keep_blank_values=True)
                fields = parse_qsl(body.decode(), keep_blank_values=True) if form else []
                # 시각 인자는 쿼리 문자열이나 폼 어느 쪽에든 올 수 있다. 합쳐서 고친 뒤 원래 자리로 보낸다
                merged, clamps, empty = clamp_params(path, query + fields, proxy.cutoff, loki=loki)
                proxy._record(clamps)
                if empty:
                    self._reply(200, _empty_result(path, loki=loki))
                    return

                headers = {k: v for k, v in self.headers.items() if k.lower() not in {"host", "content-length", "accept-encoding"}}
                url = upstream + path
                try:
                    if form:
                        response = proxy._client.post(url, data=dict(merged), headers=headers)
                    elif body is not None:
                        response = proxy._client.post(url, params=merged, content=body, headers=headers)
                    else:
                        response = proxy._client.get(url, params=merged, headers=headers)
                except httpx.HTTPError as exc:
                    self._reply(502, {"status": "error", "error": f"평가 프록시: 원본 연결 실패 ({type(exc).__name__})"})
                    return
                content = response.content
                if path == "/api/v1/rules" and response.status_code == 200:
                    content = _strip_rule_state(content)
                self.send_response(response.status_code)
                for key, value in response.headers.items():
                    if key.lower() not in _SKIP_HEADERS:
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def _reply(self, status: int, payload: dict) -> None:
                content = json.dumps(payload, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            def log_message(self, format: str, *args) -> None:  # noqa: A002 (요청마다 찍지 않는다)
                pass

        return ThreadingHTTPServer((host, port), Handler)


def describe(clamps: list[Clamp]) -> str:
    """결과 표에 쓸 한 줄 요약."""
    return "; ".join(f"{c.path} {c.param}: {c.before or '(없음)'} → {c.after}" for c in clamps)


__all__ = ["Clamp", "ClampProxy", "clamp_params", "describe", "parse_duration", "parse_time"]
