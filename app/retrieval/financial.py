"""Exact evidence selection from typed Qdrant payloads.

Never compare raw mixed units.
"""

import re
from qdrant_client import models
from app.config.stock_pool import CHEMICAL_STOCK_POOL
from app.config.settings import settings
from app.retrieval.compute import OK, amounts, ratio as compute_ratio
from app.retrieval.need import (
    APART, CHANGE, DIFFERENCE, Need, derived, figures, operation_of,
)
from app.retrieval.periods import Period, read as read_periods
from app.retrieval.terms import STRICT_TERMS, expand_strict_aliases
from app.retrieval.terms import match_terms

ALIASES = {
    alias: term.canonical for term in STRICT_TERMS for alias in term.aliases
}
STATEMENTS = ("资产负债表", "利润表", "现金流量表")
INSUFFICIENT_EVIDENCE = (
    "【证据不足】未找到通过校验的精确财务数据。"
    "以下内容来自年报原文检索，数值未经核验，请对照原文确认。"
)
# Words that join one requested item to the next: "营业收入和净利润", "存货、应收账款".
CONNECTOR = re.compile(r"以及|但是|同时|然而|[和与及、，,/／但而]")
# What a fragment may hold without being a metric of its own: the report, the scope
# and the ordinary words around a question. Periods are read before, by periods.read.
NOISE = re.compile(
    r"20\d{2}年?末?|合并|母公司|资产负债表|利润表|现金流量表|财务报表"
    r"|报告|附注|主要会计数据|主要财务指标|补充资料"
    r"|余额|净额|金额|数值|数据|是多少|多少|分别|各|是|为|有|的|中|在|里"
    r"|情况|如何|怎样|相比|相对|比较|对比|变化|趋势|增长|下降|减少|增加|同比|环比"
    r"|(?<=增长|下降|减少|增加|变动|变化)率|增速|增幅|降幅|涨幅|跌幅|上升|下滑"
    r"|增减|变动|相差|差额"
    r"|呢|吗|请|问|查|一下|看|显示|告诉|我|你|这|那|什么|哪些|哪个|年"
)
EXPLANATION_CONTEXT = re.compile(
    r"原因|为什么|解释|说明|分析|影响|驱动|经营风险|风险因素|关系|关联"
    r"|管理层讨论|经营情况|变化趋势|第三节|年报"
)


def expand(query):
    return expand_strict_aliases(query)


def companies(query):
    """The companies a question names, in the order it names them."""
    named = []
    for code, stock in CHEMICAL_STOCK_POOL.items():
        places = [at for at in (query.find(stock["name"]), query.find(code)) if at >= 0]
        if places:
            named.append((min(places), stock["name"]))
    return [name for _, name in sorted(named)]


def eligible(query):
    matches = match_terms(query)
    recognized_financial_term = any(
        match.kind in ("metric", "derived") for match in matches
    ) or (
        bool(matches)
        and bool(re.search(r"多少|几何|金额|数值|余额|分别|数据|是多少", query))
    ) or (
        not matches and bool(re.search(
            r"利润|收入|成本|资产|负债|现金|余额|存款|货币资金|收益|费用|存货|借款|应收|应付|税金|研发|商誉",
            query,
        ))
    )
    return (
        bool(companies(query))
        and bool(re.search(r"20\d{2}(?:年|\s*[QqＱHhＨ]\d)", query))
        and not re.search(
            r"sql|数据库|排名|top|预测|估值|投资建议|走势", query, re.I
        )
        and recognized_financial_term
    )


def years_of(query):
    """The report years a question names."""
    years = re.findall(r"20\d{2}(?=年|和|、|与|至|\s*[QqＱHhＨ]\d)", query)
    return sorted(set(map(int, years)))


def targets(query):
    """The companies and years a question names."""
    return [(company, year) for company in companies(query) for year in years_of(query)]


def evidence_status(query, docs):
    """exact: every metric the question asks for was verified per company and year.

    partial: some were. The answer has to name the ones that were not. unverified: the
    question asks for facts and none passed, because they are missing, ambiguous or
    outside the supported periods and scopes; the answer rests on retrieved passages.
    general: not a question for exact facts.
    """
    if not settings.ENABLE_FINANCIAL_FACTS or not eligible(query):
        return "general"
    exact = exact_metadata(docs)
    if not exact:
        return "unverified"
    # A verified cell says what was asked in all: the metrics, the companies and years.
    first = exact[0]
    asked = first.get("asked") or [(first.get("company"), first.get("year"))]
    for company, year in asked:
        got = whole_metrics(exact, company, year)
        if not got or any(not set(group) & got for group in first.get("requested", [])):
            return "partial"
    return "exact"


def with_reason(text, reason):
    """The notice with why nothing could be verified, right behind its tag."""
    return text.replace("】", f"】{reason}", 1) if reason else text


