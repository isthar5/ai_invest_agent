import asyncio
from app.agent.research_claims import typed
from app.agent.research_tools import FinanceTools
from app.agent.research_model import validate

BASE = dict(
    company="甲",
    scope="合并",
    report_year=2025,
    verification_status="exact",
    metric="营业收入",
    unit="元",
)
CALC = dict(BASE, inputs=["a", "b"], formula="current - base", value="-5")
LINE = "营业收入下降主要是由于产品价格下降"
ROW = dict(id="x", kind="管理层解释", text=LINE, refs=["C1", "P1"])
BANK = dict(C1=CALC, P1=dict(BASE, content=LINE))


def test_cascade_and_recovery():
    rows = [
        ROW,
        dict(id="y", kind="推断", text="可能存在风险", refs=["C1"], depends=["x"]),
        dict(id="z", kind="事实", text="收入变动", refs=["C1"]),
    ]
    out, g = typed(
        rows, BANK | dict(P2=dict(BASE, content="营业收入下降并非由于产品价格下降"))
    )
    assert g["x"]["counter"] == ["P2"]
    assert not g["y"]["valid"] and out[2] == rows[2]
    assert all(n["valid"] for n in typed(rows, BANK)[1].values())


def test_bad_support():
    for change in [
        dict(company="乙"),
        dict(report_year=2024),
        dict(scope="母公司"),
        dict(content="营业收入上升主要是由于产品价格上升"),
    ]:
        assert not typed([ROW], BANK | dict(P1=BANK["P1"] | change))[1]["x"]["valid"]


def test_locked_value():
    valid, _ = validate(
        [dict(kind="事实", type="calculation", text="差额99元", refs=["C1"])], BANK
    )
    assert "-5元" in valid[0]["text"] and "99" not in valid[0]["text"]


def test_compare_trace():
    tools = FinanceTools(None, None)
    cells = [
        dict(
            BASE,
            evidence_id="a",
            period="2025年",
            role="current",
            value="5",
            disclosure_version="原始披露",
        ),
        dict(
            BASE,
            evidence_id="b",
            period="2024年",
            role="prior",
            value="10",
            disclosure_version="调整后",
        ),
    ]
    tools.cards = lambda *_: cells
    rows = asyncio.run(tools.compare({}, {}))["calculations"]
    assert rows[0]["inputs"] == ["a", "b"] and rows[0]["value"] == "-5"
    assert rows[0]["versions"] == ["原始披露", "调整后"]
    cells.append(cells[0])
    assert not asyncio.run(tools.compare({}, {}))["calculations"]


def test_no_ambiguous_model_amount():
    rows, _ = validate(
        [dict(kind="事实", type="calculation", text="差额99元", refs=["C1", "P1"])],
        BANK,
    )
    assert rows[0]["kind"] == "待验证" and "99" not in rows[0]["text"]
