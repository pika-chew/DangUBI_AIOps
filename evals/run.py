"""평가 세트 실행: 사례마다 로컬 Holmes에 조사를 시키고 채점해 결과 표를 남긴다 (2-8).

holmes/ask_local.py와 같은 코드(app.holmes_client)로 보낸다. 즉 지금 운영과 같은 지시문·환경 설명·런북으로 조사한다.
런북·프롬프트·코드·모델을 바꾼 뒤 다시 돌려, 이전 결과 표와 점수를 비교한다.

준비: README "Holmes 로컬 테스트"의 LiteLLM + Holmes compose를 띄운다 (HOLMES_API_KEY 환경 변수 필요).
    python -m evals.run --label baseline

--clamp를 주면 시각 고정 프록시(evals/clamp_proxy.py)가 Holmes가 보는 localhost:9090·3100에 서서
분석 시각 이후 자료를 막는다. 이때는 같은 포트의 SSH 터널을 끄고, 원본 주소를 --prometheus-url·--loki-url로 준다.

채점 규칙이나 답지만 바꿨으면 Holmes를 다시 부르지 않고 저장된 답으로 다시 채점한다 (무료):
    python -m evals.run --rescore evals/results/raw/2026-12-15-1005-baseline.json

비용: 사례 1건에 약 $0.05~0.12 (2-5, 2-7 측정). 6건 × 3회면 약 $1~2.

과거 사례는 analyzed_at을 분석 기준 시각과 조회 종료로 전달한다.
"""

import argparse
import json
import os
import sys
from datetime import datetime
from inspect import signature
from pathlib import Path
from types import SimpleNamespace

import httpx
from pydantic import SecretStr

REPO = Path(__file__).resolve().parent.parent
sys.path.append(str(REPO))  # PYTHONPATH의 운영 체크아웃을 우선한다.

from app import holmes_client  # noqa: E402
from app.bedrock import _read_prompt  # noqa: E402
from app.holmes_client import PROMPT_FILES, HolmesResult, build_ask, investigate  # noqa: E402
from evals.case import CASES_DIR, Case, load_cases  # noqa: E402
from evals.clamp_proxy import Clamp, ClampProxy, describe  # noqa: E402
from evals.judgment import Judgments, load_judgments  # noqa: E402
from evals.score import CHECK_NAMES, CaseScore, score  # noqa: E402

RESULTS_DIR = REPO / "evals" / "results"
APP_REPO = Path(holmes_client.__file__).resolve().parents[1]
CHECK_LABELS = {
    "format": "형식",
    "times": "시각",
    "amounts": "용량",
    "mention": "필수 언급",
    "forbidden": "금지 표현",
    "confidence": "확신도",
    "commands": "명령어",
    "lookahead": "미래 조회",
}
# 1: 통과, 0: 실패, -: 이 사례에서는 보지 않음 (합계를 셀 때 그대로 더할 수 있게 숫자로 쓴다)
MARK = {True: "1", False: "0", None: "-"}


