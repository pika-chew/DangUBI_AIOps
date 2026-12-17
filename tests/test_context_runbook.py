from pathlib import Path

import pytest

from app.context.runbook import MAX_CHARS, load_runbook

REPO_RUNBOOKS = Path(__file__).resolve().parent.parent / "runbooks"


@pytest.fixture
def runbooks(tmp_path):
    (tmp_path / "_default.md").write_text("기본 런북", encoding="utf-8")
    (tmp_path / "NodeMemoryHigh.md").write_text("메모리 런북", encoding="utf-8")
    return tmp_path


def test_alert_specific_runbook_is_used(runbooks):
    runbook = load_runbook(runbooks, "NodeMemoryHigh")

    assert runbook.source == "NodeMemoryHigh.md"
    assert runbook.content == "메모리 런북"
    assert runbook.error is None


def test_default_is_used_when_no_specific_runbook(runbooks):
    runbook = load_runbook(runbooks, "KubePodCrashLooping")

    assert runbook.source == "_default.md"
    assert runbook.content == "기본 런북"


def test_unsafe_alertname_cannot_escape_folder(runbooks):
    # 런북 폴더 밖에 파일을 두고, 경로 이동 문자로 읽으려고 시도한다
    (runbooks.parent / "secret.md").write_text("비밀", encoding="utf-8")

    runbook = load_runbook(runbooks, "../secret")

    assert runbook.source == "_default.md"
    assert runbook.content == "기본 런북"


def test_empty_alertname_uses_default(runbooks):
    assert load_runbook(runbooks, "").source == "_default.md"


def test_long_runbook_is_truncated(runbooks):
    (runbooks / "Big.md").write_text("가" * (MAX_CHARS + 100), encoding="utf-8")

    assert len(load_runbook(runbooks, "Big").content) == MAX_CHARS


def test_missing_default_is_reported(tmp_path):
    runbook = load_runbook(tmp_path, "Anything")

    assert runbook.content is None
    assert runbook.error is not None


def test_repo_has_default_runbook():
    # 레포에 _default.md가 실제로 있어야 운영에서 런북 없이 분석하는 일이 없다
    assert load_runbook(REPO_RUNBOOKS, "NoSuchAlert").source == "_default.md"


def test_disk_critical_has_its_own_runbook():
    # Critical이 뜨면 AlmostFull이 억제되므로 Critical 분석에도 디스크 확인 순서가 들어가야 한다
    runbook = load_runbook(REPO_RUNBOOKS, "NodeDiskCritical")
    assert runbook.source == "NodeDiskCritical.md"
    assert "AlmostFull" in runbook.content and "du -x" in runbook.content
