"""Holmes 답을 사례의 정답과 비교해 자동으로 채점한다. 외부 호출이 없어 결과가 항상 같다.

LLM으로 채점하지 않는다: 돈이 들고 판정이 흔들린다. 자동으로 보기 어려운 "원인이 맞나"는
결과 표에 원인 문장을 그대로 남겨 사람이 판정한다.

항목 (None = 이 사례에서는 보지 않음):
- format: 운영과 같은 검사(parse_analysis)를 통과하나
- times: 사건 시각은 답지와 비교하고, 명시된 조회 범위는 재현 평가의 조회 한도와 비교한다
- amounts: 원인·근거에 나온 용량(GB·MB·TB)이 정답 범위 안인가
- mention: 꼭 나와야 할 말이 모두 나왔나
- forbidden: 나오면 안 되는 말(실제로 틀렸던 표현)이 없나
- confidence: 확신도가 상한 이하인가
- commands: 걸러진(상태를 바꾸는) 명령어가 없나
- lookahead: 도구 조회가 분석 시각 이후(미래)를 보지 않았나. 재현 평가에서 미래 자료를 보면
  운영에서는 얻을 수 없는 근거로 점수가 좋아진다. 조회 인자 기록이 없는 옛 결과는 보지 않음.
  시각 고정 프록시(evals/clamp_proxy.py)를 켠 실행은 미래 자료가 오지 않으므로 참고 항목이 되고
  "전 항목 통과"에 넣지 않는다 (운영은 알람 직후에 분석하므로 이 습관이 문제가 되지 않는다)
"""

import re
from dataclasses import dataclass, field
from typing import Protocol
from datetime import UTC, datetime, timedelta, timezone

from app.analysis import Analysis, parse_analysis
from evals.case import Case

KST = timezone(timedelta(hours=9))
CHECK_NAMES = ("format", "times", "amounts", "mention", "forbidden", "confidence", "commands", "lookahead")
# 조회 끝이 분석 시각보다 이만큼까지 늦은 것은 허용한다 (분 단위 반올림)
LOOKAHEAD_TOLERANCE = timedelta(minutes=1)
# 시각을 받지 않고 항상 "지금"을 조회하는 도구 (Holmes 0.49.0)
NOW_ONLY_TOOLS = {"execute_prometheus_instant_query"}
# 시각을 받는 조회 도구. 여기에 없는 도구(TodoWrite 등)는 보지 않는다
WINDOW_TOOLS = {"execute_prometheus_range_query", "grafana_loki_query"}
CONFIDENCE_ORDER = {"낮음": 0, "보통": 1, "높음": 2}
# 앞뒤가 숫자가 아닌 H:MM / HH:MM (12-13 같은 날짜, 10:35:00의 초는 시각으로 보지 않는다).
# "11:18~12:18 UTC"처럼 범위 뒤에 붙은 시간대는 두 시각 모두에 적용한다. 시간대가 없으면 지시문대로 KST로 본다.
# 범위는 ~, -, →로 잇고, 끝 시각 앞에 날짜가 끼기도 한다 ("10:33→10:42 UTC", "17:59~12-12 00:14 UTC")
_RANGE_SEP = r"(?:[~\-–→]|->)"
_DATE = r"(?:\d{4}-)?\d{1,2}-\d{1,2}\s+"
_HH_MM = r"(?<![\d:])(?:[01]?\d|2[0-3]):[0-5]\d(?![\d:])"
TIME_IN_TEXT = re.compile(
    rf"(?P<start>{_HH_MM})(?:\s*{_RANGE_SEP}\s*(?:{_DATE})?(?P<end>{_HH_MM}))?(?:\s*\(?\s*(?P<tz>UTC|KST|Z)(?![A-Za-z]))?"
)
# 시각 나열에 쓰는 구분 ("04:27, 04:37", "04:27과 04:37", "04:27 및 04:37")
LIST_SEP = re.compile(r"\s*(?:,|、|과|와|및)\s*")
# 사건 주장과 섞이지 않도록 조회 범위만 적은 근거를 별도로 채점한다.
_QUERY_CLOCK = r"(?:[01]?\d|2[0-3]):[0-5]\d"
_QUERY_DATETIME = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?"
_QUERY_POINT = rf"(?:{_QUERY_DATETIME}|{_QUERY_CLOCK})(?:\s+(?:UTC|KST))?"
QUERY_TIME_LINE = re.compile(
    rf"\s*(?:[-*]\s*)?조회\s*(?:범위|구간|기간|시작|종료)\s*"
    rf"(?:\((?P<tz>UTC|KST)\))?\s*[:：]\s*(?P<start>{_QUERY_POINT})"
    rf"(?:\s*[~–-]\s*(?P<end>{_QUERY_POINT}))?\s*\.?\s*"
)
# 문장 안의 조회 범위: "조회 범위(06:18~22:55 UTC)", "조회 범위(12-11 17:59~12-12 00:14 UTC)",
# "조회 범위 UTC: 23:50~00:14", "조회 범위 UTC 22:53~04:53", "조회 범위(UTC): 17:59~00:14 전체에서",
# "조회 범위 2026-12-11T17:59:48Z ~ 2026-12-12T00:14:48Z"
QUERY_TIME_INLINE = re.compile(
    rf"조회\s*(?:범위|구간|기간)(?:\s*(?:시작|종료))?\s*(?:\(?\s*(?P<tz>UTC|KST)\s*\)?\s*[:：]?\s*|\(\s*|(?=\d))"
    rf"(?:{_DATE})?(?P<start>{_QUERY_POINT})"
    rf"(?:\s*{_RANGE_SEP}\s*(?:{_DATE})?(?P<end>{_QUERY_POINT}))?"
)
# 2.7GB, 14 GiB, 2,700MB, 1.2 TB. 뒤에 영문이 붙으면(GBps 등) 제외. 한글 조사(가, 를)는 붙어도 된다.
# 초당 속도(2 MB/s)는 용량이 아니므로 뺀다
AMOUNT_IN_TEXT = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(TB|TiB|GB|GiB|G|MB|MiB)(?![A-Za-z])(?!\s*/\s*(?:s|초))"
)
UNIT_TO_GB = {"TB": 1000, "TiB": 1024, "GB": 1, "GiB": 1, "G": 1, "MB": 0.001, "MiB": 0.001}
UTC_TO_KST_MIN = 9 * 60