def main() -> int:
    parser = argparse.ArgumentParser(description="평가 세트 실행")
    parser.add_argument("--label", help="결과 파일 이름에 붙일 이름 (예: baseline, runbook-v1)")
    parser.add_argument("--rescore", type=Path, help="Holmes를 부르지 않고 이 원문 파일(results/raw/*.json)의 답을 다시 채점")
    parser.add_argument("--repeat", type=int, default=1, help="사례마다 몇 번 돌릴지 (같은 사례도 답이 흔들린다)")
    parser.add_argument("--only", nargs="*", default=[], help="이 id의 사례만")
    parser.add_argument("--split", choices=["tune", "holdout"], help="이 묶음의 사례만")
    parser.add_argument("--url", default="http://127.0.0.1:5050")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--max-alerts", type=int, default=3)
    # 운영은 PROMETHEUS_URL이 있으면 알람별 증거를 미리 조회해 질문에 붙인다. 평가도 같게 하려면 주소를 준다
    parser.add_argument("--prometheus-url", help="주면 사전 수집을 켠다 (예: http://10.20.0.140:9090)")
    parser.add_argument("--loki-url", help="워크로드 사전 수집이 로그를 읽을 주소 (예: http://10.20.0.140:3100)")
    parser.add_argument(
        "--clamp",
        action="store_true",
        help="시각 고정 프록시를 localhost:9090·3100에 띄워 분석 시각 이후 자료를 막는다 (원본은 --prometheus-url·--loki-url)",
    )
    args = parser.parse_args()

    if args.rescore:
        return rescore(args.rescore)
    if not args.label:
        parser.error("--label이 필요합니다 (--rescore가 아니면)")
    if not {"analyzed_at", "replay"} <= signature(build_ask).parameters.keys():
        parser.error('재현 분석을 지원하는 운영 체크아웃을 사용하세요. 예: PYTHONPATH="../DangUBI_AIOps:." python -P -m evals.run')

    api_key = os.environ.get("HOLMES_API_KEY")
    if args.loki_url and not args.prometheus_url:
        parser.error("--loki-url은 --prometheus-url과 같이 줘야 사전 수집이 켜집니다")
    if args.clamp and not (args.prometheus_url and args.loki_url):
        parser.error("--clamp는 프록시가 전달할 원본 주소 --prometheus-url, --loki-url이 필요합니다")
    # 주소를 준 경우만 넘긴다 (사전 수집이 없던 옛 운영 체크아웃으로도 돌 수 있게)
    prefetch = {key: value for key, value in (("prometheus_url", args.prometheus_url), ("loki_url", args.loki_url)) if value}
    if prefetch and not prefetch.keys() <= signature(build_ask).parameters.keys():
        parser.error("이 운영 체크아웃의 build_ask는 사전 수집을 지원하지 않습니다")
    print(f"사전 수집: {'켬 (' + args.prometheus_url + ')' if prefetch else '끔'}", flush=True)

    if not api_key:
        print("HOLMES_API_KEY 환경 변수가 없습니다", file=sys.stderr)
        return 2

    cases = [
        case
        for case in load_cases(sorted(CASES_DIR.glob("*.yaml")))
        if (not args.only or case.id in args.only) and (not args.split or case.split == args.split)
    ]
    if not cases:
        print("실행할 사례가 없습니다", file=sys.stderr)
        return 2

    system_prompt = "\n\n".join(_read_prompt(APP_REPO / "prompts" / name) for name in PROMPT_FILES)
    # investigate()가 쓰는 설정 값만 넘긴다 (ask_local.py와 같은 방식)
    settings = SimpleNamespace(holmes_url=args.url, holmes_api_key=SecretStr(api_key), holmes_timeout_seconds=args.timeout)

    proxy = None
    if args.clamp:
        try:
            proxy = ClampProxy(args.prometheus_url, args.loki_url).start()
        except OSError as exc:
            print(f"시각 고정 프록시를 띄우지 못했습니다 (9090·3100 포트를 쓰는 SSH 터널을 끄세요): {exc}", file=sys.stderr)
            return 2
    print(f"시각 고정 프록시: {'켬' if proxy else '끔'}", flush=True)

    try:
        runs = _run_cases(cases, args, settings, system_prompt, prefetch, proxy)
    finally:
        if proxy:
            proxy.stop()

    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    report = RESULTS_DIR / f"{stamp}-{args.label}.md"
    raw = RESULTS_DIR / "raw" / f"{stamp}-{args.label}.json"
    raw.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(render_report(args.label, runs), encoding="utf-8")
    raw.write_text(json.dumps([_raw(run) for run in runs], ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n결과 표: {_show(report)}\n원문(커밋 안 함): {_show(raw)}")
    return 0


def _run_cases(cases: list[Case], args, settings, system_prompt: str, prefetch: dict, proxy: ClampProxy | None) -> list[dict]:
    runs: list[dict] = []
    with httpx.Client() as client:
        for case in cases:
            ask = build_ask(
                case.to_alerts(),
                APP_REPO / "runbooks",
                args.max_alerts,
                analyzed_at=case.analyzed_at_utc,
                replay=True,
                **prefetch,
            )
            for attempt in range(1, args.repeat + 1):
                print(f"[{case.id} #{attempt}] 조사 중...", flush=True)
                if proxy:
                    proxy.begin(case.analyzed_at_utc)
                result = investigate(client, settings, system_prompt, ask)
                clamps = proxy.take() if proxy else None
                queries = getattr(result, "tool_queries", None)
                # 조회 인자를 남기기 전의 운영 코드로 돌리면 tool_queries가 없다 (그때는 미래 조회를 보지 않음)
                scored = score(case, result.text, result.error, queries, clamped=proxy is not None)
                runs.append({"case": case, "attempt": attempt, "holmes": result, "queries": queries, "score": scored, "clamps": clamps})
                print(f"  {_summary_line(scored, result, clamps)}", flush=True)
    return runs


def rescore(raw_path: Path) -> int:
    """저장된 Holmes 답을 지금의 답지·채점 규칙으로 다시 채점해, 같은 이름의 결과 표를 다시 쓴다."""
    stem = raw_path.stem  # 2026-12-15-1005-baseline
    parts = stem.split("-", 4)
    if len(parts) < 5:
        print(f"파일 이름이 <날짜>-<시각>-<label> 형식이 아닙니다: {raw_path.name}", file=sys.stderr)
        return 2
    run_at = datetime.strptime("-".join(parts[:4]), "%Y-%m-%d-%H%M")
    label = parts[4]

    cases = {case.id: case for case in load_cases(sorted(CASES_DIR.glob("*.yaml")))}
    saved = json.loads(raw_path.read_text(encoding="utf-8"))
    missing = sorted({item["case"] for item in saved} - cases.keys())
    if missing:
        print(f"사례 파일이 없습니다: {', '.join(missing)}", file=sys.stderr)
        return 2

    runs = []
    for item in saved:
        holmes = HolmesResult(
            text=item["text"],
            error=item["error"],
            tool_names=item["tool_names"],
            tool_calls=item["tool_calls"],
            tool_errors=item["tool_errors"],
            input_tokens=item["input_tokens"],
            cached_tokens=item["cached_tokens"],
            output_tokens=item["output_tokens"],
            latency_ms=item["latency_ms"],
        )
        # 조회 인자를 남기기 전의 원문에는 tool_queries가 없다. 그때는 미래 조회를 보지 않는다
        queries = [SimpleNamespace(**query) for query in item["tool_queries"]] if "tool_queries" in item else None
        # 프록시를 켠 실행만 clamps 키가 있다 (빈 목록 = 켰지만 고친 요청 없음)
        clamps = [Clamp(**clamp) for clamp in item["clamps"]] if "clamps" in item else None
        case = cases[item["case"]]
        scored = score(case, holmes.text, holmes.error, queries, clamped=clamps is not None)
        runs.append({"case": case, "attempt": item["attempt"], "holmes": holmes, "queries": queries, "score": scored, "clamps": clamps})

    report = RESULTS_DIR / f"{stem}.md"
    judgments = load_judgments(RESULTS_DIR / f"{stem}.judgments.yaml")
    unknown = sorted(set(judgments.items) - {(run["case"].id, run["attempt"]) for run in runs}) if judgments else []
    if unknown:
        print(f"판정 파일에 없는 실행이 있습니다: {unknown}", file=sys.stderr)
        return 2
    report.write_text(render_report(label, runs, run_at=run_at, rescored_at=datetime.now(), judgments=judgments), encoding="utf-8")
    raw_path.write_text(json.dumps([_raw(run) for run in runs], ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"다시 채점: {_show(report)} (Holmes 호출 없음)")
    return 0


def render_report(
    label: str,
    runs: list[dict],
    run_at: datetime | None = None,
    rescored_at: datetime | None = None,
    judgments: Judgments | None = None,
) -> str:
    """사례 × 항목 표, 항목별 합계, 실패 이유, 원인 판정(판정 파일이 있으면)."""
    clamped = bool(runs) and all(run.get("clamps") is not None for run in runs)
    labels = {**CHECK_LABELS, **({"lookahead": "미래 조회(참고)"} if clamped else {})}
    header = ["사례", "회", *(labels[name] for name in CHECK_NAMES), "도구", *(["고정"] if clamped else []), "초", "원인 판정"]
    run_at = run_at or datetime.now()
    lines = [
        f"# 평가 결과: {label}",
        "",
        f"- 실행: {run_at.strftime('%Y-%m-%d %H:%M')} / 사례 {len({run['case'].id for run in runs})}건, 실행 {len(runs)}회",
        "- 표기: 1 통과, 0 실패, - 이 사례에서는 보지 않음",
    ]
    if judgments:
        lines.append(f"- 원인 판정: 판정 파일(`<이 파일 이름>.judgments.yaml`) 기준, 판정 {judgments.judged_by}")
    else:
        lines.append("- 원인 판정: 아직 없음. 같은 이름의 `.judgments.yaml`에 적고 `--rescore`로 반영한다 (evals/README.md)")
    if rescored_at:
        lines.append(f"- 다시 채점: {rescored_at.strftime('%Y-%m-%d %H:%M')} (답은 실행 때 그대로, 답지·채점 규칙만 지금 것)")
    if clamped:
        total = sum(len(run["clamps"]) for run in runs)
        lines.append(
            f"- 시각 고정 프록시: 켬. 분석 시각 이후 자료는 Holmes에 가지 않았다 (고친 요청 {total}건, '고정' 칸). "
            "미래 조회는 모델의 조회 습관을 보는 참고 항목이라 전 항목 통과에 넣지 않는다"
        )
    lines += [
        "",
        "| " + " | ".join(header) + " |",
        "|" + "---|" * len(header),
    ]
    for run in runs:
        scored: CaseScore = run["score"]
        holmes: HolmesResult = run["holmes"]
        marks = [MARK[scored.checks[name].passed] for name in CHECK_NAMES]
        judgment = judgments.items.get((scored.case_id, run["attempt"])) if judgments else None
        verdict = str(judgment.cause) if judgment else ""
        lines.append(
            f"| {scored.case_id} | {run['attempt']} | "
            + " | ".join(marks)
            + f" | {holmes.tool_calls}"
            + (f" | {len(run['clamps'])}" if clamped else "")
            + f" | {holmes.latency_ms / 1000:.0f} | {verdict} |"
        )

    totals = []
    for name in CHECK_NAMES:
        judged = [run["score"].checks[name].passed for run in runs if run["score"].checks[name].passed is not None]
        totals.append(f"{sum(judged)}/{len(judged)}" if judged else "-")
    tokens_in = sum(run["holmes"].input_tokens for run in runs)
    tokens_cached = sum(run["holmes"].cached_tokens for run in runs)
    tokens_out = sum(run["holmes"].output_tokens for run in runs)
    verdicts = [judgments.items[key].cause for key in ((run["case"].id, run["attempt"]) for run in runs) if judgments and key in judgments.items]
    lines += [
        "| **합계** | | " + " | ".join(totals) + (" | " if clamped else "") + f" | | | {f'{sum(verdicts)}/{len(verdicts)}' if verdicts else ''} |",
        "",
        f"- 전 항목 통과: {sum(run['score'].passed for run in runs)}/{len(runs)}회",
        f"- 토큰 합계: 입력 {tokens_in:,} (캐시 {tokens_cached:,}) / 출력 {tokens_out:,}",
        "",
        "## 사례별 상세",
    ]
    for run in runs:
        case: Case = run["case"]
        scored = run["score"]
        lines += ["", f"### {case.id} #{run['attempt']}", f"- 정답: {case.truth.summary.strip()}"]
        if scored.error:
            lines.append(f"- 실패: {scored.error}")
        else:
            lines.append(f"- 원인 ({scored.confidence}): {scored.cause}")
        judgment = judgments.items.get((case.id, run["attempt"])) if judgments else None
        if judgment:
            lines.append(f"- 원인 판정 {judgment.cause}: {judgment.note}")
        for name in CHECK_NAMES:
            check = scored.checks[name]
            if check.passed is False and check.detail and not scored.error:
                lines.append(f"- {labels[name]} 0: {check.detail}")
        lines.append(f"- 도구 호출 순서: {', '.join(run['holmes'].tool_names) or '(없음)'}")
        if run.get("clamps"):
            lines.append(f"- 시각 고정: {describe(run['clamps'])}")
    return "\n".join(lines) + "\n"


def _show(path: Path) -> str:
    # 레포 안이면 짧게 보여준다
    return str(path.relative_to(REPO)) if path.is_relative_to(REPO) else str(path)


def _summary_line(scored: CaseScore, holmes: HolmesResult, clamps: list[Clamp] | None = None) -> str:
    if scored.error:
        return f"실패: {scored.error}"
    failed = [CHECK_LABELS[name] for name, check in scored.checks.items() if check.passed is False and name not in scored.reference]
    notes = [CHECK_LABELS[name] + "(참고)" for name, check in scored.checks.items() if check.passed is False and name in scored.reference]
    line = f"{'통과' if not failed else '실패: ' + ', '.join(failed)} / 도구 {holmes.tool_calls}회 / {holmes.latency_ms / 1000:.0f}초"
    if clamps is not None:
        line += f" / 고정 {len(clamps)}건"
    return line + (f" / {', '.join(notes)} 0" if notes else "")


def _raw(run: dict) -> dict:
    holmes: HolmesResult = run["holmes"]
    scored: CaseScore = run["score"]
    return {
        "case": run["case"].id,
        "attempt": run["attempt"],
        "text": holmes.text,
        "error": holmes.error,
        "tool_names": holmes.tool_names,
        "tool_calls": holmes.tool_calls,
        "tool_errors": holmes.tool_errors,
        "input_tokens": holmes.input_tokens,
        "cached_tokens": holmes.cached_tokens,
        "output_tokens": holmes.output_tokens,
        "latency_ms": holmes.latency_ms,
        # 기록이 없던 결과는 다시 저장해도 키를 만들지 않는다 (빈 목록이면 "조회 없음"으로 잘못 채점된다)
        **({"tool_queries": [vars(query).copy() for query in run["queries"]]} if run.get("queries") is not None else {}),
        # 프록시를 켠 실행만 남긴다 (키가 있으면 다시 채점할 때도 미래 조회를 참고 항목으로 본다)
        **({"clamps": [vars(clamp).copy() for clamp in run["clamps"]]} if run.get("clamps") is not None else {}),
        "checks": {name: {"passed": check.passed, "detail": check.detail} for name, check in scored.checks.items()},
    }


if __name__ == "__main__":
    sys.exit(main())
