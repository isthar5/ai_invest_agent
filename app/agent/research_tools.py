"""Read-only tools; no arbitrary model-supplied filters, SQL or service addresses."""

import asyncio
from decimal import Decimal
from qdrant_client import models

from app.agent.research_scan import METRICS, STOCKS, REV, PROFIT, CASH, scan
from app.retrieval import financial as f
from app.retrieval.compute import SCALE, change
from app.retrieval.periods import Period
from app.retrieval.intent import parse_query_intent


class InvalidEvidence(ValueError):
    pass


def verified(rows, company, year, basis, *, single=None):
    """Use one annual statement at a time; never mix parent and group rows."""
    cards, gaps, conflicts, resolutions = [], [], [], []
    from copy import copy

    def normalize(row):
        if (
            row.payload["metric"] == "所有者权益(或股东权益)合计"
            and row.payload["section"] == "合并资产负债表"
        ):
            row = copy(row)
            row.payload = dict(row.payload, metric="所有者权益合计")
        return row

    rows = {y: [normalize(row) for row in group] for y, group in rows.items()}
    periods = (
        (("current", year),) if single else (("current", year), ("prior", year - 1))
    )
    for metric in (single,) if single else METRICS:
        point = metric in STOCKS
        for role, when in periods:
            report = when if basis == "original" else year
            period = Period("closing" if point else "report")
            query = "合并" + metric
            hit = f.resolve([metric], period, query, when, rows[report])
            if not hit:
                gaps.append(f"{when}年{metric}缺失或有歧义")
                continue
            row, fact, label = hit
            data = row.payload
            if (
                data.get("year") != report
                or data.get("company") != company
                or fact["period"] != f"{when}年" + ("末" if point else "")
                or data["section"].startswith("母公司")
                or label != metric
                or fact.get("unit") not in SCALE
                or not data.get("source")
            ):
                raise InvalidEvidence(metric)
            blocked = False
            if role == "prior" and basis == "original":
                comparative = f.resolve([metric], period, query, when, rows[year])
                if not comparative or not f._same_fact_value(comparative[1], fact):
                    blocked = True
                    gaps.append(
                        f"{when}年{metric}原始披露与比较栏无法对齐，暂停跨期计算"
                    )
                    if comparative:
                        other = comparative[0]
                        conflicts.append(
                            dict(
                                metric=metric,
                                period=fact["period"],
                                sources=[str(other.id), str(row.id)],
                                values=[comparative[1], fact],
                                reports=[other.payload["source"], data["source"]],
                            )
                        )
            if role == "prior" and basis == "comparable":
                old = f.resolve([metric], period, query, when, rows[when])
                if old and not f._same_fact_value(old[1], fact):
                    reconciled = fact.get("variant") == "调整后" and any(
                        item["period"] == fact["period"]
                        and item.get("variant") == "调整前"
                        and f._same_fact_value(item, old[1])
                        for item in data["facts"]
                    )
                    if reconciled:
                        resolutions.append(
                            dict(
                                metric=metric,
                                period=fact["period"],
                                sources=[str(row.id), str(old[0].id)],
                                reports=[data["source"], old[0].payload["source"]],
                                original=old[1],
                                after=fact,
                                before=next(
                                    x
                                    for x in data["facts"]
                                    if x["period"] == fact["period"]
                                    and x.get("variant") == "调整前"
                                    and f._same_fact_value(x, old[1])
                                ),
                            )
                        )
                    if not reconciled:
                        conflicts.append(
                            dict(
                                metric=metric,
                                period=fact["period"],
                                sources=[str(row.id), str(old[0].id)],
                                values=[fact, old[1]],
                                reports=[data["source"], old[0].payload["source"]],
                            )
                        )
                        continue
            amount = Decimal(fact["value"]) * SCALE[fact["unit"]]
            if not amount.is_finite():
                raise InvalidEvidence(metric)
            cards.append(
                dict(
                    evidence_id=f"{row.id}:{year}:{role}:{fact['column']}",
                    point_id=str(row.id),
                    raw_fact=fact,
                    **({"incomparable": True} if blocked else {}),
                    evidence_type="fact",
                    role=role,
                    metric=metric,
                    company=company,
                    report_year=report,
                    study_year=year,
                    scope="合并",
                    period=fact["period"],
                    disclosure_version=fact.get("variant")
                    or ("原始披露" if report == when else "比较栏"),
                    disclosed_at=data.get("publish_date"),
                    source=data["source"],
                    section=data["section"],
                    page_num=data.get("page_num"),
                    value=fact["value"],
                    unit=fact["unit"],
                    yuan=str(amount),
                    verification_status="exact",
                )
            )
    return dict(cards=cards, gaps=gaps, conflicts=conflicts, resolutions=resolutions)