def evidence_notice(query, docs):
    """What the answer has to say first when its facts were not all verified."""
    status = evidence_status(query, docs)
    if status == "unverified":
        reason = unsupported(query)
        if requested_version(query) == "ambiguous":
            reason = "同时指定了不同的披露版本，需明确一个比较口径。"
        elif requested_version(query) != "default" and not reason:
            reason = "缺少能按指定披露版本对齐的证据，未改用其他口径。"
        return with_reason(INSUFFICIENT_EVIDENCE, reason)
    if status != "partial":
        return ""
    exact = exact_metadata(docs)
    named = list(dict.fromkeys(md["metric"] for md in exact if md.get("metric")))
    groups = exact[0].get("requested") or [[name] for name in named]
    asked = exact[0].get("asked") or targets(query)
    lines = []
    for company, year in asked:
        whole = whole_metrics(exact, company, year)
        held = held_metrics(exact, company, year)
        missing = [group for group in groups if not set(group) & held]
        partly = [group for group in groups if (set(group) & held) - whole]
        if not missing and not partly:
            continue
        verified = [group for group in groups if set(group) & whole]
        found = f"仅 {listed(verified)} 取得通过校验的精确数据，" if verified else ""
        undone = [
            f"{listed([group])}：{'，'.join(pending_of(exact, company, year, group))}"
            for group in partly
        ]
        lost = [f"{listed(missing)} 未找到通过校验的精确数据"] if missing else []
        lines.append(f"{company}{year}年{found}" + "；".join(undone + lost))
    if not lines:
        return INSUFFICIENT_EVIDENCE
    return (
        "【部分核验】" + "；".join(lines) + "。未核验部分的内容来自年报原文检索，"
        "数值未经核验，请对照原文确认。"
    )


UNVERIFIED_REQUIREMENT = (
    "【证据要求】这个问题涉及的财务数据没有通过校验的来源。下面各条片段中的金额已隐去，"
    "写作〔数值〕，它们不能作为答案。不要给出、估算、换算或补全任何具体金额，也不要给出"
    "由金额得出的比例或增减。请说明未找到通过校验的精确财务数据，指出相关内容所在的来源"
    "与页码，请读者对照原文确认。"
)
PARTIAL_REQUIREMENT = (
    "【证据要求】这个问题只有部分指标取得了通过校验的精确数据，即标注“已核验”的条目。"
    "其余片段中的金额已隐去，写作〔数值〕，它们不能作为答案。"
    "只对“已核验”的条目给出数值；"
    "对其余指标，请说明未找到通过校验的精确财务数据，指出相关内容所在的来源与页码，"
    "请读者对照原文确认。不要估算、换算或补全。"
)
COMPUTED_REQUIREMENT = (
    "【计算结果】标注“计算”的数值由系统依据已核验数据精确计算得出，"
    "请直接引用，不要自行计算或改算。没有给出的计算结果表示无法计算或未计算，"
    "请按说明转述原因，不要补算。"
)
HIDDEN = "〔数值〕"
# A figure as either numeral system writes it: digits with their thousands and decimal
# separators, or the numerals of an amount in Chinese.
FIGURE = re.compile(
    r"\d+(?:[,，.．]\d+)*"
    r"|[零〇一二三四五六七八九十百千两点]{2,}(?=(?:万|亿)?元)"
)
# Digits are a point in time, and no amount, only where a date is written out or a
# year is followed by 年.
DATE = re.compile(
    r"(?:19|20)\d{2}年\d{1,2}月(?:\d{1,2}日)?|(?:19|20)\d{2}[-/.．]\d{1,2}[-/.．]\d{1,2}"
)
YEAR = re.compile(r"(?:19|20)\d{2}年")


def evidence_requirement(query, docs):
    """What generation is held to when the facts of a question did not all pass.

    Returned for unverified and partial. A passage may hold an amount in another unit or
    scope, or one that failed a check. Its figures are hidden before generation reads
    it, so it cannot put a number into the answer; only a verified cell keeps its
    amounts.
    """
    status = evidence_status(query, docs)
    if status == "unverified":
        return with_reason(UNVERIFIED_REQUIREMENT, unsupported(query))
    return {"partial": PARTIAL_REQUIREMENT}.get(status, "")


def withheld(text):
    """The text with its figures hidden; what its words make a date stays.

    Four digits make no year: 2024 is an amount in "2024万元", and a year only where
    年 follows it or it is part of a date.
    """
    kept = [found.span() for found in DATE.finditer(text)]
    kept += [found.span() for found in YEAR.finditer(text)]
    pieces, start = [], 0
    for found in FIGURE.finditer(text):
        a, b = found.span()
        if any(s <= a and b <= e for s, e in kept):
            continue
        pieces += [text[start:a], HIDDEN]
        start = b
    return "".join(pieces + [text[start:]])


def exact_metadata(docs):
    return [info["metadata"] for _, info in docs if info.get("exact")]


def held_metrics(exact, company, year):
    """The metrics with a verified figure for one company and year."""
    return {
        metric
        for md in exact
        if (md.get("company"), md.get("year")) == (company, year)
        for metric in (md.get("metrics") or [md.get("metric")])
    }


def whole_metrics(exact, company, year):
    """The metrics verified for one company and year with every figure they take."""
    return {
        metric
        for md in exact
        if (md.get("company"), md.get("year")) == (company, year)
        and not md.get("pending")
        for metric in (md.get("metrics") or [md.get("metric")])
    }


def pending_of(exact, company, year, group):
    """What is still missing from the figures a metric takes for a company and year."""
    return [
        missing
        for md in exact
        if (md.get("company"), md.get("year")) == (company, year)
        and md.get("metric") in group
        for missing in md.get("pending", [])
    ]


def listed(groups):
    return "、".join("/".join(group) for group in groups)


def label_of(record):
    return re.sub(r"\(.*", "", record.payload["metric"])


def blank(text, spans):
    """The text with these spans made spaces: same length, nothing left to read."""
    for start, end in sorted((s, e) for s, e, *_ in spans)[::-1]:
        text = text[:start] + " " * (end - start) + text[end:]
    return text


