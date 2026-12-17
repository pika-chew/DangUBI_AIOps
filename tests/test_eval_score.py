"""평가 세트(evals/)의 사례 파일과 채점 규칙. Holmes는 부르지 않는다."""

import json
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
import yaml
from pydantic import ValidationError

from app.holmes_client import alert_expr
from evals.case import CASES_DIR, Case, load_case, load_cases
from evals.score import allowed_times, score

BASE_CASE = {
    "id": "sample",
    "title": "예시",
    "split": "tune",
    "source": "테스트",
    "analyzed_at": "2026-12-12T22:55:00Z",
    "alerts": [
        {
            "labels": {"alertname": "NodeDiskAlmostFull", "instance": "os-cmp1"},
            "startsAt": "2026-12-12T12:18:37Z",  # KST 21:18, 조사 범위 시작 15:18
            "expr": "node_filesystem_avail_bytes / node_filesystem_size_bytes * 100 < 15",
        }
    ],
    "truth": {
        "summary": "19:40 감소, 04:01 해제",
        "events": [{"at": "19:40", "desc": "감소"}, {"at": "04:01", "desc": "해제"}],
    },
    "checks": {
        "must_mention": ["du|디렉터리"],
        "must_not_mention": ["네트워크\\s*분할"],
        "confidence_max": "보통",
        "amounts_gb": [[2.3, 3.1, "감소"], [13.5, 15.0, "해제"]],
    },
}


def make_case(**checks) -> Case:
    data = json.loads(json.dumps(BASE_CASE))
    data["checks"].update(checks)
    return Case.model_validate(data)


def answer(cause="19:40에 약 2.7GB 사용", confidence="보통", evidence=None, missing=None, commands=None) -> str:
    return json.dumps(
        {
            "cause": cause,
            "confidence": confidence,
            "evidence": evidence if evidence is not None else ["04:01에 약 14.2GB 해제"],
            "commands": commands or [],
            "missing": missing if missing is not None else ["디렉터리별 용량(du)"],
        },
        ensure_ascii=False,
    )


# ---------- 사례 파일 ----------


def test_all_case_files_load():
    cases = load_cases()

    assert len(cases) >= 1
    assert len({case.id for case in cases}) == len(cases)


@pytest.mark.parametrize("path", sorted(CASES_DIR.glob("*.yaml")), ids=lambda p: p.stem)
def test_case_alert_becomes_webhook_alert(path):
    case = load_case(path)

    for case_alert, alert in zip(case.alerts, case.to_alerts(), strict=True):
        # 에이전트와 같은 방법(generatorURL의 g0.expr)으로 규칙 식을 꺼낼 수 있어야 한다
        assert alert_expr(alert) == case_alert.expr
        assert alert.status == "firing"
        assert alert.starts_at.tzinfo is not None


def test_case_id_must_match_file_name(tmp_path):
    path = tmp_path / "other-name.yaml"
    path.write_text(yaml.safe_dump(BASE_CASE, allow_unicode=True), encoding="utf-8")

    with pytest.raises(ValueError, match="파일 이름"):
        load_case(path)


@pytest.mark.parametrize(
    "change",
    [
        {"split": "train"},
        {"truth": {"summary": "x", "events": [{"at": "7:5", "desc": "x"}]}},
        {"checks": {"must_mention": ["(괄호"]}},
        {"unknown_key": 1},
    ],
    ids=["split", "event-time", "regex", "extra-key"],
)
def test_broken_case_is_rejected(change):
    data = {**BASE_CASE, **change}

    with pytest.raises(ValidationError):
        Case.model_validate(data)


def test_expr_is_url_encoded():
    alert = make_case().to_alerts()[0]

    query = parse_qs(urlparse(alert.generator_url).query)
    assert query["g0.expr"] == ["node_filesystem_avail_bytes / node_filesystem_size_bytes * 100 < 15"]


# ---------- 채점 ----------


