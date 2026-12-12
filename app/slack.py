"""분석 결과를 AI 알람 채널에 올린다 (지시서 4.3).

메시지 형식은 코드가 만들고, 모델은 내용(원인·근거·명령어)만 채운다.
결론(원인 후보)을 먼저 두고, 섹션은 인용(>)의 세로 막대로 묶고, 부가 정보(모델·토큰)는 하단에 작게 둔다.
분석에 실패해도 메시지를 버리지 않고 알람 요약과 "AI 분석 실패(사유)"를 올린다.

Bot Token으로 Slack Web API(chat.postMessage)를 부른다. 반복 알람 때 chat.update로
같은 메시지를 고치려면 메시지 ID(ts)가 필요해서 Incoming Webhook이 아니라 Bot Token을 쓴다.
"""

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

import httpx

from app.analysis import Analysis
from app.bedrock import BedrockResult
from app.holmes_client import HolmesResult
from app.models import Alert
from app.prompt import KST

SLACK_API = "https://slack.com/api"
HTTP_TIMEOUT_SECONDS = 10
# Slack 메시지 글자 수 한도(4만 자)보다 넉넉히 작게
MAX_TEXT_CHARS = 30_000
# 대상 이름으로 쓸 라벨 (앞에서부터 처음 있는 값).
# K8s 알람은 instance가 수집기 주소(kube-state-metrics...)라서 의미가 없으므로 K8s 객체 이름을 먼저 쓴다
K8S_OBJECT_LABELS = ("pod", "deployment", "statefulset", "daemonset", "persistentvolumeclaim", "job_name", "cronjob")
HOST_LABELS = ("node", "instance", "job")
# 4단계(보조 경로)가 생기기 전까지는 모두 기본 경로(Alertmanager 알람)다
ROUTE_DEFAULT = "기본 경로"
# 심각도 표시 (알람 라벨 severity). 목록에 없는 값은 흰 원
SEVERITY_ICONS = {"critical": "🚨", "warning": "⚠️", "info": "📢"}
# 하단의 "Holmes 실패(사유)"에 넣을 사유 최대 길이 (긴 오류 문구로 하단이 길어지지 않게)
MAX_FALLBACK_REASON_CHARS = 60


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


def build_message(
    alerts: list[Alert],
    analysis: Analysis | None,
    error: str | None,
    bedrock: BedrockResult | None,
    holmes: HolmesResult | None = None,
    fallback_reason: str | None = None,
) -> str:
    """holmes·fallback_reason은 2단계 표시용이다. 둘 다 없으면(basic 모드) 1단계와 같은 메시지가 나온다."""
    lines = _header(alerts)
    lines.append("")
    if analysis is not None:
        lines += _analysis_body(analysis)
    else:
        lines += _failure_body(alerts, error)
    footer = _footer(bedrock, holmes, fallback_reason)
    if footer:
        lines += ["", f"_{footer}_"]
    return "\n".join(lines)[:MAX_TEXT_CHARS]


def post_message(client: httpx.Client, token: str, channel: str, text: str) -> SlackResult:
    """chat.postMessage로 보낸다. 실패해도 예외를 던지지 않고 사유를 돌려준다 (토큰은 사유에 넣지 않는다)."""
    return _call(
        client,
        token,
        "chat.postMessage",
        {
            "channel": channel,
            "text": text,
            "mrkdwn": True,
            # 링크 미리보기(Grafana 화면 등)를 펼치지 않는다
            "unfurl_links": False,
            "unfurl_media": False,
        },
    )


def update_message(client: httpx.Client, token: str, channel: str, ts: str, text: str) -> SlackResult:
    """이미 올린 메시지(channel + ts)의 글을 바꾼다. 반복 알람 때 새 메시지 대신 쓴다."""
    return _call(client, token, "chat.update", {"channel": channel, "ts": ts, "text": text})


