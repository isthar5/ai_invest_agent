from uuid import uuid4
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api import studio_tasks as jobs


@pytest.fixture
def task(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARTERLY_STATE", str(tmp_path / "state.json"))
    monkeypatch.setenv("RESEARCH_DB", str(tmp_path / "studio.sqlite"))
    monkeypatch.setenv("STUDIO_LIVE_TOTAL_RMB", "0.1")
    monkeypatch.setattr(jobs.studio, "book", lambda co: {8102: {}})
    monkeypatch.setattr(jobs.worker, "submit", lambda *args: None)
    session = uuid4()
    body = jobs.Job(
        request_id=uuid4(),
        company="万华化学",
        period="2025Q3",
        mode="single",
        strategy="local",
        goal="营业收入同比变化如何？",
    )
    return session, body, jobs.create(body, None, session)["id"]


def test_session_replay_and_recovery(task, monkeypatch):
    session, body, uid = task
    assert jobs.create(body, None, session)["id"] == uid
    assert len(jobs.listing(body.company, session)) == 1
    with pytest.raises(HTTPException):
        jobs.get(uid, uuid4())
    assert jobs.control(uid, "cancel", None, session)["status"] == "cancelled"
    assert jobs.control(uid, "resume", None, session)["status"] == "queued"
    monkeypatch.setattr(jobs, "boot", "after-restart")
    assert jobs.get(uid, session)["status"] == "interrupted"
    assert jobs.control(uid, "resume", None, session)["status"] == "queued"


def test_running_cancellation_is_cooperative(task):
    session, body, uid = task
    with jobs.transaction() as db:
        j = jobs.read(db, uid, str(session))
    jobs.step(j, "核验", status="running")
    pending = jobs.control(uid, "cancel", None, session)
    assert pending["status"] == "running" and pending["cancel"]
    with pytest.raises(jobs.Halt):
        jobs.step(j, "模型调用")
    j.update(status="cancelled")
    with jobs.transaction() as db:
        jobs.write(db, j)
    assert jobs.get(uid, session)["sequence"] > pending["sequence"]


def test_paid_checkpoint_and_aggregate_limit(task):
    session, body, uid = task
    with jobs.transaction() as db:
        j = jobs.read(db, uid, str(session))
    jobs.step(j, "研究", status="running", max_models=2, budget_micro=90000)
    meter = jobs.Meter.__new__(jobs.Meter)
    meter.j = j
    calls = []

    def ask(*args):
        calls.append(1)
        return {"support": "产品销量"}

    meter.client = SimpleNamespace(
        ask=ask, last={"input_tokens": 31, "output_tokens": 5}, logs=[{"micro": 102}]
    )
    for _ in range(2):
        assert meter.ask("test", {}, True, len)["support"] == "产品销量"
    assert len(calls) == 1
    assert jobs.get(uid, session)["micro"] == 102
    assert "_cache" not in jobs.get(uid, session)
    with pytest.raises(jobs.Halt):
        meter.ask("changed", {}, True, len)
    with pytest.raises(jobs.Halt):
        jobs.reserve(j, 90000)
    j["budget_micro"] = 200000
    with pytest.raises(jobs.Halt):
        jobs.reserve(j, 100000)
    jobs.reserve(j, 20000)
    jobs.step(j, "unknown", status="interrupted")
    with pytest.raises(HTTPException):
        jobs.control(uid, "resume", None, session)


def test_resuming_interrupted_tool_preserves_slot(task, monkeypatch):
    from app.api import workflow
    from app.agent.research import Research
    from app.agent.research_context import Journal

    session, _, uid = task

    def engine():
        agent = Research(Journal(jobs.path()), SimpleNamespace(COLLECTION_NAME="test"))

        async def stop_during_read(state, tool):
            if not state.get("previous_attempts") and not state.get("calls"):
                jobs.control(uid, "cancel", None, session)
            return dict(cards=[], gaps=[])

        agent.tools.registry["quarter"] = stop_during_read
        return agent

    monkeypatch.setattr(workflow, "research_engine", engine)
    jobs.execute(uid, str(session))
    cancelled = jobs.get(uid, session)
    assert cancelled["status"] == "cancelled"
    checkpoint = Journal(jobs.path()).load(str(session), cancelled["run"])
    assert checkpoint["status"] == "paused" and not checkpoint["calls"]
    # Simulate an earlier checkpoint that counted an unsuccessful tool as a call.
    checkpoint["tasks"][0].update(status="failed", error="Halt")
    checkpoint["calls"].append(dict(checkpoint["tasks"][0]))
    Journal(jobs.path()).save(checkpoint, "interrupted")
    jobs.control(uid, "resume", None, session)
    jobs.execute(uid, str(session))
    assert jobs.get(uid, session)["status"] == "completed"
