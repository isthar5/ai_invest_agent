"""Release only reconciled note rows. Preserve conflicting disclosures separately."""

from decimal import Decimal, InvalidOperation
import re
from .research_scan import REV, COST, CASH


def reconcile(card, bank):
    text = card.get("content") or ""
    if not re.search(r"单位[：:]\s*元", text) or "母公司" in text:
        return None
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
