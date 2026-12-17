"""Compatibility entrypoint for python -m app.scripts.evaluate_retrieval."""
import asyncio
from scripts.evaluate_retrieval import (
    compute_hit_at_k, compute_recall_at_k, compute_mrr, evaluate,
)

if __name__ == "__main__":
    asyncio.run(evaluate())