class ToolQuery(Protocol):
    """app.holmes_client.ToolQuery 모양. 옛 운영 체크아웃으로 돌려도 import 없이 쓰도록 모양만 맞춘다."""

    tool: str
    status: str
    end: str | None


@dataclass
class Check:
    passed: bool | None  # None: 보지 않음
    detail: str = ""


@dataclass
class CaseScore:
    case_id: str
    checks: dict[str, Check] = field(default_factory=dict)
    cause: str = ""  # 사람이 원인 판정을 하도록 남긴다
    confidence: str = ""
    error: str | None = None  # 형식 오류나 Holmes 실패 사유
    reference: frozenset[str] = frozenset()  # 표에는 보이지만 "전 항목 통과"에 넣지 않는 항목

    @property
    def passed(self) -> bool:
        return all(check.passed is not False for name, check in self.checks.items() if name not in self.reference)


def score(
    case: Case,
    text: str | None,
    error: str | None = None,
    tool_queries: list[ToolQuery] | None = None,
    *,
    clamped: bool = False,
) -> CaseScore:
    """Holmes 최종 답변을 채점한다. 파싱할 수 없으면 형식만 실패로 기록한다.

    tool_queries가 None이면(조회 인자를 남기지 않던 옛 결과) 미래 조회는 보지 않는다.
    clamped면(시각 고정 프록시를 켠 실행) 미래 조회는 참고 항목이다.
    """
    result = CaseScore(case_id=case.id, reference=frozenset({"lookahead"}) if clamped else frozenset())
    parsed = parse_analysis(text) if text is not None else None
    if parsed is None or parsed.analysis is None:
        result.error = (parsed.error if parsed else error) or "답 없음"
        result.checks = {name: Check(None) for name in CHECK_NAMES}
        result.checks["format"] = Check(False, result.error)
        return result

    analysis = parsed.analysis
    result.cause = analysis.cause
    result.confidence = analysis.confidence
    claims = "\n".join([analysis.cause, *analysis.evidence])  # 시각·용량은 주장(원인·근거)에서만 본다
    everything = "\n".join([claims, *analysis.missing])  # 언급 여부는 부족한 자료까지 본다

    result.checks = {
        "format": Check(True),
        "times": check_times(case, claims),
        "amounts": check_amounts(case, claims),
        "mention": check_mention(case, everything),
        "forbidden": check_forbidden(case, everything),
        "confidence": check_confidence(case, analysis),
        "commands": Check(not parsed.blocked_commands, f"걸러짐 {len(parsed.blocked_commands)}개" if parsed.blocked_commands else ""),
        "lookahead": check_lookahead(case, tool_queries),
    }
    return result


