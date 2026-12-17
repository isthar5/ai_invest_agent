"""Deterministic finance terminology used by query parsing and ranking.

The groups distinguish labels that name the same stored figure from concepts that
are related to a figure and from ratios that must be calculated from multiple facts.
"""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Term:
    canonical: str
    aliases: tuple[str, ...]
    kind: str = "metric"  # metric, concept, or derived
    sections: tuple[str, ...] = ()


# Only strict synonyms are safe to expand into a structured fact lookup.
STRICT_TERMS = (
    Term("净利润", (), sections=("合并利润表",)),
    Term("营业收入", ("营收",), sections=("合并利润表", "主要会计数据", "主营业务分析")),
    Term(
        "归属于上市公司股东的净利润",
        ("归母净利润", "归属于上市公司股东净利润"),
        sections=("合并利润表", "主要会计数据", "主要财务指标"),
    ),
    Term(
        "归属于上市公司股东的扣除非经常性损益的净利润",
        ("扣非归母净利润", "扣非后归母净利润"),
        sections=("合并利润表", "主要会计数据", "主要财务指标"),
    ),
    Term(
        "经营活动产生的现金流量净额",
        ("经营活动现金流量净额", "经营现金流净额", "经营现金流"),
        sections=("合并现金流量表", "现金流", "管理层讨论与分析"),
    ),
    Term(
        "投资活动产生的现金流量净额",
        ("投资活动现金流量净额",),
        sections=("合并现金流量表", "现金流"),
    ),
    Term(
        "筹资活动产生的现金流量净额",
        ("筹资活动现金流量净额",),
        sections=("合并现金流量表", "现金流"),
    ),
    Term("负债合计", ("总负债",), sections=("合并资产负债表", "母公司资产负债表")),
    Term("货币资金", ("货币资金余额",), sections=("合并资产负债表", "财务报表附注")),
    Term("存货", (), sections=("合并资产负债表", "母公司资产负债表")),
    Term("短期借款", (), sections=("合并资产负债表", "母公司资产负债表", "财务报表附注")),
    Term("应付账款", (), sections=("合并资产负债表", "财务报表附注")),
    Term("长期借款", (), sections=("合并资产负债表", "财务报表附注")),
    Term("应收账款", (), sections=("合并资产负债表", "财务报表附注")),
    Term("资产减值损失", (), sections=("合并利润表", "主营业务分析")),
    Term("信用减值损失", (), sections=("合并利润表", "主营业务分析")),
    Term("营业成本", (), sections=("合并利润表", "主营业务分析")),
    Term("销售费用", (), sections=("合并利润表", "主营业务分析")),
    Term("研发费用", (), sections=("合并利润表", "主营业务分析")),
    Term("资产总计", ("总资产",), sections=("合并资产负债表", "母公司资产负债表")),
    Term("银行存款", (), sections=("财务报表附注",)),
    Term("基本每股收益", (), sections=("主要财务指标", "合并利润表")),
    Term("流动资产合计", (), sections=("合并资产负债表", "母公司资产负债表")),
    Term("流动负债合计", (), sections=("合并资产负债表", "母公司资产负债表")),
)

