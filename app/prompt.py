"""모은 자료(GroupContext)를 Bedrock에 보낼 사용자 메시지 글로 만든다.

여기서 만든 글은 아직 마스킹 전이다. pipeline이 이 글 전체를 마스킹한 뒤 Bedrock에 보낸다.

글이 max_chars를 넘으면 오래된 로그부터 줄인다. 로그가 대부분의 길이를 차지하고,
최근 로그가 알람과 더 관련이 깊기 때문이다.
"""

from datetime import datetime, timedelta, timezone

from app.context import AlertContext, GroupContext
from app.context.loki import LogLine
from app.context.prometheus import MetricContext, SeriesSummary

# 한국은 서머타임이 없어 고정 시차로 충분하다 (시간대 데이터가 없는 환경에서도 동작)
KST = timezone(timedelta(hours=9), "KST")
MAX_PROMPT_CHARS = 60_000
MAX_ANNOTATION_CHARS = 500
# 알람이 어떤 대상인지 보여 줄 때 뺄 라벨 (에이전트 내부용이거나 이미 제목에 있음)
HIDDEN_LABELS = {"alertname", "ai_analyze"}
# 로그 한 줄이 어느 스트림인지 보여 줄 라벨 (앞에서부터 최대 2개)
STREAM_LABELS = ("pod", "container", "unit", "service", "component", "node")
# 수집 실패 표시. 모델이 에이전트의 조회 실패(예: Loki 연결 오류)를 알람 대상의 장애로 착각한 적이 있어,
# 누구의 문제인지 글에 분명히 적는다
AGENT_FETCH_FAILED = "에이전트가 가져오지 못함 (분석 에이전트의 조회 문제이며 알람 대상의 상태와 무관)"


