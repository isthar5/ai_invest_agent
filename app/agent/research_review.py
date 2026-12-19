"""Conservative report checks; matching IDs alone do not establish entailment."""

import re
from decimal import Decimal, InvalidOperation
from .research_scan import COST, REV, PROFIT, CASH


def pair(cards, metric):
    rows = [
        c
        for c in cards
        if c.get("metric") == metric and c.get("role") in ("current", "prior")
    ]
    if len({(x.get("company"), x.get("scope"), x.get("unit")) for x in rows}) != 1:
        return None
    if any(
        c.get("incomparable")
        or c.get("conflict")
        or c.get("disclosure_version") == "调整前"
        for c in rows
    ):
        return None
    if len({str(c.get("period", ""))[4:] for c in rows}) > 1:
        return None
    years = {x["role"]: str(x.get("period", ""))[:4] for x in rows}
    if any(years.values()) and (
        not all(years.get(r, "").isdigit() for r in ("current", "prior"))
        or int(years["current"]) - int(years["prior"]) != 1
    ):
        return None
    try:
        values = {x["role"]: Decimal(x["value"]) for x in rows}
    except (KeyError, InvalidOperation, TypeError):
        return None
    if not all(v.is_finite() for v in values.values()):
        return None
    if len(rows) != 2 or len(values) != 2:
        return None
    return values["current"], values["prior"]


def growth(cards, metric):
    amounts = pair(cards, metric)
    if not amounts or amounts[1] <= 0:
        return None
    return amounts[0] / amounts[1] - 1


def explicit_absence(text, cards):
    """Only accept the issuer's own negative statement on the cited subject."""
    if not re.search(
        r"(?:公司|本集团|年报|原文|摘要|报告)(?:明确)?未(?:披露|提供|列示|单列)", text
    ):
        return None
    clause = re.split("[，。；]", text)[0]
    return any(
        c.get("evidence_type") == "passage"
        and c.get("source")
        and len(clause) >= 8
        and re.search("未披露|未提供|未列示|未单列", clause)
        and clause in (c.get("content") or "")
        for c in cards
    )


def compare_claim(text, cards):
    """Check direct two-metric comparisons, including growth on a positive base."""
    issues = []
    metrics = {
        c["metric"]
        for c in cards
        if c.get("metric") and c.get("role") in ("current", "prior")
    }
    if not metrics:
        return issues
    names = "|".join(map(re.escape, sorted(metrics, key=len, reverse=True)))
    part = rf"({names})(同比增速|同比增长率|增速|增幅|降幅)?"
    expr = part + r"(?:明显|显著)?(高于|大于|超过|低于|小于|少于|等于)" + part
    for a, x, op, b, y in re.findall(expr, text):
        scope = {
            (
                c.get("company"),
                c.get("scope"),
                c.get("study_year", c.get("report_year")),
            )
            for c in cards
            if c.get("metric") in (a, b) and c.get("role")
        }
        if len(scope) != 1:
            issues.append("大小比较企业、口径或报告年不唯一")
            continue
        if x or y:
            u, v = growth(cards, a), growth(cards, b)
            if "降幅" in (x, y):
                if u is None or v is None or u > 0 or v > 0:
                    issues.append("降幅比较缺少可比下降基数")
                    continue
                u, v = -u, -v
        else:
            rows = [
                c
                for c in cards
                if c.get("metric") in (a, b) and c.get("role") == "current"
            ]
            if (
                len(rows) != 2
                or len({c.get("unit") for c in rows}) != 1
                or len({c.get("period") for c in rows}) != 1
                or any(c.get("incomparable") for c in rows)
            ):
                issues.append("缺少同期间同单位比较值")
                continue
            try:
                data = {c["metric"]: Decimal(c["value"]) for c in rows}
            except (KeyError, InvalidOperation, TypeError):
                data = {}
            if not all(v.is_finite() for v in data.values()):
                data = {}
            u, v = data.get(a), data.get(b)
        if u is None or v is None:
            issues.append("缺少可比输入")
        elif not (
            u == v
            if op == "等于"
            else u > v
            if op in ("高于", "大于", "超过")
            else u < v
        ):
            issues.append("比较方向与数值不符")
    return issues


