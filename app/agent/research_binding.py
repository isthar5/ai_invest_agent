"""Research operand selection. Preserve canonical scan labels and registry IDs."""

import re
from .research_scan import CASH, OWNER, CORE, PROFIT

ALIASES = {
    CORE: [CORE, "扣非归母净利润", "扣非净利润", "扣非归母"],
    OWNER: [OWNER, "归属于母公司股东的净利润", "归母净利润", "归母净利"],
    PROFIT: ["合并净利润", "净利润"],
    CASH: [CASH, "经营现金流净额", "经营现金流", "经营活动现金流净额"],
    "利润总额": ["利润总额"],
    "营业利润": ["营业利润"],
}
NAMES = {a: k for k, names in ALIASES.items() for a in names}
MATCH = re.compile("|".join(sorted(NAMES, key=len, reverse=True)))


def targets(goal):
    return list(
        dict.fromkeys(
            NAMES[m[0]]
            for m in MATCH.finditer(goal)
            if not goal[m.end() :].startswith("率")
        )
    )


def bind(parts, requested, company, year, scope="合并"):
    """Use only visible exact facts. Never choose between conflicting disclosures."""
    bindings = {}
    for metric in requested:
        hits = [
            f
            for f in parts.get("facts", [])
            if f.get("company") == company
            and f.get("scope") == scope
            and f.get("metric") == metric
            and f.get("period") == f"{year}年"
            and f.get("verification_status", "exact") == "exact"
            and f.get("role") == "current"
            and f.get("disclosure_version")
            and f.get("value") is not None
            and f.get("unit")
        ]
        bindings[metric] = (
            hits[0]["evidence_id"] if len(hits) == 1 else "冲突" if hits else "缺失"
        )
    return bindings


def relation(text, quarter, converted=False):
    if not quarter:
        return "年度"
    if converted:
        return "可计算转换"
    if re.search("累计|前三季|年初至|全年|半年度|上半年", text):
        return "间接支持"
    slots = {int(n) for n in re.findall(r"[Qq]([1-4])", text)}
    slots.update(
        "一二三四".index(n) + 1 for n in re.findall(r"第?([一二三四])季度", text)
    )
    if slots:
        return "完全匹配" if slots == {quarter} else "不兼容"
    return "间接支持"


def investigation(plan, missing, quarter, evidence):
    """Spend at most two searches, preserving a competing explanation."""
    support = plan.get("support")
    if missing:
        support = "合并利润表 " + " ".join(missing)
    elif quarter and not any(relation(t, quarter) == "完全匹配" for t in evidence):
        support = "本报告期 变动原因 " + (support or "")
    return list(
        dict.fromkeys(
            q.strip()
            for q in (support, plan.get("counter"))
            if isinstance(q, str) and q.strip()
        )
    )


def localize(ctx, refs):
    """Rebind journal IDs to model-visible labels before window trimming."""
    aliases = {
        card["evidence_id"]: k for k, card in refs.items() if "evidence_id" in card
    }
    keep = set()
    for _, _, mapping, _ in ctx["operands"]:
        for metric, key in mapping.items():
            if key in ("冲突", "缺失"):
                continue
            mapping[metric] = aliases.get(key, "缺失")
            if key in aliases:
                keep.add(aliases[key])
    for label, item in ctx.get("calculations", {}).items():
        inputs = refs[label].get("inputs", [])
        if inputs and all(i in aliases for i in inputs):
            item["inputs"] = [aliases[i] for i in inputs]
            keep.update(item["inputs"])
    return keep


def delivery(state, journal):
    """Return exact operands independently of which claims survived validation."""
    requested = state["targets"]
    cards = {}
    for key, meta in state["index"].items():
        if meta["evidence_type"] == "calculation" or (
            meta["evidence_type"] == "fact" and meta.get("metric") in requested
        ):
            card = journal.read(state["session_id"], state["run_id"], key)
            if card.get("verification_status") == "exact":
                cards[key] = card
    rows = []
    for co in state["companies"]:
        for year in state["years"]:
            facts = {
                k: v
                for k, v in cards.items()
                if v["company"] == co
                and v["study_year"] == year
                and v["scope"] == state["scope"]
                and v["evidence_type"] == "fact"
            }
            mapping = bind(
                {"facts": facts.values()}, requested, co, year, state["scope"]
            )
            ids = set(mapping.values()) & facts.keys()
            calculations = []
            for card in cards.values():
                inputs = set(card.get("inputs", []))
                if (
                    card["evidence_type"] == "calculation"
                    and card["company"] == co
                    and card["study_year"] == year
                    and card["scope"] == state["scope"]
                    and inputs & set(mapping.values())
                    and inputs <= facts.keys()
                    and all(
                        not facts[k].get("incomparable")
                        and (facts[k]["role"] == "prior" or k in mapping.values())
                        for k in inputs
                    )
                ):
                    calculations.append(card)
                    ids.update(inputs)
            rows.append(
                dict(
                    company=co,
                    year=year,
                    targets=mapping,
                    facts=[
                        {k: v for k, v in facts[i].items() if k != "raw_fact"}
                        for i in sorted(ids)
                    ],
                    calculations=calculations,
                )
            )
    return rows
