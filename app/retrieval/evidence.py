"""Typed evidence cards for passages, verified facts, notes, and calculations."""

from dataclasses import asdict, dataclass
import re


def adjustment_reason(text):
    """Only recognize an actual adjustment statement, not generic policy prose."""
    text = re.sub(r"[□☐]\s*不适用", "", text or "")
    for sentence in re.split(r"[。；]", text):
        if not re.search(r"追溯调整|追溯重述|重述了|调整了", sentence):
            continue
        if re.search(
            r"如发生|若发生|不适用|无需|未进行|不涉及|不追溯|未发生|未追溯", sentence
        ):
            continue
        for reason in ("同一控制下企业合并", "会计政策变更", "前期差错更正"):
            if reason in sentence and "非同一控制下" not in sentence:
                return reason
    return None


@dataclass(frozen=True)
class EvidenceCard:
    evidence_id: str
    evidence_type: str
    company: str | None = None
    ticker: str | None = None
    report_year: int | None = None
    period: str | None = None
    metric: str | None = None
    scope: str | None = None
    section: str | None = None
    content: str = ""
    value: str | None = None
    unit: str | None = None
    source: str | None = None
    page_num: int | None = None
    verification_status: str = "unverified"
    retrieval_score: float | None = None
    calculation: dict | None = None

    disclosure_version: str | None = None
    disclosed_at: str | None = None
    adjustment_reason: str | None = None
    disclosure_basis: str | None = None
    prefix_source_id: str | None = None
    evidence_class: str | None = None
    applies_to: str | None = None

    def to_dict(self) -> dict:
        return {
            **asdict(self),
            "page_status": "located" if self.page_num else "missing",
        }


def _score(info: dict) -> float | None:
    for key in ("rerank_score", "score"):
        value = info.get(key)
        if isinstance(value, (float, int)):
            return float(value)
    return None