def refused(bare, period):
    """Why the words of a question alone keep it from a verified figure.

    "" when they do not.
    """
    if "环比" in bare and period.kind != "quarter":
        return "环比需要明确单季度及上一季度，累计期间或年度无法直接对应。"
    if period.kind == "sum" and (
        DIFFERENCE.search(bare) or (CHANGE.search(bare) and "同比" not in bare)
    ):
        return "累计期间的比较需要明确同比及对应季度。"
    if "母公司" in bare and "合并" in bare:
        return "问题同时指定了合并和母公司两个口径，无法确定该取哪一个。"
    if period.kind == "unknown":
        return (
            f"问题中的期间「{period.label}」无法对应年报披露的数据期间，没有按全年处理。"
        )
    return ""


def unsupported(query):
    """Why the words of a fact question alone keep it from a verified cell; "" if not.

    Read without the stored metrics, so it can be asked before anything is looked up.
    """
    bare, asked = read_periods(expand(query))
    return refused(bare, asked)


# Words right after a name that make it the name of another figure: 净利润率 is not
# 净利润, 应收账款周转天数 is not 应收账款, and 存货跌价准备 is not 存货. The growth of
# a metric is no figure of its own but a change of it: 营业收入增长率 asks for the two
# figures a change takes.
BEYOND = re.compile(r"(?:周转)?(?:率|比重|占比|天数|倍数)|准备|减值|跌价|坏账")


def occurrences(query, label):
    """Where the question names this metric itself."""
    return [
        found.start()
        for found in re.finditer(re.escape(label), query)
        if not BEYOND.match(query, found.end())
    ]


def label_spans(text, labels):
    """Where the question names a metric, longest first.

    Of overlapping names only the longer one counts: 净利润 inside
    归属于上市公司股东的净利润 is not a second metric.
    """
    spans = []
    for label in sorted(labels, key=len, reverse=True):
        for start in occurrences(text, label):
            end = start + len(label)
            if not any(s < end and start < e for s, e, _ in spans):
                spans.append((start, end, label))
    return sorted(spans)


def plan_metrics(query, records):
    """What a question asks for, metric by metric.

    One metric keeps the single-metric path. Several count only when connectors separate
    them and they share the companies and years; each part is then asked on its own. A
    fragment that holds words which are no known metric stays requested but can never be
    verified. None when several metrics cannot be attributed safely: nothing is then
    offered as exact.

    bare is the question without its metric names and periods, period the one it asks
    for: the rest of the question is read from both.
    """
    text = expand(query)
    labels = {label_of(rec) for rec in records} - {""}
    labels |= {"总资产"} if "资产总计" in labels else set()
    spans = label_spans(text, labels)
    bare, period = read_periods(blank(text, spans))
    setting = dict(bare=bare, period=period)
    cuts = [
        found.span()
        for found in CONNECTOR.finditer(text)
        if not any(s <= found.start() < e for s, e, _ in spans)
    ]
    segments, start = [], 0
    for a, b in cuts:
        segments.append((start, a))
        start = b
    segments.append((start, len(text)))
    # The labels of each fragment between the connectors.
    named = [
        (a, b, [label for s, e, label in spans if a <= s and e <= b])
        for a, b in segments
    ]
    bearing = [segment for segment in named if segment[2]]
    if not bearing:
        return dict(single=True, parts=[(None, text)], requested=[], **setting)
    names = sorted(
        (v["name"] for v in CHEMICAL_STOCK_POOL.values()), key=len, reverse=True
    )

    def leftover(segment):
        """Words that are neither a known metric nor the setting of a question."""
        fragment = bare[segment[0] : segment[1]]
        for word in names:
            fragment = fragment.replace(word, "")
        return NOISE.sub("", fragment).strip(" ,，、和与及/／")

    unknown = []
    for segment in named:
        if segment[2]:
            continue
        fragment = bare[segment[0] : segment[1]]
        word = leftover(segment)
        if word and not EXPLANATION_CONTEXT.search(fragment):
            unknown.append([word])
    groups = [segment[2] for segment in bearing] + unknown
    if len(bearing) == 1:
        if not unknown:
            return dict(single=True, parts=[(None, text)], requested=[], **setting)
        parts = [(bearing[0][2], text)]
        return dict(single=False, parts=parts, requested=groups, **setting)
    # Several metrics: each has to carry the same companies and years as the first.
    for a, b, _ in bearing[1:]:
        if re.search(r"20\d{2}", text[a:b]) or companies(text[a:b]):
            return None
    parts = []
    for a, b, here in bearing:
        # Asked on its own: the other metrics leave the question, the setting stays.
        others = [(s, e) for s, e, _ in spans if not (a <= s and e <= b)]
        keep = "".join(
            text[i] for i in range(len(text)) if not any(s <= i < e for s, e in others)
        )
        parts.append((here, keep))
    return dict(single=False, parts=parts, requested=groups, **setting)


