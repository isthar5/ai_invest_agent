import pytest
from app.agent.research import initialize, Request, CHEMICAL_STOCK_POOL
from app.agent.research_report import (
    SECTIONS,
    products,
    build,
    render_report,
    publish,
    contradicts,
    D,
)


def test_annual_plan():
    state = initialize(
        "s",
        Request(
            companies=[next(iter(CHEMICAL_STOCK_POOL.values()))["name"]],
            years=[2025],
            goal="分析营业收入",
            full_report=True,
        ),
        "c",
    )
    assert state["route"] == "research" and len(state["chapters"]) == 8
    assert len({t["id"] for t in state["tasks"]}) == 4


def test_products():
    table = "\n分产品\n测试材料\n80.00\n60.00\n25.00\n分地区"
    assert products([table], D(100))[0]
    assert not products([table.replace("25.00", "45.00")], D(100))[0]
    assert not products([table], D(70))[0]


def test_report_reuse_and_bounds():
    from types import SimpleNamespace

    s = dict(
        companies=["甲"],
        years=[2025],
        session_id="a",
        run_id="b",
        goal="盈利",
        conflicts=[],
        full_report=True,
        status="completed",
        index={"x": {}, "y": {}},
    )

    def read(k):
        return dict(
            company="甲",
            evidence_type="fact",
            evidence_id=k,
            metric="营业收入",
            role="current",
            year=2025,
            study_year=2025,
            report_year=2025,
            scope="合并" if k == "x" else "母公司",
            period="2025年",
            value="100",
            yuan="100",
            verification_status="exact",
            page_num=1,
        )

    b = build(s, read)
    assert len(b) == 1
    text = render_report(s, b, [dict(text="虚假内容", refs=["bad"])])
    assert text.count("## ") == len(SECTIONS) and "虚假内容" not in text
    calls = []

    def ask(*args):
        calls.append(1)
        return {"sections": [{} for _ in range(8)]}

    api = SimpleNamespace(ask=ask, logs=[{"usage": {}}])
    db = SimpleNamespace(read=lambda a, b, k: read(k), save=lambda *a: None)
    assert publish(db, s, api) == publish(db, s, api)
    assert len(calls) == 1
    with pytest.raises(ValueError):
        build(s, lambda k: dict(read(k), report_year=2024))


def test_margin_direction():
    data = {"c": dict(metric="毛利变动", delta="-10")}
    assert contradicts("毛利额与毛利率反而改善", data)
    assert not contradicts("毛利额减少，毛利率改善", data)
