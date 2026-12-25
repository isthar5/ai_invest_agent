"""Read-only tools; no arbitrary model-supplied filters, SQL or service addresses."""

import asyncio
import re
from decimal import Decimal
from qdrant_client import models

from app.agent.research_scan import METRICS, STOCKS, REV, PROFIT, CASH, scan
from app.retrieval import financial as f
from app.retrieval.compute import SCALE, change
from app.retrieval.periods import Period
from app.retrieval.intent import parse_query_intent


class InvalidEvidence(ValueError):
    pass


def comparison_bridge(rows, company, year):
    """Require two independent adjusted cells and their original disclosures."""
    from .research_scan import OWNER

    period = f"{year - 1}年"
    ids = []
    for metric in (REV, OWNER):

        def cells(y, section, variant):
            for r in rows.get(y, []):
                d = r.payload
                if (
                    d.get("section") != section
                    or d.get("company") != company
                    or d.get("year") != y
                    or not d.get("source")
                ):
                    continue
                label = re.sub(r"^\d+[.、]", "", d["metric"]).split("(")[0]
                if label != metric and not (
                    metric == OWNER and label == "归属于母公司股东的净利润"
                ):
                    continue
                for cell in d["facts"]:
                    if cell["period"] == period and cell.get("variant") == variant:
                        yield r, cell

        try:
            ((a, after),) = cells(year, "主要会计数据", "调整后")
            ((b, before),) = cells(year, "主要会计数据", "调整前")
            ((c, col),) = cells(year, "合并利润表", None)
            ((d, old),) = cells(year - 1, "主要会计数据", None)
        except ValueError:
            return None
        if (
            a.id != b.id
            or a.payload["source"] != c.payload["source"]
            or not f._same_fact_value(before, old)
            or not f._same_fact_value(after, col)
            or f._same_fact_value(before, after)
        ):
            return None
        ids.extend([str(r.id) for r in (a, c, d)])
    return ids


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
    bridge = (
        comparison_bridge(rows, company, year)
        if not single and basis == "comparable"
        else None
    )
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
            linked = False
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
                    if (
                        not reconciled
                        and bridge
                        and data["section"] == "合并利润表"
                        and not fact.get("variant")
                        and old[0].payload["section"] == "合并利润表"
                        and any(
                            str(r.id) == bridge[1]
                            and r.payload["source"] == data["source"]
                            for r in rows[year]
                        )
                    ):
                        linked = True
                        reconciled = True
                        resolutions.append(
                            dict(
                                metric=metric,
                                period=fact["period"],
                                sources=[str(row.id), str(old[0].id), *bridge],
                                before=old[1],
                                original=old[1],
                                reports=[data["source"], old[0].payload["source"]],
                                after=fact,
                                method="双指标核对合并利润表比较栏",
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
                fact_card(
                    row,
                    fact,
                    role,
                    metric,
                    company,
                    year,
                    amount,
                    comparison_sources=bridge if linked else None,
                    version="比较栏（收入及归母净利润核对调整后口径）"
                    if linked
                    else None,
                    incomparable=blocked,
                )
            )
    return dict(cards=cards, gaps=gaps, conflicts=conflicts, resolutions=resolutions)


def fact_card(
    row,
    fact,
    role,
    metric,
    company,
    year,
    amount,
    *,
    comparison_sources=None,
    version=None,
    incomparable=False,
):
    """One verified consolidated cell; comparison metadata rides on the same card."""
    data = row.payload
    own = data["year"] == (year if role == "current" else year - 1)
    return dict(
        evidence_id=f"{row.id}:{year}:{role}:{fact['column']}",
        point_id=str(row.id),
        raw_fact=fact,
        **({"incomparable": True} if incomparable else {}),
        evidence_type="fact",
        role=role,
        metric=metric,
        company=company,
        report_year=data["year"],
        study_year=year,
        scope="合并",
        period=fact["period"],
        **(
            {"comparison_sources": list(comparison_sources)}
            if comparison_sources
            else {}
        ),
        disclosure_version=version
        or fact.get("variant")
        or ("原始披露" if own else "比较栏"),
        disclosed_at=data.get("publish_date"),
        source=data["source"],
        section=data["section"],
        page_num=data.get("page_num"),
        value=fact["value"],
        unit=fact["unit"],
        yuan=str(amount),
        verification_status="exact",
    )


STATEMENTS = ("合并资产负债表", "合并利润表", "合并现金流量表")
BALANCE = ("资产总计", "负债合计", "所有者权益合计")
REPORT_LEVEL = "报表级追溯调整说明"


def link_statements(rows, company, year, result, note, reason):
    """Accept a restated comparative only when its own statement proves the restatement.

    A report that restates comparatives for a disclosed reason restates the affected
    statements as a whole, so a line is accepted when another line of the same statement
    already reconciles (adjusted cell equals the earlier report's original) or when the
    restated balance sheet balances. Keep the audited comparative figure.
    Verify why it differs from the earlier report. Keep other conflicts.
    """
    if not reason or not result["resolutions"]:
        return []
    section_of = {str(r.id): r.payload.get("section") or "" for r in rows[year]}
    proven = set()
    for v in result["resolutions"]:
        for key in [*v["sources"], *v.get("comparison_sources", [])]:
            if section_of.get(key) in STATEMENTS:
                proven.add(section_of[key])
    totals = [{}, {}]
    for c in result["cards"]:
        if c.get("role") == "prior" and c.get("metric") in BALANCE and c.get("yuan"):
            totals[0][c["metric"]] = Decimal(c["yuan"])
    for v in result["conflicts"]:
        if v["metric"] in BALANCE:
            for side, fact in enumerate(v["values"]):
                if fact.get("unit") in SCALE:
                    totals[side][v["metric"]] = (
                        Decimal(fact["value"]) * SCALE[fact["unit"]]
                    )
    if all(
        all(m in t for m in BALANCE) and t[BALANCE[0]] == t[BALANCE[1]] + t[BALANCE[2]]
        for t in totals
    ):
        proven.add("合并资产负债表")
    kept, linked = [], []
    for v in result["conflicts"]:
        key = v["sources"][0]
        statement = section_of.get(key)
        old = next(
            (r for r in rows.get(year - 1, []) if str(r.id) == v["sources"][1]), None
        )
        fact, before = v["values"]
        if (
            statement not in proven
            or old is None
            or v["period"] not in (f"{year - 1}年", f"{year - 1}年末")
            or fact.get("unit") not in SCALE
            or before.get("unit") not in SCALE
        ):
            kept.append(v)
            continue
        row = next(r for r in rows[year] if str(r.id) == key)
        card = fact_card(
            row,
            fact,
            "prior",
            v["metric"],
            company,
            year,
            Decimal(fact["value"]) * SCALE[fact["unit"]],
            comparison_sources=[key, str(old.id), str(note.id)],
            version=f"比较栏（追溯调整：{reason}）",
        )
        card["restated"] = dict(
            value=before["value"],
            unit=before["unit"],
            yuan=str(Decimal(before["value"]) * SCALE[before["unit"]]),
            source=old.payload.get("source"),
            page_num=old.payload.get("page_num"),
        )
        result["cards"].append(card)
        result["resolutions"].append(
            dict(
                metric=v["metric"],
                period=v["period"],
                sources=[key, str(old.id), str(note.id)],
                reports=v["reports"],
                before=before,
                original=before,
                after=fact,
                reason=reason,
                method=REPORT_LEVEL,
            )
        )
        linked.append(v)
    result["conflicts"] = kept
    return linked


def note_section(section):
    if not section or "母公司" in section:
        return False
    return "附注" in section or bool(
        re.search(
            r"财务报告\s*>\s*(?:[（(][一二三四五六七八九十\d]+[）)]|\d+[、.．])\s*"
            r"(?!合并|母公司|资产负债表$|利润表$|现金流量表$)[\u4e00-\u9fff]",
            section,
        )
    )


def report_text(p, t):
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
    rows = []
    while True:
        batch, offset = p.client.scroll(
            p.COLLECTION_NAME,
            scroll_filter=condition,
            limit=256,
            offset=offset,
            with_payload=True,
        )
        rows.extend(batch)
        if offset is None:
            return rows


def locate(p, t):
    """Find table headers and continuation rows within one report before MMR."""
    from app.retrieval.evidence import build_evidence_cards

    topic = t["topic"]
    terms = re.findall(r"[\u4e00-\u9fff]{2,}", topic)
    grams = {w[i : i + 2] for w in terms for i in range(len(w) - 1)}
    grams -= {"说明", "情况", "变动", "原因", "变化", "分析", "明细"}
    if not grams or not hasattr(getattr(p, "client", None), "scroll"):
        return []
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
    ranked = []
    chunks = {}
    while True:
        batch, offset = p.client.scroll(
            p.COLLECTION_NAME,
            scroll_filter=condition,
            limit=256,
            offset=offset,
            with_payload=True,
        )
        for r in batch:
            d = r.payload
            text = d.get("text") or ""
            section = d.get("section") or ""
            title = section.split(">")[-1].strip()
            if (
                "母公司" in section
                or "母公司" in text[:50]
                or (d.get("metadata") or {}).get("scope") == "母公司"
            ):
                continue
            if t["tool"] == "note" and not note_section(section):
                continue
            if isinstance(d.get("chunk_idx"), int):
                chunks[(d.get("source"), section, d["chunk_idx"])] = r
            headers = " ".join(line.split("|")[0] for line in text.splitlines())
            dimension = re.search("分产品|按产品|产品构成|分行业|分地区", topic)
            if dimension:
                label = (
                    dimension[0]
                    .replace("按产品", "分产品")
                    .replace("产品构成", "分产品")
                )
                if label not in text and label not in title:
                    continue
            score = 20 * int("合计" in text and "单位" in text) * bool(dimension) + sum(
                3 * (g in title) + 2 * (g in headers) + (g in text) for g in grams
            )
            if score >= max(4, len(grams) // 2) and "|" in text:
                ranked.append((-score, str(r.id), r))
        if offset is None:
            break
    cards = []
    for _, key, row in sorted(ranked)[:2]:
        c = build_evidence_cards([], [row])[0].to_dict()
        d = row.payload
        if "分产品" in d["text"] and isinstance(d.get("chunk_idx"), int):
            following = chunks.get((d.get("source"), d["section"], d["chunk_idx"] + 1))
            if following:
                text = following.payload["text"]
                overlap = next(
                    (
                        n
                        for n in range(min(len(text), len(d["text"])), 15, -1)
                        if d["text"].endswith(text[:n])
                    ),
                    0,
                )
                if overlap:
                    c = dict(
                        c,
                        content=d["text"] + text[overlap:],
                        evidence_id=key + ":continued:" + str(following.id),
                        continuation_page=following.payload.get("page_num"),
                    )
        if c["scope"] != "母公司":
            cards.append(
                dict(
                    c,
                    study_year=t["year"],
                    point_id=key,
                    evidence_type="passage",
                    retrieval_score=None,
                )
            )
    return cards


def passage_pool(pool, note):
    """Keep unknown sections for hydration, behind explicit note matches."""
    preferred, unknown = [], []
    for key, info in pool:
        meta = info.get("metadata") or {}
        section = meta.get("section") or ""
        if info.get("exact") or "母公司" in section or meta.get("scope") == "母公司":
            continue
        if not note or note_section(section):
            preferred.append((key, info))
        elif not section:
            unknown.append((key, info))
    return preferred + unknown[: max(0, 5 - len(preferred))]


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
        from .quarterly import quarter_tool
        self.registry = {
            'quarter':quarter_tool,
            "reports": self.reports,
            "detect_changes": self.detect_changes,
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

    async def detect_changes(self, s, t):
        from datetime import date
        from app.agent.financial_series import fact_observation
        from app.agent.temporal_detection import DetectionConfig, run_detection
        from fastapi.encoders import jsonable_encoder

        observations = []
        for card in self.cards(s, t):
            if card.get("metric") != t.get("metric"):
                continue
            raw = card.get("disclosed_at") or card.get("publish_date")
            item = fact_observation(
                card, date.fromisoformat(str(raw)[:10]) if raw else None
            )
            if item:
                observations.append(item)
        result = run_detection(
            observations, date.fromisoformat(t["as_of"]),
            DetectionConfig(**t.get("detection", {})), t.get("data_version"),
        )
        return {"cards": [], "detection": jsonable_encoder(result)}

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
        result = verified(rows, company, year, s["basis"], single=single)
        from .research_notes import collect, INVENTORY, ADJUST, EXTRA, DUE

        families = {
            "现金流": [INVENTORY, ADJUST, EXTRA],
            "偿债": [DUE],
            "资产质量": [INVENTORY],
            "盈利": [EXTRA],
        }
        kinds = list(
            dict.fromkeys(k for n in s.get("needs", []) for k in families.get(n, []))
        )
        if kinds and not single and s["basis"] == "comparable":
            text = await asyncio.to_thread(report_text, self.p, t)
            cards, audit = collect(text, company, year, result["cards"], kinds)
            result["cards"].extend(cards)
            result["audit"] = audit
        if (
            not single
            and s["basis"] == "comparable"
            and (result["resolutions"] or result["conflicts"])
            and hasattr(self.p, "restatement_source")
        ):
            from app.retrieval.evidence import build_evidence_cards

            note = await asyncio.to_thread(
                self.p.restatement_source, company, year, [str(year - 1)]
            )
            reason = build_evidence_cards([], [note])[0].to_dict() if note else {}
            if (
                reason.get("adjustment_reason")
                and reason.get("scope") != "母公司"
                and "母公司" not in (reason.get("section") or "")
                and reason.get("source") in {c["source"] for c in result["cards"]}
            ):
                linked = link_statements(
                    rows, company, year, result, note, reason["adjustment_reason"]
                )
                if len(s["companies"]) > 1 or linked:
                    result["cards"].append(
                        dict(reason, study_year=year, point_id=str(note.id))
                    )
        return result

    async def compare(self, s, t):
        from .research_review import pair as comparable

        cards = self.cards(s, t)
        results = []
        gaps = []
        for metric in METRICS:
            cells = [
                c
                for c in cards
                if c["metric"] == metric and c.get("role") in ("current", "prior")
            ]
            if not cells:
                continue
            if not comparable(cells, metric) or any(
                c.get("verification_status") != "exact" for c in cells
            ):
                gaps.append(metric + "缺少可比输入，无法计算")
                continue
            cells.sort(key=lambda c: c["role"])
            for row in change(*cells, ("amount", "rate"), "同比"):
                results.append(
                    dict(
                        metric=metric,
                        formula=row["formula"],
                        value=row["value"],
                        unit=row["unit"],
                        missing=row["missing"],
                        inputs=[x["evidence_id"] for x in cells],
                        periods=[x["period"] for x in cells],
                        versions=[x.get("disclosure_version") for x in cells],
                    )
                )
                if row["missing"]:
                    gaps.append(metric + row["missing"])
        return dict(calculations=results, gaps=gaps)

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
        if note and re.fullmatch(r"营业收入[及和与、]营业成本(?:情况)?", t["topic"]):
            return await asyncio.to_thread(income_note, p, t, self.cards(s, t))
        breakdown = bool(re.search("分产品|按产品|产品构成|产销量", t["topic"]))
        if breakdown:
            note = False
            q = q.replace("财务报表附注", "管理层讨论与分析")
        intent = parse_query_intent(q)
        pool = await p.smart_retrieval(q, 24 if note else 12)
        pool = passage_pool(pool, note)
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
            if note and not note_section(c["section"]):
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
        if (
            note
            or breakdown
            or re.search(
                "构成|分类|明细|分产品|产销量|补充资料|毛利率|到期|准备", t["topic"]
            )
        ):
            found = await asyncio.to_thread(
                locate, p, dict(t, tool="search") if breakdown else t
            )
            ids = {x["evidence_id"] for x in found}
            cards = found + [c for c in cards if c["evidence_id"] not in ids]
        from .research_selection import enabled, chapter_hits

        if (
            not note
            and enabled("CHAPTER_INDEX")
            and hasattr(getattr(p, "client", None), "scroll")
        ):
            from app.retrieval.evidence import build_evidence_cards

            rows = await asyncio.to_thread(report_text, p, t)
            for row in chapter_hits(rows, t["topic"]):
                if any(str(row.id) == c.get("point_id") for c in cards[:2]):
                    continue
                src = build_evidence_cards([], [row])[0].to_dict()
                if src["scope"] != "母公司":
                    cards.insert(
                        2,
                        dict(
                            src,
                            evidence_type="passage",
                            study_year=t["year"],
                            point_id=str(row.id),
                            retrieval_score=None,
                        ),
                    )
                    break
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