def resolve(names, period, query, year, records):
    """The stored figure that answers a metric for a period, and its matched name.

    names limits the metric to those stored names; None takes whichever the question
    names. query is the question as asked for that metric alone, so its scope and
    statement hints apply. None when no figure is there, or two different ones would
    answer.
    """
    query = expand(query)
    asks_before_adjustment = "调整前" in query
    asks_adjusted = "调整后" in query
    labels = {label_of(rec) for rec in records} - {""}
    bare = blank(query, label_spans(query, labels))
    keys = period.keys(year)
    if "母公司" in bare and "合并" in bare:
        return None
    scope = "母公司" if "母公司" in bare and "归属于母公司" not in bare else "合并"
    statement = next((s for s in STATEMENTS if s in bare), None)
    candidates = []
    for rec in records:
        p = rec.payload
        section = p["section"]
        if section.startswith("母公司") != (scope == "母公司"):
            continue
        if statement and section != scope + statement and "补充资料" not in bare:
            continue
        if "补充资料" in bare and "补充资料" not in section:
            continue
        if "附注" in bare and "附注" not in section:
            continue
        label = re.sub(r"\(.*", "", p["metric"])
        if label == "合计" and section == "货币资金附注":
            if any(k in query for k in ("银行存款", "库存现金", "其他货币资金")):
                continue
            label = "货币资金"
        if label == "资产总计" and "总资产" in query:
            label = "总资产"
        if len(label) < 2 or not occurrences(query, label):
            continue
        if names is not None and label not in names:
            continue
        for f in p["facts"]:
            variant = f.get("variant")
            if asks_before_adjustment and variant != "调整前":
                continue
            if asks_adjusted and variant == "调整前":
                continue
            if not asks_before_adjustment and variant == "调整前":
                continue
            if f["period"] not in keys:
                continue
            priority = (
                len(label),
                section in ("主要会计数据", "主要财务指标"),
                section.startswith(scope),
            )
            candidates.append((priority, rec, f, label))
    if not candidates:
        return None
    best = max(item[0] for item in candidates)
    winners = [(r, f, label) for score, r, f, label in candidates if score == best]
    return winners[0] if len(winners) == 1 else None


def select(query, year, records):
    """The one verified cell a single metric asks for, with the name it matched."""
    query = expand(query)
    labels = {label_of(rec) for rec in records} - {""}
    bare, asked = read_periods(blank(query, label_spans(query, labels)))
    if operation_of(bare, asked, years_of(query))[0] != "value":
        # Several periods, one no annual report holds, or a figure computed from
        # others: not one verified cell.
        return None
    return resolve(None, asked, query, year, records)


def choose(query, year, records):
    hit = select(query, year, records)
    return (hit[0], hit[1]) if hit else None


def need_of(query, records, company=None, year=None):
    """What a question asks of the reports it names, from its words and their metrics.

    With a company and a year, the figures that report has to supply are listed in
    cells. None when several metrics cannot be attributed to companies and years safely.
    """
    plan = plan_metrics(query, records)
    if plan is None:
        return None
    bare, period = plan["bare"], plan["period"]
    operation, measures, base = operation_of(bare, period, years_of(query))
    need = Need(
        companies=companies(query),
        years=years_of(query),
        period=period,
        scope="母公司" if "母公司" in bare else "合并",
        statement=next((s for s in STATEMENTS if s in bare), None),
        operation=operation,
        measures=measures,
        base=base,
        metrics=[tuple(names or ()) for names, _ in plan["parts"]],
        requested=plan["requested"],
        plain=plan["single"] and operation == "value",
        apart=bool(APART.search(bare)),
        unsaid=refused(bare, period),
    )
    # Per metric: the stored names that answer it, the figures it takes from this
    # report, and the question as asked for that metric alone.
    need.parts = [
        (names, figures(need, company, year, names or ()), alone)
        for names, alone in plan["parts"]
    ]
    need.cells = [cell for _, cells, _ in need.parts for cell in cells]
    return need


def found_cells(names, cells, alone, year, rows):
    """The cells of one metric that a report holds, each with the figure it verified."""
    tried = ((cell, resolve(names, cell.period, alone, year, rows)) for cell in cells)
    return [(cell, hit) for cell, hit in tried if hit]


def cell_metadata(need, asked, company, year, cells, found):
    """What one verified cell says: its figures, and what it still misses."""
    rec, f, label = found[0][1]
    metadata = dict(
        company=company,
        year=year,
        section=rec.payload.get("section"),
        source=rec.payload.get("source"),
        page_num=rec.payload.get("page_num"),
        report_type=rec.payload.get("report_type"),
        ticker=rec.payload.get("ticker"),
        scope="母公司"
        if rec.payload.get("section", "").startswith("母公司")
        else "合并",
        text=(
            f"{company} {rec.payload['section']} {rec.payload['metric']}"
            f" {f['period']} {f['raw']}{f['unit']}"
            + "".join(
                f" | {h[1]['period']} {h[1]['raw']}{h[1]['unit']}" for _, h in found[1:]
            )
        ),
        fact=f,
    )
    if not need.plain:
        held = [cell for cell, _ in found]
        # What was asked in all, the figures this one holds and those missing.
        metadata.update(
            metric=label,
            requested=need.requested,
            asked=[list(pair) for pair in asked],
            pending=[f"{cell.named()}数值未取得" for cell in cells if cell not in held],
            cells=[
                {
                    "role": cell.role,
                    "fact": hit[1],
                    "company": company,
                    "report_year": hit[0].payload.get("year", year),
                    "metric": hit[2],
                    "source": hit[0].payload.get("source"),
                    "section": hit[0].payload.get("section"),
                    "report_type": hit[0].payload.get("report_type"),
                    "page_num": hit[0].payload.get("page_num"),
                    "evidence_id": str(hit[0].id),
                    "scope": (
                        "母公司"
                        if hit[0].payload.get("section", "").startswith("母公司")
                        else "合并"
                    ),
                }
                for cell, hit in found
            ],
        )
    return metadata


