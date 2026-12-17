"""Goal-scoped retrieval, evidence needs and follow-up admission."""

import re
from .research_scan import CASH, REV, PROFIT, COST, CAPEX, OWNER, CORE, METRICS, STOCKS
from app.retrieval.intent import parse_query_intent

# Keys identify evidence needs, not conclusions. A hit is a lead for the model.
NEEDS = {
    "口径": (
        "追溯|调整前|调整后|跨报告|重述",
        "search",
        "追溯调整及合并范围变化",
        "追溯调整|追溯重述",
        [REV, PROFIT, OWNER],
    ),
    "收入构成": (
        "收入构成|收入结构|分产品|主营业务构成",
        "note",
        "营业收入和营业成本",
        "主营业务|其他业务",
        [REV, COST, PROFIT],
    ),
    "偿债": (
        "偿债|债务|短期借款|流动性",
        "search",
        "借款变动原因",
        "借款|偿债|授信",
        [
            "短期借款",
            "货币资金",
            "流动资产合计",
            "流动负债合计",
            CASH,
            "短期有息债务合计",
            "可支配资金",
        ],
    ),
    "现金流": (
        "现金流|盈利质量|现金含量",
        "search",
        "经营活动现金流量净额变动原因",
        "经营活动|回款|采购",
        [CASH, PROFIT, OWNER, CORE, CAPEX, "存货", "应收账款", REV],
    ),
    "盈利": (
        "营业收入.{0,5}原因|盈利变化|利润.{0,5}原因|毛利",
        "search",
        "营业收入下降原因",
        "营业收入变动|销售价格|销量|成本变动",
        [REV, COST, PROFIT, OWNER, CORE, "营业利润"],
    ),
    "资产质量": (
        "应收|存货|资产质量|减值",
        "note",
        "存货及跌价准备",
        "账龄|坏账|跌价|减值",
        ["存货", "应收账款", "资产减值损失", REV, COST],
    ),
    "经营": (
        "经营情况|经营诊断|同行|同业",
        "search",
        "主要业绩驱动因素及经营情况",
        "销售|产品|经营",
        [REV, COST, PROFIT, CASH],
    ),
}
RELATED = {
    "盈利": "利润|收入|产销|价格|销量|成本|毛利|费用|非经常|业务|追溯|合并",
    "经营": "经营|销售|产品|价格|收入|利润|成本|产能|业务|销量",
    "现金流": "现金|回款|存货|应收|应付|采购|结算|票据|销售|销量|资本支出|非经常",
    "偿债": "借款|负债|债务|授信|货币资金|受限|偿债|融资|流动性|票据|到期",
    "资产质量": "应收|账龄|存货|坏账|减值|跌价|商誉",
    "收入构成": "分产品|业务|收入|产销|价格|销量|成本",
    "口径": "调整|合并|重述|政策|更正|原始披露|追溯",
}


def route(s):
    q = s["goal"]
    intent = parse_query_intent(q)
    if (
        len(s["companies"]) == len(s["years"]) == 1
        and intent.operation == "value"
        and not intent.ambiguity
        and not intent.calculate
        and not intent.compare
        and len(intent.metrics) == 1
        and intent.metrics[0] in METRICS
        and intent.metrics[0] in q
        and ("年末" not in q or intent.metrics[0] in STOCKS)
        and re.fullmatch(
            r"(?:请问|请|查询|查|的|合并|年报|年末|年度|年|末|元|为|是|多少|几|[？?，,。\s])*",
            re.sub(
                r"20\d{2}",
                "",
                q.replace(s["companies"][0], "").replace(intent.metrics[0], ""),
            ),
        )
        and re.search("多少|几元|查询", q)
        and not re.search(
            "分析|构成|解释|同比|附注|变化|追溯|风险|增长|下降|期初|上年|原因|比较|诊断",
            q,
        )
    ):
        return {"route": "direct", "focus": list(intent.metrics), "needs": []}
    needs = [name for name, (pattern, *_) in NEEDS.items() if re.search(pattern, q)]
    focus = list(
        dict.fromkeys(list(intent.metrics) + [m for n in needs for m in NEEDS[n][-1]])
    )
    return {"route": "research", "needs": needs, "focus": focus}


def seed(s, enqueue):
    for name in s["needs"]:
        _, tool, topic, _, _ = NEEDS[name]
        if name == "盈利":
            topic = "营业收入变动原因" if REV in s["goal"] else "利润变动原因"
        if name == "资产质量" and "应收" in s["goal"]:
            topic = "应收账款及账龄"
        for co in s["companies"]:
            for year in s["years"]:
                enqueue(s, tool, co, year, topic, priority=50)


def related(s, topic):
    return not s.get("needs") or any(re.search(RELATED[n], topic) for n in s["needs"])


def duplicate(a, b):
    def grams(text):
        text = re.sub("及|和|与|情况|分析|变动|变化|说明|原因|[、， ]", "", text)
        return {text[i : i + 2] for i in range(len(text) - 1)}

    x, y = grams(a), grams(b)
    return a == b or (bool(x and y) and len(x & y) / len(x | y) >= 0.75)


def gaps(s, cited=None):
    return [
        f"{co}{year}年{name}"
        for co in s["companies"]
        for year in s["years"]
        for name in s["needs"]
        if not any(
            m["company"] == co
            and m["study_year"] == year
            and name in m.get("matches", [])
            for k, m in s["index"].items()
            if cited is None or k in cited
        )
    ]
