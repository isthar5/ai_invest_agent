import pytest
from app.agent.research import initialize, Request, CHEMICAL_STOCK_POOL
from app.agent.research_report import diagnose, repair, organize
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


def test_shared_comparisons():
    data = {
        "S2.1": dict(metric="营业收入", delta="4"),
        "S3.1": dict(metric="营业利润", delta="-2"),
        "S4.1": dict(metric="经营净现金流与利润差额变动", delta="-2"),
        "S5.1": dict(metric="存货", delta=None),
    }
    assert not contradicts(
        "推翻该判断的条件是现金流与利润差额扩大。存货减少项转为调减现金流", data
    )
    assert contradicts("营业利润降幅大于收入降幅", data)
    assert contradicts("存货同比上升", data)
    original = dict(
        kind="推断",
        text="营业利润降幅大于收入降幅，净利润随之下降，所得税费用下降缓冲了部分利润压力。",
        refs=["S3.1"],
    )
    fixed, trace = repair([{}, {}, original], data, {}, None)
    assert trace["local"] == [3]
    assert "营业收入同比上升，营业利润同比下降" in fixed[2]["text"]
    assert "S2.1" in fixed[2]["refs"] and "所得税费用" in fixed[2]["text"]


def test_local_budget_and_citation_isolation():
    data = {
        f"S{i}.1": dict(kind="原文", page_num=i, content="经营情况")
        for i in range(1, 4)
    }

    def good(i):
        return dict(
            id=i,
            kind="推断",
            refs=[f"S{i}.1"],
            text="本期"
            + "经营情况" * i
            + "仍受市场景气变化影响，采购成本变化的实际贡献需要继续核实。",
        )

    rows = [good(1), {}, good(3)]
    calls = []

    def ask(system, ctx, *_):
        calls.append(ctx)
        return dict(sections=[dict(good(1), text="意外改写"), good(2)])

    result, trace = repair(rows, data, {}, ask)
    assert len(calls) == 1 and list(calls[0]["chapters"]) == [2]
    assert result == [good(1), good(2), good(3)] and not trace["remaining"]
    assert not diagnose(result, data)
    assert repair(result, data, {}, ask)[0] == result and len(calls) == 1

    def fail(*_):
        raise RuntimeError("cost budget")

    assert repair(rows, data, {}, fail)[1]["remaining"].keys() == {2}
    assert organize({"sections": [good(3), good(1)]}, [1, 2, 3]) == {
        1: good(1),
        3: good(3),
    }
    assert organize({"sections": [good(2), good(2)]}, [2]) == {2: {}}
