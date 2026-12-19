"""Follow-up signals for annual reports. Monetary inputs use yuan."""

from decimal import Decimal as D
from app.retrieval.compute import change, OK

REV = "营业收入"
PROFIT = "净利润"
CASH = "经营活动产生的现金流量净额"
COST = "营业成本"
OWNER = "归属于上市公司股东的净利润"
CORE = "归属于上市公司股东的扣除非经常性损益的净利润"
CAPEX = "购建固定资产、无形资产和其他长期资产支付的现金"
LOSS = "资产减值损失"
FLOWS = (
    REV,
    PROFIT,
    CASH,
    COST,
    OWNER,
    CORE,
    CAPEX,
    LOSS,
    "营业利润",
    "利润总额",
    "所得税费用",
)
STOCKS = (
    "一年内到期的非流动负债",
    "资产总计",
    "负债合计",
    "所有者权益合计",
    "短期有息债务合计",
    "可支配资金",
    "存货",
    "应收账款",
    "货币资金",
    "短期借款",
    "商誉",
    "流动资产合计",
    "流动负债合计",
)
METRICS = FLOWS + STOCKS
DEFAULTS = dict(
    spread_pp=5,
    margin_pp=1,
    nonrecurring_pct=20,
    cash_cover=1,
    capex_cover=1,
    impairment_pct=10,
    turnover_drop_pct=10,
)


def scan(cards, thresholds):
    values = {(c["metric"], c["role"]): c for c in cards}
    signals, gaps, calculations = [], [], []
    limits = {k: D(str(v)) for k, v in {**DEFAULTS, **thresholds}.items()}

    def pair(metric):
        return [(metric, "current"), (metric, "prior")]

    def test(title, topic, keys, formula, threshold, fn):
        if any(k not in values for k in keys):
            gaps.append(title + "缺少可比数据")
            return
        items = [values[k] for k in keys]
        args = [D(c["yuan"]) for c in items]
        try:
            score = fn(*args)
        except ArithmeticError:
            gaps.append(title + "分母非正或基数不可比")
            return
        score = D(score)
        calculated = dict(
            metric=title,
            formula=formula,
            value=str(round(score, 4)),
            threshold=str(limits[threshold]),
            inputs=[c["evidence_id"] for c in items],
        )
        calculations.append(calculated)
        if score > limits[threshold]:
            signals.append(
                dict(
                    **calculated,
                    topic=topic,
                    hypothesis=title + "，需结合披露及反证核验",
                )
            )

    def div(a, b):
        if b <= 0:
            raise ArithmeticError()
        return a / b

    def growth(a, b):
        facts = [dict(value=str(n), unit="元") for n in (a, b)]
        row = change(*facts, ("rate",), "同比")[0]
        if row["status"] != OK:
            raise ArithmeticError()
        return D(row["value"])

    for left, right, title, topic in [
        (REV, PROFIT, "营收增速超过利润增速", "营业收入和净利润变化原因"),
        (PROFIT, CASH, "利润增速超过经营现金流增速", "经营现金流变化原因"),
        ("应收账款", REV, "应收增速超过营收增速", "应收账款账龄及坏账风险"),
        ("存货", COST, "存货增速超过成本增速", "存货及跌价准备"),
    ]:
        test(
            title,
            topic,
            pair(left) + pair(right),
            f"{left}同比% - {right}同比% (百分点)",
            "spread_pp",
            lambda a, b, c, d: growth(a, b) - growth(c, d),
        )
    test(
        "毛利率下降",
        "营业成本和产品价格变化原因",
        pair(COST) + pair(REV),
        "100 × (本期成本率 - 上期成本率)",
        "margin_pp",
        lambda a, b, c, d: 100 * (div(a, c) - div(b, d)),
    )
    test(
        "净利率下降",
        "净利润变化原因",
        pair(PROFIT) + pair(REV),
        "100 × (上期净利率 - 本期净利率)",
        "margin_pp",
        lambda a, b, c, d: 100 * (div(b, d) - div(a, c)),
    )
    test(
        "非经常性收益占比较高",
        "非经常性损益构成",
        [(OWNER, "current"), (CORE, "current")],
        "100 × (归母 - 扣非归母) / 归母",
        "nonrecurring_pct",
        lambda a, b: 100 * div(a - b, a),
    )
    test(
        "短期借款超过货币资金",
        "短期借款及流动性风险",
        [("短期借款", "current"), ("货币资金", "current")],
        "短期借款 / 货币资金",
        "cash_cover",
        div,
    )
    test(
        "资本开支超过经营现金流",
        "投资活动现金流量净额变动原因",
        [(CAPEX, "current"), (CASH, "current")],
        "购建长期资产支出 / 经营净现金流",
        "capex_cover",
        div,
    )
    test(
        "资产减值影响较大",
        "资产减值和商誉减值风险",
        [(LOSS, "current"), (PROFIT, "current")],
        "100 × max(0, -资产减值损失) / 净利润",
        "impairment_pct",
        lambda a, b: 100 * div(max(0, -a), b),
    )
    test("商誉增长较快", "商誉减值测试", pair("商誉"), "商誉同比%", "spread_pp", growth)
    test(
        "期末营运资金周转代理指标下降",
        "应收账款及存货变动原因",
        pair(REV) + pair("流动资产合计") + pair("流动负债合计"),
        "100 × (1 - 本期营业收入/期末营运资金 ÷ 上期营业收入/上期末营运资金)",
        "turnover_drop_pct",
        lambda a, b, c, d, e, f: 100 * (1 - div(div(a, c - e), div(b, d - f))),
    )
    return dict(signals=signals, gaps=gaps, calculations=calculations)