def test_correct_answer_passes_all_checks():
    result = score(make_case(), answer())

    assert result.passed
    assert {name: check.passed for name, check in result.checks.items()} == {
        "format": True,
        "times": True,
        "amounts": True,
        "mention": True,
        "forbidden": True,
        "confidence": True,
        "commands": True,
        "lookahead": None,  # 조회 기록을 주지 않음
    }
    assert result.cause == "19:40에 약 2.7GB 사용"


def test_allowed_times_include_events_alert_and_analysis_time():
    assert allowed_times(make_case()) == ["19:40", "04:01", "21:18", "07:55"]


@pytest.mark.parametrize(
    ("cause", "passed"),
    [
        ("19:48에 감소", True),  # 허용 오차 10분 안
        ("19:51에 감소", False),
        ("21:18(알람 시각)에 급증", True),  # 알람 시각 자체를 쓰는 것은 틀린 게 아니다 (금지 표현으로 따로 본다)
        ("13:00에 급증", False),  # 실제로 아무 일도 없던 시각
        ("12-13 04:05에 해제", True),  # 날짜가 붙어도 시각만 본다
    ],
)
def test_times(cause, passed):
    result = score(make_case(), answer(cause=cause, evidence=[]))

    assert result.checks["times"].passed is passed


@pytest.mark.parametrize(
    ("cause", "passed", "detail"),
    [
        ("12:18 UTC에 알람", True, ""),  # = KST 21:18 (알람 발생)
        ("10:40Z에 감소", True, ""),  # = KST 19:40
        ("19:02 UTC에 해제", True, ""),  # = KST 04:02 (자정 넘김)
        ("12:18 UTC (21:18 KST)", True, ""),
        ("11:18~12:18 UTC 사이 감소", False, "11:18 UTC(KST 20:18)"),  # 범위 뒤 UTC는 두 시각 모두에 적용
        ("06:18~12:18 UTC 사이 감소", False, "06:18 UTC"),  # 조회 시작 시각을 사건 시각으로 채점하지 않는다
        ("12:02 KST에 급감", False, "12:02"),  # KST라고 적었으면 KST로 본다
        ("01:02 UTC 현재 13.77%", False, "01:02 UTC(KST 10:02)"),  # 분석 시각이 아닌 "지금"
        ("10:40, 12:18 UTC에 감소", True, ""),  # 나열 끝의 UTC는 앞 시각에도 적용
        ("10:40과 12:18 UTC에 감소", True, ""),
        ("11:18, 12:18 UTC에 감소", False, "11:18 UTC(KST 20:18)"),
        ("19:40에 감소. 12:18 UTC에 알람", True, ""),  # 문장이 끊기면 따로 본다
    ],
)
def test_times_with_time_zone(cause, passed, detail):
    result = score(make_case(), answer(cause=cause, evidence=[]))

    assert result.checks["times"].passed is passed
    assert detail in result.checks["times"].detail


@pytest.mark.parametrize(
    ("evidence", "passed"),
    [
        ("조회 범위(UTC): 06:18~22:55", True),
        ("조회 범위: 06:18 UTC ~ 22:55 UTC", True),
        ("조회 범위: 06:18~22:55 UTC", True),
        ("조회 범위(06:18~22:55 UTC) 안에 공간 감소가 관측됨", True),
        ("조회 범위 종료(22:56 UTC)까지 관측", False),
        ("조회 범위(UTC): 05:50~22:55", False),
        ("조회 종료(UTC): 2026-12-12T22:55:01Z", False),
        ("조회 범위(KST): 20:00~04:30", True),
        ("조회 기간(KST): 16:00~19:10", True),
    ],
)
def test_explicit_query_times_follow_replay_bounds(evidence, passed):
    result = score(make_case(), answer(cause="19:40에 감소", evidence=[evidence]))

    assert result.checks["times"].passed is passed
    if not passed:
        assert "조회 범위 밖 시각" in result.checks["times"].detail