def with_repeat_footer(text: str, count: int, last_seen: datetime) -> str:
    """처음 올린 글 끝에 반복 횟수를 붙인다. 원래 글은 그대로 두므로 매번 처음 글에서 다시 만든다."""
    last = last_seen.astimezone(KST).strftime("%H:%M KST")
    footer = f"_🔁 반복 {count}회 · 마지막 {last}_"
    return text[: MAX_TEXT_CHARS - len(footer) - 1] + "\n" + footer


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
        return SlackResult(ok=False, error=str(body.get("error", "unknown_error")))
    return SlackResult(ok=True, ts=body.get("ts"))


# ---------- 메시지 조각 ----------


def _header(alerts: list[Alert]) -> list[str]:
    first = alerts[0]
    target = _target(first)
    if len(alerts) > 1:
        target = f"{target} 외 {len(alerts) - 1}건"
    started = first.starts_at.astimezone(KST).strftime("%Y-%m-%d %H:%M KST")
    severity = first.labels.get("severity", "-")
    icon = SEVERITY_ICONS.get(severity, "⚪")
    return [
        f"{icon} *[AI 분석] {_escape(first.name)} · {_escape(target)}*",
        f"발생 : {started} / 심각도 : {_escape(severity)} / 선별 : {ROUTE_DEFAULT}",
    ]


def _analysis_body(analysis: Analysis) -> list[str]:
    sections = [[f"*원인 후보* · 확신도 {analysis.confidence}", _escape(analysis.cause)]]
    if analysis.evidence:
        sections.append(["*근거*", *(f"• {_escape(item)}" for item in analysis.evidence)])
    if analysis.commands:
        lines = ["*확인 명령어*"]
        for c in analysis.commands:
            # 설명이 "확인합니다."처럼 끝나면 어색하므로 끝 마침표를 떼고, 명령어는 다음 줄에 둔다 (길어도 읽기 쉽게)
            lines += [f"• {_escape(c.description.rstrip('. '))}", f"  `{_code(c.command)}`"]
        sections.append(lines)
    if analysis.missing:
        sections.append(["*부족한 자료*", *(f"• {_escape(item)}" for item in analysis.missing)])
    return _quote_sections(sections)


def _failure_body(alerts: list[Alert], error: str | None) -> list[str]:
    lines = [f"*AI 분석 실패* ({_escape(error or '알 수 없는 오류')})"]
    annotations = alerts[0].annotations
    summary = annotations.get("summary") or annotations.get("description")
    if summary:
        lines.append(f"알람 요약: {_escape(summary[:500])}")
    return _quote_sections([lines])


def _quote_sections(sections: list[list[str]]) -> list[str]:
    """섹션마다 인용(>)으로 묶는다. Slack에서 왼쪽에 세로 막대가 생기고, 빈 줄로 섹션이 나뉜다."""
    lines: list[str] = []
    for index, section in enumerate(sections):
        if index:
            lines.append("")
        lines += [f"> {line}" for line in section]
    return lines


def _footer(bedrock: BedrockResult | None, holmes: HolmesResult | None, fallback_reason: str | None) -> str:
    """메시지 하단: 분석 방식, 모델, 토큰 수 (지시서 4.3).

    - Holmes 조사: "Holmes 조사 · 도구 N회 · 입력 … / 출력 … 토큰"
    - 전환: "Holmes 실패(사유) → 기본 분석 · <모델> · 입력 … / 출력 … 토큰"
    - basic 모드: "<모델> · 입력 … / 출력 … 토큰" (1단계와 같다)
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


def _tokens(input_tokens: int, output_tokens: int) -> str:
    return f"입력 {input_tokens:,} / 출력 {output_tokens:,} 토큰"


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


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


def _code(command: str) -> str:
    # 코드 표시(`...`) 안에 `가 있으면 표시가 깨지므로 '로 바꾼다
    return _escape(command.replace("`", "'"))
