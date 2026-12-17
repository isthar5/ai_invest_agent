"""Conservative report checks; matching IDs alone do not establish entailment."""

import re
from decimal import Decimal
from .research_scan import COST, REV, PROFIT, CASH


def pair(cards, metric):
    rows = [
        c
        for c in cards
        if c.get("metric") == metric and c.get("role") in ("current", "prior")
    ]
    if len({(x.get("company"), x.get("scope"), x.get("unit")) for x in rows}) != 1:
        return None
    if any(c.get("incomparable") for c in rows):
        return None
    years = {x["role"]: str(x.get("period", ""))[:4] for x in rows}
    if any(years.values()) and (
        not all(years.get(r, "").isdigit() for r in ("current", "prior"))
        or int(years["current"]) - int(years["prior"]) != 1
    ):
        return None
    values = {x["role"]: Decimal(x["value"]) for x in rows}
    if len(rows) != 2 or len(values) != 2:
        return None
    return values["current"], values["prior"]


def growth(cards, metric):
    amounts = pair(cards, metric)
    if not amounts or amounts[1] <= 0:
        return None
    return amounts[0] / amounts[1] - 1


def review(row, lookup):
    text = row["text"]
    cards = [lookup[k] for k in row["refs"]]
    if re.search(r"(?:摘要|公司|年报|原文)(?:未披露|未提供|未列示)", text):
        return ["当前片段缺失不能证明报告未披露"]
    if row["kind"] == "待验证":
        return []
    reasons = []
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
        "唯一原因|完全由|足以证明|必然导致|直接证明", text
    ):
        reasons.append("强因果表述缺少排他证据")
    for k in (COST, REV, PROFIT, CASH, "存货", "应收账款", "货币资金", "短期借款"):
        for m in re.finditer(
            r"(?<!归母)(?<!股东的)(?<!扣非)"
            r"(?<!扣除非经常性损益的)(?<!扣除非经常性损益后的)"
            + k
            + r"(?:同比|较上年末|较上年|较同期|较比较期|较去年)(?:小幅|大幅|明显|显著)?"
            r"(下降|下滑|减少|上涨|增加|增长|微增|上升|微降)",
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
            elif (values[0] - values[1]) * (
                1 if m[1] in ("下降", "下滑", "减少", "微降") else -1
            ) >= 0:
                reasons.append(k + "变化方向与引用不符")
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