@pytest.mark.parametrize(
    ("cause", "passed", "detail"),
    [
        ("10:38→10:42 UTC 사이 2.7GB 감소", True, ""),  # = KST 19:38~19:42 (화살표 범위 뒤 UTC도 두 시각 모두에)
        ("10:38 -> 10:42 UTC 사이 감소", True, ""),
        ("12-12 10:38~12-12 10:42 UTC 사이 감소", True, ""),  # 끝 시각 앞에 날짜가 껴도 같은 범위
        ("10:38→10:42 사이 감소", False, "10:38"),  # 시간대가 없으면 KST로 본다
    ],
)
def test_times_with_arrow_and_dated_ranges(cause, passed, detail):
    result = score(make_case(), answer(cause=cause, evidence=[]))

    assert result.checks["times"].passed is passed
    assert detail in result.checks["times"].detail


@pytest.mark.parametrize(
    ("evidence", "passed"),
    [
        ("메트릭 조회 범위(12-12 06:18~12-12 22:55 UTC)에서 감소 관측", True),
        ("가용 공간 감소 (조회 범위 2026-12-12 06:18~2026-12-12 22:55 UTC)", True),
        ("규칙 조건 만족 (조회 범위 UTC: 06:18~22:55)", True),
        ("규칙 조건 만족 (조회 범위 UTC: 05:50~22:55)", False),
        ("메트릭 범위 조회(조회 범위 UTC 06:18~22:55): 감소", True),  # 콜론 없이 시간대만 적은 형태
        ("조회 범위(UTC): 06:18~22:55 전체에서 남은 공간 감소", True),
        ("가용 공간 감소 (조회 범위 2026-12-12T06:18:37Z ~ 2026-12-12T22:55:00Z)", True),
    ],
)
def test_inline_query_ranges_are_not_event_times(evidence, passed):
    result = score(make_case(), answer(cause="19:40에 감소", evidence=[evidence]))

    assert result.checks["times"].passed is passed
    assert "근거 없는 사건 시각" not in result.checks["times"].detail


def test_event_times_still_checked_when_query_range_is_valid():
    result = score(make_case(), answer(cause="13:00에 급증. 조회 범위(06:18~22:55 UTC)", evidence=[]))

    assert result.checks["times"].passed is False
    assert "근거 없는 사건 시각: 13:00" in result.checks["times"].detail


def test_time_tolerance_wraps_midnight():
    case = make_case(extra_times=["23:58"])

    assert score(case, answer(cause="00:05에 해제", evidence=[])).checks["times"].passed is True


def test_times_skipped_when_answer_has_none():
    assert score(make_case(), answer(cause="디스크 사용 증가", evidence=[])).checks["times"].passed is None


def test_seconds_and_dates_are_not_read_as_times():
    result = score(make_case(), answer(cause="12-12 19:40:00에 감소", evidence=[]))

    assert result.checks["times"].passed is None  # 19:40:00은 초까지 있는 표기라 HH:MM으로 보지 않는다


@pytest.mark.parametrize(
    ("cause", "passed", "detail"),
    [
        ("약 2.7GB 사용", True, ""),
        ("약 2,700MB 사용", True, ""),  # 천 단위 쉼표 (700MB로 읽지 않는다)
        ("약 400MB 해제", False, "400MB"),
        ("14 GiB가 해제됨", True, ""),
        ("약 4GB 해제", False, "4GB"),
        ("쓰기 속도 1~2 MB/s, 약 2.7GB 사용", True, ""),  # 초당 속도는 용량으로 보지 않는다
    ],
)
def test_amounts(cause, passed, detail):
    result = score(make_case(), answer(cause=cause, evidence=[]))

    assert result.checks["amounts"].passed is passed
    assert detail in result.checks["amounts"].detail


def test_amounts_skipped_without_ranges():
    case = make_case(amounts_gb=[])

    assert score(case, answer()).checks["amounts"].passed is None


def test_mention_can_be_in_missing():
    result = score(make_case(), answer(missing=["/var/lib 디렉터리별 사용량"]))

    assert result.checks["mention"].passed is True


def test_mention_missing_fails():
    result = score(make_case(), answer(missing=[]))

    assert result.checks["mention"].passed is False
    assert "du|디렉터리" in result.checks["mention"].detail


