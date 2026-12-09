import sqlite3
from datetime import UTC, datetime

import pytest

from app.dedup import RETENTION_SECONDS, DedupStore, dedup_key
from app.models import Alert

WINDOW = 30 * 60
T0 = 1_765_245_000.0  # 아무 시각 (유닉스 초)


@pytest.fixture
def store(tmp_path):
    return DedupStore(tmp_path / "data" / "ai-analyzer.db")


def make_alert(name):
    return Alert(status="firing", labels={"alertname": name}, starts_at=datetime.now(UTC))


def test_key_combines_group_key_and_sorted_names():
    alerts = [make_alert("B"), make_alert("A"), make_alert("B")]
    assert dedup_key("g1", alerts) == "g1|A,B"


def test_first_time_is_new(store):
    reservation = store.reserve("k", T0, WINDOW)
    assert reservation.is_new and reservation.count == 1


def test_repeat_in_window_counts_up_and_returns_message(store):
    store.reserve("k", T0, WINDOW)
    store.save_message("k", "C0TEST", "111.222", "처음 글")

    second = store.reserve("k", T0 + 60, WINDOW)
    third = store.reserve("k", T0 + 120, WINDOW)

    assert not second.is_new and second.count == 2
    assert (third.count, third.channel, third.ts, third.text) == (3, "C0TEST", "111.222", "처음 글")


def test_repeat_while_first_analysis_in_progress_has_no_ts(store):
    store.reserve("k", T0, WINDOW)
    reservation = store.reserve("k", T0 + 5, WINDOW)
    assert not reservation.is_new and reservation.ts is None


def test_window_counts_from_first_analysis(store):
    # 반복이 계속 와도 창은 늘어나지 않는다. 처음 분석 후 30분이 지나면 다시 분석한다
    store.reserve("k", T0, WINDOW)
    store.reserve("k", T0 + 25 * 60, WINDOW)

    reservation = store.reserve("k", T0 + WINDOW, WINDOW)

    assert reservation.is_new and reservation.count == 1


def test_different_keys_are_independent(store):
    store.reserve("a", T0, WINDOW)
    assert store.reserve("b", T0, WINDOW).is_new


def test_save_message_returns_count_seen_during_analysis(store):
    store.reserve("k", T0, WINDOW)
    store.reserve("k", T0 + 10, WINDOW)  # 분석 중에 또 옴

    assert store.save_message("k", "C0TEST", "111.222", "글") == (2, T0 + 10)


def test_release_allows_new_analysis(store):
    store.reserve("k", T0, WINDOW)
    store.release("k")
    assert store.reserve("k", T0 + 1, WINDOW).is_new


def test_records_survive_restart(tmp_path):
    path = tmp_path / "ai-analyzer.db"
    DedupStore(path).reserve("k", T0, WINDOW)

    # 컨테이너가 재시작되어 새로 연 것과 같다
    assert not DedupStore(path).reserve("k", T0 + 60, WINDOW).is_new


def test_old_records_are_deleted(store):
    store.reserve("old", T0, WINDOW)

    store.reserve("other", T0 + RETENTION_SECONDS + 1, WINDOW)

    with sqlite3.connect(store.path) as conn:
        keys = [row[0] for row in conn.execute("SELECT key FROM analyses")]
    assert keys == ["other"]
