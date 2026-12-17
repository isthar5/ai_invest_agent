"""Small, deterministic financial query intent shared by both retrieval paths."""

from dataclasses import asdict, dataclass
import re

from app.config.stock_pool import CHEMICAL_STOCK_POOL
from app.retrieval.financial import companies, eligible
from app.retrieval.periods import period_of
from app.retrieval.terms import match_terms


EXPLANATION = re.compile(r"为什么|原因|解释|影响|驱动|风险|分析|情况|如何|怎样|压力|趋势|关系|关联|为何|解释|披露了哪些|驱动因素|异常|产能变化")
COMPARISON = re.compile(r"对比|比较|分别|差额|相差|相比|一致|是否一致|高于|低于")
CALCULATION = re.compile(r"同比|环比|增长率|增幅|降幅|变化率|比率|百分比|毛利率|净利率|资产负债率|流动比率")
VALUE_ASK = re.compile(r"多少|几何|数值|金额|余额|净额|是多少")


SECTION_RULES = (
    ("风险因素", re.compile(r"风险|不确定性|诉讼|环保|安全")),
    ("分产品经营情况", re.compile(r"分产品|产品结构|产品价格|售价|毛利")),
    ("现金流", re.compile(r"现金流|经营现金")),
    ("财务报表附注", re.compile(r"附注|会计政策|科目构成|应收|借款|债务|减值|存货|偿债")),
    ("主要财务指标", re.compile(r"比率|利润率|毛利率|资产负债率|流动比率|盈利能力")),
    ("主营业务分析", re.compile(r"主营业务|成本|原材料|产销量|销量|产能|收入变化|利润变化|市场")),
    ("管理层讨论与分析", re.compile(r"管理层|公司如何|原因|解释|影响|经营情况|业务发展|竞争")),
    ("公司业务概要", re.compile(r"业务概要|主要产品|业务模式|产业链")),
    ("财务报表", re.compile(r"资产负债表|利润表|现金流量表|财务数据|财务指标")),
)


@dataclass(frozen=True)
class QueryIntent:
    query: str
    companies: tuple[str, ...]
    tickers: tuple[str, ...]
    years: tuple[int, ...]
    period_kind: str
    period_label: str
    metrics: tuple[str, ...]
    concepts: tuple[str, ...]
    derived_metrics: tuple[str, ...]
    scope: str | None
    operation: str
    evidence_types: tuple[str, ...]
    calculate: bool
    explain: bool
    compare: bool
    sections: tuple[str, ...]
    missing: tuple[str, ...]
    ambiguity: tuple[str, ...]
    retrieval_mode: str
    disclosure_basis: str = "default"

    def to_dict(self) -> dict:
        """JSON-safe stable representation for RAG and Workflow responses."""
        return asdict(self)


def parse_query_intent(query: str) -> QueryIntent:
    from app.retrieval.financial import requested_version

    matches = match_terms(query)
    metric_names = tuple(
        dict.fromkeys(m.canonical for m in matches if m.kind == "metric")
    )
    concepts = tuple(dict.fromkeys(m.canonical for m in matches if m.kind == "concept"))
    derived = tuple(dict.fromkeys(m.canonical for m in matches if m.kind == "derived"))
    named_companies = tuple(companies(query))
    tickers = tuple(
        f"{code}.{'SH' if str(code).startswith('6') else 'SZ'}"
        for company in named_companies
        for code, item in CHEMICAL_STOCK_POOL.items()
        if item.get("name") == company
    )
    years = tuple(sorted({int(year) for year in re.findall(r"20\d{2}", query)}))
    period = period_of(query)
    scopes = tuple(scope for scope in ("合并", "母公司") if scope in query)
    explain_text = query.replace("趋势", "") if "可比口径" in query else query
    explain = bool(EXPLANATION.search(explain_text))
    compare = (
        bool(COMPARISON.search(query))
        or len(named_companies) > 1
        or len(years) > 1
    )
    calculate = bool(CALCULATION.search(query)) or bool(derived)
    fact_question = bool(
        metric_names or derived or VALUE_ASK.search(query) or eligible(query)
    )
    numeric_request = bool(VALUE_ASK.search(query) or calculate or compare)
    if fact_question and explain:
        retrieval_mode = "hybrid"
    elif (fact_question and numeric_request) or eligible(query):
        retrieval_mode = "structured"
    else:
        retrieval_mode = "semantic"

    sections = []
    for section, pattern in SECTION_RULES:
        if pattern.search(query) or any(section in m.sections for m in matches):
            sections.append(section)
    evidence_types = []
    if fact_question or numeric_request:
        evidence_types.append("fact")
    if "附注" in query:
        evidence_types.append("note")
    if explain or concepts or not evidence_types:
        evidence_types.append("passage")
    if calculate:
        evidence_types.append("calculation")

    missing = []
    if retrieval_mode != "semantic" and not named_companies:
        missing.append("company")
    if retrieval_mode != "semantic" and not years:
        missing.append("report_year")
    if fact_question and not metric_names and not derived:
        missing.append("metric")

    ambiguity = []
    if len(scopes) > 1:
        ambiguity.append("scope")
    if period.kind == "unknown":
        ambiguity.append("period")
    if len(years) > 2 and compare:
        ambiguity.append("comparison_years")

    operation = (
        "explain" if explain else
        "compare" if compare else
        "calculate" if calculate else
        "value" if fact_question else
        "retrieve"
    )
    return QueryIntent(
        query=query,
        companies=named_companies,
        tickers=tickers,
        years=years,
        period_kind=period.kind,
        period_label=period.label,
        metrics=metric_names,
        concepts=concepts,
        derived_metrics=derived,
        scope=scopes[0] if len(scopes) == 1 else None,
        operation=operation,
        evidence_types=tuple(dict.fromkeys(evidence_types)),
        calculate=calculate,
        explain=explain,
        compare=compare,
        sections=tuple(dict.fromkeys(sections)),
        missing=tuple(missing),
        ambiguity=tuple(ambiguity),
        retrieval_mode=retrieval_mode,
        disclosure_basis=requested_version(query),
    )
