from decimal import Decimal
from app.agent.research_analysis import analyze, note_analysis
from app.agent.research_claims import graded
from app.agent.research_model import ModelPolicy
from app.agent.research_scan import CASH, PROFIT, OWNER, CORE, REV, COST
from app.agent.research_notes import ADJUST


def test_default_no_experimental_pass():
    policy = ModelPolicy(None, len, 4096)
    assert not policy.strict and not policy.auto_repair


def test_disclosure_without_bridge():
    line = "原材料价格上涨导致产品毛利下降"
    r = graded(
        dict(kind="管理层解释", text=line, refs=["P"]), {"P": dict(content=line)}
    )
    assert r["level"] == "disclosure" and r["text"] == line
    r = graded(
        dict(kind="推断", text="毛利承压", refs=["P", "Q"]),
        {"P": dict(content=line), "Q": dict(content="成本上涨")},
    )
    assert r["level"] == "inference" and "毛利承压" in r["text"]


def test_hard_and_soft():
    def check(text):
        return graded(
            dict(kind="事实", text=text, refs=["C"]),
            {
                "C": dict(
                    metric="收入",
                    unit="元",
                    period="2024年",
                    value="-7",
                    scope="合并",
                    formula="current - base",
                )
            },
        )

    for text in (
        "母公司收入下降",
        "2023年收入为-7元",
        "收入为-7万元",
        "收入同比上升",
        "公司称“需求下降”",
        "收入为8元",
    ):
        assert check(text)["level"] == "unverified"
    assert check("“渠道关闭”无证据支持")["level"] != "unverified"


def test_precomputed():
    cells = [
        dict(metric=m, role=r, yuan=str(v), evidence_id=m + r)
        for m, values in {
            CASH: (18, 20),
            PROFIT: (9, 8),
            OWNER: (8, 6),
            CORE: (5, 5),
            REV: (20, 10),
            COST: (13, 7),
            "营业利润": (12, 10),
            "利润总额": (11, 9),
            "所得税费用": (2, 1),
        }.items()
        for r, v in zip(("current", "prior"), values)
    ]
    vals = {r["metric"]: Decimal(r["value"]) for r in analyze(cells)[0]}
    assert vals["归母减扣非差额变动"] == 2 and vals["毛利率变动"] == 5
    assert vals["经营净现金流与利润差额变动"] == -3 and vals["净利润变动桥"] == 1
    assert "缩小" in note_analysis(ADJUST, {CASH: [18, 20], PROFIT: [9, 8]})
    cells[0]["incomparable"] = True
    assert not any(
        x["metric"] == "经营净现金流与利润差额变动" for x in analyze(cells)[0]
    )


def test_signed_delta_without_metric_alias():
    bank = {
        "C1": dict(
            formula="current - base",
            metric="期内收入",
            value="-40",
            verification_status="exact",
        )
    }
    row = dict(kind="事实", text="收入同比为负方向", refs=["C1"])
    assert graded(row, bank)["level"] == "computed"
    assert graded(row | dict(text="差额为正"), bank)["level"] == "unverified"
