"""Verify financial predicates separately from qualitative explanations."""

import re
from decimal import Decimal

from .research_report import directions

COMPARE = re.compile(
    r"(?P<left>[\u4e00-\u9fff]+?)(?P<growth>增速|增长率)?"
    r"(?:将|可能|仍|继续|持续|会)*(?P<op>高于|低于|快于|慢于)"
    r"(?P<right>[\u4e00-\u9fff]+)"
)


def checks(h, data, read, company, year):
    ledger = directions(data)
    aliases = {name: pair[0] for name, pair in ledger.items()}
    for key, card in data.items():
        name = card.get("metric")
        if name:
            aliases.setdefault(name, key)
    if "营业收入" in aliases:
        aliases.setdefault("收入", aliases["营业收入"])
    for n in list(aliases):
        if "的" in n:
            aliases.setdefault(n.replace("的", ""), aliases[n])
    names = sorted(aliases, key=len, reverse=True)

    def values(key, growth):
        card = data[key]
        if card.get("kind") != "报表":
            return None
        amounts = {}
        for eid in card.get("inputs", []):
            c = read(eid)
            if not c:
                return None
            role = c.get("role")
            if (
                role in amounts
                or role not in ("current", "prior")
                or c.get("company") != company
                or c.get("scope") != "合并"
                or c.get("metric") != card["metric"]
                or c.get("report_year") != year
                or c.get("period")
                not in (
                    f"{year - (role == 'prior')}年",
                    f"{year - (role == 'prior')}年末",
                )
                or c.get("verification_status") != "exact"
                or c.get("conflict")
                or c.get("incomparable")
                or c.get("disclosure_version") == "调整前"
                or c.get("yuan") is None
            ):
                return None
            amounts[role] = Decimal(str(c["yuan"]))
        now = amounts.get("current")
        if now is None or not growth:
            return now
        prior = amounts.get("prior")
        return now / prior - 1 if prior and prior > 0 else None

    rows = []
    for clause in re.split("[，。；]", h["statement"]):
        match = COMPARE.search(clause)
        if not match:
            continue
        a, b = match["left"], match["right"]
        growth = bool(match["growth"]) or match["op"] in ("快于", "慢于")
        if growth:
            b = b.removesuffix("增速").removesuffix("增长率")
        left = next((n for n in names if a in (n, "若" + n, "如果" + n)), None)
        right = b if b in aliases else None
        keys = [aliases[n] for n in (left, right) if n]
        observed = None
        if len(set(keys)) == 2:
            x, y = (values(k, growth) for k in keys)
            if x is not None and y is not None:
                observed = "高于" if x > y else "低于" if x < y else "相等"
        rows.append(
            dict(
                metric=f"{a}与{b}" + ("增速" if growth else "金额"),
                direction="高于" if match["op"] in ("快于", "高于") else "低于",
                observed=observed,
                key=keys[0] if keys else None,
                keys=keys,
            )
        )
    # Expand coordinated predicates only when the entire subjects match known metrics.
    for clause in re.split("[，。；且]", h["statement"]):
        match = re.fullmatch(
            r"(?:若|如果)?(.+?)(?:将|可能|仍|继续|保持|均|同时)*(上升|下降|增长|减少)",
            clause,
        )
        if not match or COMPARE.search(clause):
            continue
        subjects = (
            re.split("和|及|与|、", match[1]) if match[1] not in aliases else [match[1]]
        )
        if not all(n in aliases for n in subjects):
            continue
        for n in subjects:
            k = aliases[n]
            metric = data[k]["metric"]
            hit = ledger.get(metric.removesuffix("变动"))
            if not hit or hit[0] != k or any(k in r["keys"] for r in rows):
                continue
            rows.append(
                dict(
                    metric=metric,
                    key=k,
                    keys=[k],
                    direction="上升" if match[2] in ("增长", "上升") else "下降",
                    observed=None if hit[1] == "缺可比数" else hit[1],
                )
            )
    for e in h["expect"]:
        name = e["metric"].removesuffix("变动")
        key, obs = ledger.get(name, (None, None))
        if any(key in r["keys"] for r in rows) or (
            COMPARE.search(h["statement"]) and len(h["expect"]) == 1
        ):
            continue
        if re.search("显著|大幅|明显|不会|不再|未必|不一定", h["statement"]):
            obs = None
        rows.append(
            dict(
                e,
                observed=None if obs == "缺可比数" else obs,
                key=key,
                keys=[key] if key else [],
            )
        )
    return rows


def assess(h, rows, support, counter):
    known = [o for o in rows if o["observed"] is not None]
    met = sum(o["observed"] == o["direction"] for o in known)
    compound = bool(
        re.search("若|如果|前提|可能|因为|导致|支撑|受益|且|，|；", h["statement"])
    )
    if not known:
        status = "证据不足"
    elif 0 < met < len(known) or (met and counter):
        status = "需要修正"
    elif not met:
        status = (
            "出现反证" if compound or len(known) < len(rows) or support else "已被推翻"
        )
    else:
        status = "部分支持" if compound or met < len(rows) else "获得支持"
    note = f"可核实 {len(known)}/{len(rows)} 项，符合预期 {met} 项"
    if support and counter:
        note += "，支持和反证线索并存"
    if compound:
        note += "，仅核对列出的财务条件，其他前提与经营原因待核"
    return status, note