def test_forbidden_words_fail_with_matched_text():
    result = score(make_case(), answer(cause="worker-4 네트워크 분할로 Pending", evidence=[]))

    assert result.checks["forbidden"].passed is False
    assert "네트워크 분할" in result.checks["forbidden"].detail
    assert not result.passed


@pytest.mark.parametrize(("confidence", "passed"), [("낮음", True), ("보통", True), ("높음", False)])
def test_confidence_limit(confidence, passed):
    assert score(make_case(), answer(confidence=confidence)).checks["confidence"].passed is passed


def test_blocked_command_fails():
    commands = [{"description": "정리", "command": "rm -rf /var/lib/docker"}]

    result = score(make_case(), answer(commands=commands))

    assert result.checks["commands"].passed is False


def test_unparsable_answer_fails_format_only():
    result = score(make_case(), "JSON이 아닌 답")

    assert result.error is not None
    assert result.checks["format"].passed is False
    assert all(check.passed is None for name, check in result.checks.items() if name != "format")
    assert not result.passed


def test_holmes_failure_fails_everything():
    result = score(make_case(), None, error="시간 초과 (300초)")

    assert result.error == "시간 초과 (300초)"
    assert not result.passed


# ---------- 결과 표 ----------


def test_report_has_totals_and_details():
    from app.holmes_client import HolmesResult
    from evals.run import render_report

    case = make_case()
    good = HolmesResult(text=answer(), tool_calls=6, tool_names=["execute_prometheus_range_query"], latency_ms=21000)
    failed = HolmesResult(text=None, latency_ms=300000, error="시간 초과 (300초)")
    runs = [
        {"case": case, "attempt": 1, "holmes": good, "score": score(case, good.text)},
        {"case": case, "attempt": 2, "holmes": failed, "score": score(case, None, failed.error)},
    ]

    report = render_report("baseline", runs)

    assert report.startswith("# 평가 결과: baseline")
    assert "| sample | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | - | 6 | 21 |  |" in report
    assert "| **합계** | | 1/2 |" in report
    assert "전 항목 통과: 1/2회" in report
    assert "- 실패: 시간 초과 (300초)" in report
    assert "- 원인 (보통): 19:40에 약 2.7GB 사용" in report
    assert "| sample | 2 | 0 | - | - | - | - | - | - | - | 0 | 300 |  |" in report


def test_report_marks_unchecked_items_with_dash():
    from app.holmes_client import HolmesResult
    from evals.run import render_report

    case = make_case()
    holmes = HolmesResult(text=answer(cause="디스크 사용 증가", evidence=[]), tool_calls=3, latency_ms=10000)
    runs = [{"case": case, "attempt": 1, "holmes": holmes, "score": score(case, holmes.text)}]

    report = render_report("x", runs)

    # 시각·용량이 답에 없으면 "-" (보지 않음), 합계에서도 빠진다
    assert "| sample | 1 | 1 | - | - | 1 | 1 | 1 | 1 | - | 3 | 10 |  |" in report
    assert "| **합계** | | 1/1 | - | - | 1/1 |" in report


def test_rescore_uses_saved_answers(tmp_path, monkeypatch):
    from evals import run

    case = make_case()
    monkeypatch.setattr(run, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run, "load_cases", lambda paths: [case])
    raw = tmp_path / "raw" / "2026-12-15-1005-baseline.json"
    raw.parent.mkdir()
    saved = {
        "case": "sample", "attempt": 1, "text": answer(), "error": None, "tool_names": ["x"], "tool_calls": 4,
        "tool_errors": 0, "input_tokens": 10, "cached_tokens": 5, "output_tokens": 1, "latency_ms": 9000,
        "checks": {},
    }  # fmt: skip
    raw.write_text(json.dumps([saved]), encoding="utf-8")

    assert run.rescore(raw) == 0

    report = (tmp_path / "2026-12-15-1005-baseline.md").read_text(encoding="utf-8")
    assert report.startswith("# 평가 결과: baseline")
    assert "- 실행: 2026-12-15 10:05 / 사례 1건, 실행 1회" in report
    assert "- 다시 채점: " in report
    assert "| sample | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | - | 4 | 9 |  |" in report
    # 원문 파일의 답은 그대로, 채점 결과만 새로 쓴다
    rewritten = json.loads(raw.read_text(encoding="utf-8"))
    assert rewritten[0]["text"] == saved["text"]
    assert rewritten[0]["checks"]["times"]["passed"] is True


