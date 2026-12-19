"""Optional extractive chapter/question index and marginal coverage ranking."""

import os
import re
from collections import Counter


def enabled(name):
    return os.getenv("CHEM_" + name, "1").lower() in ("1", "true", "yes")


def terms(text):
    text = re.sub(r"变动|情况|原因|说明|分析|及|和|与", " ", text)
    return {
        word[i : i + 2]
        for word in re.findall(r"[\u4e00-\u9fff]+", text)
        for i in range(len(word) - 1)
    }


def chapter_hits(rows, topic, limit=2):
    """Build a transient heading/row-label index scoped to a single report."""
    query = terms(topic)
    ranked = []
    for r in rows:
        d = r.payload
        title = d.get("section") or ""
        text = d.get("text") or ""
        if "母公司" in title or "母公司" in text[:60]:
            continue
        labels = " ".join(x.split("|")[0][:30] for x in text.splitlines() if "|" in x)
        summary = title.split(">")[-1] + labels + text[:100]
        questions = []
        if re.search("增加|减少|变动|增长|下降", text):
            questions.append("变动原因 经营驱动")
        if re.search("价格|产量|销量|毛利率", summary):
            questions.append("产品经营 量价 毛利")
        if re.search("借款|债务|负债", summary):
            questions.append("偿债 融资 期限结构")
        hits = query & terms(summary)
        if not hits:
            continue
        score = 3 * len(hits) + len(query & terms(" ".join(questions)))
        if "原因" in topic and re.search("由于|主要系|导致|原因说明", text):
            score += 5
        ranked.append((-score, str(r.id), r))
    return [r for _, _, r in sorted(ranked)[:limit]]


def select(items, needs, limit):
    """Rerank passages only. Never discard contradictory evidence as a duplicate."""
    candidates = list(enumerate(items))
    chosen = []
    covered = Counter()
    used = set()
    while candidates and len(chosen) < limit:

        def gain(item):
            rank, (key, m) = item
            scope = (m.get("company"), m.get("study_year"))
            facets = {(scope, n) for n in m.get("matches", []) if n in needs}
            facets.add((scope, m.get("section") or key))
            value = sum(1 / (1 + covered[f]) for f in facets)
            score = (
                2 / (rank + 1)
                + 2 * value
                + 4 * (m.get("card_type") == "verified_table")
                + 2 * bool(m.get("adjustment_reason"))
                + 3 * bool(m.get("conflict"))
                - 2 * (key in used)
                - 10 * bool(m.get("incomparable"))
            )
            return score, facets

        best = max(candidates, key=lambda x: gain(x)[0])
        covered.update(gain(best)[1])
        candidates.remove(best)
        chosen.append(best[1])
        used.add(best[1][0])
    return chosen


def compatibility(card, request):
    """Eligibility for arithmetic, not a reason to hide a conflicting disclosure."""
    if card.get("incomparable") or card.get("conflict"):
        return "conflict"
    missing = False
    for field, allowed in (
        ("company", request["companies"]),
        ("report_year", request["reports"]),
        ("scope", [request.get("scope", "合并")]),
    ):
        value = card.get(field)
        if not value:
            missing = True
        elif value not in allowed:
            return "conflict"
    if card.get("evidence_type") == "fact":
        period = card.get("period")
        if period and period not in request["periods"]:
            return "conflict"
        unit = card.get("unit")
        if unit and unit != request.get("unit", "元"):
            return "conflict"
        version = card.get("disclosure_version")
        basis = request.get("basis", "comparable")
        if basis == "original" and version and version != "原始披露":
            return "conflict"
        if basis == "comparable" and version == "调整前":
            return "conflict"
        if (
            version
            and version.startswith("比较栏（")
            and not card.get("comparison_sources")
        ):
            missing = True
        if period and card.get("report_year"):
            if not re.fullmatch(r"\d{4}年末?", period):
                return "unknown"
            lag = card["report_year"] - int(period[:4])
            if (
                lag < 0
                or (lag and version == "原始披露")
                or (not lag and version == "比较栏")
            ):
                return "conflict"
        if not (
            period and unit and version and card.get("verification_status") == "exact"
        ):
            missing = True
    elif card.get("card_type") != "verified_table":
        missing = True
    return "unknown" if missing else "eligible"


def order_pool(pool, strategy, request, vectors=None):
    """Input always in BGE order. MMR uses cached unit-length embeddings."""
    if strategy == "A":
        return pool[:]
    if strategy == "B":
        import numpy as np

        sims = vectors @ vectors.T
        scores = np.asarray([x["score"] for _, x in pool])
        scores = (scores - scores.min()) / max(float(np.ptp(scores)), 1e-9)
        remaining = list(range(len(pool)))
        chosen = []
        penalty = np.zeros(len(pool))
        while remaining:
            best = max(remaining, key=lambda i: 0.7 * scores[i] - 0.3 * penalty[i])
            remaining.remove(best)
            chosen.append(pool[best])
            penalty = np.maximum(penalty, sims[best])
        return chosen
    if strategy not in ("C", "D"):
        raise ValueError("unknown selection strategy")
    if strategy == "D":
        eligible = []
        for key, c in pool:
            state = compatibility(c, request)
            if state != "conflict":
                eligible.append((key, dict(c, compatibility=state)))
        pool = eligible
    return select(pool, request["needs"], len(pool))


def pack(ordered, budget):
    """Each evidence block is separately tokenized, no cell truncation."""
    kept = []
    for key, c in ordered:
        if c["tokens"] <= budget:
            kept.append((key, c))
            budget -= c["tokens"]
    return kept