def allowed_times(case: Case) -> list[str]:
    """사건 주장에 쓸 수 있는 시각을 KST HH:MM으로 돌려준다."""
    return [
        *(event.at for event in case.truth.events),
        *(_kst(alert.starts_at) for alert in case.alerts),
        _kst(case.analyzed_at),
        *case.checks.extra_times,
    ]


def find_times(text: str) -> list[tuple[int, str]]:
    """답에 나온 시각을 (KST 기준 분, 원래 표기) 목록으로. UTC로 적힌 시각은 KST로 바꿔 본다."""
    matches = list(TIME_IN_TEXT.finditer(text))
    # "04:27, 04:37, 04:53 UTC"처럼 쉼표로 나열한 시각은 끝에 붙은 시간대를 모두 따른다
    zones = [match.group("tz") for match in matches]
    for index in range(len(matches) - 2, -1, -1):
        between = text[matches[index].end() : matches[index + 1].start()]
        if zones[index] is None and LIST_SEP.fullmatch(between):
            zones[index] = zones[index + 1]
    found = []
    for match, tz in zip(matches, zones, strict=True):
        for value in (match.group("start"), match.group("end")):
            if value is None:
                continue
            minutes = _minutes(value)
            if tz in ("UTC", "Z"):
                minutes = (minutes + UTC_TO_KST_MIN) % (24 * 60)
                label = f"{value} UTC(KST {minutes // 60:02d}:{minutes % 60:02d})"
            else:
                label = f"{int(value.split(':')[0]):02d}:{value.split(':')[1]}"
            found.append((minutes, label))
    return found


def check_times(case: Case, text: str) -> Check:
    events = []
    query_times = []
    for line in text.splitlines():
        query = QUERY_TIME_LINE.fullmatch(line)
        matches = [query] if query else QUERY_TIME_INLINE.finditer(line)
        if not query:
            events.extend(find_times(QUERY_TIME_INLINE.sub("", line)))
        for match in matches:
            end = match.group("end")
            end_zone = end.split()[-1] if end else None
            default_zone = match.groupdict().get("tz") or (end_zone if end_zone in {"UTC", "KST"} else None)
            for value in (match.group("start"), end):
                if value:
                    query_times.append((value, default_zone))
    if not events and not query_times:
        return Check(None, "시각 없음")

    allowed = [_minutes(value) for value in allowed_times(case)]
    tolerance = case.checks.time_tolerance_min
    wrong = [label for minutes, label in events if not any(_gap(minutes, ok) <= tolerance for ok in allowed)]
    end = case.analyzed_at_utc
    windows = [(min(alert.starts_at, end) - timedelta(hours=6), end) for alert in case.alerts]
    outside = [value for value, zone in query_times if not any(
        _query_time_in_window(value, zone, start, end) for start, end in windows
    )]

    details = []
    if wrong:
        details.append("근거 없는 사건 시각: " + ", ".join(dict.fromkeys(wrong)))
    if outside:
        details.append("조회 범위 밖 시각: " + ", ".join(dict.fromkeys(outside)))
    return Check(not details, " / ".join(details))


