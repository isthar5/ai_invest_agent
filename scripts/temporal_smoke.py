"""Offline paired annual evidence smoke test, no generation or collection writes."""

import argparse
from datetime import date
import json

from qdrant_client import QdrantClient, models
from app.agent.research_tools import verified
from app.agent.temporal import TemporalMemory, observation
from app.retrieval.financial import held_rows, lookup


def passages(db, collection, company, year):
    offset = None
    where = models.Filter(
        must=[
            models.FieldCondition(key=k, match=models.MatchValue(value=v))
            for k, v in (("company", company), ("year", year), ("type", "text"))
        ]
    )
    while True:
        batch, offset = db.scroll(
            collection, scroll_filter=where, offset=offset, limit=128
        )
        yield from batch
        if offset is None:
            break


def run(db, collection, company, year, dates, metric, project, products):
    years = [year - 1, year]
    raw = {year - 2: []}
    bank = {}
    obs = []
    baseline = []
    snippets = []
    for i, y in enumerate(years):
        raw[y] = held_rows(db, collection, company, y)
        baseline.append(
            {
                str(k)
                for k, c in lookup(db, collection, f"{company}{y}年{metric}")
                if c.get("exact")
            }
        )
        for c in verified(raw, company, y, "comparable")["cards"]:
            if c["metric"] != metric or (not i and c["role"] != "current"):
                continue
            o = observation(c, str(y), {c["source"]: dates[i]})
            if o:
                bank[str(y), o.evidence_id] = c
                obs.append(o)
        for row in passages(db, collection, company, y):
            p = row.payload
            text = p["text"]
            for kind, name in (("project", project), ("product", products[i])):
                if not name or name not in text:
                    continue
                c = dict(p, evidence_id=str(row.id), report_year=y, scope="年报提及")
                o = observation(c, str(y), {c["source"]: dates[i]}, kind, name)
                if o:
                    obs.append(o)
                    if kind == "project" and not any(s[0] == y for s in snippets):
                        pos = text.index(name)
                        snippets.append((y, str(row.id), text[pos : pos + 50]))
    mem = TemporalMemory(obs, max(map(date.fromisoformat, dates)))
    try:
        tracks = [t for t in mem.tracks.values() if t.entity.kind == "metric"]
        assert len(tracks) == 1
        uid = tracks[0].id
        refs = mem.get_entity_history(uid)
        assert all((r["run"], r["evidence_id"]) in bank for r in refs)
        assert set.union(*baseline) <= {c["point_id"] for c in bank.values()}
        versions = mem.trace_disclosure_versions(uid, year - 1)
        print(
            json.dumps(
                dict(
                    company=company,
                    A=len(baseline[-1]),
                    B=len(set.union(*baseline)),
                    C=len(refs),
                    versions=[r["version"] for r in versions],
                    pages=[r["page"] for r in refs],
                    change=mem.compare_entity_states(
                        uid, year - 1, year, lambda r, k: bank[r, k]
                    ),
                    projects=snippets,
                    tracks=[
                        (t.entity.name, sorted(set(t.history)))
                        for t in mem.tracks.values()
                    ],
                    candidates=[round(c.score, 3) for c in mem.candidates],
                ),
                ensure_ascii=False,
            )
        )
    finally:
        mem.db.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for flag in ("url", "collection", "company", "metric", "project"):
        p.add_argument("--" + flag, required=True)
    p.add_argument("--year", type=int, required=True)
    p.add_argument("--dates", nargs=2, required=True)
    p.add_argument("--products", nargs=2, required=True)
    args = vars(p.parse_args())
    db = QdrantClient(url=args.pop("url"), check_compatibility=False)
    try:
        run(db, **args)
    finally:
        db.close()