def review(row, lookup):
    text = row["text"]
    cards = [lookup[k] for k in row["refs"]]
    if explicit_absence(text, cards) is False:
        return ["当前片段缺失不能证明报告未披露"]
    tentative = row["kind"] == "待验证"
    reasons = compare_claim(text, cards)
    if "不存在重大差异" in text and not any(
        "不存在重大差异" in (c.get("content") or "") for c in cards
    ):
        reasons.append("不适用或缺少说明不能证明不存在重大差异")
    if row["kind"] == "管理层解释":
        excerpts = " ".join(c.get("content") or "" for c in cards if c.get("content"))
        terms = set(re.findall(r"(?=([一-鿿]{2}))", text))
        if not excerpts or sum(term in excerpts for term in terms) < max(
            2, len(terms) * 0.18
        ):
            reasons.append("归因与所引原文重合不足，需复核")
    if row["kind"] in ("事实", "反证") and re.search(
        "唯一原因|完全由|足以证明|必然导致|直接证明|必然是|确定由|全部归因于", text
    ):
        reasons.append("强因果表述缺少排他证据")
    metrics = {COST, REV, PROFIT, CASH, "存货", "应收账款", "货币资金", "短期借款"}
    metrics.update(
        c["metric"]
        for c in cards
        if c.get("role") in ("current", "prior") and c.get("metric")
    )
    for k in sorted(metrics):
        for m in re.finditer(
            r"(?<!归母)(?<!股东的)(?<!扣非)"
            r"(?<!扣除非经常性损益的)(?<!扣除非经常性损益后的)"
            + re.escape(k)
            + r"(?:期末(?:余额)?较期初|年末(?:余额)?较年初|"
            r"同比|比上年同期|较上年同期|较上年末|较上年|较同期|较比较期|较去年)(?:小幅|大幅|明显|显著)?"
            r"(下降|下滑|减少|上涨|增加|增长|微增|上升|微降|降低|提高|持平)",
            text,
        ):
            clause = re.split("[。；，,]", text[: m.start()])[-1]
            companies = {
                c.get("company")
                for c in cards
                if c.get("company") and c["company"] in clause
            }
            scoped = [
                c for c in cards if not companies or c.get("company") in companies
            ]
            values = pair(scoped, k)
            if values is None:
                if not any(k in (c.get("content") or "") for c in scoped):
                    reasons.append(k + "未引用完整比较期")
            elif m[1] == "持平":
                if values[0] != values[1]:
                    reasons.append(k + "两期并未持平")
            elif (values[0] - values[1]) * (
                1 if m[1] in ("下降", "下滑", "减少", "微降", "降低") else -1
            ) >= 0:
                reasons.append(k + "变化方向与引用不符")
    if tentative:
        return reasons
    m = re.search(r"(?:营业)?成本增速(低于|高于|快于|慢于)(?:营业)?收入增速", text)
    if m:
        a, b = growth(cards, COST), growth(cards, REV)
        if a is None or b is None:
            reasons.append("缺少成本与收入的可比输入")
        elif (a - b) * (1 if m[1] in ("低于", "慢于") else -1) >= 0:
            reasons.append("成本与收入增速排序错误")
    if row["kind"] == "事实" and re.search(
        "管理层|主要是|主要因|主要系|导致|归因于", text
    ):
        reasons.append("归因需与事实分开")
    if row["kind"] == "管理层解释" and not any(k.startswith("P") for k in row["refs"]):
        reasons.append("未引原文")
    return reasons


def checked(report):
    accepted = []
    flags = []
    for r in report["claims"]:
        reasons = review(r, report["sources"])
        if reasons:
            flags.append(dict(claim=r, issues=reasons))
        else:
            accepted.append(r)
    contradictory = set()
    for i, a in enumerate(accepted):
        if a["kind"] == "待验证":
            continue
        for j, b in enumerate(accepted[:i]):
            if b["kind"] == "待验证":
                continue
            if not set(a["refs"]) & set(b["refs"]):
                continue
            for metric in (
                "非经常性损益",
                "资产减值",
                "原材料价格",
                "存货",
                "应收账款",
            ):
                if metric not in a["text"] or metric not in b["text"]:
                    continue

                def attribution(text):
                    if re.search("不成立|排除|并非|不能归因于", text):
                        return -1
                    return int(
                        bool(re.search("重要来源|主要原因|主要来自|导致|主要由", text))
                    )

                if attribution(a["text"]) * attribution(b["text"]) < 0:
                    contradictory.update((i, j))
    flags.extend(
        dict(claim=accepted[i], issues=["归因与反证冲突，需复核"])
        for i in sorted(contradictory)
    )
    return dict(
        claims=[r for i, r in enumerate(accepted) if i not in contradictory],
        flags=flags,
    )
