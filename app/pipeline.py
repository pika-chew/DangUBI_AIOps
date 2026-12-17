"""알람 묶음 1개를 분석하는 흐름.

ANALYSIS_MODE=holmes (2단계)
  - 알람 내용·런북으로 질문 글을 만들어 마스킹한 뒤 Holmes에 조사를 맡긴다 (Holmes가 직접 Prometheus·Loki 조회)
  - 답을 1단계와 같은 검사로 확인한다
  - 호출 실패, 시간 초과, 검사 실패 중 하나면 아래 1단계 방식(비상용)으로 전환하고 사유를 남긴다

ANALYSIS_MODE=basic (1단계 방식, Holmes 전환 시에도 이 흐름)
  1. 컨텍스트 수집 (Prometheus, Loki, 런북)
  2. 사용자 메시지 글 만들기
  3. 마스킹 (글 전체에 한 번)
  4. Bedrock 호출 (1회, 도구 없이)
  5. 답 검사 (형식, 위험 명령어 걸러내기)
  6. Slack 전송 (성공이든 실패든 올린다)
맨 앞에서 중복 방지를 확인한다. 30분 안에 같은 알람을 분석했으면 1~6을 건너뛰고
처음 올린 Slack 메시지에 반복 횟수만 고쳐 쓴다 (Bedrock 비용 0).
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.analysis import Analysis, ParseResult, parse_analysis
from app.bedrock import BedrockResult, converse, get_bedrock_client, get_system_prompt
from app.config import get_settings
from app.context import GroupContext, collect_context
from app.dedup import Reservation, dedup_key, get_dedup_store
from app.holmes_client import HolmesResult, build_ask, get_holmes_client, get_holmes_prompt, investigate
from app.masking import get_masker
from app.models import Alert, WebhookPayload
from app.prompt import build_user_message
from app.chart import fetch_chart
from app.slack import SlackResult, build_message, get_slack_client, post_message, update_message, with_repeat_footer

logger = logging.getLogger(__name__)


@dataclass
class AnalysisOutcome:
    """분석 1회의 결과."""

    group: GroupContext | None
    analysis: Analysis | None = None
    error: str | None = None  # 실패 사유 → Slack에 "AI 분석 실패(사유)"
    bedrock: BedrockResult | None = None  # 모델 이름·토큰 수 (메시지 하단 표시)
    masked: dict[str, int] = field(default_factory=dict)
    slack: SlackResult | None = None  # 전송(또는 반복 표시 수정) 결과
    repeat_count: int = 1  # 2 이상이면 반복 알람이라 분석하지 않았다
    method: str = "basic"  # 결과를 만든 방식: holmes(Holmes 조사) 또는 basic(1단계 방식)
    holmes: HolmesResult | None = None  # Holmes를 불렀으면 그 결과 (도구 수·토큰, 실패 사유)
    fallback_reason: str | None = None  # Holmes가 실패해 1단계 방식으로 전환했으면 그 사유


def analyze_group(payload: WebhookPayload, alerts: list[Alert], now: float | None = None) -> AnalysisOutcome:
    """웹훅 응답을 보낸 뒤 백그라운드에서 실행된다. 여기서 난 오류는 Alertmanager에 전달되지 않는다.

    now: 테스트에서 시각을 정할 때만 넘긴다 (유닉스 초).
    """
    group_key = payload.group_key
    now = time.time() if now is None else now
    key = dedup_key(group_key, alerts)
    log_base = {"group_key": group_key, "alertnames": sorted({alert.name for alert in alerts})}

    reservation = _reserve(key, now, log_base)
    if reservation is not None and not reservation.is_new:
        return _handle_repeat(key, reservation, now, log_base)

    logger.info("analysis started", extra={"fields": {**log_base, "alert_count": len(alerts)}})

    # 백그라운드 작업의 예외는 아무도 받아 주지 않으므로, 예상 못 한 오류도 여기서 잡아 실패로 남긴다
    try:
        outcome = _run_analysis(group_key, alerts, datetime.fromtimestamp(now, UTC))
    except Exception as exc:
        logger.exception("analysis crashed", extra={"fields": {"group_key": group_key}})
        outcome = AnalysisOutcome(group=None, error=f"내부 오류: {type(exc).__name__}")

    if outcome.error:
        logger.warning("analysis failed", extra={"fields": {"group_key": group_key, "reason": outcome.error}})

    # 분석에 실패해도 메시지는 올린다 (지시서 4.3: 버리지 않고 "AI 분석 실패(사유)")
    outcome.slack, text = _notify(group_key, alerts, outcome)
    if reservation is not None:
        _record_message(key, outcome, text, log_base)
    return outcome


def _reserve(key: str, now: float, log_base: dict) -> Reservation | None:
    """중복인지 확인하고 기록한다. 저장소 오류면 None (중복 방지 없이 분석한다. 알람을 놓치는 것보다 낫다)."""
    try:
        window = get_settings().dedup_window_minutes * 60
        return get_dedup_store().reserve(key, now, window)
    except Exception:
        logger.exception("dedup unavailable", extra={"fields": log_base})
        return None


def _handle_repeat(key: str, reservation: Reservation, now: float, log_base: dict) -> AnalysisOutcome:
    fields = {**log_base, "repeat_count": reservation.count}
    outcome = AnalysisOutcome(group=None, repeat_count=reservation.count)

    if reservation.ts is None:
        # 첫 분석이 아직 진행 중이다. 횟수만 올려 두면 첫 분석이 메시지를 올릴 때 반복 표시를 붙인다
        logger.info("repeat counted: first analysis in progress", extra={"fields": fields})
        return outcome

    outcome.slack = _update_repeat(reservation.channel, reservation.ts, reservation.text or "", reservation.count, now)
    fields.update(ok=outcome.slack.ok, error=outcome.slack.error)
    if outcome.slack.ok:
        logger.info("repeat updated", extra={"fields": fields})
    else:
        # 고치지 못해도 새 메시지를 올리지는 않는다. 횟수는 기록에 남아 다음 반복 때 반영된다
        logger.error("repeat update failed", extra={"fields": fields})
    return outcome


def _record_message(key: str, outcome: AnalysisOutcome, text: str, log_base: dict) -> None:
    try:
        store = get_dedup_store()
        if not outcome.slack.ok:
            # 고칠 메시지가 없으므로 기록을 지워 다음 웹훅 때 다시 분석하게 한다
            store.release(key)
            return
        # 분석이 실패했어도 "AI 분석 실패" 메시지가 올라갔으면 기록을 남긴다 (30분 동안 같은 실패를 반복하지 않는다)
        channel = get_settings().slack_channel_id
        count, last_seen = store.save_message(key, channel, outcome.slack.ts, text)
    except Exception:
        logger.exception("dedup record failed", extra={"fields": log_base})
        return

    if count > 1:
        # 분석하는 동안 같은 알람이 또 왔다. 올린 메시지에 바로 반복 표시를 붙인다
        outcome.repeat_count = count
        result = _update_repeat(channel, outcome.slack.ts, text, count, last_seen)
        logger.info("repeat updated", extra={"fields": {**log_base, "repeat_count": count, "ok": result.ok}})


def _update_repeat(channel: str, ts: str, text: str, count: int, last_seen: float) -> SlackResult:
    try:
        settings = get_settings()
        when = datetime.fromtimestamp(last_seen, tz=UTC)
        return update_message(
            get_slack_client(),
            settings.slack_bot_token.get_secret_value(),
            channel,
            ts,
            with_repeat_footer(text, count, when),
        )
    except Exception as exc:
        logger.exception("slack update crashed", extra={"fields": {"ts": ts}})
        return SlackResult(ok=False, error=f"내부 오류: {type(exc).__name__}")


def _notify(group_key: str, alerts: list[Alert], outcome: AnalysisOutcome) -> tuple[SlackResult, str]:
    """메시지를 올리고 (결과, 올린 메시지 JSON)을 돌려준다. 저장한 JSON은 반복 표시를 붙일 때 다시 쓴다."""
    text = ""
    try:
        settings = get_settings()
        now = datetime.now(UTC)
        chart = None
        try:
            chart = fetch_chart(get_holmes_client(), settings.prometheus_url, alerts[0], now)
        except Exception:
            # 차트는 덤이다. 실패해도 메시지는 차트 없이 나간다
            logger.exception("chart crashed", extra={"fields": {"group_key": group_key}})
        message = build_message(
            alerts,
            outcome.analysis,
            outcome.error,
            outcome.bedrock,
            holmes=outcome.holmes,
            fallback_reason=outcome.fallback_reason,
            chart=chart,
            grafana_url=settings.grafana_external_url,
            analyzed_at=now,
        )
        text = message.dumps()
        result = post_message(
            get_slack_client(), settings.slack_bot_token.get_secret_value(), settings.slack_channel_id, message
        )
    except Exception as exc:
        logger.exception("slack notify crashed", extra={"fields": {"group_key": group_key}})
        return SlackResult(ok=False, error=f"내부 오류: {type(exc).__name__}"), text

    fields = {"group_key": group_key, "ok": result.ok, "ts": result.ts, "error": result.error}
    if result.ok:
        logger.info("slack posted", extra={"fields": fields})
    else:
        # 토큰 만료(invalid_auth), 봇이 채널에 없음(not_in_channel) 등. 토큰 값은 남기지 않는다
        logger.error("slack post failed", extra={"fields": fields})
    return result, text


def _run_analysis(group_key: str, alerts: list[Alert], analyzed_at: datetime) -> AnalysisOutcome:
    """분석 방식을 고른다. holmes 모드에서 Holmes가 실패하면 1단계 방식으로 한 번 더 분석한다."""
    if get_settings().analysis_mode != "holmes":
        return _analyze(group_key, alerts)

    try:
        holmes_outcome = _investigate(group_key, alerts, analyzed_at)
    except Exception as exc:
        # Holmes 경로의 예상 못 한 오류도 전환 사유로 다룬다 (비상용 분석까지 막히지 않게)
        logger.exception("holmes crashed", extra={"fields": {"group_key": group_key}})
        holmes_outcome = AnalysisOutcome(group=None, method="holmes", error=f"내부 오류: {type(exc).__name__}")

    if holmes_outcome.error is None:
        return holmes_outcome

    logger.warning("analysis fallback", extra={"fields": {"group_key": group_key, "reason": holmes_outcome.error}})
    outcome = _analyze(group_key, alerts)
    outcome.holmes = holmes_outcome.holmes
    outcome.fallback_reason = holmes_outcome.error
    return outcome


def _investigate(group_key: str, alerts: list[Alert], analyzed_at: datetime) -> AnalysisOutcome:
    """Holmes 조사 1회. 실패하면 error가 채워진 결과를 돌려준다 (호출한 쪽이 1단계 방식으로 전환)."""
    settings = get_settings()

    # Holmes→Bedrock 요청은 LiteLLM이 마스킹하지만, Holmes 자체 로그에 원문이 남지 않게 여기서도 가린다
    ask = build_ask(
        alerts, settings.runbooks_dir, settings.context_max_alerts,
        analyzed_at=analyzed_at, prometheus_url=settings.prometheus_url, loki_url=settings.loki_url,
        facts_dir=settings.facts_dir,
    )
    masked_ask, masked = get_masker().mask(ask)

    result = investigate(get_holmes_client(), settings, get_holmes_prompt(), masked_ask)
    logger.info(
        "holmes called",
        extra={
            "fields": {
                "group_key": group_key,
                "ask_chars": len(masked_ask),
                "masked": masked,
                "latency_ms": result.latency_ms,
                "tool_calls": result.tool_calls,
                "tool_errors": result.tool_errors,
                # 어떤 도구를 썼는지는 조사 품질을 볼 때 필요하다 (도구 이름만, 인자·결과는 남기지 않는다)
                "tools": result.tool_names,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "cached_tokens": result.cached_tokens,
                "error": result.error,
            }
        },
    )
    outcome = AnalysisOutcome(group=None, method="holmes", holmes=result, masked=masked)
    if result.error:
        outcome.error = result.error
        return outcome

    parsed = parse_analysis(result.text)
    if parsed.error:
        _log_unparsed(group_key, "holmes", result.text, parsed)
        outcome.error = parsed.error
        return outcome

    # 데이터 조회에 한 번도 성공하지 않고 쓴 답은 근거가 없다. 1단계의 "자료 없으면 낮음" 규칙과 같다
    confidence_capped = result.tool_calls - result.tool_errors <= 0 and parsed.analysis.confidence != "낮음"
    if confidence_capped:
        parsed.analysis.confidence = "낮음"

    _log_parsed(group_key, "holmes", parsed, confidence_capped)
    outcome.analysis = parsed.analysis
    return outcome


def _analyze(group_key: str, alerts: list[Alert]) -> AnalysisOutcome:
    settings = get_settings()

    group = collect_context(alerts, settings)
    _log_context_summary(group_key, group)

    # 마스킹은 다 만든 글에 마지막으로 한 번 적용한다. 이 아래로는 마스킹된 글만 쓴다
    masked_text, masked = get_masker().mask(build_user_message(group))

    result = converse(get_bedrock_client(), settings, get_system_prompt(), masked_text)
    logger.info(
        "bedrock called",
        extra={
            "fields": {
                "group_key": group_key,
                "model": result.model_id,
                "prompt_chars": len(masked_text),
                "masked": masked,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "latency_ms": result.latency_ms,
                "stop_reason": result.stop_reason,
                "error": result.error,
            }
        },
    )
    if result.error:
        return AnalysisOutcome(group=group, error=result.error, bedrock=result, masked=masked)

    parsed = parse_analysis(result.text)
    if parsed.error:
        _log_unparsed(group_key, "basic", result.text, parsed)
        return AnalysisOutcome(group=group, error=parsed.error, bedrock=result, masked=masked)

    # 프롬프트로 지시해도 모델이 자료 없이 "높음"을 줄 때가 있다(실제로 확인함).
    # 메트릭·로그가 하나도 없으면 코드가 확신도를 "낮음"으로 내린다
    confidence_capped = not _has_evidence(group) and parsed.analysis.confidence != "낮음"
    if confidence_capped:
        parsed.analysis.confidence = "낮음"

    # 수집 실패는 코드가 이미 알고 있으므로 missing에 직접 넣는다 (모델이 빈 배열로 둔 적이 있다).
    # 모델이 적은 항목은 그 뒤에 이어 붙인다
    gaps = _collection_gaps(group)
    parsed.analysis.missing = gaps + [item for item in parsed.analysis.missing if item not in gaps]

    _log_parsed(group_key, "basic", parsed, confidence_capped)
    return AnalysisOutcome(group=group, analysis=parsed.analysis, bedrock=result, masked=masked)


# 형식이 깨진 답의 원인을 볼 수 있게 남기는 앞뒤 길이 (원문 전체는 남기지 않는다)
UNPARSED_SNIPPET_CHARS = 200


def _log_unparsed(group_key: str, method: str, text: str, parsed: ParseResult) -> None:
    """형식 검사에 떨어진 답의 앞뒤 일부와 실패 위치를 남긴다. 답은 마스킹된 자료로 만든 글이다."""
    logger.warning(
        "analysis unparsed",
        extra={
            "fields": {
                "group_key": group_key,
                "method": method,
                "error": parsed.error,
                "detail": parsed.detail,
                "answer_chars": len(text),
                "head": text[:UNPARSED_SNIPPET_CHARS],
                "tail": text[-UNPARSED_SNIPPET_CHARS:] if len(text) > UNPARSED_SNIPPET_CHARS else "",
            }
        },
    )


def _log_parsed(group_key: str, method: str, parsed: ParseResult, confidence_capped: bool) -> None:
    logger.info(
        "analysis parsed",
        extra={
            "fields": {
                "group_key": group_key,
                "method": method,
                "confidence": parsed.analysis.confidence,
                "confidence_capped": confidence_capped,
                "evidence": len(parsed.analysis.evidence),
                "commands": len(parsed.analysis.commands),
                # 걸러낸 명령어가 자주 생기면 시스템 프롬프트를 손봐야 한다는 신호다
                "blocked_commands": len(parsed.blocked_commands),
                "missing": len(parsed.analysis.missing),
            }
        },
    )


def _has_evidence(group: GroupContext) -> bool:
    """메트릭 시계열이나 로그 줄이 하나라도 있으면 True."""
    return any(ctx.metrics.series or ctx.logs.lines for ctx in group.alerts)


def _collection_gaps(group: GroupContext) -> list[str]:
    """가져오지 못한 자료 목록. 알람이 여러 개면 어느 알람인지 앞에 붙인다."""
    gaps = []
    for ctx in group.alerts:
        prefix = f"{ctx.alert.name}({ctx.alert.labels.get('instance', '')}) " if len(group.alerts) > 1 else ""
        if ctx.metrics.error:
            gaps.append(f"{prefix}메트릭: 에이전트 조회 실패")
        if ctx.logs.error:
            gaps.append(f"{prefix}로그: 에이전트 조회 실패")
        elif ctx.logs.skipped_reason:
            gaps.append(f"{prefix}로그: 알람 라벨로 대상을 좁힐 수 없어 조회 생략")
        if ctx.runbook.content is None:
            gaps.append(f"{prefix}런북 없음")
    # 같은 문구는 한 번만 (알람 1개일 때 접두어가 없어 겹칠 일은 없지만 안전하게)
    return list(dict.fromkeys(gaps))


def _log_context_summary(group_key: str, group: GroupContext) -> None:
    # 개수와 실패 사유만 남긴다. 로그 원문·라벨 값은 마스킹 전이라 남기지 않는다 (지시서 4.5)
    for ctx in group.alerts:
        logger.info(
            "context collected",
            extra={
                "fields": {
                    "group_key": group_key,
                    "alertname": ctx.alert.name,
                    "metric_series": len(ctx.metrics.series),
                    "metric_total_series": ctx.metrics.total_series,
                    "metric_error": ctx.metrics.error,
                    "log_lines": len(ctx.logs.lines),
                    "log_skipped": ctx.logs.skipped_reason,
                    "log_error": ctx.logs.error,
                    "runbook": ctx.runbook.source,
                }
            },
        )
    if group.omitted:
        logger.info("context omitted", extra={"fields": {"group_key": group_key, "omitted": group.omitted}})