def income_note(p, t, facts):
    import re
    from app.retrieval.evidence import build_evidence_cards

    targets = {c["metric"]: Decimal(c["yuan"]) for c in facts if c["role"] == "current"}
    condition = models.Filter(
        must=[
            models.FieldCondition(key=k, match=models.MatchValue(value=v))
            for k, v in (
                ("company", t["company"]),
                ("year", t["year"]),
                ("type", "text"),
            )
        ]
    )
    offset = None
    found = []
    seen = False
    while True:
        rows, offset = p.client.scroll(
            p.COLLECTION_NAME,
            scroll_filter=condition,
            offset=offset,
            limit=256,
            with_payload=True,
        )
        for row in rows:
            d = row.payload
            section = d.get("section") or ""
            text = d.get("text", "")
            if (
                "营业收入" not in section
                or "营业成本" not in section
                or "母公司" in section + text
            ):
                continue
            seen = True
            unit = re.search(r"单位[：:]\s*(万元|元|千元|亿元)", text)
            total = re.search(
                r"(?m)^\s*合计\s*\|\s*([\d,.]+)\s*\|\s*([\d,.]+)\s*\|", text
            )
            if not (
                unit
                and unit[1] in SCALE
                and total
                and "本期" in text[: total.start()]
                and re.search(r"收入\s*\|\s*成本", text[: total.start()])
            ):
                continue
            try:
                amounts = [
                    Decimal(x.replace(",", "")) * SCALE[unit[1]] for x in total.groups()
                ]
            except ArithmeticError:
                continue
            if amounts == [targets.get(REV), targets.get("营业成本")]:
                src = build_evidence_cards([], [row])[0].to_dict()
                found.append(
                    dict(
                        src,
                        evidence_id=str(row.id) + ":note",
                        point_id=str(row.id),
                        scope="合并",
                        study_year=t["year"],
                        retrieval_score=None,
                    )
                )
        if offset is None:
            break
    if len(found) == 1:
        return dict(cards=found, gaps=[])
    return dict(
        cards=[],
        gaps=[
            "收入附注已索引但合并口径无法唯一确认"
            if seen
            else "索引未定位收入附注，需检查原文和解析结果"
        ],
    )


