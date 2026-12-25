import pytest
from app.agent.research_hypotheses import decide
from app.agent.research_report import disclosure_changes
from app.agent.research_memory import follow_up


@pytest.mark.parametrize(
    "movement, support, counter, status",
    [
        (None, [], [], "证据不足"),
        ("上升", ["s"], [], "获得支持"),
        ("下降", [], [], "出现反证"),
        ("下降", [], ["c"], "已被推翻"),
        ("上升", ["s"], ["c"], "出现反证"),
    ],
)
def test_direction(movement, support, counter, status):
    assert (
        decide([dict(direction="上升", observed=movement)], support, counter) == status
    )


def test_mixed():
    rows = [dict(direction="上升", observed=d) for d in ["上升", "下降"]]
    assert decide(rows, [], []) == "需要修正"


def test_versions():
    v = dict(
        metric="收入",
        company="甲",
        year=2025,
        before=dict(unit="元", value="100000000"),
        after=dict(unit="元", value="200000000"),
    )
    assert "1.00→2.00" in disclosure_changes(
        dict(companies=["甲"], years=[2025], resolutions=[v])
    )


def test_disabled(tmp_path):
    from app.agent.research_context import Journal

    state = dict(full_report=True, memory_enabled=False)
    follow_up(Journal(tmp_path / "a"), state, None)
    assert "memory" not in state


def test_no_disclosure_claim_from_masked_text():
    from app.agent.research_hypotheses import qualify

    r = qualify(dict(note="年报未披露应收账款", open="未提供数据"))
    assert not r["open"] and "未披露" not in r["note"]


def test_patterns_not_empty():
    import re
    from app.retrieval.disclosure import SEGMENT, DISCUSSION, SUBSIDIARY

    assert all(
        not re.search(pattern, "") for pattern in (SEGMENT, DISCUSSION, SUBSIDIARY)
    )
