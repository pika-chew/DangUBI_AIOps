"""분석 결과를 AI 알람 채널에 올린다 (지시서 4.3).

메시지 형식은 코드가 만들고, 모델은 내용(원인·근거·명령어)만 채운다.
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
from app.models import Alert
from app.prompt import KST

SLACK_API = "https://slack.com/api"
HTTP_TIMEOUT_SECONDS = 10
# Slack 메시지 글자 수 한도(4만 자)보다 넉넉히 작게
MAX_TEXT_CHARS = 30_000
# 대상 이름으로 쓸 라벨 (앞에서부터 처음 있는 값)
TARGET_LABELS = ("instance", "node", "pod", "container", "job")
# 4단계(보조 경로)가 생기기 전까지는 모두 기본 경로(Alertmanager 알람)다
ROUTE_DEFAULT = "기본 경로"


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
    grafana_url: str,
) -> str:
    lines = _header(alerts)
    lines.append("")
    if analysis is not None:
        lines += _analysis_body(analysis)
    else:
        lines += _failure_body(alerts, error)
    lines.append("")
    lines.append(f"링크: <{grafana_url}|Grafana>")
    if bedrock is not None and (bedrock.input_tokens or bedrock.output_tokens):
        lines.append(
            f"_{_escape(bedrock.model_id)} · 입력 {bedrock.input_tokens:,} / 출력 {bedrock.output_tokens:,} 토큰_"
        )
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
    return [
        f"*[AI 분석] {_escape(first.name)} · {_escape(target)}*",
        f"선별: {ROUTE_DEFAULT} | 발생: {started} | 심각도: {_escape(severity)}",
    ]


def _analysis_body(analysis: Analysis) -> list[str]:
    lines = [f"*원인 후보* (확신도: {analysis.confidence})", _escape(analysis.cause)]
    if analysis.evidence:
        lines += ["", "*근거*", *(f"• {_escape(item)}" for item in analysis.evidence)]
    if analysis.commands:
        lines += ["", "*확인 명령어*"]
        # 설명이 "확인합니다."처럼 끝나면 "확인합니다.: 명령"이 되어 어색하므로 끝 마침표를 뗀다
        lines += [f"• {_escape(c.description.rstrip('. '))}: `{_code(c.command)}`" for c in analysis.commands]
    if analysis.missing:
        lines += ["", f"*부족한 자료*: {_escape(', '.join(analysis.missing))}"]
    return lines


def _failure_body(alerts: list[Alert], error: str | None) -> list[str]:
    lines = [f"*AI 분석 실패* ({_escape(error or '알 수 없는 오류')})"]
    annotations = alerts[0].annotations
    summary = annotations.get("summary") or annotations.get("description")
    if summary:
        lines.append(f"알람 요약: {_escape(summary[:500])}")
    return lines


def _target(alert: Alert) -> str:
    for name in TARGET_LABELS:
        if alert.labels.get(name):
            return alert.labels[name]
    return "-"


def _escape(text: str) -> str:
    # Slack 메시지에서 &, <, >는 링크·멘션 문법에 쓰이므로 바꿔 써야 그대로 보인다
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _code(command: str) -> str:
    # 코드 표시(`...`) 안에 `가 있으면 표시가 깨지므로 '로 바꾼다
    return _escape(command.replace("`", "'"))
