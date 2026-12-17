import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.api import workflow
from app.runtime import ExecutionRuntime, Task
from app.rag import pipeline
from app.config.settings import Settings


def test_rest_default_and_override():
    opts = Settings(QDRANT_GRPC_PORT=16334, QDRANT_PREFER_GRPC=True).qdrant_options()
    assert opts["grpc_port"] == 16334 and opts["prefer_grpc"]
    assert Settings(QDRANT_PREFER_GRPC=False).qdrant_options()["prefer_grpc"] is False


def test_real_scheduler_guard():
    async def run():
        rt = ExecutionRuntime.create()
        try:
            task = Task(skill="workflow_executor", payload={
                "__executor__": "guard", "allowed_tables": ["financials"],
                "sql": "SELECT stock_code FROM financials LIMIT 1"})
            result = await (await rt.submit(task)).wait()
            assert result.is_success and result.result["is_safe"]
        finally:
            await rt.shutdown()
    asyncio.run(run())


def test_failure_not_answer(monkeypatch):
    monkeypatch.setattr(pipeline, "smart_retrieval", AsyncMock(side_effect=ValueError("private")))

    async def run():
        return [json.loads(x[6:]) async for x in workflow._execute_and_stream("rag", "q")]

    events = asyncio.run(run())
    assert [e["type"] for e in events][-2:] == ["task_failed", "workflow_failed"]
    assert "private" not in str(events)


def test_live_stream_and_full_result(monkeypatch):
    async def run():
        release = asyncio.Event()

        async def branch(emit, query):
            await workflow._run_step(emit, "waiting", "Wait", "test", release.wait)
            return "a" * 4500

        monkeypatch.setattr(workflow, "_run_rag_workflow", branch)
        stream = workflow._execute_and_stream("rag", "q")
        for _ in range(3):
            event = json.loads((await asyncio.wait_for(anext(stream), 1))[6:])
        assert event["task_id"] == "waiting"
        release.set()
        tail = [json.loads(x[6:]) async for x in stream]
        assert len(tail[-1]["answer"]) == 4500
    asyncio.run(run())


def test_timeout(monkeypatch):
    async def run():
        monkeypatch.setattr(workflow, "settings", SimpleNamespace(WORKFLOW_TIMEOUT=0.03))
        monkeypatch.setattr(pipeline, "smart_retrieval", lambda *_: asyncio.sleep(10))
        return [json.loads(x[6:]) async for x in workflow._execute_and_stream("rag", "q")]
    events = asyncio.run(run())
    assert events[-1]["type"] == "workflow_failed"
    assert events[-2]["type"] == "task_failed"


def test_disconnect(monkeypatch):
    async def run():
        stopped = asyncio.Event()

        async def wait(*args):
            try:
                await asyncio.sleep(10)
            finally:
                stopped.set()

        monkeypatch.setattr(pipeline, "smart_retrieval", wait)
        stream = workflow._execute_and_stream("rag", "q")
        for _ in range(3):
            await anext(stream)
        await stream.aclose()
        assert stopped.is_set()
    asyncio.run(run())