def build_user_message(group: GroupContext, max_chars: int = MAX_PROMPT_CHARS) -> str:
    # 알람마다 남길 로그 줄 수. 처음엔 전부, 길이가 넘으면 가장 많이 남은 알람부터 줄인다
    keep = [len(ctx.logs.lines) for ctx in group.alerts]
    while True:
        text = _render(group, keep)
        if len(text) <= max_chars or not any(keep):
            break
        largest = max(range(len(keep)), key=lambda i: keep[i])
        keep[largest] -= max(1, keep[largest] // 5)  # 한 번에 20%씩 줄인다

    if len(text) > max_chars:
        # 로그를 다 빼도 넘으면(설명·런북이 아주 긴 경우) 뒤를 자른다
        text = text[: max_chars - 20] + "\n...(이하 생략)"
    return text


def _render(group: GroupContext, keep: list[int]) -> str:
    parts = []
    if group.omitted:
        parts.append(f"이 묶음에는 알람이 {len(group.alerts) + group.omitted}건 있으며, 앞의 {len(group.alerts)}건만 자료를 모았습니다.")
    for index, (ctx, kept) in enumerate(zip(group.alerts, keep, strict=True), start=1):
        parts.append(_render_alert(index, ctx, kept))
    parts.append(_render_runbooks(group.alerts))
    return "\n\n".join(parts)


def _render_alert(index: int, ctx: AlertContext, kept_logs: int) -> str:
    alert = ctx.alert
    labels = ", ".join(f"{k}={v}" for k, v in sorted(alert.labels.items()) if k not in HIDDEN_LABELS)
    lines = [
        f"# 알람 {index}: {alert.name}",
        f"- 발생: {_kst(alert.starts_at)}",
        f"- 라벨: {labels or '(없음)'}",
    ]
    for key, value in sorted(alert.annotations.items()):
        lines.append(f"- {key}: {value[:MAX_ANNOTATION_CHARS]}")
    lines.append(f"- 자료 조회 범위: {_kst(ctx.start)} ~ {_kst(ctx.end)}")
    lines += ["", "## 메트릭", *_render_metrics(ctx.metrics)]
    lines += ["", "## 로그", *_render_logs(ctx, kept_logs)]
    return "\n".join(lines)


def _render_metrics(metrics: MetricContext) -> list[str]:
    if metrics.expr:
        lines = [f"PromQL: {metrics.expr}"]
    else:
        lines = []
    if metrics.error:
        return [*lines, f"{AGENT_FETCH_FAILED}: {metrics.error}"]
    if not metrics.series:
        return [*lines, "결과 없음 (조회 범위에서 조건을 만족한 값이 없음)"]
    lines += [_render_series(series) for series in metrics.series]
    hidden = metrics.total_series - len(metrics.series)
    if hidden > 0:
        lines.append(f"- 그 밖에 같은 조건을 넘은 시계열 {hidden}개 생략")
    return lines


def _render_series(series: SeriesSummary) -> str:
    tag = "[알람 대상]" if series.is_alert_target else "[다른 대상]"
    labels = ", ".join(f'{k}="{v}"' for k, v in sorted(series.labels.items()))
    trend = ", ".join(_number(v) for v in series.trend)
    return (
        f"- {tag} {{{labels}}} 최소 {_number(series.min)} / 최대 {_number(series.max)} / 마지막 {_number(series.last)}\n"
        f"  흐름(오래된 → 최근): {trend}"
    )


def _render_logs(ctx: AlertContext, kept: int) -> list[str]:
    logs = ctx.logs
    if logs.skipped_reason:
        return [f"에이전트가 조회하지 않음: {logs.skipped_reason}"]
    lines = [f"셀렉터: {logs.selector}"]
    if logs.error:
        return [*lines, f"{AGENT_FETCH_FAILED}: {logs.error}"]
    if not logs.lines:
        return [*lines, "조회 범위에 로그 없음"]

    shown = logs.lines[len(logs.lines) - kept :] if kept else []
    dropped = len(logs.lines) - len(shown)
    if dropped:
        lines.append(f"(길이 제한으로 오래된 로그 {dropped}줄 생략)")
    lines += ["```", *(_render_log_line(log) for log in shown), "```"]
    return lines


def _render_log_line(log: LogLine) -> str:
    stream = [f"{name}={log.stream[name]}" for name in STREAM_LABELS if name in log.stream][:2]
    prefix = f"[{' '.join(stream)}] " if stream else ""
    # 로그 안의 줄바꿈은 한 줄로 합친다 (줄 단위로 읽히도록)
    text = log.line.replace("\r", " ").replace("\n", " ⏎ ")
    return f"{log.time.astimezone(KST):%H:%M:%S} {prefix}{text}"


def _render_runbooks(alerts: list[AlertContext]) -> str:
    # 같은 런북을 여러 알람이 쓰면 한 번만 넣는다
    seen: dict[str, list[str]] = {}
    contents: dict[str, str] = {}
    failures = []
    for ctx in alerts:
        runbook = ctx.runbook
        if runbook.content is None:
            failures.append(f"{ctx.alert.name}: {runbook.error}")
            continue
        seen.setdefault(runbook.source, []).append(ctx.alert.name)
        contents[runbook.source] = runbook.content

    parts = []
    for source, names in seen.items():
        used_by = ", ".join(sorted(set(names)))
        parts.append(f"# 런북: {source} (해당 알람: {used_by})\n{contents[source].strip()}")
    for failure in sorted(set(failures)):
        parts.append(f"# 런북 없음\n{failure}")
    return "\n\n".join(parts)


def _kst(moment: datetime) -> str:
    return moment.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S KST")


def _number(value: float) -> str:
    # 7.0 → "7", 7.1235 → "7.1235", 8123456789.0 → "8123456789" (큰 값도 자릿수를 잃지 않게)
    if value != value or value in (float("inf"), float("-inf")):  # NaN, 무한대
        return str(value)
    return f"{value:.4f}".rstrip("0").rstrip(".")
