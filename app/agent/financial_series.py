"""Point-in-time inputs for the opt-in financial change tools."""

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from itertools import groupby
from typing import Literal

from .project_states import SCALE

PER_YEAR = {"annual": 1, "half": 2, "quarter": 4}
UNITS = {**SCALE, "%": 1}


@dataclass(frozen=True)
class FinancialObservation:
    company: str
    object_id: str
    metric: str
    year: int
    disclosed: date | None
    raw: Decimal | None
    unit: str
    scope: str
    version: str
    evidence_ids: tuple[str, ...]
    trusted: bool = False
    frequency: Literal["annual", "half", "quarter"] = "annual"
    slot: int = 1
    cumulative: bool = False
    perimeter: str = ""
    basis: str = "flow"
    normalized: Decimal | None = field(init=False)
    # A restatement is an explicit source annotation, never inferred from recency.
    restatement: bool = False
    cumulative_inputs: tuple[tuple[Decimal, str, tuple[str, ...]], ...] = ()

    def __post_init__(self):
        if not 1 <= self.slot <= PER_YEAR[self.frequency] or not 1 <= self.year <= 9999:
            raise ValueError("invalid period")
        v = Decimal(str(self.raw)) if self.raw is not None else None
        if v is not None and (not v.is_finite() or abs(v) > Decimal("1e80")):
            raise ValueError("invalid amount")
        object.__setattr__(self, "raw", v)
        object.__setattr__(
            self,
            "normalized",
            v * UNITS[self.unit] if v is not None and self.unit in UNITS else None,
        )

    @property
    def index(self):
        return self.year * PER_YEAR[self.frequency] + self.slot - 1

    @property
    def identity(self):
        return (self.company, self.object_id, self.metric, self.frequency)

    @property
    def accounting(self):
        return (self.scope, self.perimeter, self.basis, self.unit == "%")

    @property
    def usable(self):
        return (
            self.trusted
            and self.disclosed
            and self.normalized is not None
            and self.scope not in ("", "未知", "未标明")
            and self.version not in ("", "未知")
            and self.evidence_ids
            and all(self.evidence_ids)
            and all(self.identity)
        )


@dataclass
class FinancialSeries:
    observations: list[FinancialObservation]
    as_of: date
    version: str | None = None

    def prepare(self):
        visible = [
            o
            for o in self.observations
            if o.disclosed
            and o.disclosed <= self.as_of
            and (not self.version or self.version == o.version)
        ]
        limits = []
        if any(not o.disclosed for o in self.observations):
            limits.append("unknown_disclosure")
        if len({o.identity for o in visible}) > 1:
            return [], ["mixed_series"]
        if len({o.accounting for o in visible}) > 1:
            return [], ["accounting_change"]
        chosen = []
        for idx, group in groupby(
            sorted(visible, key=lambda o: o.index), key=lambda o: o.index
        ):
            items = list(group)
            valid = [o for o in items if o.usable]
            if not valid:
                limits.append(f"missing_or_unverified:{items[0].year}/{items[0].slot}")
                continue
            corrections = [o for o in valid if o.restatement]
            if corrections:
                day = max(o.disclosed for o in corrections)
                valid = [o for o in valid if o.disclosed >= day]
            if len({(o.normalized, o.cumulative) for o in valid}) != 1:
                limits.append(f"conflict:{items[0].year}/{items[0].slot}")
                continue
            chosen.append(
                min(
                    valid,
                    key=lambda o: (
                        o.disclosed,
                        not o.restatement,
                        o.version,
                        o.evidence_ids,
                    ),
                )
            )
        # A comparative restatement only establishes comparability back to its
        # earliest restated period, not to older reports on an unknown basis.
        dates = [o.disclosed for o in chosen if o.version == "调整后"]
        if dates:
            start = min(
                o.index
                for o in chosen
                if o.version == "调整后" and o.disclosed == max(dates)
            )
            if any(o.index < start for o in chosen):
                limits.append("pre_adjustment_history")
        result = []
        for i, o in enumerate(chosen):
            prev = chosen[i - 1] if i else None
            if prev and o.index != prev.index + 1:
                limits.append(f"gap:{prev.year}/{prev.slot}-{o.year}/{o.slot}")
            if o.cumulative:
                if o.frequency != "quarter" or o.basis != "flow" or o.unit == "%":
                    limits.append("invalid_cumulative")
                    continue
                if o.slot > 1:
                    if (
                        not prev
                        or prev.index + 1 != o.index
                        or not prev.cumulative
                        or prev.version != o.version
                    ):
                        limits.append(f"missing_ytd_base:{o.year}/{o.slot}")
                        continue
                    o = replace(
                        o,
                        raw=o.normalized - prev.normalized,
                        cumulative_inputs=(
                            (prev.raw, prev.unit, prev.evidence_ids),
                            (o.raw, o.unit, o.evidence_ids),
                        ),
                        unit="元",
                        disclosed=max(o.disclosed, prev.disclosed),
                        evidence_ids=tuple(
                            dict.fromkeys(prev.evidence_ids + o.evidence_ids)
                        ),
                    )
                o = replace(o, cumulative=False)
            result.append(o)
        return result, limits


def fact_observation(card, day):
    import re

    period = re.fullmatch(
        r"(\d{4})年(末|第[1-4]季度|上半年|下半年)?", card.get("period", "")
    )
    if not period:
        return None
    suffix = period[2] or ""
    freq = "quarter" if "季度" in suffix else "half" if "半年" in suffix else "annual"
    slot = int(suffix[1]) if freq == "quarter" else 2 if suffix == "下半年" else 1
    version = card.get("disclosure_version") or "未知"
    if version == "调整前" and not card.get("comparable"):
        version = "未知"
    return FinancialObservation(
        card["company"],
        card["metric"],
        card["metric"],
        int(period[1]),
        day,
        card.get("value"),
        card.get("unit", ""),
        card.get("scope", ""),
        version,
        (card["evidence_id"],),
        card.get("verification_status") == "exact"
        and not card.get("conflict")
        and not card.get("incomparable"),
        freq,
        slot,
        bool(card.get("cumulative")),
        card.get("perimeter", ""),
        "balance" if suffix == "末" else "flow",
        restatement=version == "调整后",
    )


def project_observations(records, metric):
    from app.retrieval.table_evidence import continuity

    last = None
    for r in sorted(records, key=lambda x: x["year"]):
        parent = r.get("parent_ref") or {}

        def make(value, unit, verified):
            return FinancialObservation(
                r["company"],
                r["object_id"],
                metric,
                r["year"],
                date.fromisoformat(r["disclosed"]),
                value,
                unit,
                parent.get("scope", r["scope"]),
                parent.get("version", r["version"]),
                tuple(filter(None, [r["evidence_id"], parent.get("table")])),
                verified,
                perimeter=r["perimeter"],
                basis="balance" if metric == "在建余额" else "state",
            )

        for cell in r["cells"]:
            if cell["field"] == metric:
                trusted = cell["verified"]
                if metric == "在建余额" and trusted:
                    state = {
                        "year": r["year"],
                        "parents": [parent] if parent else [],
                        "在建余额": (cell["normalized"], "元"),
                    }
                    if last and last["year"] != r["year"]:
                        trusted = continuity(last, state) in (
                            None,
                            "一致",
                            "舍入范围内",
                        )
                    last = state
                yield make(
                    cell["raw"].replace(",", "").rstrip("%％"), cell["unit"], trusted
                )
        for label, value in r["attributes"]:
            if metric == label == "进度":
                yield make(value, "%", bool(parent and parent.get("scope") == "合并"))
