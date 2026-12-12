"""로컬 Holmes에 알람 1건을 조사시키는 확인용 스크립트 (2-3).

Alertmanager 웹훅 형식의 JSON 파일을 읽어, 2-4에서 에이전트가 보낼 것과 같은 모양으로 Holmes에 보낸다.
- additional_system_prompt: prompts/holmes_investigation.md + prompts/environment.md
- ask: 알람 내용(이름, 라벨, 설명, 발생 시각, 규칙 식) + 런북
받은 답은 1단계와 같은 검사(app.analysis.parse_analysis)로 확인하고, 호출된 도구와 사용량을 출력한다.

실행 (레포 루트에서, HOLMES_API_KEY 환경 변수 필요):
    .venv\\Scripts\\python.exe holmes/ask_local.py examples/alert-firing.json
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))  # app 패키지를 쓰기 위해

from app.analysis import parse_analysis  # noqa: E402
from app.context.runbook import load_runbook  # noqa: E402
from app.models import WebhookPayload  # noqa: E402

PROMPT_FILES = ("holmes_investigation.md", "environment.md")
HIDDEN_LABELS = {"ai_analyze"}


def build_system_prompt() -> str:
    return "\n\n".join((REPO / "prompts" / name).read_text(encoding="utf-8") for name in PROMPT_FILES)


def build_ask(payload: WebhookPayload) -> str:
    parts = []
    runbooks: dict[str, str] = {}
    for index, alert in enumerate(payload.alerts, start=1):
        labels = ", ".join(f"{k}={v}" for k, v in sorted(alert.labels.items()) if k not in HIDDEN_LABELS)
        lines = [
            f"# 알람 {index}: {alert.name}",
            f"- 상태: {alert.status}",
            f"- 발생 시각(UTC): {alert.starts_at.isoformat()}",
            f"- 라벨: {labels}",
        ]
        for key, value in sorted(alert.annotations.items()):
            lines.append(f"- {key}: {value}")
        expr = parse_qs(urlparse(alert.generator_url).query).get("g0.expr")
        if expr:
            lines.append(f"- 알람 규칙 식(PromQL): {expr[0]}")
        parts.append("\n".join(lines))

        if alert.name not in runbooks:
            runbook = load_runbook(REPO / "runbooks", alert.name)
            runbooks[alert.name] = runbook.content or f"(런북 없음: {runbook.error})"

    for name, content in runbooks.items():
        parts.append(f"# 런북: {name}\n{content}")
    parts.append("위 알람을 조사하고, 지시된 JSON 형식으로만 답하십시오.")
    return "\n\n".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description="로컬 Holmes에 알람 1건 조사 요청")
    parser.add_argument("alert_file", type=Path, help="Alertmanager 웹훅 형식 JSON")
    parser.add_argument("--url", default="http://127.0.0.1:5050")
    parser.add_argument("--timeout", type=float, default=300)
    args = parser.parse_args()

    api_key = os.environ.get("HOLMES_API_KEY")
    if not api_key:
        print("HOLMES_API_KEY 환경 변수가 없습니다", file=sys.stderr)
        return 2

    payload = WebhookPayload.model_validate_json(args.alert_file.read_text(encoding="utf-8"))
    body = {"ask": build_ask(payload), "additional_system_prompt": build_system_prompt()}

    started = time.monotonic()
    response = httpx.post(
        f"{args.url.rstrip('/')}/api/chat",
        json=body,
        headers={"X-API-Key": api_key},
        timeout=args.timeout,
    )
    elapsed = time.monotonic() - started
    if response.status_code != 200:
        print(f"HTTP {response.status_code}: {response.text[:500]}", file=sys.stderr)
        return 1

    data = response.json()
    tool_calls = data.get("tool_calls") or []
    print(f"소요 시간: {elapsed:.1f}초 / 도구 호출: {len(tool_calls)}회")
    for call in tool_calls:
        name = call.get("tool_name") or call.get("name")
        print(f"  - {name}: {call.get('description', '')[:150]}")
    print(f"metadata: {json.dumps(data.get('metadata'), ensure_ascii=False)}")

    print("\n===== Holmes 답 원문 =====")
    print(data.get("analysis", ""))

    result = parse_analysis(data.get("analysis", ""))
    print("\n===== 1단계 검사(parse_analysis) =====")
    if result.analysis is None:
        print(f"실패: {result.error}")
        return 1
    print(json.dumps(result.analysis.model_dump(), ensure_ascii=False, indent=2))
    if result.blocked_commands:
        print(f"걸러낸 명령어: {len(result.blocked_commands)}개")
    return 0


if __name__ == "__main__":
    sys.exit(main())
