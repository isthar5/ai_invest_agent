"""Incrementally index one already-ingested report for the temporal endpoint."""

import argparse
from pathlib import Path

from qdrant_client import QdrantClient

from app.agent.entity_index import EntityIndex
from app.agent.research_tools import verified
from app.retrieval.financial import held_rows
from scripts.temporal_smoke import passages


def cards(db, collection, company, year):
    for row in passages(db, collection, company, year):
        p = row.payload
        yield dict(
            p,
            content=p["text"],
            evidence_id=str(row.id),
            report_year=year,
            evidence_type="passage",
        )
    rows = {y: held_rows(db, collection, company, y) for y in (year, year - 1)}
    for c in verified(rows, company, year, "comparable")["cards"]:
        if c.get("report_year") == year:
            yield c


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("url", "collection", "company", "session"):
        parser.add_argument("--" + arg, required=True)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--journal", type=Path, required=True)
    args = parser.parse_args()
    db = QdrantClient(url=args.url, check_compatibility=False)
    try:
        run = f"qdrant:{args.collection}:{args.company}:{args.year}"
        count = EntityIndex(args.journal).ingest(
            args.session,
            run,
            args.company,
            cards(db, args.collection, args.company, args.year),
        )
        print(run, count)
    finally:
        db.close()