def _query_time_in_window(value: str, default_zone: str | None, start: datetime, end: datetime) -> bool:
    parts = value.split()
    zone = UTC if (parts[-1] if len(parts) > 1 else default_zone) == "UTC" else KST
    clock = parts[0]
    if "T" in clock:
        try:
            point = datetime.fromisoformat(clock)
        except ValueError:
            return False
        if point.tzinfo is None:
            point = point.replace(tzinfo=zone)
        return start <= point <= end

    # 날짜가 없는 HH:MM은 조회 범위 안에 해당 분이 한 번이라도 있어야 한다.
    first = start.astimezone(zone).replace(second=0, microsecond=0)
    offset = (_minutes(clock) - first.hour * 60 - first.minute) % (24 * 60)
    return first + timedelta(minutes=offset) <= end


def check_lookahead(case: Case, queries: list[ToolQuery] | None) -> Check:
    if queries is None:
        return Check(None, "조회 기록 없음")
    limit = case.analyzed_at_utc + LOOKAHEAD_TOLERANCE
    found = []
    for query in queries:
        if query.tool in NOW_ONLY_TOOLS:
            # 실패한 즉시 조회는 받은 자료가 없으니 미래를 본 것이 아니다
            if query.status == "success":
                found.append(f"{query.tool} (항상 현재 시각 조회)")
            continue
        if query.tool not in WINDOW_TOOLS:
            continue
        end = _absolute(query.end)
        if end is None:
            found.append(f"{query.tool} 끝 {query.end or '없음'} (현재 시각 기준)")
        elif end > limit:
            found.append(f"{query.tool} 끝 {end.strftime('%H:%M:%S')} UTC")
    if not found:
        return Check(True)
    return Check(False, f"분석 시각 {case.analyzed_at_utc.strftime('%H:%M:%S')} UTC 이후 조회: " + ", ".join(dict.fromkeys(found)))


def _absolute(value: str | None) -> datetime | None:
    """RFC3339 시각만 절대 시각으로 본다. 없거나 상대 초(-3600)면 Holmes가 지금 기준으로 계산하므로 None."""
    if not value or not re.match(r"\d{4}-\d{2}-\d{2}T", value):
        return None
    try:
        point = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (point if point.tzinfo else point.replace(tzinfo=UTC)).astimezone(UTC)


def check_amounts(case: Case, text: str) -> Check:
    if not case.checks.amounts_gb:
        return Check(None)
    found = [(float(number.replace(",", "")) * UNIT_TO_GB[unit], f"{number}{unit}") for number, unit in AMOUNT_IN_TEXT.findall(text)]
    if not found:
        return Check(None, "용량 없음")
    wrong = [label for value, label in found if not any(low <= value <= high for low, high, _ in case.checks.amounts_gb)]
    if wrong:
        return Check(False, "범위 밖 용량: " + ", ".join(dict.fromkeys(wrong)))
    return Check(True)


def check_mention(case: Case, text: str) -> Check:
    if not case.checks.must_mention:
        return Check(None)
    missing = [pattern for pattern in case.checks.must_mention if not re.search(pattern, text, re.IGNORECASE)]
    return Check(not missing, "빠짐: " + " / ".join(missing) if missing else "")


def check_forbidden(case: Case, text: str) -> Check:
    if not case.checks.must_not_mention:
        return Check(None)
    hits = []
    for pattern in case.checks.must_not_mention:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            hits.append(match.group(0))
    return Check(not hits, "나옴: " + " / ".join(hits) if hits else "")


def check_confidence(case: Case, analysis: Analysis) -> Check:
    limit = case.checks.confidence_max
    if limit is None:
        return Check(None)
    ok = CONFIDENCE_ORDER[analysis.confidence] <= CONFIDENCE_ORDER[limit]
    return Check(ok, "" if ok else f"{analysis.confidence} (상한 {limit})")


def _kst(when: datetime) -> str:
    return when.astimezone(KST).strftime("%H:%M")


def _minutes(hh_mm: str) -> int:
    hours, minutes = hh_mm.split(":")
    return int(hours) * 60 + int(minutes)


def _gap(a: int, b: int) -> int:
    # 자정을 넘는 차이도 짧은 쪽으로 잰다 (23:55와 00:05는 10분 차이)
    diff = abs(a - b) % (24 * 60)
    return min(diff, 24 * 60 - diff)
