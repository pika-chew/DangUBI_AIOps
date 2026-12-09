"""알람에 맞는 런북(대응 메모)을 읽는다.

runbooks/<alertname>.md가 있으면 그 파일을, 없으면 runbooks/_default.md를 쓴다.
런북은 코드가 아니라 마크다운이라, 코드를 고치지 않고 파일만 추가·수정하면 된다.
"""

import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_NAME = "_default"
# 런북이 길면 그대로 AI에 들어가 토큰이 늘어난다. 넘으면 잘라 쓴다
MAX_CHARS = 8000
# 알람 이름은 Prometheus 규칙 이름이라 보통 영문·숫자·_ 이다.
# 이 모양이 아니면(예: "../secret") 파일 경로로 쓰지 않는다 → 런북 폴더 밖의 파일을 읽지 못하게 막는다
SAFE_NAME = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass
class Runbook:
    source: str | None  # 실제로 읽은 파일 이름 (예: "NodeMemoryHigh.md", "_default.md")
    content: str | None
    error: str | None = None


def load_runbook(runbooks_dir: Path, alertname: str) -> Runbook:
    candidates = [DEFAULT_NAME]
    if SAFE_NAME.match(alertname):
        candidates.insert(0, alertname)

    for name in candidates:
        path = runbooks_dir / f"{name}.md"
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return Runbook(source=path.name, content=None, error=f"{type(exc).__name__}: {exc}"[:200])
        return Runbook(source=path.name, content=content[:MAX_CHARS])

    return Runbook(source=None, content=None, error="런북 파일 없음 (_default.md도 없음)")
