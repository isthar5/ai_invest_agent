import pytest
from app.agent.report_delivery import workspace, changes
from app.agent.research_report import build, render_report


@pytest.fixture
def case():
    s = dict(
        companies=["甲"], years=[2025], goal="盈利", conflicts=[], index=["x", "y"]
    )
    bank = {
        k: dict(
            company="甲",
            report_year=2025,
            study_year=2025,
            scope="合并",
            metric="营业收入",
            value=v,
            yuan=v,
            evidence_id=k,
            evidence_type="fact",
            verification_status="exact",
            page_num=4,
            role=r,
            period=p,
        )
        for k, v, r, p in [
            ("x", "200000000", "current", "2025年"),
            ("y", "100000000", "prior", "2024年"),
        ]
    }
    cards = build(s, bank.__getitem__)
    rows = [{} for _ in range(8)]
    s["annual_report"] = dict(
        evidence=cards,
        markdown=render_report(s, cards, rows),
        quality=dict(remaining=[1]),
        initial_sections=rows,
        model_sections=rows,
        history=[],
    )
    return s, bank


def test_review_and_fact_jump(case):
    s, bank = case
    page = workspace(s, bank.__getitem__)
    assert page["inputs"]["y"]["period"] == "2024年"
    assert page["quality"]["status"] == "review"
    assert page["quality"]["checked"] == 1


@pytest.mark.parametrize(
    "target", ["markdown", "fact", "card", "empty_column", "reference"]
)
def test_block(case, target):
    s, bank = case
    report = s["annual_report"]
    if target == "fact":
        bank["x"]["yuan"] = "900"
    elif target == "card":
        next(iter(report["evidence"].values()))["content"] = "错误"
    elif target == "empty_column":
        report["markdown"] = report["markdown"].replace("| 报表 |", "| | 报表 |")
    elif target == "reference":
        report["markdown"] += "\n*依据　S9.99*"
    else:
        report["markdown"] = report["markdown"].replace("亿元", "万元")
    assert workspace(s, bank.__getitem__)["quality"]["status"] == "blocked"


def test_raw_unit_conflict(case):
    s, bank = case
    bank["x"]["raw_fact"] = dict(unit="万元", raw="200000000")
    assert workspace(s, bank.__getitem__)["quality"]["status"] == "blocked"


def test_diff_preserves_both():
    a, b = "收入上升，成本持平", "收入下降，成本持平"
    diff = changes(a, b)
    assert "".join(x for _, x, _ in diff) == a
    assert "".join(x for _, _, x in diff) == b
