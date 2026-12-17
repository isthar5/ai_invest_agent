import os
import redis.asyncio as aioredis
from pathlib import Path
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

# 数据库配置
from app.config.settings import settings


def readonly_url(url):
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite":
        return url
    if not parsed.database or parsed.database == ":memory:":
        raise ValueError("金融库必须是已有文件")
    path = Path(parsed.database).resolve()
    return f"sqlite:///{path.as_uri()}?mode=ro&uri=true"


DATABASE_URL = readonly_url(settings.TEXT2SQL_DB_URL)
# 异步 URL: PostgreSQL 替换为 asyncpg, SQLite 替换为 aiosqlite
if DATABASE_URL.startswith("postgresql://"):
    ASYNC_DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://")
elif DATABASE_URL.startswith("sqlite:///"):
    ASYNC_DATABASE_URL = DATABASE_URL.replace("sqlite:///", "sqlite+aiosqlite:///")
else:
    ASYNC_DATABASE_URL = DATABASE_URL

# Redis 配置
REDIS_URL = settings.TEXT2SQL_REDIS_URL
REDIS_MAX_CONNECTIONS = int(os.getenv("REDIS_MAX_CONNECTIONS", "50"))

# 缓存配置
SCHEMA_CACHE_TTL = int(os.getenv("SCHEMA_CACHE_TTL", "86400"))  # 24小时
SAMPLE_ROWS_LIMIT = int(os.getenv("SAMPLE_ROWS_LIMIT", "3"))

# 向量配置
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-zh-v1.5")
VECTOR_SIMILARITY_THRESHOLD = float(os.getenv("VECTOR_SIMILARITY_THRESHOLD", "0.3"))

# 全局连接池
_redis_pool: aioredis.Redis = None
_engine = None
_async_engine = None

async def get_redis() -> aioredis.Redis:
    """获取 Redis 连接池（单例）"""
    global _redis_pool
    if _redis_pool is None:
        _redis_pool = aioredis.from_url(
            REDIS_URL,
            max_connections=REDIS_MAX_CONNECTIONS,
            decode_responses=True,
            socket_timeout=5,
            socket_connect_timeout=5,
            health_check_interval=30
        )
    return _redis_pool

def get_engine():
    """获取同步数据库引擎（单例）"""
    global _engine
    if _engine is None:
        _engine = create_engine(
            DATABASE_URL,
            pool_size=10,
            max_overflow=20,
            pool_pre_ping=True,
            echo=False
        )
        if _engine.dialect.name == "sqlite":
            @event.listens_for(_engine, "connect")
            def query_only(conn, _):
                conn.execute("PRAGMA query_only=ON")
    return _engine

def get_async_engine():
    """获取异步数据库引擎（单例）"""
    global _async_engine
    if _async_engine is None:
        _async_engine = create_async_engine(
            ASYNC_DATABASE_URL,
            pool_size=10,
            max_overflow=20,
            pool_pre_ping=True,
            echo=False
        )
    return _async_engine