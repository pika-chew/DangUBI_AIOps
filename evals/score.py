"""Holmes 답을 사례의 정답과 비교해 자동으로 채점한다. 외부 호출이 없어 결과가 항상 같다.

LLM으로 채점하지 않는다: 돈이 들고 판정이 흔들린다. 자동으로 보기 어려운 "원인이 맞나"는
결과 표에 원인 문장을 그대로 남겨 사람이 판정한다.

항목 (None = 이 사례에서는 보지 않음):
- format: 운영과 같은 검사(parse_analysis)를 통과하나
- times: 원인·근거에 나온 HH:MM이 실제 사건·알람·조사 범위·분석 시각 근처(±허용 분)인가. UTC 표기는 KST로 바꿔 본다
- amounts: 원인·근거에 나온 용량(GB·MB·TB)이 정답 범위 안인가
- mention: 꼭 나와야 할 말이 모두 나왔나
- forbidden: 나오면 안 되는 말(실제로 틀렸던 표현)이 없나
- confidence: 확신도가 상한 이하인가
- commands: 걸러진(상태를 바꾸는) 명령어가 없나
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.analysis import Analysis, parse_analysis
from evals.case import Case

KST = timezone(timedelta(hours=9))
CHECK_NAMES = ("format", "times", "amounts", "mention", "forbidden", "confidence", "commands")
CONFIDENCE_ORDER = {"낮음": 0, "보통": 1, "높음": 2}
# 앞뒤가 숫자가 아닌 H:MM / HH:MM (12-13 같은 날짜, 10:35:00의 초는 시각으로 보지 않는다).
# "11:18~12:18 UTC"처럼 범위 뒤에 붙은 시간대는 두 시각 모두에 적용한다. 시간대가 없으면 지시문대로 KST로 본다
_HH_MM = r"(?<![\d:])(?:[01]?\d|2[0-3]):[0-5]\d(?![\d:])"
TIME_IN_TEXT = re.compile(
    rf"(?P<start>{_HH_MM})(?:\s*[~\-–]\s*(?P<end>{_HH_MM}))?(?:\s*\(?\s*(?P<tz>UTC|KST|Z)(?![A-Za-z]))?"
)
# 2.7GB, 14 GiB, 2,700MB, 1.2 TB. 뒤에 영문이 붙으면(GBps 등) 제외. 한글 조사(가, 를)는 붙어도 된다.
# 초당 속도(2 MB/s)는 용량이 아니므로 뺀다
AMOUNT_IN_TEXT = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(TB|TiB|GB|GiB|G|MB|MiB)(?![A-Za-z])(?!\s*/\s*(?:s|초))"
)
UNIT_TO_GB = {"TB": 1000, "TiB": 1024, "GB": 1, "GiB": 1, "G": 1, "MB": 0.001, "MiB": 0.001}
# 조사 범위 (지시문: 알람 발생 6시간 전 ~ 발생 후 30분). 범위의 시작·끝 시각을 쓰는 것은 틀린 게 아니다
WINDOW_BEFORE = timedelta(hours=6)
WINDOW_AFTER = timedelta(minutes=30)
UTC_TO_KST_MIN = 9 * 60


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

    @property
    def passed(self) -> bool:
        return all(check.passed is not False for check in self.checks.values())


def score(case: Case, text: str | None, error: str | None = None) -> CaseScore:
    """Holmes 답 원문(text)을 채점한다. 답이 없으면(error) 모든 항목 실패."""
    result = CaseScore(case_id=case.id)
    if text is None:
        result.error = error or "답 없음"
        result.checks = {name: Check(False, result.error) for name in CHECK_NAMES}
        return result

    parsed = parse_analysis(text)
    if parsed.analysis is None:
        result.error = parsed.error
        result.checks = {name: Check(False, parsed.error or "") for name in CHECK_NAMES}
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
    }
    return result


def allowed_times(case: Case) -> list[str]:
    """답에 써도 되는 시각 (KST HH:MM): 실제 사건, 알람 발생, 조사 범위 시작·끝, 분석 시각, 추가 지정."""
    times = [event.at for event in case.truth.events]
    for alert in case.alerts:
        times.append(_kst(alert.starts_at))
        times.append(_kst(alert.starts_at - WINDOW_BEFORE))
        times.append(_kst(alert.starts_at + WINDOW_AFTER))
    times.append(_kst(case.analyzed_at))
    times.extend(case.checks.extra_times)
    return times


def find_times(text: str) -> list[tuple[int, str]]:
    """답에 나온 시각을 (KST 기준 분, 원래 표기) 목록으로. UTC로 적힌 시각은 KST로 바꿔 본다."""
    found = []
    for match in TIME_IN_TEXT.finditer(text):
        tz = match.group("tz")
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
    found = find_times(text)
    if not found:
        return Check(None, "시각 없음")
    allowed = [_minutes(value) for value in allowed_times(case)]
    tolerance = case.checks.time_tolerance_min
    wrong = [label for minutes, label in found if not any(_gap(minutes, ok) <= tolerance for ok in allowed)]
    if wrong:
        return Check(False, "근거 없는 시각: " + ", ".join(dict.fromkeys(wrong)))
    return Check(True)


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