RATIO_INPUTS = {
    "毛利率": ("营业收入", "营业成本"),
    "净利率": ("净利润", "营业收入"),
    "资产负债率": ("负债合计", "资产总计"),
    "流动比率": ("流动资产合计", "流动负债合计"),
}
RATIO_FORMULAS = {
    "毛利率": "(营业收入 - 营业成本) / 营业收入 * 100",
    "净利率": "净利润 / 营业收入 * 100",
    "资产负债率": "负债合计 / 资产总计 * 100",
    "流动比率": "流动资产合计 / 流动负债合计",
}


def _ratio_input(hit, metric, company):
    rec, value, label = hit
    payload = rec.payload
    return {
        "metric": label or metric,
        "value": value.get("value"),
        "raw": value.get("raw"),
        "unit": value.get("unit"),
        "period": value.get("period"),
        "company": company,
        "report_year": payload.get("year"),
        "scope": "母公司"
        if payload.get("section", "").startswith("母公司")
        else "合并",
        "source": payload.get("source"),
        "section": payload.get("section"),
        "page_num": payload.get("page_num"),
        "evidence_id": str(rec.id),
    }


def lookup_derived(client, collection, query, ratios):
    """Calculate supported ratios only from same-period, same-scope verified facts."""
    pairs = targets(query)
    if not pairs or len(pairs) > 5 or "合并" in query and "母公司" in query:
        return []
    _, period = read_periods(expand(query))
    if period.kind == "unknown":
        return []
    ratio_names = list(dict.fromkeys(ratios))
    requested_matches = match_terms(query)
    requested = []
    for match in requested_matches:
        if match.kind in ("metric", "derived"):
            group = [match.canonical]
            if group not in requested:
                requested.append(group)
    docs = []
    for company, year in pairs:
        rows = held_rows(client, collection, company, year)
        calculations, successful, all_inputs = [], [], []
        missing = []
        input_hits = []
        for name in ratio_names:
            names = RATIO_INPUTS.get(name)
            if not names:
                missing.append(f"{name}未支持计算")
                continue
            balance = name in ("资产负债率", "流动比率")
            when = Period("closing") if balance and period.kind == "report" else period
            hits = []
            for metric in names:
                alone = expand(query) + metric
                hit = resolve((metric,), when, alone, year, rows)
                if hit:
                    hits.append((metric, hit))
            if len(hits) != len(names):
                missing.append(f"{name}缺少同口径输入数据")
                continue
            periods = {hit[1]["period"] for _, hit in hits}
            scopes = {
                "母公司"
                if hit[0].payload.get("section", "").startswith("母公司")
                else "合并"
                for _, hit in hits
            }
            if len(periods) != 1 or len(scopes) != 1:
                missing.append(f"{name}输入期间或报表口径不一致")
                continue
            found = dict(hits)
            inputs = [_ratio_input(hit, metric, company) for metric, hit in hits]
            all_inputs.extend(inputs)
            input_hits.extend(hit for _, hit in hits)
            if name == "毛利率":
                revenue = found["营业收入"][1]
                cost = found["营业成本"][1]
                numbers, unit = amounts([revenue, cost, revenue])
                if numbers is None:
                    result = [
                        {
                            "kind": "ratio",
                            "status": "no_amount",
                            "text": "",
                            "value": None,
                            "unit": "%",
                            "missing": "毛利率输入不是金额",
                            "formula": RATIO_FORMULAS[name],
                            "inputs": inputs,
                        }
                    ]
                else:
                    numerator = dict(value=str(numbers[0] - numbers[1]), unit=unit)
                    denominator = dict(value=str(numbers[2]), unit=unit)
                    formula_inputs = [
                        *inputs,
                        {**inputs[0], "role": "denominator"},
                    ]
                    result = compute_ratio(
                        numerator,
                        denominator,
                        label=name,
                        formula=RATIO_FORMULAS[name],
                        percent=True,
                        inputs=formula_inputs,
                    )
            else:
                numerator_metric, denominator_metric = names
                result = compute_ratio(
                    found[numerator_metric][1],
                    found[denominator_metric][1],
                    label=name,
                    formula=RATIO_FORMULAS[name],
                    percent=name != "流动比率",
                    inputs=inputs,
                )
            calculation = result[0]
            calculation["metric"] = name
            calculations.extend(result)
            if calculation["status"] == OK:
                successful.append(name)
            else:
                missing.append(calculation.get("missing") or f"{name}未计算")

        if not input_hits or not calculations:
            continue
        rec, fact, _ = input_hits[0]
        text = "；".join(item["text"] or item["missing"] for item in calculations)
        metadata = {
            "company": company,
            "year": year,
            "metric": successful[0] if successful else ratio_names[0],
            "metrics": successful,
            "requested": requested,
            "asked": [list(pair) for pair in pairs],
            "pending": missing,
            "text": (
                f"{company} {rec.payload.get('section', '')} "
                f"{rec.payload.get('metric', '')} {fact.get('period', '')} "
                f"{fact.get('raw', '')}{fact.get('unit', '')} | {text}"
            ),
            "fact": fact,
            "derived": calculations,
            "calculation_only": True,
            "cells": [
                {"role": "input", "fact": hit[1], **item}
                for item, hit in zip(all_inputs, input_hits)
            ],
            "scope": all_inputs[0]["scope"] if all_inputs else None,
        }
        docs.append((rec.id, dict(exact=True, score=1.0, metadata=metadata)))
    return docs


