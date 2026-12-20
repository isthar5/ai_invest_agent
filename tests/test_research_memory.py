import json
import sqlite3

import pytest
from app.agent.research_context import Journal
from app.agent.research_memory import timeline, follow_up
from app.agent.research_report import build, render_report
from app.agent.research import enqueue


def annual(
    db, run, year, text, session="a", company="甲", basis="comparable", scope="合并"
):
    state = dict(
        companies=[company],
        years=[year],
        session_id=session,
        run_id=run,
        goal="盈利",
        full_report=True,
        status="completed",
        basis=basis,
        scope="合并",
        tasks=[],
        conflicts=[],
        issues=[
            dict(
                company=company,
                year=year,
                name="盈利",
                priority=30,
                candidates=[dict(hypothesis="销售量下降", support=["p"], counter=[])],
            )
        ],
    )
    base = dict(company=company, study_year=year, report_year=year, scope="合并")
    bank = {
        "p": dict(
            base,
            evidence_id="p",
            evidence_type="passage",
            content=text,
            section="经营",
            page_num=1,
        )
    }
    bank["p"]["scope"] = scope
    for k, amount, y in [("current", "100", year), ("prior", "90", year - 1)]:
        bank[k] = dict(
            base,
            evidence_id=k,
            evidence_type="fact",
            metric="营业收入",
            period=f"{y}年",
            role=k,
            yuan=amount,
            value=amount,
            verification_status="exact",
            page_num=1,
            disclosure_version="原始披露" if k == "current" else "调整后",
        )
    state["index"] = list(bank)
    cards = build(state, bank.__getitem__)
    rows = [{} for _ in range(8)]
    state["annual_report"] = dict(
        evidence=cards,
        model_sections=rows,
        initial_sections=rows,
        quality=dict(remaining=[]),
        markdown=render_report(state, cards, rows),
        history=[],
    )
    with sqlite3.connect(db.path) as conn:
        conn.execute(
            "INSERT INTO research VALUES(?,?,1,?)", (run, session, json.dumps(state))
        )
        conn.executemany(
            "INSERT INTO evidence VALUES(?,?,?)",
            [(run, k, json.dumps(v)) for k, v in bank.items()],
        )
    return state


def test_reverse_and_restate(tmp_path):
    db = Journal(tmp_path / "m")
    annual(db, "old", 2024, "销量下降")
    s = annual(db, "new", 2025, "销量增加")
    page = timeline(db, s)
    assert page["baseline"] == "old"
    v = page["views"][0]
    assert v["change"] == "新增反证线索"
    assert v["previous"]["support"][0]["run"] == "old"
    assert v["current"]["counter"][0]["run"] == "new"
    assert page["differences"][0]["previous"]["yuan"] == "100"
    assert page["differences"][0]["current"]["yuan"] == "90"
    follow_up(db, s, enqueue)
    follow_up(db, s, enqueue)
    assert len(s["tasks"]) == 1 and s["memory_review"]["run"] == "old"


@pytest.mark.parametrize(
    "text,scope,status",
    [
        ("销量增长", "母公司", "未核实"),
        ("暂无数据", "合并", "未核实"),
        ("销量增长，销量下降", "合并", "线索冲突"),
    ],
)
def test_ambiguity(tmp_path, text, scope, status):
    db = Journal(tmp_path / "m")
    annual(db, "a", 2024, "销量下降")
    annual(db, "b", 2024, "销量下降")
    s = annual(db, "c", 2025, text, scope=scope)
    assert timeline(db, s)["baseline"] is None
    assert timeline(db, s, "a")["views"][0]["current"]["status"] == status


def test_unscoped_clue(tmp_path):
    db = Journal(tmp_path / "m")
    s = annual(db, "new", 2025, "销量增加", scope=None)
    view = timeline(db, s)["views"][0]["current"]
    assert view["pending"][0]["direction"] == "counter"
    assert not view["counter"] and view["status"] == "未核实"


def test_isolation(tmp_path):
    db = Journal(tmp_path / "m")
    annual(db, "other", 2024, "", company="乙")
    annual(db, "private", 2024, "", session="b")
    annual(db, "original", 2024, "", basis="original")
    annual(db, "future", 2026, "")
    s = annual(db, "current", 2025, "")
    assert not timeline(db, s)["options"]
    for key in ("other", "private", "original", "future", "current"):
        with pytest.raises(KeyError):
            timeline(db, s, key)