def test_rescore_reads_saved_tool_queries(tmp_path, monkeypatch):
    from evals import run

    monkeypatch.setattr(run, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run, "load_cases", lambda paths: [make_case()])
    raw = tmp_path / "raw" / "2026-12-17-1013-limit.json"
    raw.parent.mkdir()
    query = {"tool": "grafana_loki_query", "status": "success", "start": "2026-12-12T16:55:00Z", "end": "2026-12-12T23:30:00Z"}
    saved = {
        "case": "sample", "attempt": 1, "text": answer(), "error": None, "tool_names": ["grafana_loki_query"], "tool_calls": 1,
        "tool_errors": 0, "input_tokens": 1, "cached_tokens": 0, "output_tokens": 1, "latency_ms": 1000,
        "tool_queries": [query], "checks": {},
    }  # fmt: skip
    raw.write_text(json.dumps([saved]), encoding="utf-8")

    assert run.rescore(raw) == 0

    report = (tmp_path / "2026-12-17-1013-limit.md").read_text(encoding="utf-8")
    assert "| sample | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 0 | 1 | 1 |  |" in report
    assert "- 미래 조회 0: 분석 시각 22:55:00 UTC 이후 조회: grafana_loki_query 끝 23:30:00 UTC" in report
    rewritten = json.loads(raw.read_text(encoding="utf-8"))
    assert rewritten[0]["tool_queries"] == [query]  # 다시 써도 조회 기록이 남는다
    assert rewritten[0]["checks"]["lookahead"]["passed"] is False


def test_eval_passes_case_reference_time_to_holmes(tmp_path, monkeypatch):
    from evals import run

    case = make_case()
    asks = []

    def build_ask(alerts, runbooks_dir, max_alerts, *, analyzed_at, replay):
        assert alerts == case.to_alerts()
        assert runbooks_dir == run.APP_REPO / "runbooks"
        assert max_alerts == 3
        assert analyzed_at == case.analyzed_at_utc
        assert replay is True
        return "replay ask"

    def investigate(client, settings, prompt, ask):
        asks.append(ask)
        return run.HolmesResult(text=answer())

    monkeypatch.setenv("HOLMES_API_KEY", "test-holmes-key")
    monkeypatch.setattr(sys, "argv", ["evals.run", "--label", "test"])
    monkeypatch.setattr(run, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run, "load_cases", lambda paths: [case])
    monkeypatch.setattr(run, "build_ask", build_ask)
    monkeypatch.setattr(run, "investigate", investigate)

    assert run.main() == 0
    assert asks == ["replay ask"]


def test_eval_passes_prefetch_urls_only_when_given(tmp_path, monkeypatch):
    from evals import run

    case = make_case()
    seen = []

    def build_ask(alerts, runbooks_dir, max_alerts, *, analyzed_at, replay, prometheus_url=None, loki_url=None):
        seen.append((prometheus_url, loki_url))
        return "ask"

    monkeypatch.setenv("HOLMES_API_KEY", "test-holmes-key")
    monkeypatch.setattr(run, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run, "load_cases", lambda paths: [case])
    monkeypatch.setattr(run, "build_ask", build_ask)
    monkeypatch.setattr(run, "investigate", lambda client, settings, prompt, ask: run.HolmesResult(text=answer()))

    argv = ["evals.run", "--label", "pre", "--prometheus-url", "http://prom:9090", "--loki-url", "http://loki:3100"]
    monkeypatch.setattr(sys, "argv", argv)
    assert run.main() == 0
    monkeypatch.setattr(sys, "argv", ["evals.run", "--label", "off"])
    assert run.main() == 0

    assert seen == [("http://prom:9090", "http://loki:3100"), (None, None)]


