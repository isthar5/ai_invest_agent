"""Independent adaptations, no upstream runtime or copied code.
Generative Agents cognitive_modules/retrieve.py (Apache-2.0): weighted retrieval.
EventMemAgent memory/builder.py (Apache-2.0): linked transition context.
submodlib cpp/submod/{FacilityLocation,GraphCut,SetCover}.cpp and
cpp/optimizers/NaiveGreedyOptimizer.cpp (MIT): marginal gains.
"""

from decimal import Decimal
import re

from rapidfuzz.fuzz import WRatio

from .project_events import report_event
from .research_context import encode
from .temporal import semantic


def version(e):
    return tuple(
        (e.get(k) or {}).get("version") for k in ("previous_state", "current_state")
    )


def ratios(e):
    """Only T6 released movements with positive, comparable opening values."""
    a, b = e.get("previous_state"), e["current_state"]
    if (
        not a
        or not a.get("version")
        or a["version"] in ("未知",)
        or a["version"] != b["version"]
    ):
        return {}
    if e.get("balance_check") not in (None, "一致", "舍入范围内"):
        return {}
    result = {}
    for key in ("预算", "在建余额", "累计投资", "本期增加", "转固"):
        if key not in e["numeric_changes"] or key not in a or key not in b:
            continue
        delta, u = e["numeric_changes"][key]
        x, unit = a[key]
        y, other = b[key]
        if (
            unit == other == u == "元"
            and Decimal(x) > 0
            and Decimal(y) - Decimal(x) == Decimal(delta)
        ):
            result[key] = float(Decimal(delta) / Decimal(x))
    return result


def features(events, query, vectors=semantic):
    if not events:
        return []
    years = {int(y) for y in re.findall(r"(?:19|20)\d{2}", query)}
    texts = [
        f"{e['company']} {e['name']} "
        f"{e['period_start']}年至{e['period_end']}年 {e['event_type']}"
        for e in events
    ]
    matrix = vectors([query] + texts) if query.strip() else None
    result = []
    for i, e in enumerate(events):
        rel = (
            float(matrix[i + 1] @ matrix[0])
            if matrix is not None
            else WRatio(query, texts[i]) / 100
        )
        relative = ratios(e)
        finance = min(1, max(map(abs, relative.values()), default=0))
        progress = abs(float(e["numeric_changes"].get("进度", [0])[0])) / 100
        status = e["current_state"].get("状态")
        transition = status and status != (e.get("previous_state") or {}).get("状态")
        movement = min(
            1,
            max(
                progress,
                finance,
                1 if transition else 0.5 if "转固披露" in e["current_state"] else 0,
            ),
        )
        time = (
            1
            if not years or e["period_end"] in years
            else 0.5
            if e["period_start"] in years
            else 0
        )
        trust = (
            0
            if not e["evidence_ids"]
            else 0.25
            if e["confidence"] == "待核"
            else 1
            if e["numeric_changes"]
            else 0.65
        )
        result.append(
            dict(
                values=(max(0, min(1, rel)), finance, movement, time, trust),
                ratios=relative,
                backend="dense" if matrix is not None else "lexical",
            )
        )
    return result


def concepts(e):
    tags = {
        ("year", e["period_end"]),
        ("stage", e["entity_id"], e["period_end"], version(e)),
    }
    tags.update(("type", s) for s in e["event_type"].split("、"))
    if e.get("previous_state"):
        tags.add(("year", e["period_start"]))
        tags.add(
            (
                "transition",
                e["entity_id"],
                e["period_start"],
                e["period_end"],
                version(e),
            )
        )
    return tags


def similarity(a, b):
    if a["entity_id"] == b["entity_id"] and version(a) != version(b):
        return 0

    def overlap(x, y):
        return len(x & y) / max(1, len(x | y))

    return (
        0.35 * (a["entity_id"] == b["entity_id"])
        + 0.35 * overlap(set(a["evidence_ids"]), set(b["evidence_ids"]))
        + 0.3 * overlap(concepts(a), concepts(b))
    )


def select(
    events, signals, strategy, count, limit, k, weights=(0.55, 0.15, 0.12, 0.08, 0.10)
):
    """Rank whole transitions and charge the full serialized context."""
    parts = {"events": []}
    selected = []
    scores = [
        s["values"][0]
        if strategy == "relevance"
        else sum(v * w for v, w in zip(s["values"], weights)) / sum(weights)
        for s in signals
    ]
    remaining = set(range(len(events)))
    covered = set()
    nearest = [0.0] * len(events)
    tags = list(map(concepts, events))
    while remaining and len(selected) < k:

        def gain(i):
            if strategy == "mmr":
                return scores[i] - 0.32 * nearest[i]
            if strategy != "coverage":
                return scores[i]
            # Facility location gain over the fixed pool; graph-cut pair penalty.
            facility = sum(
                max(0, similarity(events[i], e) - nearest[j]) * scores[j]
                for j, e in enumerate(events)
            ) / len(events)
            penalty = sum(similarity(events[i], events[j]) for j in selected)
            return (
                scores[i]
                + 0.35 * facility
                + 0.18 * len(tags[i] - covered) / len(tags[i])
                - 0.16 * penalty
            )

        i = max(sorted(remaining), key=gain)
        remaining.remove(i)
        if gain(i) <= 0 and strategy == "coverage":
            break
        parts["events"].append(report_event(events[i]))
        if count(encode(parts)) > limit:
            parts["events"].pop()
            continue
        selected.append(i)
        covered.update(tags[i])
        remaining = {
            j
            for j in remaining
            if (events[j]["event_id"], version(events[j]))
            != (events[i]["event_id"], version(events[i]))
        }
        if strategy in ("coverage", "mmr"):
            nearest = [
                max(v, similarity(events[i], e)) for v, e in zip(nearest, events)
            ]
    return parts, [
        dict(
            event_id=events[i]["event_id"],
            version=version(events[i]),
            score=scores[i],
            **signals[i],
        )
        for i in selected
    ]
