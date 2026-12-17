"""What a fact question asks for, as far as its words can say.

A question is read into a Need: the companies, the report years, the period, the scope
of the statements, the operation, and the stored figures that operation takes. The
figures are listed before anything is looked up, so that an answer can be held to all
of them: "同比增长了多少" takes this year's figure and last year's, and is not answered
by this year's alone. What is then computed from the verified figures is in derived().
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field

from app.retrieval.compute import added, amounts, change, difference, uncomputed
from app.retrieval.periods import Period

# How a notice names a figure by its role in a question.
ROLE = {
    "before": "（上年同期）", "previous_quarter": "（上一季度）",
    "opening": "（期初）", "closing": "（期末）",
}

CHANGE = re.compile(
    r"同比|比上年|较上年|比去年|较去年|相比上年|相比去年|增长|增加|下跌|下降|减少|下滑"
    r"|环比|上升|增减|变动|变化|增幅|降幅|增速|涨幅|跌幅"
)
# What follows the verb of a change says whether the rate or the amount is asked for.
VERB = re.compile(
    r"(?:增长|增加|下跌|下降|减少|下滑|上升|增减|变动|变化)"
    r"([\u4e00-\u9fff%％]{0,4})"
)
RATE = re.compile(r"率|速度|百分比|百分之|百分点|几个点|%|％")
AMOUNT = re.compile(r"额|金额|多少元|多少万|多少亿|多少钱")
RATE_WORDS = re.compile(r"增幅|降幅|增速|涨幅|跌幅")
# How far two figures are apart, and whether the question asks that, or how much more
# or less the first is than the second.
DIFFERENCE = re.compile(r"相差|差额|差多少|差了|多多少|少多少|高多少|低多少")
APART = re.compile(r"相差|差额|差多少|差了")


@dataclass(frozen=True)
class Cell:
    """One stored figure a question needs, before anything is looked up."""

    company: str
    year: int  # the report that holds it
    metric: tuple  # the stored names that answer it, longest first
    period: Period  # the period it was reported for
    role: str  # value, before, opening, closing, part

    def named(self):
        """How a notice names it."""
        return f"{self.period.named(self.year)}{ROLE.get(self.role, '')}"


@dataclass
class Need:
    """What a fact question asks of the reports it names.

    companies, years, period, scope and operation are read from its words. metrics
    holds, for each metric asked, the stored names that answer it. cells holds every
    stored figure the question takes from one report: an answer is exact only when all
    of them were verified.
    """

    companies: list
    years: list
    period: Period
    scope: str  # 合并 or 母公司
    statement: str | None
    operation: str  # value, change, balance, total, compare
    measures: tuple  # for a change: any of rate and amount
    base: str  # for a change: before (its comparative) or earlier (a named year)
    metrics: list  # a group of stored names per metric asked; () for whichever is named
    requested: list  # the metrics as asked, for notices
    plain: bool  # one metric, asked for its value
    apart: bool  # a comparison asks how far apart, not how much more or less
    unsaid: str = ""  # why nothing can be exact, when the words alone say so
    parts: list = field(default_factory=list)  # per metric: names, cells, asked alone
    cells: list = field(default_factory=list)  # Cell: every figure one report supplies


def operation_of(bare, period, years):
    """(operation, measures, base) of a question given without metrics and periods.

    A change is between this period and the one before it: before, the comparative the
    report itself holds, or earlier, when the question names two years. compare asks
    how far two figures are apart. Whether a question can be answered at all is not
    decided here, see refused().
    """
    if period.kind == "balance":
        asked = CHANGE.search(bare) or DIFFERENCE.search(bare)
        return "balance", measures_of(bare) if asked else (), ""
    if period.kind == "sum" and "同比" in bare:
        return "change", measures_of(bare), "before"
    if period.kind == "quarter" and "环比" in bare:
        return "change", measures_of(bare), "previous_quarter"
    if period.kind == "sum":
        return "total", (), ""
    if DIFFERENCE.search(bare) and not CHANGE.search(bare):
        return "compare", ("amount",), ""
    if not CHANGE.search(bare):
        return "value", (), ""
    # Of three or more named years each is read against its own comparative: which
    # two of them the question means is not for us to say.
    return "change", measures_of(bare), "earlier" if len(years) == 2 else "before"


def measures_of(bare):
    """What a change is asked in: the rate, the amount, or both when unset."""
    found = set()
    for verb in VERB.finditer(bare):
        found |= {"rate"} if RATE.search(verb[1]) else set()
        found |= {"amount"} if AMOUNT.search(verb[1]) else set()
    found |= {"rate"} if RATE_WORDS.search(bare) else set()
    found |= {"amount"} if DIFFERENCE.search(bare) else set()
    return tuple(sorted(found or {"amount", "rate"}))


def figures(need, company, year, names):
    """The stored figures one report contributes for one metric: one Cell each."""
    period = need.period
    if need.operation in ("value", "compare"):
        roles = [("value", period)]
    elif need.operation == "change" and period.kind == "sum":
        roles = [
            (role, Period("quarter", (n,), back))
            for role, back in (("part", period.back), ("before_part", period.back + 1))
            for n in period.quarters
        ]
    elif need.operation == "change" and need.base == "previous_quarter":
        roles = [("value", period), ("previous_quarter", period.previous_quarter())]
    elif need.operation == "change":
        # Against the report's own comparative both figures come from that report;
        # against a year the question names, each comes from its own report.
        roles = (
            [("value", period)]
            if need.base == "earlier"
            else [("value", period), ("before", period.before())]
        )
    elif need.operation == "balance":
        roles = [("opening", Period("opening")), ("closing", Period("closing"))]
    else:
        roles = [("part", Period("quarter", (n,))) for n in period.quarters]
    return [Cell(company, year, tuple(names), when, role) for role, when in roles]


def derived(need, held, find):
    """The figures computed from what was verified, each with its status.

    held is, per metric asked, what every report verified for it: {report: [(Cell,
    hit)]}. find answers a further figure a report holds for a metric, which a sum is
    held to. Returns, per metric, the figures that belong to each report. A figure
    that is not ok states what was left uncomputed, and keeps the answer from being
    exact.
    """
    out = {names: {} for names in held}
    if need.operation == "change" and need.period.kind == "sum":
        for names, reports in held.items():
            for target, found in reports.items():
                out[names][target] = cumulative_change(need, found, target[1])
    elif need.operation == "change" and need.base == "previous_quarter":
        for names, reports in held.items():
            for target, found in reports.items():
                hits = {cell.role: hit for cell, hit in found}
                if {"value", "previous_quarter"} <= hits.keys():
                    out[names][target] = change(
                        hits["value"][1], hits["previous_quarter"][1],
                        need.measures, "环比", "上一季度",
                    )
    elif need.operation == "change" and need.base == "before":
        for names, reports in held.items():
            for target, found in reports.items():
                hits = {cell.role: hit for cell, hit in found}
                if {"value", "before"} <= hits.keys():
                    out[names][target] = change(
                        hits["value"][1], hits["before"][1], need.measures, "同比"
                    )
    elif need.operation == "balance" and need.measures:
        for names, reports in held.items():
            for target, found in reports.items():
                hits = {cell.role: hit for cell, hit in found}
                if {"opening", "closing"} <= hits.keys():
                    out[names][target] = change(
                        hits["closing"][1],
                        hits["opening"][1],
                        need.measures,
                        "期末较期初",
                        "期初",
                    )
    elif need.operation == "total":
        out.update(totals(need, held, find))
    elif need.operation in ("change", "compare"):
        out.update(between(need, held))
    return out


def cumulative_change(need, found, year):
    """Compare the same sets of verified quarters across years."""
    current = [hit[1] for cell, hit in found if cell.role == "part"]
    prior = [hit[1] for cell, hit in found if cell.role == "before_part"]
    count = len(need.period.quarters)
    if len(current) != count or len(prior) != count:
        return []  # Missing quarters remain listed as pending.
    numbers, unit = amounts(current + prior)
    if numbers is None:
        return uncomputed("change", "no_amount", "累计同比未计算，数值不是金额")
    facts = [
        dict(value=str(sum(part)), unit=unit, period=period, header="季度合计")
        for part, period in (
            (numbers[:count], need.period.named(year)),
            (numbers[count:], need.period.before().named(year)),
        )
    ]
    results = change(*facts, need.measures, "累计同比")
    inputs = [
        {key: fact.get(key) for key in ("value", "unit", "period", "header")}
        for fact in current + prior
    ]
    for result in results:
        result["formula"] = (
            "(sum(current_quarters) - sum(prior_quarters)) / sum(prior_quarters) * 100"
            if result["kind"] == "rate" else "sum(current_quarters) - sum(prior_quarters)"
        )
        result["inputs"] = inputs
        result["normalized_inputs"] = [
            {"value": str(number), "unit": unit} for number in numbers
        ]
    return results


def totals(need, held, find):
    """The sum of a cumulative period, held to the year it is part of.

    A report that holds the four quarters and the year itself says whether its
    quarters add up: when they do not, the sum is not offered.
    """
    out = {}
    for names, reports in held.items():
        out[names] = {}
        for target, found in reports.items():
            if len(found) != len(need.period.quarters):
                continue  # a quarter is missing; it is named as such
            year = target[1]
            lead = need.period.named(year)
            rest = [
                find(names, Period("quarter", (n,)), target)
                for n in range(1, 5)
                if n not in need.period.quarters
            ]
            annual = find(names, Period("report"), target)
            if annual and all(rest):
                facts = [hit[1] for _, hit in found] + [hit[1] for hit in rest]
                numbers, _ = amounts(facts + [annual[1]])
                if numbers is None or sum(numbers[:4]) != numbers[4]:
                    out[names][target] = uncomputed(
                        "total",
                        "not_additive",
                        f"{lead}合计未计算，四个单季度合计与年度数据不一致",
                    )
                    continue
            out[names][target] = added([hit[1] for _, hit in found], lead)
    return out


def between(need, held):
    """A change between two named years, or how far two named figures are apart.

    The figures are taken in the order of the question: its metrics, its companies,
    its years. The result belongs to the second figure's report. A comparison that
    leaves open which two it means gets none, and says so.
    """
    # What the two figures differ in: the metric, the company or the year.
    axes = ("metric", "company", "year")
    sizes = dict(zip(axes, (len(need.parts), len(need.companies), len(need.years))))
    along = [axis for axis in axes if sizes[axis] == 2]
    if need.operation == "change":
        along = "year"  # a change is between two years, for each company apart
    else:
        along = along[0] if len(along) == 1 else None
    named = {
        "metric": lambda value: value[2][2],
        "company": lambda value: value[1][0],
        "year": lambda value: f"{value[1][1]}年",
    }
    value_of = (
        lambda value: value[0],
        lambda value: value[1][0],
        lambda value: value[1][1],
    )
    order = {tuple(names or ()): i for i, (names, _, _) in enumerate(need.parts)}
    rank = {company: i for i, company in enumerate(need.companies)}
    values = sorted(
        [
            (names, target, hit)
            for names, reports in held.items()
            for target, found in reports.items()
            for cell, hit in found
            if cell.role == "value"
        ],
        key=lambda value: (
            order.get(value[0], len(order)),
            rank[value[1][0]],
            value[1][1],
        ),
    )
    out = {names: {} for names in held}
    if along is None:
        for names, target, _ in values:
            out[names][target] = uncomputed(
                "difference", "not_computed", "差值未计算，问题未明确比较哪两个数值"
            )
        return out
    groups = defaultdict(list)
    for value in values:
        key = tuple(get(value) for get, axis in zip(value_of, axes) if axis != along)
        groups[key].append(value)
    for group in groups.values():
        if len(group) != 2:
            continue  # one is missing; it is named as such
        first, second = group
        if need.operation == "change":
            lead = f"{second[1][1]}年较{first[1][1]}年"
            out[second[0]][second[1]] = change(
                second[2][1], first[2][1], need.measures, lead, f"{first[1][1]}年"
            )
        else:
            out[second[0]][second[1]] = difference(
                first[2][1],
                second[2][1],
                (named[along](first), named[along](second)),
                need.apart,
            )
    return out