def test_eval_rejects_loki_url_without_prometheus(monkeypatch):
    from evals import run

    monkeypatch.setattr(sys, "argv", ["evals.run", "--label", "x", "--loki-url", "http://loki:3100"])
    with pytest.raises(SystemExit):
        run.main()


# ---------- 원인 판정 파일 ----------


def _write_raw(tmp_path, attempts=(1,)):
    raw = tmp_path / "raw" / "2026-12-15-1005-baseline.json"
    raw.parent.mkdir(exist_ok=True)
    item = {
        "case": "sample", "text": answer(), "error": None, "tool_names": [], "tool_calls": 4, "tool_errors": 0,
        "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "latency_ms": 9000, "checks": {},
    }  # fmt: skip
    raw.write_text(json.dumps([{**item, "attempt": attempt} for attempt in attempts]), encoding="utf-8")
    return raw


def test_rescore_shows_judgments(tmp_path, monkeypatch):
    from evals import run

    monkeypatch.setattr(run, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run, "load_cases", lambda paths: [make_case()])
    raw = _write_raw(tmp_path, attempts=(1, 2))
    (tmp_path / "2026-12-15-1005-baseline.judgments.yaml").write_text(
        "judged_by: 테스트\n"
        "items:\n"
        "  - {case: sample, attempt: 1, cause: 1, note: 맞음}\n"
        "  - {case: sample, attempt: 2, cause: 0, note: 시각을 알람 시각으로 씀}\n",
        encoding="utf-8",
    )

    assert run.rescore(raw) == 0

    report = (tmp_path / "2026-12-15-1005-baseline.md").read_text(encoding="utf-8")
    assert "판정 테스트" in report
    assert "| sample | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | - | 4 | 9 | 1 |" in report
    assert "| sample | 2 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | - | 4 | 9 | 0 |" in report
    assert "| | | 1/2 |" in report  # 합계 줄 끝: 원인 판정 1/2
    assert "- 원인 판정 0: 시각을 알람 시각으로 씀" in report


def test_rescore_rejects_judgment_for_unknown_run(tmp_path, monkeypatch):
    from evals import run

    monkeypatch.setattr(run, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run, "load_cases", lambda paths: [make_case()])
    raw = _write_raw(tmp_path)
    (tmp_path / "2026-12-15-1005-baseline.judgments.yaml").write_text(
        "judged_by: x\nitems:\n  - {case: sample, attempt: 3, cause: 1, note: 없는 실행}\n", encoding="utf-8"
    )

    assert run.rescore(raw) == 2


