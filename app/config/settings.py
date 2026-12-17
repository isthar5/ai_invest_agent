from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except Exception:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except Exception:
        return default


def _env_path(name: str, default: Path, project_root: Path) -> Path:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    p = Path(raw)
    if not p.is_absolute():
        p = project_root / p
    return p


@dataclass(frozen=True)
class Settings:
    PROJECT_ROOT: Path = Path(__file__).resolve().parents[2]

    QDRANT_HOST: str = os.getenv("QDRANT_HOST", "127.0.0.1")
    QDRANT_PORT: int = _env_int("QDRANT_PORT", 6333)
    QDRANT_GRPC_PORT: int = _env_int("QDRANT_GRPC_PORT", 6334)
    QDRANT_PREFER_GRPC: bool = _env_bool("QDRANT_PREFER_GRPC", False)
    QDRANT_TIMEOUT: int = _env_int("QDRANT_TIMEOUT", 10)
    DENSE_VECTOR_SIZE: int = _env_int("DENSE_VECTOR_SIZE", 512)
    WORKFLOW_TIMEOUT: float = _env_float("WORKFLOW_TIMEOUT", 120.0)
    COLLECTION_NAME: str = os.getenv("COLLECTION_NAME", "finance_reports")

    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

    RERANKER_DEVICE: str = os.getenv("RERANKER_DEVICE", "cpu")
    ENABLE_FINANCIAL_FACTS: bool = _env_bool("ENABLE_FINANCIAL_FACTS", False)
    ENABLE_MMR: bool = _env_bool("ENABLE_MMR", True)
    MMR_LAMBDA: float = _env_float("MMR_LAMBDA", 0.7)

    # Memory 配置
    MEMORY_REDIS_URL: str = os.getenv("MEMORY_REDIS_URL", "redis://127.0.0.1:6379")
    TEXT2SQL_REDIS_URL: str = os.getenv("TEXT2SQL_REDIS_URL") or MEMORY_REDIS_URL
    TEXT2SQL_DB_URL: str = os.getenv(
        "TEXT2SQL_DB_URL", f"sqlite:///{(PROJECT_ROOT / 'data/chemical_stocks.db').as_posix()}"
    )
    MEMORY_SHORT_TERM_TTL: int = _env_int("MEMORY_SHORT_TERM_TTL", 3600)
    MEMORY_LONG_TERM_TTL: int = _env_int("MEMORY_LONG_TERM_TTL", 2592000)  # 30天
    MEMORY_SHORT_TERM_MAX_LEN: int = _env_int("MEMORY_SHORT_TERM_MAX_LEN", 20)

    # Memory v2 配置
    MEMORY_SUMMARY_TTL: int = _env_int("MEMORY_SUMMARY_TTL", 2592000)       # 摘要 TTL（30天）
    MEMORY_SHARED_TTL: int = _env_int("MEMORY_SHARED_TTL", 86400)           # 共享记忆 TTL（24小时）
    MEMORY_SUMMARY_TRIGGER_INTERVAL: int = _env_int("MEMORY_SUMMARY_TRIGGER_INTERVAL", 10)  # 摘要触发间隔（轮次）
    CONTEXT_MAX_TOKENS: int = _env_int("CONTEXT_MAX_TOKENS", 8000)           # 上下文窗口最大 token 数

    PDF_DIR: Path = field(init=False)
    MARKDOWN_DIR: Path = field(init=False)
    REPORT_PATH: Path = field(init=False)

    def qdrant_options(self, *, timeout: int | None = None) -> dict:
        return dict(host=self.QDRANT_HOST, port=self.QDRANT_PORT,
                    grpc_port=self.QDRANT_GRPC_PORT, prefer_grpc=self.QDRANT_PREFER_GRPC,
                    timeout=timeout or self.QDRANT_TIMEOUT, check_compatibility=False)

    def __post_init__(self) -> None:
        if not (1 <= self.QDRANT_PORT <= 65535 and 1 <= self.QDRANT_GRPC_PORT <= 65535):
            raise ValueError("Invalid Qdrant port")
        if not (self.QDRANT_TIMEOUT > 0 and self.DENSE_VECTOR_SIZE > 0 and
                0 < self.WORKFLOW_TIMEOUT < float("inf")):
            raise ValueError("Invalid timeout or vector size")
        object.__setattr__(
            self,
            "PDF_DIR",
            _env_path("PDF_DIR", self.PROJECT_ROOT / "data" / "pdfs", self.PROJECT_ROOT),
        )
        object.__setattr__(
            self,
            "MARKDOWN_DIR",
            _env_path("MARKDOWN_DIR", self.PROJECT_ROOT / "data" / "markdowns", self.PROJECT_ROOT),
        )
        object.__setattr__(
            self,
            "REPORT_PATH",
            _env_path("REPORT_PATH", self.PROJECT_ROOT / "reports", self.PROJECT_ROOT),
        )


settings = Settings()
