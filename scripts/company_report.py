"""Run one shared annual research plan. Paid synthesis requires explicit --budget."""

import argparse
import asyncio
from decimal import Decimal
from pathlib import Path
from qdrant_client import QdrantClient
from app.agent.research import Research, Request
from app.agent.research_context import Journal
from app.rag import pipeline as p
from app.retrieval import hybrid
from app.retrieval.reranker import Reranker


async def main(a):
    a.out.mkdir(parents=True, exist_ok=True)
    journal = Journal(a.out / "research.sqlite")
    if a.run:
        state = journal.load("annual", a.run)
        if (
            state["companies"] != [a.company]
            or state["years"] != [a.year]
            or state["goal"] != a.goal
        ):
            raise ValueError("scope mismatch")
    else:
        if not a.url or not a.collection or Reranker().model is None:
            raise ValueError("Qdrant and BGE required")
        db = QdrantClient(url=a.url, timeout=45)
        p.client = hybrid.client = db
        p.COLLECTION_NAME = hybrid.COLLECTION_NAME = a.collection
        engine = Research(journal, p)
        state = engine.create(
            "annual",
            Request(
                full_report=True,
                goal=a.goal,
                companies=[a.company],
                years=[a.year],
                max_calls=24,
                seconds=850,
                tokens=90000,
                window=12000,
            ),
        )
        print(a.company, state["run_id"], flush=True)
        try:
            state = await engine.run("annual", state["run_id"])
        finally:
            db.close()
    print(
        state["status"],
        state["elapsed"],
        len(state["index"]),
        [(t["tool"], t.get("error")) for t in state["calls"] if t["status"] != "done"],
        flush=True,
    )
    if a.budget:
        from scripts.research_live import Client
        from app.agent.research_report import publish

        api = Client(a)
        api.run = state["run_id"]
        try:
            text = publish(journal, state, api, a.pdf, recheck=a.recheck)
            quality = state["annual_report"]["delivery"]
            print(quality, flush=True)
            suffix = ".review" if quality["status"] == "review" else ""
            (a.out / f"{a.company}-{a.year}{suffix}.md").write_text(text, encoding="utf8")
        finally:
            api.http.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--company", required=True)
    parser.add_argument("--year", required=True, type=int)
    parser.add_argument("--goal", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--url")
    parser.add_argument("--collection")
    parser.add_argument("--pdf", type=Path)
    parser.add_argument("--run")
    parser.add_argument(
        "--recheck",
        action="store_true",
        help="Validate cached chapter drafts and only repair failed sections",
    )
    parser.add_argument("--budget", type=Decimal)
    parser.add_argument(
        "--config", type=Path, default=Path.home() / ".cheminvest/deepseek.json"
    )
    parser.set_defaults(window=16000)
    asyncio.run(main(parser.parse_args()))