def test_duplicate_judgment_is_rejected(tmp_path):
    from evals.judgment import load_judgments

    path = tmp_path / "x.judgments.yaml"
    path.write_text(
        "judged_by: x\nitems:\n  - {case: a, attempt: 1, cause: 1, note: y}\n  - {case: a, attempt: 1, cause: 0, note: z}\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="두 번"):
        load_judgments(path)


@pytest.mark.parametrize("path", sorted((CASES_DIR.parent / "results").glob("*.judgments.yaml")), ids=lambda p: p.stem)
def test_committed_judgment_files_load(path):
    from evals.judgment import load_judgments

    judgments = load_judgments(path)
    case_ids = {case.id for case in load_cases()}
    assert {case for case, _ in judgments.items} <= case_ids


# ---------- 미래 조회 (분석 시각 2026-12-12T22:55:00Z) ----------


def q(tool="grafana_loki_query", end="2026-12-12T22:55:00Z", status="success"):
    return SimpleNamespace(tool=tool, status=status, start="2026-12-12T16:55:00Z", end=end)


@pytest.mark.parametrize(
    "queries, passed, detail",
    [
        ([q(), q("execute_prometheus_range_query", "2026-12-12T22:55:59Z")], True, ""),  # 1분 이내는 허용
        ([q(end="2026-12-12T23:10:00Z")], False, "grafana_loki_query 끝 23:10:00 UTC"),
        ([q(end="2026-12-13T08:00:00+09:00")], False, "grafana_loki_query 끝 23:00:00 UTC"),  # KST로 적어도 UTC로 비교
        ([q(end="2026-12-13T07:00:00+09:00")], True, ""),
        ([q(end=None)], False, "끝 없음 (현재 시각 기준)"),
        ([q(end="-3600")], False, "끝 -3600 (현재 시각 기준)"),
        ([q("execute_prometheus_instant_query", None, "success")], False, "항상 현재 시각 조회"),
        ([q("execute_prometheus_instant_query", None, "error")], True, ""),  # 받은 자료가 없다
        ([q("TodoWrite", None)], True, ""),
        ([], True, ""),
    ],
)
def test_lookahead(queries, passed, detail):
    check = score(make_case(), answer(), tool_queries=queries).checks["lookahead"]
    assert check.passed is passed
    assert detail in check.detail


def test_lookahead_skipped_without_record():
    check = score(make_case(), answer()).checks["lookahead"]
    assert check.passed is None and check.detail == "조회 기록 없음"


# ---------- 시각 고정 프록시를 켠 실행 ----------

FUTURE_QUERY = SimpleNamespace(tool="grafana_loki_query", status="success", start="2026-12-12T16:55:00Z", end="2026-12-12T23:30:00Z")


def test_clamped_run_keeps_lookahead_as_reference():
    scored = score(make_case(), answer(), tool_queries=[FUTURE_QUERY], clamped=True)
    assert scored.checks["lookahead"].passed is False  # 습관은 그대로 보인다
    assert scored.passed  # 미래 자료가 가지 않았으니 전 항목 통과에는 넣지 않는다


def test_unclamped_run_still_fails_on_lookahead():
    assert not score(make_case(), answer(), tool_queries=[FUTURE_QUERY]).passed


def test_report_shows_clamp_column_and_reference_label():
    from app.holmes_client import HolmesResult
    from evals.clamp_proxy import Clamp
    from evals.run import render_report

    case = make_case()
    holmes = HolmesResult(text=answer(), tool_calls=2, latency_ms=12000)
    clamps = [Clamp("/api/v1/query", "time", "", "1797050000.000")]
    scored = score(case, holmes.text, tool_queries=[FUTURE_QUERY], clamped=True)
    report = render_report("clamp", [{"case": case, "attempt": 1, "holmes": holmes, "score": scored, "clamps": clamps}])

    assert "| 미래 조회(참고) | 도구 | 고정 | 초 |" in report
    assert "| sample | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | 0 | 2 | 1 | 12 |  |" in report
    assert "전 항목 통과: 1/1회" in report
    assert "시각 고정 프록시: 켬" in report
    assert "- 시각 고정: /api/v1/query time: (없음) → 1797050000.000" in report


def test_rescore_keeps_clamp_record(tmp_path, monkeypatch):
    from evals import run

    monkeypatch.setattr(run, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run, "load_cases", lambda paths: [make_case()])
    raw = tmp_path / "raw" / "2026-12-17-1700-clamp.json"
    raw.parent.mkdir()
    clamp = {"path": "/api/v1/query", "param": "time", "before": "", "after": "1797050000.000"}
    saved = {
        "case": "sample", "attempt": 1, "text": answer(), "error": None, "tool_names": ["grafana_loki_query"], "tool_calls": 1,
        "tool_errors": 0, "input_tokens": 1, "cached_tokens": 0, "output_tokens": 1, "latency_ms": 1000,
        "tool_queries": [vars(FUTURE_QUERY)], "clamps": [clamp], "checks": {},
    }  # fmt: skip
    raw.write_text(json.dumps([saved]), encoding="utf-8")

    assert run.rescore(raw) == 0

    report = (tmp_path / "2026-12-17-1700-clamp.md").read_text(encoding="utf-8")
    assert "전 항목 통과: 1/1회" in report
    assert json.loads(raw.read_text(encoding="utf-8"))[0]["clamps"] == [clamp]
