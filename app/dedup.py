"""같은 알람의 반복 분석을 막는다 (지시서 1단계 4번).

Alertmanager는 계속 울리는 알람을 여러 번 다시 보낸다 (묶음이 바뀌면 group_interval마다, 아니면 repeat_interval마다).
groupKey + alertname이 같은 알람이 DEDUP_WINDOW_MINUTES 안에 다시 오면 Bedrock을 부르지 않고,
처음 올린 Slack 메시지에 반복 횟수만 갱신한다. 시간은 처음 분석한 시각부터 센다.

상태는 SQLite 파일(DATA_DIR/ai-analyzer.db)에 저장해 재시작해도 유지된다.
운영에서는 DATA_DIR(/data)가 호스트 /var/lib/monitoring/ai-analyzer 볼륨이다.
"""

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.config import get_settings
from app.models import Alert

DB_FILE = "ai-analyzer.db"
RETENTION_SECONDS = 7 * 24 * 3600  # 7일 지난 기록은 지운다


@dataclass
class Reservation:
    is_new: bool  # True: 처음(또는 창 밖)이라 새로 분석한다. False: 반복이다
    count: int  # 이번 것을 포함한 횟수
    channel: str | None = None  # 반복일 때 고칠 메시지 위치
    ts: str | None = None  # 반복인데 None이면 첫 분석이 아직 진행 중이다
    text: str | None = None  # 처음 올린 메시지 글 (반복 표시를 붙여 다시 올린다)


def dedup_key(group_key: str, alerts: list[Alert]) -> str:
    # 묶음 기준(group_by)에 alertname이 있어 보통 이름은 1개지만, 여러 개여도 같은 키가 되게 정렬한다
    names = ",".join(sorted({alert.name for alert in alerts}))
    return f"{group_key}|{names}"


class DedupStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        # 같은 프로세스 안의 동시 요청(백그라운드 스레드)을 줄 세운다. 다른 프로세스와는 SQLite 잠금으로 막는다
        self._lock = threading.Lock()
        with self._db() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS analyses (
                    key        TEXT PRIMARY KEY,
                    first_seen REAL NOT NULL,   -- 처음 분석한 시각 (유닉스 초)
                    last_seen  REAL NOT NULL,   -- 마지막으로 받은 시각
                    count      INTEGER NOT NULL,
                    channel    TEXT,
                    ts         TEXT,            -- Slack 메시지 ID. 분석 중이면 NULL
                    text       TEXT             -- Slack에 올린 글
                )
                """
            )

    def reserve(self, key: str, now: float, window_seconds: float) -> Reservation:
        """확인과 기록을 한 번에 한다. 창 안에 기록이 있으면 횟수만 올리고, 없으면 "분석 중"으로 먼저 기록한다.

        먼저 기록해 두는 이유: 같은 알람 2건이 거의 동시에 오면 둘 다 분석하는 일을 막기 위해서다.
        """
        with self._lock, self._db() as conn, self._transaction(conn):
            conn.execute("DELETE FROM analyses WHERE last_seen < ?", (now - RETENTION_SECONDS,))
            row = conn.execute(
                "SELECT first_seen, count, channel, ts, text FROM analyses WHERE key = ?", (key,)
            ).fetchone()
            if row and now - row[0] < window_seconds:
                count = row[1] + 1
                conn.execute("UPDATE analyses SET count = ?, last_seen = ? WHERE key = ?", (count, now, key))
                return Reservation(is_new=False, count=count, channel=row[2], ts=row[3], text=row[4])

            conn.execute(
                "INSERT OR REPLACE INTO analyses (key, first_seen, last_seen, count) VALUES (?, ?, ?, 1)",
                (key, now, now),
            )
            return Reservation(is_new=True, count=1)

    def save_message(self, key: str, channel: str, ts: str, text: str) -> tuple[int, float]:
        """올린 메시지를 기록하고 (지금까지의 횟수, 마지막 시각)을 돌려준다.

        분석하는 동안 반복 알람이 들어왔다면 횟수가 2 이상이다. 그때는 호출한 쪽이 반복 표시를 바로 붙인다.
        """
        with self._lock, self._db() as conn, self._transaction(conn):
            conn.execute("UPDATE analyses SET channel = ?, ts = ?, text = ? WHERE key = ?", (channel, ts, text, key))
            row = conn.execute("SELECT count, last_seen FROM analyses WHERE key = ?", (key,)).fetchone()
            return (row[0], row[1]) if row else (1, 0.0)

    def release(self, key: str) -> None:
        """Slack에 올리지 못했을 때 기록을 지운다. 고칠 메시지가 없으니 다음 웹훅 때 다시 분석하게 한다."""
        with self._lock, self._db() as conn, self._transaction(conn):
            conn.execute("DELETE FROM analyses WHERE key = ?", (key,))

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        # isolation_level=None: 트랜잭션을 아래 _transaction에서 직접 연다
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _transaction(self, conn: sqlite3.Connection) -> Iterator[None]:
        # IMMEDIATE: 시작하자마자 쓰기 잠금을 잡아, 확인과 기록 사이에 다른 요청이 끼어들지 못하게 한다
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")


@lru_cache
def get_dedup_store() -> DedupStore:
    """앱 시작 때 한 번 만든다. 데이터 폴더에 쓸 수 없으면 여기서 실패해 바로 알 수 있다."""
    return DedupStore(get_settings().data_dir / DB_FILE)
