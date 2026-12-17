"""Financial periods, read once and named the way stored facts name them.

A fact carries the period it was reported for: 2024年, 2024年末, 2024年第一季度.
This module turns what a question says into that vocabulary. Whatever is left of a
question that still looks like a period is one an annual report does not hold: it is
reported as unknown, never read as the whole year.
"""

import re
from dataclasses import dataclass, field

QUARTERS = "一二三四"
DIGITS = str.maketrans("１２３４ＱＨ", "1234QH")
NUMERAL = dict(zip("一二三四1234", (1, 2, 3, 4, 1, 2, 3, 4)))


@dataclass(frozen=True)
class Period:
    kind: str  # report, closing, opening, prior, quarter, sum, balance, unknown
    quarters: tuple = ()  # the quarter, or those to add up
    back: int = 0  # years before the report year
    # How the question spelled it, for notices. 一季度 and 第一季度 are one period.
    label: str = field(default="", compare=False)

    def keys(self, year):
        """The stored periods of a report year that hold the figure asked for."""
        year -= self.back
        end = f"{year}年末"
        if self.kind == "report":
            return {f"{year}年", end}
        if self.kind == "closing":
            return {end}
        if self.kind == "opening":
            return {f"{year - 1}年末"}
        if self.kind == "prior":
            return {f"{year - 1}年", f"{year - 1}年末"}
        if self.kind == "quarter":
            return {Period("quarter", self.quarters).named(year)}
        return set()

    def parts(self, year):
        """The stored periods of the single quarters a cumulative period adds up."""
        return tuple(
            Period("quarter", (n,)).named(year - self.back) for n in self.quarters
        )

    def before(self):
        """The same period a year earlier: what a change is measured against."""
        if self.kind == "closing":
            return Period("opening", label=self.label)
        if self.kind == "report":
            return Period("prior", label=self.label)
        return Period(self.kind, self.quarters, self.back + 1, self.label)

    def previous_quarter(self):
        """The immediately preceding quarter, including the previous year's Q4."""
        if self.kind != "quarter" or len(self.quarters) != 1:
            raise ValueError("A single quarter is required")
        quarter = self.quarters[0]
        return Period("quarter", (quarter - 1,), self.back) if quarter > 1 else Period(
            "quarter", (4,), self.back + 1
        )

    def named(self, year):
        """How a notice names it for a report year."""
        year -= self.back
        if self.kind == "report":
            return f"{year}年"
        if self.kind == "closing":
            return f"{year}年末"
        if self.kind == "opening":
            return f"{year - 1}年末"
        if self.kind == "prior":
            return f"{year - 1}年"
        if self.kind == "quarter":
            return f"{year}年第{QUARTERS[self.quarters[0] - 1]}季度"
        if self.kind == "balance":
            return f"{year - 1}年末至{year}年末"
        if self.kind == "unknown":
            return self.label
        return f"{year}年{self.label or '合计'}"

    def single(self):
        """Whether one stored figure answers it."""
        return self.kind in ("report", "closing", "opening", "prior", "quarter")


def _total(match):
    return "sum", tuple(range(1, NUMERAL[match["q"]] + 1))


def _quarter(match):
    return "quarter", (NUMERAL[match["q"]],)


def _one(match):
    return "quarter", (int(match["n"]),)


# Read in this order: the first three quarters are not the third quarter, and a report
# for another period is not an annual report.
RULES = [
    (re.compile(r"半年报|中报|季报"), "unknown"),
    (re.compile(r"前(?P<q>[一二三1234])个?季度"), _total),
    (re.compile(r"前(?P<q>[一二三123])季(?!度)"), _total),
    (re.compile(r"[Qq](?P<q>[1-4])(?:季度)?累计"), _total),
    (re.compile(r"(?P<q>[一二三四1234])季度累计"), _total),
    (re.compile(r"上半年"), lambda m: ("sum", (1, 2))),
    (re.compile(r"下半年"), lambda m: ("sum", (3, 4))),
    (re.compile(r"1[-~～—－至到]3月"), lambda m: ("quarter", (1,))),
    (re.compile(r"1[-~～—－至到]6月"), lambda m: ("sum", (1, 2))),
    (re.compile(r"1[-~～—－至到]9月"), lambda m: ("sum", (1, 2, 3))),
    (re.compile(r"(?<![近各每连前])第?(?P<q>[一二三四1234])季度末?"), _quarter),
    (re.compile(r"第(?P<q>[一二三四1234])季(?!度)"), _quarter),
    (re.compile(r"[Qq](?P<n>[1-4])(?!\d)(?:季度)?末?"), _one),
    (re.compile(r"年初|期初"), "opening"),
    (re.compile(r"年末|年底|年终|期末"), "closing"),
    (re.compile(r"12月31[日号]"), "closing"),
    (re.compile(r"上期|上年同期|去年同期|上年度?|上年数|去年"), "prior"),
    (re.compile(r"年度报告|年报|全年|年度|本年|当年|本期|报告期|当期|累计"), "annual"),
]
# What still looks like a period once every known one is read. The years of the
# question are not part of it.
YEARS = re.compile(r"\d{4}年?")
LEFTOVER = re.compile(
    r"[\d.]*[\u4e00-\u9fff]*(?:季|月|旬|中期|中报|财年|半年|[QqHh]\d)"
    r"[\d.日号]*[\u4e00-\u9fff]*"
)


def read(text):
    """(the text without its period expressions, the one period they name).

    "report" when the text names none: the report year, read the way each metric is
    reported. "unknown" when it names one an annual report does not hold, or more
    than one; label then says which.
    """
    text = text.translate(DIGITS)
    found = []
    for pattern, means in RULES:
        def take(match, means=means):
            kind, quarters = means(match) if callable(means) else (means, ())
            found.append(Period(kind, quarters, label=match[0]))
            return " " * len(match[0])
        text = pattern.sub(take, text)
    if any(p.kind == "unknown" for p in found):
        return text, next(p for p in found if p.kind == "unknown")
    left = LEFTOVER.search(YEARS.sub(" ", text))
    if left:
        return text, Period("unknown", label=left[0].strip())
    main = [p for p in found if p.kind != "annual"]
    if not main:
        return text, Period("report")
    kinds = {p.kind for p in main}
    if kinds == {"opening", "closing"}:
        return text, Period("balance", label="期初和期末")
    if kinds == {"prior", "closing"}:
        return text, Period("opening")
    one = main[0]
    if all((p.kind, p.quarters) == (one.kind, one.quarters) for p in main):
        if one.kind == "sum" and len(one.quarters) == 1:
            return text, Period("quarter", one.quarters, label=one.label)
        return text, one
    words = "、".join(dict.fromkeys(p.label for p in main))
    return text, Period("unknown", label=words)


def period_of(text):
    """The financial period a question asks for; see read()."""
    return read(text)[1]
