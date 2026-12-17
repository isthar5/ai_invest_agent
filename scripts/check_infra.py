"""Read-only infrastructure smoke test. No embeddings, inference, or payload output."""
import asyncio
import json

from qdrant_client import AsyncQdrantClient
from app.config.settings import settings
from app.readiness import check_dependencies, valid_collection


async def probe():
    checks = await check_dependencies()
    result = {"checks": checks, "collection": settings.COLLECTION_NAME,
              "transport": "grpc" if settings.QDRANT_PREFER_GRPC else "rest"}
    client = AsyncQdrantClient(**settings.qdrant_options(timeout=4))
    try:
        names = [c.name for c in (await client.get_collections()).collections]
        result["reachable"] = True
        if settings.COLLECTION_NAME not in names:
            result["error"] = "collection_missing"
            return result
        info = await client.get_collection(settings.COLLECTION_NAME)
        result.update(points=info.points_count, state=info.status)
        if not valid_collection(info):
            result["error"] = "empty_or_incompatible_collection"
            return result
        points, _ = await client.scroll(settings.COLLECTION_NAME, limit=1,
                                        with_payload=False, with_vectors=True)
        vectors = points[0].vector
        for name in ["dense_vector", "bm25"]:
            hits = await client.query_points(settings.COLLECTION_NAME, using=name,
                                             query=vectors[name], limit=1,
                                             with_payload=False, with_vectors=False)
            result[name] = bool(hits.points)
    except Exception as exc:
        result["error"] = type(exc).__name__
    finally:
        await client.close()
    return result


if __name__ == "__main__":
    report = asyncio.run(probe())
    print(json.dumps(report, indent=2))
    required = ("redis", "qdrant", "financial_db", "text2sql_redis")
    ok = all(report["checks"].get(key, True) for key in required)
    raise SystemExit(0 if ok and report.get("dense_vector") and report.get("bm25") else 1)