def _same_fact_value(left, right):
    if left.get("unit") == right.get("unit"):
        try:
            from decimal import Decimal

            return Decimal(left["value"]) == Decimal(right["value"])
        except (KeyError, ValueError):
            return left.get("value") == right.get("value")
    values, _ = amounts([left, right])
    return values is not None and values[0] == values[1]


def cross_report_conflicts(need, company, year, rows, later_rows, annual_base=False):
    """Compare a requested figure with its next-report comparative value."""
    if not later_rows:
        return []
    conflicts = []
    for names, cells, alone in need.parts:
        for cell in cells:
            if annual_base and cell != cells[0]:
                continue
            if not annual_base and cell.role != "value":
                continue
            period = Period("report") if annual_base else cell.period
            current = resolve(names, period, alone, year, rows)
            later = resolve(names, period.before(), alone, year + 1, later_rows)
            if (
                not current or not later
                or current[1]["period"] != later[1]["period"]
                or _same_fact_value(current[1], later[1])
            ):
                continue
            current_rec, current_fact, label = current
            later_rec, later_fact, _ = later
            restated = later_fact.get("variant") == "调整后" and any(
                f.get("variant") == "调整前"
                and f["period"] == current_fact["period"]
                and _same_fact_value(current_fact, f)
                for f in later_rec.payload["facts"]
            )
            conflicts.append(
                {
                    "conflict_type": "cross_report_value_mismatch",
                    "restated": restated,
                    "headers": [current_fact.get("header"), later_fact.get("header")],
                    "company": company,
                    "metric": label,
                    "period": current_fact["period"],
                    "scope": (
                        "母公司"
                        if current_rec.payload.get("section", "").startswith("母公司")
                        else "合并"
                    ),
                    "values": [current_fact.get("raw"), later_fact.get("raw")],
                    "unit": [current_fact.get("unit"), later_fact.get("unit")],
                    "reports": [
                        {
                            "report_year": year,
                            "source": current_rec.payload.get("source"),
                            "section": current_rec.payload.get("section"),
                            "page_num": current_rec.payload.get("page_num"),
                            "evidence_id": str(current_rec.id),
                        },
                        {
                            "report_year": year + 1,
                            "source": later_rec.payload.get("source"),
                            "section": later_rec.payload.get("section"),
                            "page_num": later_rec.payload.get("page_num"),
                            "evidence_id": str(later_rec.id),
                        },
                    ],
                }
            )
    return conflicts


def lookup_mixed(client, collection, query, ratios, strict_metrics):
    """Combine requested raw metrics with any ratios calculated from verified inputs."""
    characters = list(query)
    for match in match_terms(query):
        if match.kind == "derived":
            characters[match.start : match.end] = " " * (match.end - match.start)
    fact_query = "".join(characters).strip(" \t\n和与及、，,/／以及")
    facts = lookup(client, collection, fact_query) if fact_query else []
    ratios_found = lookup_derived(client, collection, query, ratios)
    groups = []
    for match in match_terms(query):
        if match.kind in ("metric", "derived"):
            group = [match.canonical]
            if group not in groups:
                groups.append(group)

    by_target = {}
    for entry in facts:
        metadata = entry[1].get("metadata", {})
        target = (metadata.get("company"), metadata.get("year"))
        by_target.setdefault(target, []).append(entry)
    ratio_by_target = {
        (info["metadata"].get("company"), info["metadata"].get("year")): (key, info)
        for key, info in ratios_found
    }
    targets_found = list(dict.fromkeys([*by_target, *ratio_by_target]))
    combined = []
    for target in targets_found:
        fact_entries = by_target.get(target, [])
        ratio_entry = ratio_by_target.get(target)
        if not fact_entries and ratio_entry:
            key, info = ratio_entry
            metadata = dict(info["metadata"])
            available = list(metadata.get("metrics") or [])
            missing = [
                f"{metric}未找到通过校验的精确数据"
                for metric in strict_metrics
                if metric not in available
            ]
            metadata["requested"] = groups
            metadata["pending"] = list(
                dict.fromkeys([*metadata.get("pending", []), *missing])
            )
            combined.append((key, dict(info, metadata=metadata)))
            continue
        if not fact_entries:
            continue

        ratio_metadata = ratio_entry[1]["metadata"] if ratio_entry else {}
        ratio_calculations = ratio_metadata.get("derived", [])
        ratio_metrics = ratio_metadata.get("metrics", [])
        ratio_pending = ratio_metadata.get("pending", [])
        fact_metrics = []
        fact_pending = []
        for _, info in fact_entries:
            metadata = info.get("metadata", {})
            fact_metrics.extend(metadata.get("metrics") or [metadata.get("metric")])
            fact_pending.extend(metadata.get("pending", []))
        if len(strict_metrics) == 1 and fact_entries and not any(fact_metrics):
            fact_metrics = list(strict_metrics)
        available = list(
            dict.fromkeys(
                [metric for metric in (*fact_metrics, *ratio_metrics) if metric]
            )
        )
        pending = list(dict.fromkeys([*fact_pending, *ratio_pending]))
        for metric in (*strict_metrics, *ratios):
            if metric not in available and not any(metric in item for item in pending):
                pending.append(f"{metric}未找到通过校验的精确数据")

        for index, (key, info) in enumerate(fact_entries):
            metadata = dict(info.get("metadata", {}))
            metadata["requested"] = groups
            metadata["metrics"] = available
            metadata["metric"] = (
                available[0] if available else (strict_metrics or ratios)[0]
            )
            metadata["pending"] = pending
            if index == 0 and ratio_calculations:
                metadata["derived"] = [
                    *metadata.get("derived", []),
                    *ratio_calculations,
                ]
                metadata["cells"] = [
                    *metadata.get("cells", []),
                    *ratio_metadata.get("cells", []),
                ]
                said = "；".join(
                    item.get("text") or item.get("missing", "")
                    for item in ratio_calculations
                )
                metadata["text"] = f"{metadata.get('text', '')} | 〔计算〕{said}"
            combined.append((key, dict(info, metadata=metadata)))
    return combined