# Related language helps semantic retrieval but does not authorize a numeric answer.
CONCEPT_TERMS = (
    Term(
        "经营现金流", ("经营现金流", "经营性现金流", "现金流质量"),
        "concept", ("现金流", "管理层讨论与分析"),
    ),
    Term(
        "有息负债", ("有息负债", "短期债务", "债务结构"), "concept",
        ("合并资产负债表", "财务报表附注", "管理层讨论与分析"),
    ),
    Term(
        "偿债能力", ("偿债能力", "短期偿债压力", "流动性压力"), "concept",
        ("合并资产负债表", "风险因素", "管理层讨论与分析"),
    ),
    Term(
        "盈利能力", ("盈利能力", "盈利质量", "利润率水平"), "concept",
        ("主营业务分析", "管理层讨论与分析", "主要财务指标"),
    ),
    Term(
        "成本压力", ("成本压力", "原材料成本", "成本端压力"), "concept",
        ("主营业务分析", "管理层讨论与分析", "分产品经营情况"),
    ),
    Term(
        "价格波动", ("产品价格", "价格波动", "售价变化"), "concept",
        ("主营业务分析", "管理层讨论与分析", "分产品经营情况"),
    ),
    Term(
        "产品结构", ("产品结构", "产品组合", "分产品经营情况"), "concept",
        ("公司业务概要", "主营业务分析", "分产品经营情况"),
    ),
    Term(
        "市场竞争", ("市场竞争", "竞争格局", "市场情况"), "concept",
        ("公司业务概要", "管理层讨论与分析", "主营业务分析"),
    ),
    Term(
        "经营风险", ("经营风险", "主要风险", "风险因素"), "concept",
        ("风险因素", "管理层讨论与分析"),
    ),
    Term(
        "利润变化原因", ("利润变化原因", "利润下降原因", "利润增长原因"),
        "concept", ("管理层讨论与分析", "主营业务分析"),
    ),
    Term(
        "研发投入", ("研发投入", "研发开支"), "concept",
        ("主营业务分析", "管理层讨论与分析"),
    ),
)

# These labels describe derived measures. They are never treated as stored facts.
DERIVED_TERMS = (
    Term("毛利率", ("毛利率", "毛利率水平"), "derived", ("主要财务指标", "主营业务分析")),
    Term("净利率", ("净利率", "净利润率", "销售净利率"), "derived", ("主要财务指标", "合并利润表")),
    Term("资产负债率", ("资产负债率",), "derived", ("主要财务指标", "合并资产负债表")),
    Term("流动比率", ("流动比率",), "derived", ("主要财务指标", "合并资产负债表")),
)

ALL_TERMS = tuple(
    sorted(
        (*STRICT_TERMS, *CONCEPT_TERMS, *DERIVED_TERMS),
        key=lambda item: max(map(len, (item.canonical, *item.aliases))),
        reverse=True,
    )
)
_NON_FACT_SUFFIX = re.compile(r"(?:率|比重|占比|天数|倍数|周转|准备|减值|跌价|坏账)")


@dataclass(frozen=True)
class TermMatch:
    canonical: str
    matched: str
    kind: str
    start: int
    end: int
    sections: tuple[str, ...]


def match_terms(text: str) -> list[TermMatch]:
    """Return longest non-overlapping term matches, keeping strict and derived apart."""
    candidates = []
    for term in ALL_TERMS:
        for alias in (term.canonical, *term.aliases):
            start = 0
            while (at := text.find(alias, start)) >= 0:
                end = at + len(alias)
                if term.kind == "metric" and _NON_FACT_SUFFIX.match(text[end:]):
                    start = at + 1
                    continue
                candidates.append(
                    TermMatch(term.canonical, alias, term.kind, at, end, term.sections)
                )
                start = end
    priority = {"metric": 0, "derived": 1, "concept": 2}
    candidates.sort(
        key=lambda match: (
            match.kind == "concept", -(match.end - match.start),
            match.start, priority.get(match.kind, 3)
        )
    )
    kept = []
    for candidate in candidates:
        if any(
            candidate.start < existing.end and existing.start < candidate.end
            for existing in kept
        ):
            continue
        kept.append(candidate)
    return sorted(kept, key=lambda match: match.start)


def expand_strict_aliases(text: str) -> str:
    """Replace only strict synonyms; related concepts remain semantic search terms."""
    out = text
    aliases = {
        alias: term.canonical
        for term in STRICT_TERMS
        for alias in term.aliases
    }
    for alias, canonical in sorted(
        aliases.items(), key=lambda item: len(item[0]), reverse=True
    ):
        out = out.replace(alias, canonical)
    return out
