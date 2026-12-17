"""Bounded dependency checks. Never generate embeddings or call the LLM."""

import asyncio
from importlib.util import find_spec

from app.config.settings import settings


def _database():
    from sqlalchemy import inspect
    from app.services.text2sql.config import get_engine
    from app.services.text2sql.sql_guard import build_guard_from_schema

    tables = set(inspect(get_engine()).get_table_names())
    return build_guard_from_schema().allowed_tables <= tables


async def _ping(url):
    from redis.asyncio import Redis
    from redis.asyncio.retry import Retry
    from redis.backoff import NoBackoff

    async with Redis.from_url(
        url, socket_connect_timeout=1, socket_timeout=1, retry=Retry(NoBackoff(), 0)
    ) as client:
        return await client.ping()


async def _redis():
    return await _ping(settings.MEMORY_REDIS_URL)


def valid_collection(info):
    params = info.config.params
    vectors = params.vectors
    return bool(
        info.status in {"green", "yellow"}
        and info.points_count
        and isinstance(vectors, dict)
        and "dense_vector" in vectors
        and vectors["dense_vector"].size == settings.DENSE_VECTOR_SIZE
        and vectors["dense_vector"].distance == "Cosine"
        and "bm25" in (params.sparse_vectors or {})
    )


async def _qdrant():
    from qdrant_client import AsyncQdrantClient

    client = AsyncQdrantClient(**settings.qdrant_options(timeout=2))
    try:
        return valid_collection(await client.get_collection(settings.COLLECTION_NAME))
    finally:
        await client.close()


async def _bounded(probe):
    try:
        return bool(await asyncio.wait_for(probe, timeout=2))
    except Exception:
        return False


async def check_dependencies():
    probes = {
        "redis": _redis(),
        "qdrant": _qdrant(),
        "financial_db": asyncio.to_thread(_database),
    }
    if settings.TEXT2SQL_REDIS_URL != settings.MEMORY_REDIS_URL:
        probes["text2sql_redis"] = _ping(settings.TEXT2SQL_REDIS_URL)
    values = await asyncio.gather(*(_bounded(p) for p in probes.values()))
    return {
        **dict(zip(probes, values)),
        "llm_key_configured": bool(settings.DEEPSEEK_API_KEY.strip()),
        "fastembed_installed": find_spec("fastembed") is not None,
        "sql_parser": find_spec("sqlglot") is not None,
    }