def build_evidence_cards(selected: list, rows: list) -> list[EvidenceCard]:
    """Build auditable cards without promoting raw semantic text to verified facts."""
    selected_by_id = {str(key): info for key, info in selected}
    cards = []
    for row in rows:
        payload = getattr(row, "payload", {}) or {}
        point_id = str(getattr(row, "id", ""))
        info = selected_by_id.get(point_id, {})
        metadata = info.get("metadata", {})
        exact = bool(info.get("exact"))
        fact = metadata.get("fact") if exact else None
        fact = fact or payload.get("selected_fact")
        section = payload.get("section") or metadata.get("section")
        source = payload.get("source") or metadata.get("source")
        content = metadata.get("text") or payload.get("text", "")
        is_note = bool(section and ("附注" in section or "附注" in str(source)))
        if fact:
            if not metadata.get("calculation_only"):
                status = "exact" if exact else "unverified"
                cards.append(
                    EvidenceCard(
                        evidence_id=point_id,
                        evidence_type="note" if is_note else "fact",
                        company=metadata.get("company") or payload.get("company"),
                        ticker=payload.get("ticker"),
                        report_year=payload.get("year")
                        or metadata.get("report_year")
                        or metadata.get("year"),
                        disclosed_at=payload.get("publish_date") or None,
                        disclosure_basis=metadata.get("requested_version"),
                        disclosure_version=fact.get("variant")
                        or (
                            "原始披露"
                            if str(fact.get("period")).startswith(
                                str(payload.get("year"))
                            )
                            else "比较栏"
                        ),
                        period=(
                            fact.get("period")
                            or payload.get("period")
                            or metadata.get("period")
                        ),
                        metric=(
                            payload.get("metric")
                            or fact.get("metric")
                            or metadata.get("metric")
                        ),
                        scope=metadata.get("scope")
                        or (
                            "母公司"
                            if str(section).startswith("母公司")
                            else "合并"
                            if str(section).startswith("合并")
                            else None
                        ),
                        section=section,
                        content=content,
                        value=fact.get("value") or fact.get("yuan"),
                        unit=fact.get("unit"),
                        source=source,
                        page_num=payload.get("page_num") or metadata.get("page_num"),
                        verification_status=status,
                        retrieval_score=_score(info),
                    )
                )
        else:
            from app.retrieval.disclosure import classify

            evidence_class, applies_to = classify(section, content)
            cards.append(
                EvidenceCard(
                    evidence_id=point_id,
                    evidence_type="note" if is_note else "passage",
                    company=payload.get("company") or metadata.get("company"),
                    ticker=payload.get("ticker"),
                    report_year=payload.get("year") or metadata.get("year"),
                    period=payload.get("period") or metadata.get("period"),
                    metric=payload.get("metric") or metadata.get("metric"),
                    scope=metadata.get("scope")
                    or (
                        "母公司"
                        if str(section).startswith("母公司")
                        else "合并"
                        if str(section).startswith("合并")
                        else None
                    ),
                    evidence_class=evidence_class,
                    applies_to=applies_to,
                    section=section,
                    content=content,
                    source=source,
                    page_num=payload.get("page_num") or metadata.get("page_num"),
                    disclosed_at=payload.get("publish_date") or None,
                    adjustment_reason=adjustment_reason(content),
                    prefix_source_id=payload.get("prefix_source_id"),
                    verification_status="unverified",
                    retrieval_score=_score(info),
                )
            )
        for index, calculation in enumerate(payload.get("computed") or []):
            cards.append(
                EvidenceCard(
                    evidence_id=f"{point_id}:calculation:{index}",
                    evidence_type="calculation",
                    company=payload.get("company") or metadata.get("company"),
                    ticker=payload.get("ticker"),
                    report_year=payload.get("year") or metadata.get("year"),
                    period=calculation.get("period")
                    or next(
                        (
                            item.get("period")
                            for item in calculation.get("inputs", [])
                            if item.get("period")
                        ),
                        None,
                    ),
                    metric=(
                        calculation.get("metric")
                        or metadata.get("metric")
                        or payload.get("metric")
                    ),
                    scope=metadata.get("scope"),
                    section=section,
                    content=calculation.get("text") or calculation.get("missing", ""),
                    value=calculation.get("value"),
                    unit=calculation.get("unit"),
                    source=source,
                    page_num=payload.get("page_num") or metadata.get("page_num"),
                    verification_status=(
                        "exact"
                        if calculation.get("status") == "ok"
                        else calculation.get("status", "unverified")
                    ),
                    retrieval_score=_score(info),
                    calculation=calculation,
                    disclosed_at=payload.get("publish_date") or None,
                    disclosure_basis=metadata.get("requested_version"),
                    disclosure_version=next(
                        (
                            item["variant"]
                            for item in calculation.get("inputs", [])
                            if item.get("variant")
                        ),
                        None,
                    ),
                )
            )
    return cards


def conflicting_facts(cards: list[EvidenceCard]) -> list[dict]:
    """Report selected verified values that disagree on the same aligned key."""
    grouped = {}
    for card in cards:
        if card.verification_status != "exact" or card.evidence_type not in (
            "fact",
            "note",
        ):
            continue
        key = (
            card.company,
            card.ticker,
            card.report_year,
            card.period,
            card.metric,
            card.scope,
            card.unit,
        )
        grouped.setdefault(key, []).append(card)
    conflicts = []
    for key, facts in grouped.items():
        values = {fact.value for fact in facts if fact.value is not None}
        if len(values) > 1:
            conflicts.append(
                {
                    "company": key[0],
                    "ticker": key[1],
                    "report_year": key[2],
                    "period": key[3],
                    "metric": key[4],
                    "scope": key[5],
                    "unit": key[6],
                    "values": sorted(values),
                    "evidence_ids": [fact.evidence_id for fact in facts],
                }
            )
    return conflicts


def response_evidence(cards: list[EvidenceCard]) -> dict:
    """Stable response projections, keeping raw facts separate from calculations."""
    serialized = [card.to_dict() for card in cards]
    verified = [
        card
        for card in serialized
        if card["evidence_type"] in ("fact", "note")
        and card["verification_status"] == "exact"
    ]
    semantic = [
        card
        for card in serialized
        if card["evidence_type"] in ("passage", "note")
        and card["verification_status"] != "exact"
    ]
    return {
        "evidence_cards": serialized,
        "verified_facts": verified,
        "semantic_evidence": semantic,
        "calculations": [c for c in serialized if c["evidence_type"] == "calculation"],
        "conflicts": conflicting_facts(cards),
    }
