"""Release only reconciled note rows. Preserve conflicting disclosures separately."""

from decimal import Decimal, InvalidOperation
import re
from .research_scan import REV, COST, CASH


def reconcile(card, bank):
    if not card.get("header_parent_id"):
        return _reconcile(card, bank)
    if card.get("header_parent_id"):
        from app.retrieval.table_evidence import continuation

        parent = bank.get(card["header_parent_id"])
        if not parent or parent.get("evidence_id") != card["header_parent_id"]:
            return None
        card = continuation(parent, card)
        if not card or card["scope"] != "合并" or card["unit"] != "元":
            return None
        card = dict(card, content="单位：元\n" + card["content"])
        result = _reconcile(card, bank)
        if result:
            result["header_evidence"] = parent["evidence_id"]
        return result


def _reconcile(card, bank):
    text = card.get("content") or ""
    if not re.search(r"单位[：:]\s*元", text) or "母公司" in text:
        return None
    if "分产品" in text and "营业收入合计" in text:
        return product_revenue(card, bank)
    rows = {}
    for line in text.splitlines():
        label, *fields = [x.strip() for x in line.strip("|").split("|")]
        if not fields or label == "项目":
            continue
        if label in rows:
            return None
        rows[label] = fields

    def amount(label, i):
        n = Decimal(rows[label][i].replace(",", ""))
        if not n.is_finite():
            raise ValueError
        return n

    def verified(metric, role):
        matches = {
            Decimal(c["value"])
            for c in bank.values()
            if c.get("metric") == metric
            and c.get("role") == role
            and c.get("company") == card["company"]
            and c.get("report_year") == card["report_year"]
            and c.get("scope") == "合并"
            and c.get("period")
            == str(card["report_year"] - int(role == "prior")) + "年"
            and c.get("unit") == "元"
            and not c.get("incomparable")
        }
        (value,) = matches
        return value

    try:
        if card["evidence_id"].endswith(":note") and card.get("scope") == "合并":
            if not re.search(
                r"本期发生额.*上期发生额\s*\n项目\s*\|\s*收入\s*\|\s*成本", text
            ):
                return None
            for i, m in enumerate((REV, COST, REV, COST)):
                total = amount("合计", i)
                if total != amount("主营业务", i) + amount(
                    "其他业务", i
                ) or total != verified(m, "prior" if i >= 2 else "current"):
                    return None
            return dict(
                status="reconciled",
                content=text.split("主营业务 |")[0][-115:]
                + "\n"
                + "\n".join(
                    k + " | " + " | ".join(rows[k][:4])
                    for k in ("主营业务", "其他业务", "合计")
                ),
            )
        if CASH in rows and re.search(rf"项目\s*\|\s*{card['report_year']}\s*年", text):
            reported = amount(CASH, 0)
            base = verified(CASH, "current")
            if reported != base:
                return dict(
                    status="conflict",
                    content=f"经营现金流净额与合并事实不一致，禁止混算及据此归因。该表为{reported}元，合并事实为{base}元。",
                )
    except (KeyError, InvalidOperation, ValueError, IndexError):
        return None
    return None


def product_revenue(card, bank):
    """Release only product amounts reconciled against both annual revenue cells."""
    text = card["content"]
    year = card["report_year"]
    if not re.search(rf"{year}年.*{year - 1}年", text) or "占营业收入比重" not in text:
        return None
    values = {}
    inside = False
    for line in text.splitlines():
        cols = [x.strip() for x in line.split("|")]
        if cols[0] == "分产品":
            inside = True
            continue
        if not inside or not cols[0]:
            continue
        if len(cols) > 1 and cols[0] == cols[1]:
            break
        if len(cols) < 5 or cols[0] in values:
            return None
        try:
            values[cols[0]] = tuple(Decimal(cols[i].replace(",", "")) for i in (1, 3))
        except InvalidOperation:
            return None
    if not values:
        return None
    for i, role in enumerate(("current", "prior")):
        targets = {
            Decimal(c["value"])
            for c in bank.values()
            if c.get("metric") == REV
            and c.get("company") == card["company"]
            and c.get("role") == role
            and c.get("period") == f"{year - i}年"
            and c.get("report_year") == year
            and c.get("scope") == "合并"
            and c.get("unit") == "元"
            and not c.get("incomparable")
        }
        amounts = [x[i] for x in values.values()]
        if not all(x.is_finite() for x in amounts) or targets != {sum(amounts)}:
            return None
    return dict(
        status="reconciled",
        content=f"分产品营业收入（元） | {year}年 | {year - 1}年\n"
        + "\n".join(f"{name} | {a} | {b}" for name, (a, b) in values.items()),
    )
