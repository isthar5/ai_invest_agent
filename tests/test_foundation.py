import asyncio
import json
import sqlite3
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from app import readiness
from app.api import workflow
from app.main import app
from app.services.text2sql import main as sql
from app.services.text2sql.config import readonly_url
from app.services.text2sql.hybrid_linker import HybridSchemaLinker
from app.workflow import get_registry
from scripts import import_csv_to_text2sql as importer


@pytest.mark.parametrize("ok,code", [(True, 200), (False, 503)])
def test_probes(monkeypatch, ok, code):
    checks = AsyncMock(return_value={"redis": ok})
    monkeypatch.setattr(readiness, "check_dependencies", checks)
    with TestClient(app) as client:
        live = client.get("/health")
        assert live.status_code == 200 and live.headers["x-request-id"]
        checks.assert_not_called()
        ready = client.get("/ready")
        assert ready.status_code == code
        assert ready.json()["checks"]["redis"] is ok


def test_outages(monkeypatch):
    monkeypatch.setattr(readiness, "_redis", AsyncMock(side_effect=TimeoutError))
    monkeypatch.setattr(readiness, "_qdrant", AsyncMock(side_effect=ConnectionError))
    monkeypatch.setattr(readiness, "_database", Mock(return_value=False))
    checks = asyncio.run(readiness.check_dependencies())
    assert not any(checks[k] for k in ("redis", "qdrant", "financial_db"))


def test_workflow_registry():
    assert set(get_registry().list_ids()) >= {"agent_skills", "text2sql", "report_generation"}


def test_sql_rejection_stops_workflow(monkeypatch):
    monkeypatch.setattr(HybridSchemaLinker, "warmup", AsyncMock())
    monkeypatch.setattr(HybridSchemaLinker, "link",
                        AsyncMock(return_value={"tables": [{"name": "financials"}]}))
    monkeypatch.setattr(HybridSchemaLinker, "build_schema_prompt", lambda *_: "fixture")
    generate = AsyncMock(return_value="SELECT stock_code FROM financials")
    monkeypatch.setattr(workflow, "_llm_generate_sql", generate)
    execute = Mock()
    monkeypatch.setattr(sql, "safe_execute", execute)

    async def collect():
        return [json.loads(e[6:]) async for e in workflow._execute_and_stream("text2sql", "fixture")]

    events = asyncio.run(collect())
    generate.assert_awaited_once()
    execute.assert_not_called()
    assert any(e.get("task_id") == "validate-sql" and e["type"] == "task_failed" for e in events)
    assert events[-1]["type"] == "workflow_failed"
    assert not any(e["type"] == "workflow_complete" for e in events)


QUERY = "SELECT stock_code FROM financials LIMIT 1"


@pytest.mark.parametrize("tables,parser", [([], True), (["financials"], False),
                                           (["stock_basic"], True)])
def test_reject_before_connect(monkeypatch, tables, parser):
    engine = Mock()
    monkeypatch.setattr(sql, "engine", engine)
    monkeypatch.setattr(sql, "_HAS_SQLGLOT", parser)
    with pytest.raises(HTTPException) as exc:
        sql.safe_execute(QUERY, tables)
    assert exc.value.status_code == 403
    engine.connect.assert_not_called()


@pytest.fixture
def target(tmp_path, monkeypatch):
    path = tmp_path / "stock file.db"
    monkeypatch.setattr(importer, "CSV_DIR", tmp_path)
    monkeypatch.setattr(importer, "DB_PATH", path)
    return path


def test_import_and_readonly_query(target, monkeypatch):
    (target.parent / "financials.csv").write_text("stock_code\n600309\n", encoding="utf8")
    importer.import_csv_to_sqlite()
    original = target.read_bytes()
    with pytest.raises(FileExistsError):
        importer.import_csv_to_sqlite()
    engine = create_engine(readonly_url("sqlite:///" + target.as_posix()))
    monkeypatch.setattr(sql, "engine", engine)
    try:
        assert sql.safe_execute(QUERY, ["financials"]) == [{"stock_code": "600309"}]
        with engine.connect() as conn, pytest.raises(OperationalError):
            conn.exec_driver_sql("CREATE TABLE test_only (id INTEGER)")
    finally:
        engine.dispose()
    assert target.read_bytes() == original


def test_failed_import_does_not_publish(target):
    (target.parent / "financials.csv").write_text("a,a\n1,2\n", encoding="utf8")
    with pytest.raises(sqlite3.OperationalError):
        importer.import_csv_to_sqlite()
    assert not target.exists()


def test_missing_db_not_created(target):
    engine = create_engine(readonly_url("sqlite:///" + target.as_posix()))
    with pytest.raises(OperationalError):
        engine.connect()
    engine.dispose()
    assert not target.exists()


def test_stream_failure_is_readable(monkeypatch):
    from app.rag import pipeline

    mock = AsyncMock(side_effect=RuntimeError("private fixture detail"))
    monkeypatch.setattr(pipeline.llm_client.chat.completions, "create", mock)

    async def consume():
        stream = await pipeline.generate_answer_stream("fixture", [], None)
        return [chunk async for chunk in stream]

    chunks = asyncio.run(consume())
    mock.assert_awaited_once()
    assert len(chunks) == 1 and "失败" in chunks[0]
    assert "private" not in chunks[0]


def test_readiness_checks_schema(monkeypatch, tmp_path):
    from app.services.text2sql import config

    path = tmp_path / "finance.db"
    with sqlite3.connect(path) as db:
        for name in importer.TABLE_MAP.values():
            db.execute(f'CREATE TABLE "{name}" (stock_code TEXT)')
    db.close()
    engine = create_engine(readonly_url("sqlite:///" + path.as_posix()))
    monkeypatch.setattr(config, "get_engine", lambda: engine)
    try:
        assert readiness._database()
    finally:
        engine.dispose()
