from pathlib import Path

import pytest

from app.context import facts
from app.context.facts import load_cards, select_cards

REPO_FACTS = Path(__file__).resolve().parent.parent / "facts"

COLLECTOR_CARD = """---
match:
  - {namespace: dangubi, pod: "collector-*"}
  - {namespace: dangubi, deployment: collector}
sources: [health.go]
checked: 2026-12-17
---
- collector 사실
"""


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_card_matches_any_rule_with_glob(tmp_path):
    write(tmp_path, "DangUBI_Collector/collector.md", COLLECTOR_CARD)
    cards = load_cards(tmp_path)

    by_pod = select_cards(cards, [{"namespace": "dangubi", "pod": "collector-7d4f6c66d4-lptjs"}])
    by_deployment = select_cards(cards, [{"namespace": "dangubi", "deployment": "collector"}])

    assert [c.name for c in by_pod] == ["DangUBI_Collector/collector.md"]
    assert [c.name for c in by_deployment] == ["DangUBI_Collector/collector.md"]
    assert by_pod[0].body == "- collector 사실"


@pytest.mark.parametrize(
    "labels",
    [
        {"namespace": "dangubi", "pod": "sync-785fbfc6fc-88nl9"},  # 다른 파드
        {"namespace": "other", "pod": "collector-1"},  # 같은 이름, 다른 네임스페이스
        {"pod": "collector-1"},  # 키 하나가 없음
    ],
)
def test_card_needs_every_key_of_a_rule(tmp_path, labels):
    write(tmp_path, "c.md", COLLECTOR_CARD)
    assert select_cards(load_cards(tmp_path), [labels]) == []


@pytest.mark.parametrize(
    "text",
    [
        "- 앞머리 없음\n",
        "---\nmatch: [{pod: a}]\n- 끝 표시 없음\n",
        "---\nmatch: []\n---\n- 빈 match\n",
        "---\nmatch: [pod]\n---\n- 라벨 묶음이 아님\n",
        "---\nmatch: [{pod: a}]\n---\n\n",
        "---\nmatch: [{pod: [\n---\n- 깨진 YAML\n",
    ],
)
def test_broken_card_is_skipped(tmp_path, text):
    write(tmp_path, "broken.md", text)
    write(tmp_path, "good.md", COLLECTOR_CARD)
    assert [c.name for c in load_cards(tmp_path)] == ["good.md"]


def test_missing_folder_gives_no_cards(tmp_path):
    assert load_cards(tmp_path / "none") == []


def test_limits_count_and_size(tmp_path, monkeypatch):
    monkeypatch.setattr(facts, "MAX_CARDS", 2)
    monkeypatch.setattr(facts, "MAX_CHARS", 30)
    card = "---\nmatch: [{pod: a}]\n---\n{body}\n"
    write(tmp_path, "1.md", card.replace("{body}", "가" * 20))
    write(tmp_path, "2.md", card.replace("{body}", "나" * 20))  # 합치면 30자를 넘어 빠진다
    write(tmp_path, "3.md", card.replace("{body}", "다" * 5))
    write(tmp_path, "4.md", card.replace("{body}", "라" * 1))  # 2장이 차서 빠진다

    chosen = select_cards(load_cards(tmp_path), [{"pod": "a"}])

    assert [c.name for c in chosen] == ["1.md", "3.md"]


def test_repo_cards_are_valid():
    """레포에 넣은 카드가 모두 읽혀야 한다 (깨진 카드는 운영에서 조용히 빠지므로 여기서 잡는다)."""
    paths = sorted(REPO_FACTS.rglob("*.md"))
    assert paths
    assert len(load_cards(REPO_FACTS)) == len(paths)


def test_postgresql_card_matches_wal_volume_and_pods():
    """WAL 볼륨 알람(노드 라벨)과 PostgreSQL 파드 알람 모두에 붙고, 같은 마운트가 아닌 노드 디스크 알람에는 붙지 않는다."""
    cards = load_cards(REPO_FACTS)
    wal = select_cards(cards, [{"instance": "k8s-worker-4", "mountpoint": "/mnt/data/postgresql-wal"}])
    pod = select_cards(cards, [{"namespace": "dangubi-data", "pod": "dangubi-postgresql-1"}])
    root = select_cards(cards, [{"instance": "k8s-worker-4", "mountpoint": "/"}])
    assert [c.name for c in wal] == ["DangUBI_GitOps/postgresql.md"]
    assert [c.name for c in pod] == ["DangUBI_GitOps/postgresql.md"]
    assert root == []

def test_postgresql_card_matches_new_postgres_alerts_without_pod_label():
    """슬롯·디스크 경로 알람은 pod 라벨이 없어도 알람 이름(Postgres*)으로 카드가 붙는다."""
    cards = load_cards(REPO_FACTS)
    slot = select_cards(cards, [{"alertname": "PostgresReplicationSlotRetained", "slot_name": "_cnpg_dangubi_postgresql_3"}])
    flush = select_cards(cards, [{"alertname": "PostgresLoopFlushSlow", "instance": "os-cmp1", "device": "loop3"}])
    other = select_cards(cards, [{"alertname": "KubePodNotReady", "namespace": "monitoring", "pod": "alloy-abcde"}])
    assert [c.name for c in slot] == ["DangUBI_GitOps/postgresql.md"]
    assert [c.name for c in flush] == ["DangUBI_GitOps/postgresql.md"]
    assert other == []
