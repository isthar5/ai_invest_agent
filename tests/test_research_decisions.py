from decimal import Decimal
from types import SimpleNamespace as NS
from app.agent.research import enqueue
from app.agent.research_questions import plan, update
from app.agent.research_analysis import (
    analyze,
    OP,
    TOTAL,
    TAX,
    EQUITY,
    ASSETS,
    FREE,
    DEBT,
)
from app.agent.research_scan import PROFIT, CASH, CAPEX, REV, COST
from app.agent.research_tools import income_note


def facts(values):
    return [
        dict(metric=k, role=r, yuan=str(v), evidence_id=k + r)
        for k, pair in values.items()
        for r, v in zip(("current", "prior"), pair)
    ]


def test_bridges_and_dupont():
    cards = facts(
        {
            REV: (100, 90),
            COST: (60, 55),
            OP: (30, 20),
            TOTAL: (29, 20),
            TAX: (9, 5),
            PROFIT: (20, 15),
            CASH: (12,),
            CAPEX: (18,),
            EQUITY: (90, 70),
            ASSETS: (200, 120),
            "负债合计": (110,),
            "应收账款": (12, 8),
            "存货": (25, 15),
            FREE: (50,),
            DEBT: (40,),
        }
    )
    rows, gaps = analyze(cards)
    assert not gaps
    values = {r["metric"]: Decimal(r["value"]) for r in rows}
    assert values["营业利润其他变动残差"] == 5
    assert values["营业外净额变动"] == -1
    assert values["净利润未解释差额"] == 0
    assert values["杜邦ROE（合并含少数股东）"] == 25
    assert values["应收周转率（收入代理）"] == 10
    assert values["存货周转率"] == 3
    assert values["自由现金流代理"] == -6
    assert values["短债资金覆盖"] == Decimal("1.25")
    assert all(r["inputs"] and r["unit"] for r in rows)


def test_no_cash_substitution_or_loss_denominator():
    rows, gaps = analyze(
        facts({PROFIT: (-1,), CASH: (10,), "货币资金": (12,), "短期借款": (2,)})
    )
    assert not {"净现比", "短债资金覆盖"} & {r["metric"] for r in rows}
    assert any("短债" in x for x in gaps)


def test_group_and_counter_search():
    state = dict(goal="存货", tasks=[], conflicts=[])
    signals = [
        dict(metric=m, topic="x", inputs=["a"], value="12", threshold="5")
        for m in ["存货增速超过成本增速", "期末营运资金周转代理指标下降"]
    ]
    plan(state, "甲", 2025, signals, [], enqueue)
    (issue,) = state["issues"]
    assert issue["inputs"] == ["a"] and len(issue["candidates"]) == 5

    def step(key, text):
        update(
            state, state["tasks"][-1], [dict(evidence_id=key, content=text)], enqueue
        )

    step("a", "销量同比下降，产能未增加")
    assert state["tasks"][-1]["topic"] != state["tasks"][0]["topic"]
    step("b", "销量增长")
    assert issue["candidates"][0]["support"] == ["a"]
    assert issue["candidates"][0]["counter"] == ["b"]
    assert not issue["candidates"][2]["support"]
    step("b", "销量增长")
    assert len(state["tasks"]) == 3 and issue["stop"] == "未新增方向性证据"


def test_numbered_note_requires_two_totals_and_unique_match():
    def row(i, cost):
        return NS(
            id=i,
            payload=dict(
                company="甲",
                year=2025,
                section="财务报告 > 4、营业收入和营业成本",
                source="a.pdf",
                text=f"单位：元\n本期发生额\n收入 | 成本\n合计 | 100 | {cost} | 90",
            ),
        )

    rows = [row(1, 40), row(2, 50)]
    p = NS(client=NS(scroll=lambda *a, **kw: (rows, None)), COLLECTION_NAME="test")

    def run():
        return income_note(
            p, dict(company="甲", year=2025), facts({REV: (100,), COST: (40,)})
        )

    assert run()["cards"][0]["point_id"] == "1"
    rows.append(row(3, 40))
    assert not run()["cards"]
    rows.clear()
    assert "索引" in run()["gaps"][0]
