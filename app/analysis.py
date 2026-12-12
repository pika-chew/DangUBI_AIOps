"""Bedrock 답(JSON)을 검사하고, 상태를 바꾸는 명령어를 걸러낸다.

시스템 프롬프트로 "읽기 전용 명령어만"이라고 지시하지만(1차 방어), 모델이 실수할 수 있다.
그래서 명령어마다 여기서 한 번 더 검사해(2차 방어) 걸리면 Slack에 내보내지 않는다 (CLAUDE.md 6번).

형식이 깨진 답은 명령어 검사를 할 수 없으므로 분석 실패로 처리한다.
"""

import json
import re
import shlex
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

MAX_CAUSE_CHARS = 200
MAX_EVIDENCE = 3
MAX_EVIDENCE_CHARS = 150
MAX_COMMANDS = 3
MAX_COMMAND_CHARS = 300


class Command(BaseModel):
    description: str = Field(min_length=1)
    command: str = Field(min_length=1)


class Analysis(BaseModel):
    cause: str = Field(min_length=1)
    confidence: Literal["높음", "보통", "낮음"]
    evidence: list[str] = Field(default_factory=list)
    commands: list[Command] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)

    # 길이가 넘는 정도로는 실패시키지 않고 잘라 쓴다 (내용은 대부분 쓸 만하므로)
    @field_validator("cause")
    @classmethod
    def _cut_cause(cls, value: str) -> str:
        return value.strip()[:MAX_CAUSE_CHARS]

    @field_validator("evidence")
    @classmethod
    def _cut_evidence(cls, value: list[str]) -> list[str]:
        return [item.strip()[:MAX_EVIDENCE_CHARS] for item in value if item.strip()][:MAX_EVIDENCE]


@dataclass
class ParseResult:
    analysis: Analysis | None
    error: str | None = None
    blocked_commands: list[str] = field(default_factory=list)  # 걸러낸 명령어 (로그에는 개수만 남긴다)
    detail: str | None = None  # JSON이 깨진 이유와 위치 (로그용)


def parse_analysis(text: str) -> ParseResult:
    data, detail = _extract_json(text)
    if data is None:
        return ParseResult(analysis=None, error="응답 형식 오류: JSON이 아님", detail=detail)
    try:
        analysis = Analysis.model_validate(data)
    except ValidationError as exc:
        fields = sorted({".".join(str(part) for part in err["loc"]) for err in exc.errors()})
        return ParseResult(analysis=None, error=f"응답 형식 오류: {', '.join(fields)}")

    safe, blocked = [], []
    for command in analysis.commands:
        if len(command.command) <= MAX_COMMAND_CHARS and is_read_only(command.command):
            safe.append(command)
        else:
            blocked.append(command.command)
    analysis.commands = safe[:MAX_COMMANDS]
    return ParseResult(analysis=analysis, blocked_commands=blocked)


def _extract_json(text: str) -> tuple[dict | None, str | None]:
    """(꺼낸 객체, 실패 이유)를 돌려준다."""
    # 지시해도 ```json ... ``` 으로 감싸거나 앞뒤에 문장을 붙이는 경우가 있어, 첫 { 부터 마지막 } 까지를 꺼낸다
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None, "중괄호 없음"
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        # 위치는 원문 기준으로 바꿔 남긴다 (로그의 앞뒤 일부와 맞춰 보기 위해)
        return None, f"{exc.msg} (원문 위치 {start + exc.pos})"
    return data, None  # { 로 시작해 } 로 끝나므로 성공하면 항상 객체다


# ---------- 명령어 검사 ----------

# 이름만으로 상태를 바꾸는 명령어
FORBIDDEN_PROGRAMS = {
    "rm", "mv", "cp", "kill", "pkill", "killall", "reboot", "shutdown", "poweroff", "halt",
    "mkfs", "dd", "chmod", "chown", "truncate", "shred", "tee", "sudo", "su",
    "ansible", "ansible-playbook", "iptables", "nft", "crontab", "useradd", "userdel", "passwd",
}  # fmt: skip