def requested_version(query):
    versions = [
        version for version, pattern in (
            ("original", r"原始披露|原始年报|原年报|首次披露"),
            ("before", r"调整前|重述前"),
            ("adjusted", r"调整后|重述后"),
            ("comparable", r"可比口径|同口径"),
        ) if re.search(pattern, query)
    ]
    if set(versions) == {"adjusted", "comparable"}:
        return "adjusted"
    return "ambiguous" if len(versions) > 1 else next(iter(versions), "default")


def lookup(client, collection, query):
    """The verified figures a question needs, each saying what it answers.

    Every figure the question takes is looked up before anything is offered, and one
    that is missing is named in what is offered; see evidence_status. What the question
    computes from them is added once every report was read: a figure of its own, with
    its status, in the cell of the report it belongs to.
    """
    version = requested_version(query)
    years = years_of(query)
    if version == "ambiguous":
        return []
    if version != "default":
        query = re.sub(
            r"调整[前后]|重述[前后]|可比口径|同口径|原始披露|原始年报|原年报|首次披露",
            "", query,
        )
        # An adjacent-year comparison can use both columns of the newer report.
        if len(years) > 1 and version in ("adjusted", "comparable"):
            if "趋势" in query and not CHANGE.search(query):
                query = query.replace("趋势", "同比变化")
            if (len(years) != 2 or years[1] != years[0] + 1
                    or not CHANGE.search(query)):
                return []
            query = re.sub(str(years[0]) + "年?", "", query)
            query = query.replace("至" + str(years[1]), str(years[1]))
    ratio_names = [
        match.canonical for match in match_terms(query) if match.kind == "derived"
    ]
    strict_metrics = [
        match.canonical for match in match_terms(query) if match.kind == "metric"
    ]
    if ratio_names and version != "default":
        return []
    if ratio_names and strict_metrics:
        return lookup_mixed(client, collection, query, ratio_names, strict_metrics)
    if (
        ratio_names
        and not strict_metrics
        and not (CHANGE.search(query) or DIFFERENCE.search(query))
    ):
        pairs = targets(query)
        stored_ratio = False
        for company, year in pairs:
            rows = held_rows(client, collection, company, year)
            labels = {
                match.canonical
                for row in rows
                for match in match_terms(label_of(row))
                if match.kind == "derived"
            }
            if set(ratio_names) & labels:
                stored_ratio = True
                break
        if not stored_ratio:
            return lookup_derived(client, collection, query, ratio_names)
    if not eligible(query):
        return []
    pairs = targets(query)
    if len(pairs) > 5:
        return []
    docs, held, asked_with = {}, {}, {}
    for company, year in pairs:
        rows = held_rows(client, collection, company, year)
        need = need_of(query, rows, company, year)
        if need is None or need.unsaid:
            return []
        if version != "default" and need.period.kind not in ("report", "closing"):
            return []
        if version in ("original", "before") and need.operation != "value":
            return []
        later_rows = held_rows(client, collection, company, year + 1)
        conflicts = cross_report_conflicts(need, company, year, rows, later_rows)
        # A single-year YoY question still consumes last year's value.
        # Compare that input with the original report, not just year+1 vs year.
        if (
            need.operation == "change"
            and need.base == "before"
            and need.period.kind in ("report", "closing", "quarter", "sum")
        ):
            original = held_rows(client, collection, company, year - 1)
            if original:
                conflicts.extend(
                    cross_report_conflicts(
                        need, company, year - 1, original, rows,
                        annual_base=need.period.kind in ("quarter", "sum"),
                    )
                )
        prior_rows = {}
        offered = []
        for names, cells, alone in need.parts:
            key = (tuple(names or ()), company, year)
            found = found_cells(names, cells, alone, year, rows)
            if version in ("before", "adjusted", "comparable") and need.operation == "value":
                variant = "调整前" if version == "before" else "调整后"
                hit = resolve(names, need.period, alone + variant, year, later_rows)
                if hit and hit[1].get("variant") == variant:
                    found = [(cells[0], hit)]
                elif version != "comparable":
                    return []
            found_by_cell = dict(found)
            for cell in cells:
                if (
                    cell in found_by_cell
                    or cell.period.kind != "quarter"
                    or not cell.period.back
                ):
                    continue
                prior_year = year - cell.period.back
                if prior_year not in prior_rows:
                    prior_rows[prior_year] = held_rows(
                        client, collection, company, prior_year
                    )
                hit = resolve(names, cell.period, alone, year, prior_rows[prior_year])
                if hit:
                    found_by_cell[cell] = hit
            found = [
                (cell, found_by_cell[cell]) for cell in cells if cell in found_by_cell
            ]
            held.setdefault(key[0], {})[key[1:]] = found
            asked_with[key] = alone, rows
            if found:
                offered.append((key, cells, found))
        # One metric asked for its value, for several companies or years: all or none.
        if need.plain and not offered:
            return []
        for key, cells, found in offered:
            metadata = cell_metadata(need, pairs, company, year, cells, found)
            related = [
                conflict for conflict in conflicts
                if conflict["metric"] == found[0][1][2]
            ]
            if version != "default":
                first = found[0][1]
                metadata["report_year"] = first[0].payload.get("year", year)
                metadata["requested_version"] = version
                if version == "original" and need.operation == "value":
                    related = []
                elif need.operation == "value" and first[1].get("variant"):
                    related = []
                elif need.operation == "change" and need.base == "before":
                    base = next((h for c, h in found if c.role == "before"), None)
                    if version == "adjusted" and (
                        not base or base[1].get("variant") != "调整后"
                    ):
                        return []
                    if base and base[1].get("variant") == "调整后":
                        related = [
                            conflict for conflict in related
                            if not (conflict["restated"]
                                    and conflict["period"] == base[1]["period"])
                        ]
                metadata["text"] += " | 口径：" + "、".join(
                    h[1].get("header") or h[1]["period"] for _, h in found
                )
            if related:
                metadata["metric"] = found[0][1][2]
                metadata["conflicts"] = related
                metadata.setdefault("pending", []).append(
                    "相邻年报披露了调整前后两种口径，原报告与调整前一致，需确认比较口径"
                    if all(c["restated"] for c in related)
                    else "相邻年报披露值不一致，需核实是否追溯调整或口径变化"
                )
            docs[key] = found[0][1][0].id, metadata

    def find(names, period, target):
        """A further figure of a metric, one that the question did not ask for."""
        alone, rows = asked_with[names, *target]
        return resolve(names or None, period, alone, target[1], rows)

    computed = derived(need, held, find)
    conflicted_metrics = {
        key[0] for key, (_, metadata) in docs.items() if metadata.get("conflicts")
    }
    for key, (_, metadata) in docs.items():
        figures = computed.get(key[0], {}).get(key[1:], [])
        if not figures:
            continue
        if key[0] in conflicted_metrics:
            for figure in figures:
                figure.update(
                    status="conflicting_evidence", text="", value=None, unit="",
                    missing="计算未执行，同一期间的跨报告数据不一致，需核实调整口径",
                )
        said = "，".join(f["text"] for f in figures if f["text"])
        undone = [f["missing"] for f in figures if f["status"] != OK]
        metadata["derived"] = figures
        for calculation in figures:
            used = set()
            traced = []
            for value in calculation.get("inputs", []):
                match = next((
                    (index, cell)
                    for index, cell in enumerate(metadata.get("cells", []))
                    if index not in used
                    and cell["fact"].get("period") == value.get("period")
                    and cell["fact"].get("header") == value.get("header")
                    and cell["fact"].get("value") == value.get("value")
                    and cell["fact"].get("unit") == value.get("unit")
                ), None)
                if match:
                    index, cell = match
                    used.add(index)
                    provenance = {k: v for k, v in cell.items() if k != "fact"}
                    traced.append({
                        **value, **provenance,
                        "variant": cell["fact"].get("variant"),
                    })
                else:
                    traced.append(value)
            calculation["inputs"] = traced
        metadata["text"] += " | 〔计算〕" + "；".join(s for s in [said, *undone] if s)
        metadata["pending"] += undone
    return [
        (point, dict(exact=True, score=1.0, metadata=metadata))
        for point, metadata in docs.values()
    ]


