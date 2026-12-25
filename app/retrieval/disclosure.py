"""Where a qualitative disclosure applies, read from the report's own chapter structure.

The accounting scope of an amount is never inferred here. This only says which part of
the business a passage describes, so management discussion can take part in a research
judgement without being treated as a consolidated figure.
"""

import re

CLASSES = (
    "合并报表",
    "母公司报表",
    "财务摘要",
    "财务附注",
    "公司经营披露",
    "板块经营披露",
    "子公司经营披露",
    "行业环境描述",
    "其他",
)
APPLIES = {
    "合并报表": "合并",
    "财务摘要": "合并",
    "财务附注": "合并",
    "公司经营披露": "合并",
    "板块经营披露": "板块",
    "子公司经营披露": "子公司",
    "行业环境描述": "行业",
}
PARENT = r"母公司(资产负债表|利润表|现金流量表|所有者权益变动表|股东权益变动表)$"
CONSOLIDATED = r"合并(资产负债表|利润表|现金流量表|所有者权益变动表|股东权益变动表)$"
SUBSIDIARY = (
    r"主要控股参股公司|控股参股公司分析|主要子公司|"
    r"子公司及对公司净利润|参股公司情况|控制的结构化主体"
)
SEGMENT = (
    r"分产品|分行业|分地区|产销量|成本分析表|主要产品情况|"
    r"产品价格|销售量|生产量|库存量|营业收入构成|收入构成"
)
INDUSTRY = (
    r"行业基本情况|所处行业|行业情况|行业景气|行业周期|行业竞争|行业发展趋势|行业形势|行业政策|"
    r"外部环境|宏观经济|市场供需|供需格局"
)
# Numbered market commentary under the discussion chapter.
MARKET_ITEM = r"^\d+[.、].*?(价格|市场|供需|景气|产能|需求)"
NOTES = r"附注|会计政策|会计估计|合并范围|主要税种"
SUMMARY = r"主要会计数据|财务指标|非经常性损益|分季度"
DISCUSSION = (
    r"管理层讨论与分析|经营情况讨论与分析|"
    r"经营情况回顾|董事会报告|主营业务分析|收入和成本分析"
)
COMPANY = (
    r"主要业务|经营模式|核心竞争力|投资状况|重大股权投资|重大项目投资|重大资产和股权出售|"
    r"重大合同|担保|诉讼|风险|重要事项|经营计划|未来发展|经营数据|经营情况"
)


def parts(section):
    return [
        p
        for p in (
            re.sub(r"\s|√适用|□不适用", "", x)
            for x in re.split(r"[>\n]", section or "")
        )
        if p
    ]


def classify(section, text=""):
    """Return (evidence_class, applies_to) for one passage."""
    items = parts(section)

    def hit(pattern, where=items):
        return any(re.search(pattern, p) for p in where)

    if hit(PARENT):
        return "母公司报表", None
    if hit(CONSOLIDATED):
        return "合并报表", "合并"
    if hit(SUBSIDIARY):
        return "子公司经营披露", "子公司"
    if hit(INDUSTRY):
        return "行业环境描述", "行业"
    if hit(r"风险"):
        return "公司经营披露", "合并"
    if hit(SEGMENT):
        return "板块经营披露", "板块"
    if hit(MARKET_ITEM):
        return "行业环境描述", "行业"
    if hit(r"财务报告|审计报告") or hit(NOTES):
        return "财务附注", "合并"
    if hit(SUMMARY):
        return "财务摘要", "合并"
    if hit(DISCUSSION) or hit(COMPANY):
        return "公司经营披露", "合并"
    return "其他", None


def applies(card):
    """Applicability of a stored card; older journals are classified on read."""
    if card.get("scope") == "母公司":
        return None
    if card.get("scope") == "合并":
        return "合并"
    if card.get("applies_to"):
        return card["applies_to"]
    if card.get("card_type") == "verified_table":
        return "合并"
    if card.get("evidence_type") == "fact":
        return None
    return classify(card.get("section"), card.get("content") or "")[1]


def usable(card):
    """Company and segment evidence only."""
    return applies(card) in ("合并", "板块")