# 프로그램별로 금지하는 하위 명령.
# "kubectl -n app delete pod x"처럼 옵션 값이 하위 명령 앞에 올 수 있어, 위치와 상관없이 단어가 하나라도 있으면 막는다.
# (예: 이름이 딱 "start"인 컨테이너의 로그 조회도 막히지만, 안전한 쪽으로 틀리는 편을 택했다)
FORBIDDEN_SUBCOMMANDS = {
    "kubectl": {
        "delete", "apply", "create", "edit", "patch", "replace", "scale", "rollout", "drain",
        "cordon", "uncordon", "exec", "cp", "label", "annotate", "taint", "set", "run",
        "expose", "autoscale", "debug", "port-forward", "attach", "proxy",
    },
    "systemctl": {
        "start", "stop", "restart", "reload", "try-restart", "reload-or-restart", "enable",
        "disable", "mask", "unmask", "kill", "isolate", "daemon-reload", "reset-failed",
    },
    "docker": {
        "run", "stop", "start", "restart", "rm", "rmi", "kill", "exec", "up", "down", "pull",
        "push", "prune", "create", "update", "pause", "unpause", "cp", "commit", "build",
        "volume", "network", "system", "image", "container",
    },
    "openstack": {
        "create", "delete", "set", "unset", "reboot", "migrate", "rebuild", "resize", "stop",
        "start", "pause", "unpause", "suspend", "resume", "shelve", "unshelve", "add", "remove",
        "evacuate", "lock", "unlock", "rescue", "unrescue",
    },
    "terraform": {"apply", "destroy", "import", "taint", "untaint", "state", "init"},
    "helm": {"install", "upgrade", "uninstall", "delete", "rollback"},
}  # fmt: skip

# 앞에 붙어 다른 명령을 실행하는 프로그램. 떼어 내고 뒤의 명령으로 판단한다 (xargs rm → rm)
WRAPPERS = {"xargs", "env", "nohup", "nice", "timeout", "watch", "time", "command", "exec"}
# aws CLI: 상태를 바꾸는 동작 이름(create-*, delete-*, s3 cp 등)이 하나라도 있으면 막는다
AWS_WRITE_ACTION = re.compile(
    r"^(create|delete|put|update|modify|start|stop|terminate|run|invoke|send|attach|detach|associate|"
    r"disassociate|reboot|set|tag|untag|remove|add|enable|disable|import|restore|register|deregister|"
    r"publish|purge|cancel|copy|reset|change|accept|reject|revoke|authorize|replace|release|allocate|"
    r"apply|batch|execute|upload|sync|cp|mv|rm|rb|mb)(-|$)"
)
# find의 실행·삭제 옵션
FIND_ACTIONS = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls"}
# 데이터를 보내는 curl/wget 옵션
SENDS_DATA = re.compile(r"(^|\s)(-X\s*(POST|PUT|PATCH|DELETE)|--request\s+(POST|PUT|PATCH|DELETE)|-d\b|--data\S*|-F\b|--form|-T\b|--upload-file|--post-data|--post-file|--method)", re.IGNORECASE)  # noqa: E501
# 파일에 쓰는 리다이렉션: "> /tmp/x", ">> log". PromQL 비교(> 4)는 숫자가 와서 걸리지 않는다
WRITE_REDIRECT = re.compile(r">>?\s*[/~.A-Za-z_]")
# sed -i (파일 직접 수정)
SED_IN_PLACE = re.compile(r"(^|\s)-i\b|--in-place")
# 명령을 잇는 기호: | ; && || 그리고 $( ) 나 `...` 안의 명령
SEGMENT_SPLIT = re.compile(r"\|\||&&|[|;\n]|\$\(|`")


def is_read_only(command: str) -> bool:
    """명령어를 잇는 기호로 나눈 조각이 모두 읽기 전용이면 True."""
    if WRITE_REDIRECT.search(command):
        return False
    return all(_segment_is_read_only(segment) for segment in SEGMENT_SPLIT.split(command))


def _segment_is_read_only(segment: str) -> bool:
    try:
        words = shlex.split(segment)
    except ValueError:
        # 따옴표 짝이 안 맞는 등 해석할 수 없으면 공백으로만 나눈다
        words = segment.split()
    # 서브셸 괄호 잔여물을 떼어 낸다 ("$(rm -rf /)" → "rm", "-rf", "/")
    words = [word.strip("()") for word in words]
    words = [word for word in words if word]

    # xargs, env 같은 앞잡이 명령과 그 옵션(-n1, VAR=값)을 떼어 낸다
    while words and _program_name(words[0]) in WRAPPERS:
        words = words[1:]
        while words and (words[0].startswith("-") or "=" in words[0]):
            words = words[1:]
    if not words:
        return True

    program = _program_name(words[0])
    args = words[1:]
    # 옵션(-n, --since)을 뺀 단어들. 옵션 값(-n 뒤의 app)도 섞이지만 금지 단어 검사에는 상관없다
    positional = [arg for arg in args if not arg.startswith("-")]

    if program in FORBIDDEN_PROGRAMS:
        return False
    if program in ("curl", "wget") and SENDS_DATA.search(segment):
        return False
    if program == "sed" and SED_IN_PLACE.search(segment):
        return False
    if program == "find" and FIND_ACTIONS.intersection(args):
        return False
    if program == "aws":
        return not any(AWS_WRITE_ACTION.match(word) for word in positional)

    forbidden = FORBIDDEN_SUBCOMMANDS.get(program, set())
    return not any(word in forbidden for word in positional)


def _program_name(word: str) -> str:
    return word.rsplit("/", 1)[-1]  # /usr/bin/kubectl → kubectl