def held_rows(client, collection, company, year):
    """Every fact the collection holds for one company and report year."""
    condition = models.Filter(
        must=[
            models.FieldCondition(key=k, match=models.MatchValue(value=v))
            for k, v in {"company": company, "year": year, "type": "facts"}.items()
        ]
    )
    rows, offset = [], None
    while True:
        batch, offset = client.scroll(
            collection,
            scroll_filter=condition,
            limit=256,
            offset=offset,
            with_payload=[
                "section", "metric", "facts", "source", "page_num",
                "report_type", "ticker", "year", "company", "publish_date",
            ],
        )
        rows.extend(batch)
        if offset is None:
            return rows


def pin(candidates, ranked, count):
    """The verified cells first, then the ranked passages, up to count.

    Every verified cell stays. A question may verify several metrics for several
    companies and years; a cell dropped here would leave its metric without evidence.
    """
    exact = [doc for doc in candidates if doc[1].get("exact")]
    ids = {key for key, _ in exact}
    remaining = [d for d in ranked if d[0] not in ids]
    return exact + remaining[: max(0, count - len(exact))]


def focus(rows, selected):
    """Pass the selected cell, period and units to generation.

    Citation metadata is retained.
    """
    exact = {k: v["metadata"] for k, v in selected if v.get("exact")}
    for row in rows:
        if row.id in exact:
            md = exact[row.id]
            f = md["fact"]
            normalized = (
                f"（折合{f['yuan']}元）" if f.get("yuan") and f["unit"] != "元" else ""
            )
            indexed = row.payload.get("facts", [])
            same_row = [
                cell["fact"] for cell in md.get("cells", [])
                if str(cell.get("evidence_id")) == str(row.id)
            ]
            if f not in indexed or any(item not in indexed for item in same_row):
                raise ValueError("Indexed fact changed during retrieval")
            row.payload = dict(
                row.payload,
                text=md["text"] + normalized,
                selected_fact=f,
                computed=md.get("derived") or [],
            )
    if exact:
        pages = {
            (r.payload.get("source"), r.payload.get("page_num"))
            for r in rows
            if r.id in exact and r.payload.get("page_num")
        }
        rows = [
            r
            for r in rows
            if r.id in exact
            or (r.payload.get("source"), r.payload.get("page_num")) not in pages
        ]
    return rows
