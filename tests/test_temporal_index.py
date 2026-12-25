from datetime import date

import numpy as np
import pytest
from app.agent.entity_discovery import discover, normalize
from app.agent.entity_index import EntityIndex
from app.agent.temporal import project
from app.agent.research_context import Journal


def passage(y, text, **extra):
    return dict(
        company="甲",
        report_year=y,
        source=str(y),
        evidence_id=str(y),
        evidence_type="passage",
        content=text,
        **extra,
    )


def test_sections():
    c = passage(
        2023,
        "分产品 | 分产品 | 分产品\n甲产品 | 21 | 1\n分地区 | 金额\n华北 | 2\n合计 | 2",
    )
    assert list(discover(c)) == [("product", "甲产品", "table")]
    assert normalize("Ａ １") == "a1"
    c = passage(2024, "项目名称 | 金额\n生产工程 | 10\n合计 | 10", section="在建工程")
    assert [r[1] for r in discover(c)] == ["生产工程"]


def test_index(tmp_path):
    path = tmp_path / "i"
    idx = EntityIndex(path)
    c = passage(2022, "分行业 | 收入\n化工 | 10")
    key = ("session", "qdrant:t", "甲")
    assert idx.ingest(*key, [c]) == 1
    assert idx.ingest(*key, [c]) == 0
    journal = Journal(path)
    dates = {}

    def query(cutoff=date.max):
        m, rows, _, u = project(
            journal, "session", ["qdrant:t"], "甲", cutoff, dates, "segment", []
        )
        m.db.close()
        return rows, u

    assert query() == ([], 1)
    dates.update({"2022": "2023-04-01", "2024": "2025-03-01"})
    first = query()[0][0]
    assert first["normalized_name"] == "化工"
    assert idx.ingest(*key, [passage(2024, "分行业 | 收入\n化工 | 29")]) == 1
    second = query()[0][-1]
    assert first["object_id"] == second["object_id"]
    assert second["state"] == "recovered"
    assert query(date(2024, 1, 1))[0] == [first]
    assert len(query()[0]) == 2
    assert not idx.load("other", ["qdrant:t"], "甲", "segment", date.max, dates)[1]


@pytest.mark.parametrize("event", ["split", "merge", "scope_change"])
def test_pending(tmp_path, event):
    idx = EntityIndex(tmp_path / "index")
    c = passage(2024, "", product_name="材料", event=event, disclosed_at="2025-03-01")
    idx.ingest("s", "r", "甲", [c])
    m, rows, _, _ = idx.load("s", ["r"], "甲", "product", date.max, {})
    assert not rows and m.pending[0].event == event
    m.db.close()


def test_persist_candidates(tmp_path):
    idx = EntityIndex(tmp_path / "i")
    cards = [
        passage(y, "", project_name=name, disclosed_at=f"{y + 1}-01-01")
        for y, name in [(2021, "材料加工建设项目"), (2022, "材料加工改造建设项目")]
    ]
    idx.ingest("s", "r", "甲", cards)

    def fail(names):
        raise AssertionError("should not re-embed")

    for fn in (lambda names: np.ones((len(names), 1)), fail):
        m, rows, _, _ = idx.load("s", ["r"], "甲", "project", date.max, {}, fn)
        assert len(m.tracks) == 2 and len(m.candidates) == 1
        assert m.candidates[0].target_name == cards[1]["project_name"]
        m.db.close()
