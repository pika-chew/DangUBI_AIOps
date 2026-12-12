"""로컬 Holmes에 알람 1건을 조사시키는 확인용 스크립트 (2-3).

Alertmanager 웹훅 형식의 JSON 파일을 읽어, 에이전트와 같은 코드(app.holmes_client)로 Holmes에 보낸다.
- additional_system_prompt: prompts/holmes_investigation.md + prompts/environment.md
- ask: 알람 내용(이름, 라벨, 설명, 발생 시각, 규칙 식) + 런북
받은 답은 1단계와 같은 검사(app.analysis.parse_analysis)로 확인하고, 호출된 도구와 사용량을 출력한다.
에이전트 설정(Slack 토큰 등)은 필요 없다.

실행 (레포 루트에서, HOLMES_API_KEY 환경 변수 필요):
    .venv\\Scripts\\python.exe holmes/ask_local.py examples/alert-firing.json
"""

import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
from pydantic import SecretStr

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))  # app 패키지를 쓰기 위해

from app.analysis import parse_analysis  # noqa: E402
from app.bedrock import _read_prompt  # noqa: E402
from app.holmes_client import PROMPT_FILES, build_ask, investigate  # noqa: E402
from app.models import WebhookPayload  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="로컬 Holmes에 알람 1건 조사 요청")
    parser.add_argument("alert_file", type=Path, help="Alertmanager 웹훅 형식 JSON")
    parser.add_argument("--url", default="http://127.0.0.1:5050")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--max-alerts", type=int, default=3)
    args = parser.parse_args()

    api_key = os.environ.get("HOLMES_API_KEY")
    if not api_key:
        print("HOLMES_API_KEY 환경 변수가 없습니다", file=sys.stderr)
        return 2

    payload = WebhookPayload.model_validate_json(args.alert_file.read_text(encoding="utf-8"))
    system_prompt = "\n\n".join(_read_prompt(REPO / "prompts" / name) for name in PROMPT_FILES)
    ask = build_ask(payload.alerts, REPO / "runbooks", args.max_alerts)
    # investigate()가 쓰는 설정 값만 넘긴다 (에이전트 전체 설정을 읽지 않기 위해)
    settings = SimpleNamespace(holmes_url=args.url, holmes_api_key=SecretStr(api_key), holmes_timeout_seconds=args.timeout)

    with httpx.Client() as client:
        result = investigate(client, settings, system_prompt, ask)

    print(f"소요 시간: {result.latency_ms / 1000:.1f}초 / 데이터 도구 호출: {result.tool_calls}회 (실패 {result.tool_errors}회)")
    print(f"  호출 순서: {', '.join(result.tool_names) or '(없음)'}")
    print(f"토큰: 입력 {result.input_tokens:,} (캐시 {result.cached_tokens:,}) / 출력 {result.output_tokens:,}")
    if result.error:
        print(f"실패: {result.error}", file=sys.stderr)
        return 1

    print("\n===== Holmes 답 원문 =====")
    print(result.text)

    parsed = parse_analysis(result.text)
    print("\n===== 1단계 검사(parse_analysis) =====")
    if parsed.analysis is None:
        print(f"실패: {parsed.error}")
        return 1
    print(json.dumps(parsed.analysis.model_dump(), ensure_ascii=False, indent=2))
    if parsed.blocked_commands:
        print(f"걸러낸 명령어: {len(parsed.blocked_commands)}개")
    return 0


if __name__ == "__main__":
    sys.exit(main())