class FinanceTools:
    def __init__(self, journal, pipeline):
        self.db, self.p = journal, pipeline
        self.registry = {
            "reports": self.reports,
            "facts": self.facts,
            "compare": self.compare,
            "scan": self.analyze,
            "peers": self.peers,
            "search": self.passages,
            "note": self.passages,
            "read": self.read,
            "status": self.status,
        }

    async def execute(self, s, t):
        op = t["tool"]
        if (
            op not in self.registry
            or t["company"] not in s["companies"]
            or t["year"] not in s["years"]
            or s["collection"] != self.p.COLLECTION_NAME
            or s["scope"] != "合并"
            or s["basis"] not in ("original", "comparable")
        ):
            raise ValueError("invalid research scope")
        if op in ("note", "search") and not t.get("topic"):
            raise ValueError("missing topic")
        if op in ("note", "search"):
            intent = parse_query_intent(t["topic"])
            if (
                set(intent.companies) - {t["company"]}
                or set(intent.years) - {t["year"]}
                or "母公司" in t["topic"]
            ):
                raise InvalidEvidence("topic outside scope")
        result = await self.registry[op](s, t)
        for card in result.get("cards", []):
            if (
                not card.get("source")
                or card["company"] != t["company"]
                or card["study_year"] != t["year"]
                or not card["evidence_id"]
                or card.get("scope") == "母公司"
            ):
                raise InvalidEvidence(op)
        if op in ("facts", "search", "note") and not result.get("cards"):
            result.setdefault("gaps", []).append("无可用证据")
        return result

    def cards(self, s, t):
        return [
            self.db.read(s["session_id"], s["run_id"], key)
            for key, m in s["index"].items()
            if m["company"] == t["company"]
            and m["study_year"] == t["year"]
            and m["evidence_type"] == "fact"
        ]

    async def reports(self, s, t):
        company, year = t["company"], t["year"]
        condition = models.Filter(
            must=[
                models.FieldCondition(key=k, match=models.MatchValue(value=v))
                for k, v in (("company", company), ("year", year), ("type", "facts"))
            ]
        )
        rows, _ = await asyncio.to_thread(
            self.p.client.scroll,
            s["collection"],
            scroll_filter=condition,
            limit=1,
            with_payload=["source"],
        )
        return dict(
            report=rows[0].payload.get("source") if rows else None,
            gaps=[] if rows else ["未收录该企业年度财务事实"],
        )

    async def facts(self, s, t):
        company, year = t["company"], t["year"]
        single = s["focus"][0] if s.get("route") == "direct" else None
        rows = {
            y: await asyncio.to_thread(
                f.held_rows, self.p.client, s["collection"], company, y
            )
            for y in ((year,) if single else (year, year - 1))
        }
        return verified(rows, company, year, s["basis"], single=single)

    async def compare(self, s, t):
        data = {
            (c["metric"], c["role"]): c
            for c in self.cards(s, t)
            if not c.get("incomparable")
        }
        results = []
        for metric in METRICS:
            pair = [data.get((metric, r)) for r in ("current", "prior")]
            if all(pair):
                row = change(*pair, ("rate",), "同比")[0]
                results.append(
                    dict(
                        metric=metric,
                        formula=row["formula"],
                        value=row["value"],
                        unit=row["unit"],
                        missing=row["missing"],
                        inputs=[x["evidence_id"] for x in pair],
                    )
                )
        return dict(
            calculations=results,
            gaps=[r["metric"] + r["missing"] for r in results if r["missing"]],
        )

    async def analyze(self, s, t):
        from .research_analysis import analyze

        cards = [c for c in self.cards(s, t) if not c.get("incomparable")]
        result = scan(cards, s["thresholds"][t["company"]])
        extra, gaps = analyze(cards)
        result["calculations"].extend(extra)
        result["gaps"].extend(gaps)
        return result

    async def peers(self, s, t):
        sets = [
            {
                c["metric"]: c
                for c in self.cards(s, dict(t, company=company))
                if c["role"] == "current"
            }
            for company in s["companies"]
        ]
        comparisons = []
        for metric in (REV, PROFIT, CASH):
            if not all(metric in data for data in sets):
                continue
            for other in sets[1:]:
                a, b = sets[0][metric], other[metric]
                comparisons.append(
                    dict(
                        metric=metric,
                        formula="首家减同行",
                        unit="元",
                        value=str(Decimal(a["yuan"]) - Decimal(b["yuan"])),
                        inputs=[a["evidence_id"], b["evidence_id"]],
                    )
                )
        gaps = (
            []
            if len(comparisons) == 3 * (len(sets) - 1)
            else ["同行比较缺少同口径输入"]
        )
        for other in sets[1:]:
            if any(
                k not in data for data in (sets[0], other) for k in (REV, PROFIT)
            ) or any(Decimal(data[REV]["yuan"]) <= 0 for data in (sets[0], other)):
                gaps.append("同行净利率缺少可比输入")
                continue
            refs = [data[k] for data in (sets[0], other) for k in (PROFIT, REV)]
            a, b, c, d = [Decimal(x["yuan"]) for x in refs]
            comparisons.append(
                dict(
                    metric="同行净利率差",
                    formula="100 × (首家净利润/收入 - 同行净利润/收入)",
                    unit="百分点",
                    value=str(round(100 * (a / b - c / d), 6)),
                    inputs=[x["evidence_id"] for x in refs],
                )
            )
        return dict(calculations=comparisons, gaps=gaps)

    async def passages(self, s, t):
        p = self.p
        note = t["tool"] == "note"
        q = (
            f"{t['company']}{t['year']}年"
            + (
                "财务报表附注"
                if note
                else ("" if t["topic"].endswith("原因") else "管理层讨论与分析")
            )
            + t["topic"]
        )
        if note and "营业收入" in q:
            return await asyncio.to_thread(income_note, p, t, self.cards(s, t))
        intent = parse_query_intent(q)
        pool = await p.smart_retrieval(q, 12)
        pool = [(k, v) for k, v in pool if not v.get("exact")]
        ranked = await asyncio.to_thread(p.rerank_candidates, q, pool, intent)
        selected = (
            await p.diversify_candidates(q, ranked, pool, intent) if ranked else []
        )
        evidence = (
            await p.hydrate_evidence(q, selected, intent)
            if selected
            else dict(semantic_evidence=[], missing_evidence=[])
        )
        cards = []
        for c in evidence["semantic_evidence"]:
            if c["report_year"] != t["year"] or c["company"] != t["company"]:
                raise InvalidEvidence("passage scope")
            if note and "附注" not in (c["section"] or ""):
                continue
            if c["scope"] == "母公司" or "母公司" in (c["section"] or ""):
                continue
            # Stable snapshots must not depend on query-specific scores.
            cards.append(
                dict(
                    c,
                    study_year=t["year"],
                    retrieval_score=None,
                    point_id=c["evidence_id"],
                )
            )
        if "追溯调整" in t["topic"] and hasattr(p, "restatement_source"):
            row = await asyncio.to_thread(
                p.restatement_source, t["company"], t["year"], [str(t["year"] - 1)]
            )
            if row:
                from app.retrieval.evidence import build_evidence_cards

                source = build_evidence_cards([], [row])[0].to_dict()
                cards = [dict(source, study_year=t["year"], point_id=str(row.id))] + [
                    card for card in cards if card["evidence_id"] != str(row.id)
                ]
        return dict(
            cards=cards[:3],
            gaps=[
                x
                for x in evidence["missing_evidence"]
                if "披露" in x or "原文" in x or "章节" in x
            ],
        )

    async def read(self, s, t):
        c = self.db.read(s["session_id"], s["run_id"], t["key"])
        if c["company"] != t["company"] or c["study_year"] != t["year"]:
            raise InvalidEvidence("wrong evidence")
        return dict(cards=[c])

    async def status(self, s, t):
        return dict(
            count=len(s["index"]), missing=len(s["gaps"]), conflicts=len(s["conflicts"])
        )
