"""분석 결과를 AI 알람 채널에 올린다 (지시서 4.3).

메시지 형식은 코드가 만들고, 모델은 내용(원인·근거·명령어)만 채운다. 분석 JSON은 그대로 두고 보여 주는 방식만 정한다.
메시지 하나에 다 담는다 (스레드 답글 없음).

- 위쪽(판단용): 제목 → 원인 요약 → 심각도·확신도·발생·주요 수치 → 메트릭 추이 차트 → 먼저 확인할 것(항목마다 버튼)
- 구분선 아래(참고용): 근거, 추가 확인이 필요한 자료, 분석 메타를 작은 글씨(context)로

색 막대(attachment color)는 쓰지 않는다. attachment 안의 블록은 폭이 좁아 근거·코드가 일찍 꺾인다.
심각도는 제목 앞 아이콘(🚨 ⚠️ ✅)과 대문자 심각도 칸으로 구분한다. 맨 위 blocks가 있으면 대체 글(text)은 본문에 겹쳐 보이지 않는다.

모든 시각은 KST "12/17 19:02:48" 형식으로 보여 준다. 모델은 평가 채점 때문에 UTC로 쓰므로 표시할 때만 바꾼다.
분석에 실패해도 메시지를 버리지 않고 알람 요약과 "AI 분석 실패(사유)"를 올린다.

Bot Token으로 Slack Web API(chat.postMessage)를 부른다. 반복 알람 때 chat.update로
같은 메시지를 고치려면 메시지 ID(ts)가 필요해서 Incoming Webhook이 아니라 Bot Token을 쓴다.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import quote

import httpx

from app.analysis import Analysis
from app.bedrock import BedrockResult
from app.holmes_client import HolmesResult
from app.models import Alert
from app.prompt import KST

SLACK_API = "https://slack.com/api"
HTTP_TIMEOUT_SECONDS = 10
# 알림 미리보기(푸시·채널 목록)에 쓰는 대체 글 길이
MAX_FALLBACK_CHARS = 300
# 대상 이름으로 쓸 라벨 (앞에서부터 처음 있는 값).
# K8s 알람은 instance가 수집기 주소(kube-state-metrics...)라서 의미가 없으므로 K8s 객체 이름을 먼저 쓴다
K8S_OBJECT_LABELS = ("pod", "deployment", "statefulset", "daemonset", "persistentvolumeclaim", "job_name", "cronjob")
HOST_LABELS = ("node", "instance", "job")
# 심각도 표시 (알람 라벨 severity). 목록에 없는 값은 흰 원
SEVERITY_ICONS = {"critical": "🚨", "warning": "⚠️", "info": "📢"}
# 하단의 "Holmes 실패(사유)"에 넣을 사유 최대 길이 (긴 오류 문구로 하단이 길어지지 않게)
MAX_FALLBACK_REASON_CHARS = 60
# 분석 실패 사유를 운영자가 바로 알아볼 말로 바꾼다. 원문은 아래 참고용에 작게 남긴다
FAILURE_REASONS = (
    (re.compile(r"UnrecognizedClient|security token|InvalidSignature|AccessDenied|ExpiredToken", re.I), "AWS 인증 실패"),
    (re.compile(r"Throttling|ratelimit|Too ?Many", re.I), "요청 한도 초과"),
    (re.compile(r"timeout|timed out|시간 초과", re.I), "시간 초과"),
    (re.compile(r"ConnectError|연결 실패|Connection", re.I), "연결 실패"),
    (re.compile(r"형식 오류|JSON", re.I), "응답 형식 오류"),
)
# Block Kit 한도 (docs.slack.dev reference/block-kit)
MAX_HEADER_CHARS = 150
MAX_SECTION_CHARS = 3000
MAX_BUTTON_URL_CHARS = 3000
MAX_CHART_TITLE_CHARS = 50
MAX_CHART_LABEL_CHARS = 20
BUTTON_TEXT = "Grafana에서 보기"
# Explore 링크에 쓰는 데이터 소스 UID (DangUBI_Infra grafana/provisioning/datasources/datasources.yml)
GRAFANA_DATASOURCES = {"PromQL": ("prometheus", "prometheus"), "LogQL": ("loki", "loki")}
# Explore 조회 기간: 알람 발생 30분 전부터 분석 시각까지
EXPLORE_LEAD = timedelta(minutes=30)

# ---------- 시각 표시 (UTC → KST) ----------
_CLOCK = r"(?<![\d:])(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?![\d:])"
_DATE = r"(?:(?:\d{4}-)?\d{1,2}-\d{1,2}\s+)?"
_TIMES = rf"{_DATE}{_CLOCK}(?:\s*(?:[~–→]|->|,|-)\s*{_DATE}{_CLOCK})*"
# "12-17 10:02 UTC", "10:02~10:10 UTC", "10:02:48 UTC", "10:27, 10:37 UTC"(나열)
UTC_TIMES = re.compile(rf"(?P<times>{_TIMES})\s*UTC(?![A-Za-z])")
# "조회 범위(UTC): 06:00~07:00"처럼 시간대가 앞에 오는 형식
UTC_LABELED = re.compile(rf"\(UTC\)(?P<sep>\s*[:：]\s*)(?P<times>{_TIMES})")
UTC_TIME_PART = re.compile(rf"(?P<date>(?:\d{{4}}-)?\d{{1,2}}-\d{{1,2}}\s+)?(?P<clock>{_CLOCK})")
# 2026-12-17T10:02:48Z, 2026-12-17T10:02:48.123Z
ISO_UTC = re.compile(r"(?P<date>\d{4}-\d{2}-\d{2})T(?P<clock>\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?Z")
UTC_TO_KST = timedelta(hours=9)

# ---------- 원인 요약 ----------
# 원인 첫 문장(한 줄 요약)을 굵게 보여 준다. 마침표 뒤에 공백이 있어야 문장 끝으로 본다 (1.5GB 같은 소수점 제외)
FIRST_SENTENCE = re.compile(r"^(?P<head>.+?[.!?])\s+(?P<rest>\S.*)$", re.DOTALL)

# ---------- 명령어 종류 ----------
# 에이전트 도구 호출 형식("execute_prometheus_range_query: ...", "LogQL: ...")의 머리말
COMMAND_PREFIX = re.compile(
    r"^\s*(?:LogQL|PromQL|execute_\w+|grafana_\w+|fetch_\w+)[^:`{]{0,20}:\s*", re.IGNORECASE
)
# execute_prometheus_range_query(query='...', ...) 처럼 함수 호출로 쓴 경우 query 인자만 꺼낸다
TOOL_CALL = re.compile(r"^\s*(?:execute_\w+|grafana_\w+|fetch_\w+)\s*\(\s*(?:query\s*=\s*)?(?P<q>'[^']*'|\"[^\"]*\")")
LOGQL_PIPE = re.compile(r"\|[=~]|!=\s*\"|!~|\|\s*(?:json|logfmt|line_format|pattern|regexp)\b")
PROMQL_START = re.compile(
    r"^[A-Za-z_:][\w:]*\s*(?:\{|\[|$)|^(?:sum|max|min|avg|count|rate|increase|irate|topk|bottomk|"
    r"histogram_quantile|label_replace|abs|delta|deriv|predict_linear|quantile_over_time|max_over_time|min_over_time|avg_over_time)\s*[(\s]"
)
# 쿼리 뒤에 모델이 붙인 한국어 메모 "(현재 primary는 dangubi-postgresql-2)".
# 쿼리에서 떼어 Explore가 깨지지 않게 하고, 메모는 항목 설명 뒤에 붙인다
TRAILING_NOTE = re.compile(r"\s*\((?P<note>(?=[^()]*[가-힣])[^()]*)\)\s*$")
# 메트릭 이름(밑줄이 들어간 단어)으로 시작하면 PromQL로 본다 (cnpg_pg_replication_in_recovery)
METRIC_NAME = re.compile(r"^[A-Za-z:][\w:]*_[\w:]*(?:\s*(?:\{|\[|$|\s))")
SHELL_PROGRAMS = ("openstack", "systemctl", "journalctl", "docker", "df", "du", "findmnt", "free", "top", "ps", "ss", "curl", "aws", "cat", "ls")


@lru_cache
def get_slack_client() -> httpx.Client:
    # 클라이언트를 만들 때마다 SSL 인증서 목록을 다시 읽어 느리다 (Windows에서 1초 가까이).
    # 한 번 만들어 재사용한다. 여러 스레드에서 같이 써도 안전하다
    return httpx.Client(timeout=HTTP_TIMEOUT_SECONDS)


@dataclass
class SlackResult:
    ok: bool
    ts: str | None = None  # 메시지 ID. 같은 메시지를 고칠 때(chat.update) 쓴다
    error: str | None = None


@dataclass
class ChartSeries:
    name: str
    points: list[tuple[datetime, float]]


@dataclass
class Chart:
    """알람 대상 메트릭의 추이. 조회에 실패하면 만들지 않는다 (차트 블록 생략).

    title은 무엇을 재는지(알람 규칙 annotation value_label), unit은 값 단위(value_unit)다.
    """

    title: str
    unit: str = ""
    series: list[ChartSeries] = field(default_factory=list)


@dataclass
class SlackMessage:
    text: str  # 알림 미리보기용 대체 글 (blocks가 있으면 본문에는 안 보인다)
    blocks: list[dict]

    def payload(self) -> dict:
        return {"text": self.text, "blocks": self.blocks}

    def dumps(self) -> str:
        """반복 알람 때 같은 메시지를 다시 만들 수 있게 저장하는 형태."""
        return json.dumps(self.payload(), ensure_ascii=False)


def build_message(
    alerts: list[Alert],
    analysis: Analysis | None,
    error: str | None,
    bedrock: BedrockResult | None,
    holmes: HolmesResult | None = None,
    fallback_reason: str | None = None,
    *,
    chart: Chart | None = None,
    grafana_url: str = "",
    analyzed_at: datetime | None = None,
) -> SlackMessage:
    """holmes·fallback_reason은 2단계 표시용이다. 둘 다 없으면(basic 모드) 1단계 방식의 메타만 붙는다."""
    first = alerts[0]
    base = first.starts_at
    analyzed_at = analyzed_at or datetime.now(UTC)

    top = [_header_block(alerts)]
    if analysis is not None:
        top.append(_section(_cause_text(analysis.cause, base)))
    else:
        top.append(_section(f"*AI 분석 실패* · {_failure_reason(error)}"))

    blocks: list[dict] = [_fields_block(first, analysis.confidence if analysis else None, chart)]
    chart_block = _chart_block(chart) if chart is not None else None
    if chart_block:
        blocks.append(chart_block)
    if analysis is not None and analysis.commands:
        blocks += _check_blocks(analysis, base, first.starts_at - EXPLORE_LEAD, analyzed_at, grafana_url)

    reference = _reference_elements(analysis, error, base, bedrock, holmes, fallback_reason)
    if reference:
        blocks.append({"type": "divider"})
        blocks.append({"type": "context", "elements": reference})

    return SlackMessage(text=_fallback_text(alerts, analysis, error, base), blocks=top + blocks)


def post_message(client: httpx.Client, token: str, channel: str, message: SlackMessage) -> SlackResult:
    """chat.postMessage로 보낸다. 실패해도 예외를 던지지 않고 사유를 돌려준다 (토큰은 사유에 넣지 않는다)."""
    return _call(
        client,
        token,
        "chat.postMessage",
        {
            "channel": channel,
            **message.payload(),
            # 링크 미리보기(Grafana 화면 등)를 펼치지 않는다
            "unfurl_links": False,
            "unfurl_media": False,
        },
    )


def update_message(client: httpx.Client, token: str, channel: str, ts: str, payload: dict) -> SlackResult:
    """이미 올린 메시지(channel + ts)를 바꾼다. 반복 알람 때 새 메시지 대신 쓴다."""
    return _call(client, token, "chat.update", {"channel": channel, "ts": ts, **payload})


def with_repeat_footer(saved: str, count: int, last_seen: datetime) -> dict:
    """처음 올린 메시지 끝에 반복 횟수를 붙인다. 원래 메시지는 그대로 두므로 매번 저장해 둔 처음 메시지에서 다시 만든다.

    블록 메시지 이전에 저장한 기록(일반 글)도 읽을 수 있게 둔다.
    """
    footer = f"🔁 반복 {count}회 · 마지막 {_kst_label(last_seen)}"
    try:
        payload = json.loads(saved)
    except ValueError:
        payload = None
    blocks = payload.get("blocks") if isinstance(payload, dict) else None
    if not isinstance(blocks, list):
        return {"text": f"{saved}\n_{footer}_"}
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": footer}]})
    return payload


def _call(client: httpx.Client, token: str, method: str, payload: dict) -> SlackResult:
    try:
        response = client.post(
            f"{SLACK_API}/{method}",
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        if response.status_code == 429:
            return SlackResult(ok=False, error=f"ratelimited (Retry-After: {response.headers.get('Retry-After')})")
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return SlackResult(ok=False, error=f"{type(exc).__name__}: {exc}"[:200])

    # Slack은 실패해도 HTTP 200에 {"ok": false, "error": "channel_not_found"}처럼 답한다
    if not body.get("ok"):
        # invalid_blocks일 때 어느 블록이 틀렸는지 알려 준다
        detail = body.get("response_metadata", {}).get("messages")
        error = str(body.get("error", "unknown_error"))
        return SlackResult(ok=False, error=f"{error} {detail}"[:300] if detail else error)
    return SlackResult(ok=True, ts=body.get("ts"))


# ---------- 판단용 ----------


def _header_block(alerts: list[Alert]) -> dict:
    first = alerts[0]
    target = _target(first)
    if len(alerts) > 1:
        target = f"{target} 외 {len(alerts) - 1}건"
    icon = "✅" if first.status == "resolved" else SEVERITY_ICONS.get(first.labels.get("severity", ""), "⚪")
    text = _shorten(f"{icon} {first.name} · {target}", MAX_HEADER_CHARS)
    return {"type": "header", "text": {"type": "plain_text", "text": text, "emoji": True}}


def _cause_text(cause: str, base: datetime) -> str:
    """첫 문장(요약)은 굵게, 나머지(경과)는 다음 줄에 둔다."""
    text = _text(cause, base)
    match = FIRST_SENTENCE.match(text)
    if not match:
        return f"*{text}*"
    return f"*{match.group('head')}*\n{match.group('rest')}"


def _fields_block(alert: Alert, confidence: str | None, chart: Chart | None) -> dict:
    """심각도·확신도·발생·주요 수치 (2×2). 값이 없는 칸은 뺀다."""
    severity = (alert.labels.get("severity") or "-").upper()
    if alert.status == "resolved":
        severity = f"RESOLVED · {severity}"
    summary = alert.annotations.get("summary") or alert.annotations.get("description")
    figures = [_escape(_shorten(summary, 200))] if summary else []
    trend = _trend(chart)
    if trend:
        figures.append(trend)
    cells = [
        ("심각도", severity),
        ("확신도", _escape(confidence) if confidence else None),
        ("발생", _kst_label(alert.starts_at)),
        ("주요 수치", "\n".join(figures) if figures else None),
    ]
    return {"type": "section", "fields": [{"type": "mrkdwn", "text": f"*{name}*\n{value}"} for name, value in cells if value]}


def _trend(chart: Chart | None) -> str | None:
    """차트 첫 시계열(알람 대상)의 지금 값과 구간 최고값. "현재 31% · 최고 59%"."""
    if chart is None or not chart.series or not chart.series[0].points:
        return None
    values = [value for _, value in chart.series[0].points]
    current, peak = values[-1], max(values)
    if current == peak:
        return f"현재 {_number(current, chart.unit)} (구간 최고)"
    return f"현재 {_number(current, chart.unit)} · 최고 {_number(peak, chart.unit)}"


def _chart_block(chart: Chart) -> dict | None:
    """선 차트. 모든 시계열에 값이 있는 시각만 쓴다 (Slack은 시계열마다 모든 x값을 요구한다)."""
    series = [s for s in chart.series if s.points][:12]
    if not series:
        return None
    shared = sorted(set.intersection(*(set(when for when, _ in s.points) for s in series)))[-20:]
    if len(shared) < 2:
        return None
    labels = {when: when.astimezone(KST).strftime("%H:%M") for when in shared}
    if len(set(labels.values())) < len(labels):
        labels = {when: when.astimezone(KST).strftime("%H:%M:%S") for when in shared}
    names: list[str] = []
    data = []
    for s in series:
        name = _unique(_shorten(s.name, MAX_CHART_LABEL_CHARS), names)
        names.append(name)
        values = dict(s.points)
        data.append({"name": name, "data": [{"label": labels[when], "value": _round(values[when])} for when in shared]})
    axis = {"categories": [labels[when] for when in shared], "x_label": "KST"}
    if chart.unit:
        axis["y_label"] = _shorten(chart.unit, MAX_CHART_TITLE_CHARS)
    title = f"{chart.title} ({chart.unit})" if chart.unit else chart.title
    return {
        "type": "data_visualization",
        "title": _shorten(title, MAX_CHART_TITLE_CHARS),
        "chart": {"type": "line", "series": data, "axis_config": axis},
    }


def _check_blocks(
    analysis: Analysis, base: datetime, start: datetime, end: datetime, grafana_url: str
) -> list[dict]:
    """먼저 확인할 것. 항목마다 한 줄씩 두고, PromQL·LogQL은 그 줄 오른쪽에 Explore 버튼, 나머지는 코드로 보여 준다.

    버튼이 자기 항목 옆에 붙으므로 문구를 "Grafana에서 보기"로 같게 써도 헷갈리지 않는다.
    """
    blocks: list[dict] = [_section("*먼저 확인할 것*")]
    has_primary = False
    for number, command in enumerate(analysis.commands, start=1):
        kind, query, note = _command_parts(command.command)
        description = command.description.rstrip(". ")
        if note:
            description = f"{description} ({note})"
        url = _explore_url(grafana_url, kind, query, start, end) if kind in GRAFANA_DATASOURCES else None
        text = f"*{number}.* {_text(description, base)}"
        if not url:
            text += f"\n```{_escape(query.replace('```', chr(39) * 3))}```"
        block = _section(text)
        if url:
            button = {"type": "button", "text": {"type": "plain_text", "text": BUTTON_TEXT}, "url": url}
            if not has_primary:
                button["style"] = "primary"
                has_primary = True
            block["accessory"] = button
        blocks.append(block)
    return blocks


def _explore_url(grafana_url: str, kind: str, query: str, start: datetime, end: datetime) -> str | None:
    """쿼리와 기간을 채운 Grafana Explore 링크. 주소가 없거나 너무 길면 None (코드로 보여 준다)."""
    if not grafana_url or not query:
        return None
    ds_type, uid = GRAFANA_DATASOURCES[kind]
    pane = {
        "datasource": uid,
        "queries": [{"refId": "A", "expr": query, "datasource": {"type": ds_type, "uid": uid}}],
        "range": {"from": str(int(start.timestamp() * 1000)), "to": str(int(end.timestamp() * 1000))},
    }
    panes = json.dumps({"a": pane}, ensure_ascii=False, separators=(",", ":"))
    url = f"{grafana_url.rstrip('/')}/explore?schemaVersion=1&orgId=1&panes={quote(panes, safe='')}"
    return url if len(url) <= MAX_BUTTON_URL_CHARS else None


# ---------- 참고용 ----------


def _reference_elements(
    analysis: Analysis | None,
    error: str | None,
    base: datetime,
    bedrock: BedrockResult | None,
    holmes: HolmesResult | None,
    fallback_reason: str | None,
) -> list[dict]:
    elements = []
    if analysis is not None and analysis.evidence:
        lines = "\n".join(f"• {_text(item, base)}" for item in analysis.evidence)
        elements.append({"type": "mrkdwn", "text": _shorten(f"*근거*\n{lines}", MAX_SECTION_CHARS)})
    if analysis is not None and analysis.missing:
        lines = "\n".join(f"• {_text(item, base)}" for item in analysis.missing)
        elements.append({"type": "mrkdwn", "text": _shorten(f"*추가 확인 필요*\n{lines}", MAX_SECTION_CHARS)})
    if analysis is None and error:
        elements.append({"type": "mrkdwn", "text": f"*실패 사유 원문*\n{_escape(_shorten(error, 300))}"})
    footer = _footer(bedrock, holmes, fallback_reason)
    if footer:
        elements.append({"type": "mrkdwn", "text": footer})
    return elements


def _footer(bedrock: BedrockResult | None, holmes: HolmesResult | None, fallback_reason: str | None) -> str:
    """분석 방식, 모델, 토큰 수 (지시서 4.3).

    - Holmes 조사: "Holmes 조사 · 도구 N회 · 입력 … / 출력 … 토큰"
    - 전환: "Holmes 실패(사유) → 기본 분석 · <모델> · 입력 … / 출력 … 토큰"
    - basic 모드: "<모델> · 입력 … / 출력 … 토큰"
    """
    parts = []
    if fallback_reason:
        parts.append(f"Holmes 실패({_escape(_shorten(fallback_reason, MAX_FALLBACK_REASON_CHARS))}) → 기본 분석")
    elif holmes is not None:
        # Holmes는 모델 이름을 돌려주지 않는다 (LiteLLM 뒤의 모델은 infra 설정이 정한다)
        parts.append(f"Holmes 조사 · 도구 {holmes.tool_calls}회")
        if holmes.input_tokens or holmes.output_tokens:
            parts.append(_tokens(holmes.input_tokens, holmes.output_tokens))
        return " · ".join(parts)

    if bedrock is not None and (bedrock.input_tokens or bedrock.output_tokens):
        parts += [_escape(bedrock.model_id), _tokens(bedrock.input_tokens, bedrock.output_tokens)]
    return " · ".join(parts)


# ---------- 공통 ----------


def _fallback_text(alerts: list[Alert], analysis: Analysis | None, error: str | None, base: datetime) -> str:
    first = alerts[0]
    icon = SEVERITY_ICONS.get(first.labels.get("severity", ""), "⚪")
    head = f"{icon} [AI 분석] {first.name} · {_target(first)}"
    if analysis is not None:
        match = FIRST_SENTENCE.match(analysis.cause)
        summary = match.group("head") if match else analysis.cause
        return _shorten(f"{head} — {to_kst(summary, base)}", MAX_FALLBACK_CHARS)
    return _shorten(f"{head} — AI 분석 실패 ({_failure_reason(error)})", MAX_FALLBACK_CHARS)


def _failure_reason(error: str | None) -> str:
    if not error:
        return "알 수 없는 오류"
    for pattern, reason in FAILURE_REASONS:
        if pattern.search(error):
            return reason
    return _escape(_shorten(error, 80))


def command_kind(command: str) -> tuple[str, str]:
    """명령어 종류(kubectl, PromQL, LogQL, 셸 등)와 도구 호출 머리말·메모를 뗀 명령어. 알 수 없으면 종류는 빈 문자열."""
    kind, query, _ = _command_parts(command)
    return kind, query


def _command_parts(command: str) -> tuple[str, str, str]:
    call = TOOL_CALL.match(command)
    stripped = call.group("q")[1:-1] if call else COMMAND_PREFIX.sub("", command, count=1).strip()
    first = stripped.split(maxsplit=1)[0] if stripped else ""
    if first == "kubectl":
        return "kubectl", stripped, ""
    if first in SHELL_PROGRAMS:
        return "셸", stripped, ""
    note_match = TRAILING_NOTE.search(stripped)
    query = stripped[: note_match.start()] if note_match else stripped
    note = note_match.group("note").strip() if note_match else ""
    if query.startswith("{") or LOGQL_PIPE.search(query):
        return "LogQL", query, note
    if PROMQL_START.match(query) or METRIC_NAME.match(query):
        return "PromQL", query, note
    return "", stripped, ""


def to_kst(text: str, base: datetime | None = None) -> str:
    """본문의 UTC 시각을 KST "12/17 19:02:48"로 바꾼다.

    날짜가 없으면 base(알람 발생 시각)의 UTC 날짜로 보고, 9시간을 더해 날짜가 넘어가면 날짜도 넘긴다.
    범위·나열에서 앞 시각과 날짜가 같으면 뒤 시각의 날짜는 생략한다 ("12/17 19:02~19:10").
    """
    base_date = (base or datetime.now(UTC)).astimezone(UTC).date()

    def convert_times(times: str) -> str:
        previous_day = None
        previous_utc = None

        def convert_part(part: re.Match) -> str:
            nonlocal previous_day, previous_utc
            clock = part.group("clock")
            hour, minute, *second = (int(value) for value in clock.split(":"))
            day = base_date
            if part.group("date"):
                *year, month, date = (int(value) for value in part.group("date").strip().split("-"))
                try:
                    day = day.replace(year=year[0] if year else day.year, month=month, day=date)
                except ValueError:
                    pass
            utc = datetime(day.year, day.month, day.day, hour, minute, *(second or [0]))
            # "23:50~00:10 UTC"처럼 날짜 없이 앞 시각보다 이르면 다음 날이다
            if not part.group("date") and previous_utc is not None and utc < previous_utc:
                utc += timedelta(days=1)
            previous_utc = utc
            moved = utc + UTC_TO_KST
            shown = moved.strftime("%H:%M:%S" if second else "%H:%M")
            if moved.date() != previous_day:
                shown = f"{moved.month:02d}/{moved.day:02d} {shown}"
            previous_day = moved.date()
            return shown

        return UTC_TIME_PART.sub(convert_part, times)

    def convert_iso(match: re.Match) -> str:
        when = datetime.fromisoformat(f"{match.group('date')}T{match.group('clock')}+00:00")
        fmt = "%m/%d %H:%M:%S" if match.group("clock").count(":") == 2 else "%m/%d %H:%M"
        return when.astimezone(KST).strftime(fmt)

    text = ISO_UTC.sub(convert_iso, text)
    text = UTC_LABELED.sub(lambda m: "(KST)" + m.group("sep") + convert_times(m.group("times")), text)
    return UTC_TIMES.sub(lambda m: convert_times(m.group("times")), text)


def _kst_label(when: datetime) -> str:
    return when.astimezone(KST).strftime("%m/%d %H:%M:%S")


def _text(text: str, base: datetime) -> str:
    """mrkdwn에 넣을 글: 시각을 KST로 바꾸고 특수문자를 막는다."""
    return _escape(to_kst(text, base))


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": _shorten(text, MAX_SECTION_CHARS)}}


def _tokens(input_tokens: int, output_tokens: int) -> str:
    return f"입력 {input_tokens:,} / 출력 {output_tokens:,} 토큰"


def _number(value: float, unit: str) -> str:
    """단위가 붙은 짧은 숫자. 단위가 없으면 큰 값은 K·M·G로 줄인다."""
    if unit:
        shown = f"{value:,.0f}" if abs(value) >= 100 else f"{value:.3g}"
        return f"{shown}{unit}" if unit == "%" else f"{shown} {unit}"
    for size, suffix in ((1e9, "G"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= size:
            return f"{value / size:.3g}{suffix}"
    return f"{value:.3g}"


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _unique(name: str, taken: list[str]) -> str:
    candidate, index = name, 2
    while candidate in taken:
        suffix = f"#{index}"
        candidate, index = name[: MAX_CHART_LABEL_CHARS - len(suffix)] + suffix, index + 1
    return candidate


def _round(value: float) -> float:
    return float(f"{value:.4g}")


def _target(alert: Alert) -> str:
    """K8s 객체면 "namespace/이름", 아니면 노드·서버 이름."""
    labels = alert.labels
    namespace = labels.get("namespace")
    obj = next((labels[name] for name in K8S_OBJECT_LABELS if labels.get(name)), None)
    if obj:
        return f"{namespace}/{obj}" if namespace else obj
    host = next((labels[name] for name in HOST_LABELS if labels.get(name)), None)
    return host or namespace or "-"


def _escape(text: str) -> str:
    # Slack 메시지에서 &, <, >는 링크·멘션 문법에 쓰이므로 바꿔 써야 그대로 보인다
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
