"""
Workflow Run API — SSE streaming endpoint.

POST /api/workflow/run
  → classify intent → route to agent → execute → stream SSE
  → frontend Workflow Trace updates in real-time.

Three agent paths:
  quant:    Router → DataFetch → Skills (YAML) → Summary → Report
  text2sql: Router → SchemaLink → GenerateSQL → ValidateSQL → ExecuteSQL → Result
  rag:      Router → Retriever → Reranker → MMR → LLM → Answer
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing, suppress
from app.config.settings import settings
import json
import logging
import time
from typing import Any, AsyncGenerator

from fastapi import APIRouter, Header, HTTPException, Query
from app.agent.research import Research, Request as ResearchRequest
from app.agent.research_context import Journal, StaleRun
from fastapi.responses import StreamingResponse
from datetime import date
from typing import Literal
from pydantic import BaseModel, Field
from app.agent.temporal_detection import DetectionConfig, from_track, list_detectors

logger = logging.getLogger("api.workflow")

router = APIRouter()

from app.api.chat import _classify_workflow


class WorkflowRunRequest(BaseModel):
    query: str


# ═══════════════════════════════════════════════════════
#  SSE helpers
# ═══════════════════════════════════════════════════════


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _emit_task(
    yielder,
    *,
    typ: str,
    task_id: str,
    skill: str,
    stage: str = "",
    status: str = "",
    duration_ms: float = 0,
    started_at: float = 0,
    finished_at: float = 0,
    error: str = "",
) -> str:
    """Emit a single task event. Returns the SSE string for convenience."""
    evt: dict[str, Any] = {"type": typ, "task_id": task_id, "skill": skill}
    if stage:
        evt["stage"] = stage
    if status:
        evt["status"] = status
    if duration_ms:
        evt["duration_ms"] = duration_ms
    if started_at:
        evt["started_at"] = started_at
    if finished_at:
        evt["finished_at"] = finished_at
    if error:
        evt["error"] = "任务执行失败"
    return _sse(evt)


async def _run_step(yielder, task_id: str, skill: str, stage: str, coro, *args) -> Any:
    """Run an async step, emitting task_started / task_completed / task_failed."""
    t0 = time.time()
    yielder(
        _emit_task(
            yielder,
            typ="task_started",
            task_id=task_id,
            skill=skill,
            stage=stage,
            started_at=t0,
        )
    )

    try:
        result = await coro(*args)
        if result is None or isinstance(result, str) and not result.strip():
            raise ValueError("Empty step result")
        t1 = time.time()
        yielder(
            _emit_task(
                yielder,
                typ="task_completed",
                task_id=task_id,
                skill=skill,
                stage=stage,
                status="COMPLETED",
                duration_ms=round((t1 - t0) * 1000, 1),
                started_at=t0,
                finished_at=t1,
            )
        )
        return result
    except (Exception, asyncio.CancelledError) as exc:
        yielder(
            _emit_task(
                yielder,
                typ="task_failed",
                task_id=task_id,
                skill=skill,
                stage=stage,
                error=str(exc),
            )
        )
        raise


# ═══════════════════════════════════════════════════════
#  Agent executors
# ═══════════════════════════════════════════════════════


async def _run_quant_workflow(yielder, query: str) -> str:
    """Quant Agent: DataFetch → Skills → Summary → Report (Markdown)."""
    from app.workflow import get_registry, TaskBuilder
    from app.runtime import ExecutionRuntime

    from app.agent.runtime import (
        AgentState,
        planner_node,
        data_fetch_node,
        _build_summary_task,
    )
    from app.agent.synthesizer import synthesize_financial_report
    from app.agent.fusion import CrossSkillFusion

    plan = TaskBuilder().build(get_registry().get("agent_skills"), question=query)
    state = await _run_step(
        yielder, "planner", "Planner", "plan", planner_node, AgentState(query=query)
    )
    state.selected_skills = [
        t.task_id for t in plan.tasks if t.payload["__executor__"] == "skill"
    ]

    async def fetch():
        result = await data_fetch_node(state)
        if result.error:
            raise RuntimeError("Prefetch failed")
        return result

    state = await _run_step(yielder, "data-fetch", "Data Fetch", "prefetch", fetch)
    runtime = ExecutionRuntime.create(max_workers=4)
    outputs = {}

    async def execute(task):
        handle = await runtime.submit(task)
        completed = await handle.wait()
        if not completed.is_success:
            raise RuntimeError("Skill failed")
        return completed.result

    try:
        for task in plan.tasks:
            if task.task_id == "summary":
                summary = _build_summary_task(outputs, {})
                if summary is None:
                    raise RuntimeError("Missing summary inputs")
                task.payload = summary.payload
            else:
                task.payload["state"] = state.model_dump()
            outputs[task.task_id] = await _run_step(
                yielder, task.task_id, task.task_id, task.stage, execute, task
            )
    finally:
        await runtime.shutdown()

    def report():
        financial = outputs["financial_analysis"]
        industry = outputs["industry_comparison"]
        fusion = CrossSkillFusion.fuse(
            financial=financial.get("financial", {}),
            quant=financial.get("quant", {}),
            industry=industry,
        )
        return synthesize_financial_report(
            {
                **financial,
                "industry": industry,
                "fusion": fusion,
                "summary": outputs.get("summary"),
            },
            strict=True,
        )

    return await _run_step(
        yielder,
        "synthesizer",
        "Report Generation",
        "synthesize",
        asyncio.to_thread,
        report,
    )


async def _run_text2sql_workflow(yielder, query: str) -> str:
    """Text2SQL Agent: SchemaLink → GenerateSQL → ValidateSQL → ExecuteSQL → Result."""
    from app.workflow import get_registry, TaskBuilder

    definition = get_registry().get("text2sql")
    plan = TaskBuilder().build(definition, question=query)
    schema_task = plan.tasks[0]

    yielder(
        _emit_task(
            yielder,
            typ="task_started",
            task_id=schema_task.task_id,
            skill="Schema Link",
            stage="schema",
        )
    )

    t0 = time.time()
    try:
        from app.services.text2sql.hybrid_linker import HybridSchemaLinker

        linker = HybridSchemaLinker()
        await linker.warmup()
        linked = await linker.link(query)
        linked_tables = [t["name"] for t in linked.get("tables", [])]
        if not linked_tables:
            raise ValueError("未匹配到可用数据表")
        yielder(
            _emit_task(
                yielder,
                typ="task_completed",
                task_id=schema_task.task_id,
                skill="Schema Link",
                stage="schema",
                status="COMPLETED",
                duration_ms=round((time.time() - t0) * 1000, 1),
                started_at=t0,
                finished_at=time.time(),
            )
        )
    except Exception as exc:
        yielder(
            _emit_task(
                yielder,
                typ="task_failed",
                task_id=schema_task.task_id,
                skill="Schema Link",
                error=str(exc),
            )
        )
        raise

    from app.services.text2sql.main import _validate_sql, safe_execute

    schema_prompt = linker.build_schema_prompt(linked)
    sql = await _run_step(
        yielder,
        "generate-sql",
        "Generate SQL",
        "llm_gen",
        _llm_generate_sql,
        query,
        schema_prompt,
    )
    validated = await _run_step(
        yielder,
        "validate-sql",
        "Validate SQL",
        "guard",
        asyncio.to_thread,
        _validate_sql,
        sql,
        linked_tables,
    )
    rows = await _run_step(
        yielder,
        "execute-sql",
        "Execute SQL",
        "exec",
        asyncio.to_thread,
        safe_execute,
        validated,
        linked_tables,
    )
    return json.dumps(
        {"sql": validated, "rows": rows, "row_count": len(rows)},
        ensure_ascii=False,
        indent=2,
        default=str,
    )


async def _run_rag_workflow(yielder, query: str) -> str:
    """RAG Agent: Retriever → Reranker → MMR → LLM → Answer."""
    from app.rag.pipeline import (
        smart_retrieval,
        rerank_candidates,
        diversify_candidates,
        hydrate_evidence,
    )
    from app.retrieval.intent import parse_query_intent

    from app.rag.pipeline import generate_answer

    async def retrieve():
        docs = await smart_retrieval(query, 20)
        if not docs:
            raise ValueError("No evidence")
        return docs

    docs = await _run_step(
        yielder, "smart-retrieval", "Smart Retrieval", "retrieve", retrieve
    )
    query_intent = parse_query_intent(query)
    ranked = await _run_step(
        yielder,
        "reranker",
        "Reranker",
        "rerank",
        asyncio.to_thread,
        rerank_candidates,
        query,
        docs,
        query_intent,
    )
    final = await _run_step(
        yielder,
        "mmr",
        "MMR",
        "diversify",
        diversify_candidates,
        query,
        ranked,
        docs,
        query_intent,
    )
    prepared = await _run_step(
        yielder,
        "evidence-cards",
        "Evidence Cards",
        "hydrate",
        hydrate_evidence,
        query,
        final,
        query_intent,
    )
    notice = prepared["notice"]
    requirement = prepared["requirement"]

    async def answer():
        evidence = prepared["docs"]
        result = await generate_answer(
            query, evidence, None, strict=True, requirement=requirement
        )
        if not result or not result.strip():
            raise ValueError("Empty answer")
        if notice:
            # Same notice as the online RAG path: nothing or only part verified.
            result = notice + "\n\n" + result
        references = []
        for index, row in enumerate(evidence, 1):
            meta = row.payload or {}
            location = meta.get("source") or str(row.id)
            if meta.get("page_num"):
                location += f" · PDF 第 {meta['page_num']} 页"
            if meta.get("section"):
                location += f" · {meta['section']}"
            references.append(f"[{index}] {location}")
        return result + "\n\n检索来源\n" + "\n".join(references)

    return await _run_step(
        yielder, "answer-generation", "Answer Generation", "llm", answer
    )


async def _llm_generate_sql(question: str, schema_prompt: str) -> str:
    """Generate SQL via DeepSeek LLM."""
    from openai import AsyncOpenAI
    from app.config.settings import settings

    client = AsyncOpenAI(
        api_key=settings.DEEPSEEK_API_KEY,
        base_url=settings.DEEPSEEK_BASE_URL,
    )
    resp = await client.chat.completions.create(
        model="deepseek-chat",
        messages=[
            {
                "role": "system",
                "content": "你是一个只输出单条只读 SELECT 查询的助手，必须包含 LIMIT，最多 100 行。不要加解释或 markdown。",
            },
            {
                "role": "user",
                "content": f"Schema:\n{schema_prompt}\n\nQuestion: {question}\n\nSQL:",
            },
        ],
        temperature=0.1,
        max_tokens=1000,
    )
    sql = resp.choices[0].message.content.strip()
    if sql.startswith("```"):
        lines = sql.split("\n")
        sql = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
    return sql.strip().rstrip(";")


# ═══════════════════════════════════════════════════════
#  Main executor
# ═══════════════════════════════════════════════════════


async def _execute_and_stream(
    workflow_id: str, query: str
) -> AsyncGenerator[str, None]:
    t0 = time.time()

    # ── Router (all paths) ──
    yield _emit_task(
        None,
        typ="task_started",
        task_id="router",
        skill="Router",
        stage="route",
        started_at=t0,
    )
    yield _emit_task(
        None,
        typ="task_completed",
        task_id="router",
        skill="Router",
        stage="route",
        status="COMPLETED",
        duration_ms=round((time.time() - t0) * 1000, 1),
        started_at=t0,
        finished_at=time.time(),
    )

    events = asyncio.Queue()
    runners = {
        "quant": _run_quant_workflow,
        "rag": _run_rag_workflow,
        "text2sql": _run_text2sql_workflow,
    }

    async def produce():
        try:
            async with asyncio.timeout(settings.WORKFLOW_TIMEOUT):
                answer = await runners[workflow_id](events.put_nowait, query)
                if not answer:
                    raise ValueError("No result")
            terminal = {"type": "workflow_complete", "answer": answer}
        except (Exception, asyncio.CancelledError) as exc:
            logger.warning("Workflow %s failed (%s)", workflow_id, type(exc).__name__)
            terminal = {
                "type": "workflow_failed",
                "error": "工作流超时"
                if isinstance(exc, TimeoutError)
                else "工作流执行失败",
            }
        events.put_nowait(_sse({**terminal, "workflow_id": workflow_id}))
        events.put_nowait(None)

    producer = asyncio.create_task(produce())
    try:
        while (event := await events.get()) is not None:
            yield event
    finally:
        producer.cancel()
        with suppress(asyncio.CancelledError):
            await producer


@router.post("/workflow/run")
async def workflow_run(req: WorkflowRunRequest):
    workflow_id = _classify_workflow(req.query)
    logger.info("Workflow run: %s", workflow_id)

    async def event_stream():
        async with aclosing(_execute_and_stream(workflow_id, req.query)) as stream:
            async for sse in stream:
                yield sse
        yield _sse({"type": "done"})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "X-Workflow-Id": workflow_id,
        },
    )


# Explicit opt-in: normal chat never starts a long-running research job.


def research_engine():
    import os
    from pathlib import Path
    from app.rag import pipeline

    path = os.getenv("RESEARCH_DB") or Path.home() / ".cheminvest" / "research.sqlite"
    return Research(Journal(path), pipeline)


@router.post("/workflow/research")
async def start_research(
    request: ResearchRequest,
    x_session_id: str = Header(min_length=1, max_length=128),
    steps: int = Query(default=0, ge=0, le=80),
):
    engine = research_engine()
    try:
        state = engine.create(x_session_id, request)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if steps:
        return await engine.run(x_session_id, state["run_id"], steps)
    return state


@router.post("/workflow/research/{run_id}/resume")
async def resume_research(
    run_id: str,
    x_session_id: str = Header(min_length=1, max_length=128),
    steps: int = Query(default=80, ge=1, le=80),
):
    try:
        return await research_engine().run(x_session_id, run_id, steps)
    except KeyError as exc:
        raise HTTPException(404, "Unknown research") from exc
    except (StaleRun, ValueError) as exc:
        raise HTTPException(409, "Research busy or dataset changed") from exc


class TemporalRequest(BaseModel):
    runs: list[str] = Field(min_length=1, max_length=24)
    company: str = Field(min_length=1, max_length=80)
    kind: Literal["metric", "product", "segment", "project"]
    names: list[str] = Field(default_factory=list, max_length=16)
    start: int
    end: int
    as_of: date
    operation: Literal[
        "get_entity_history",
        "compare_entity_states",
        "search_temporal_evidence",
        "trace_disclosure_versions",
        "get_entity_events",
        "get_event_transitions",
        "search_events",
        "get_events_as_of",
        "search_project_states",
        "detect_changes",
    ]
    query: str = Field(default="", max_length=200)
    match_mode: Literal["exact", "hybrid"] = "hybrid"
    top_k: int = Field(default=5, ge=1, le=30)
    entity_id: str = ""
    event_type: str = ""
    metric: str = ""
    detection: DetectionConfig = Field(default_factory=DetectionConfig)
    data_version: str | None = None
    event_strategy: Literal[
        "auto", "legacy", "relevance", "importance", "mmr", "coverage"
    ] = "auto"
    event_weights: tuple[float, float, float, float, float] = (
        0.55,
        0.15,
        0.12,
        0.08,
        0.10,
    )
    window: int = Field(default=4000, ge=512, le=16000)


@router.get("/workflow/research/temporal/detectors")
def temporal_algorithms():
    return list_detectors()


@router.post("/workflow/research/temporal")
def temporal_research(
    req: TemporalRequest, x_session_id: str = Header(min_length=1, max_length=128)
):
    """Only this explicit route opts into tracking. Dates come from trusted sources."""
    import os
    from pathlib import Path

    from app.agent.temporal import project
    from app.agent.research_context import ContextEngine

    if req.start > req.end or any(not n.strip() or len(n) > 120 for n in req.names):
        raise HTTPException(422, "Invalid entity or interval")
    manifest = os.getenv("TEMPORAL_DISCLOSURES")
    dates = json.loads(Path(manifest).read_text("utf8")) if manifest else {}
    db = research_engine().db
    try:
        memory, rows, bank, excluded = project(
            db,
            x_session_id,
            req.runs,
            req.company,
            req.as_of,
            dates,
            req.kind,
            req.names,
        )
    except KeyError as exc:
        raise HTTPException(404, "Unknown research or evidence") from exc
    try:
        if req.operation == "detect_changes":
            try:
                return from_track(db.path, x_session_id, rows, bank, req)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        if req.operation == "search_project_states":
            from app.agent.project_states import indexed, retrieve

            if req.kind != "project":
                raise HTTPException(422, "Projects only")
            hits = retrieve(indexed(db.path, x_session_id, rows, bank), req)
            trusted = {h["entity_id"] for h in hits if h["match"] == "track"}
            evidence = [r for r in rows if r["object_id"] in trusted]
            return dict(
                tracks=hits,
                excluded=excluded,
                context=ContextEngine(db).temporal(evidence, {}, req.window),
            )
        if req.operation in (
            "get_entity_events",
            "get_event_transitions",
            "search_events",
            "get_events_as_of",
        ):
            from app.agent.project_events import query_events, report_event

            if req.kind != "project":
                raise HTTPException(422, "Project events only")
            events = query_events(db.path, x_session_id, rows, bank, req)
            refs = {
                (e["entity_id"], *source)
                for e in events
                for state in (e["previous_state"], e["current_state"])
                if state
                for source in state["sources"]
            }
            evidence = [
                r for r in rows if (r["object_id"], r["run"], r["evidence_id"]) in refs
            ]
            engine = ContextEngine(db)
            from app.agent.research_context import encode

            strategy = req.event_strategy
            if strategy == "auto":
                strategy = "relevance" if req.query.strip() else "legacy"
            if strategy != "legacy":
                from app.agent.event_selection import features, select

                weights = req.event_weights
                if not all(0 <= v <= 1 for v in weights) or not sum(weights):
                    raise HTTPException(422, "Invalid event weights")
                parts, ranking = select(
                    events,
                    features(events, req.query),
                    strategy,
                    engine.count,
                    req.window,
                    req.top_k,
                    weights,
                )
                return dict(
                    events=events,
                    evidence=evidence,
                    excluded=excluded,
                    ranking=ranking,
                    context=dict(
                        parts=parts,
                        input_tokens=engine.count(encode(parts)),
                        meter=engine.meter,
                    ),
                )
            parts = {"events": []}
            for event in reversed(events):
                parts["events"].append(report_event(event))
                if engine.count(encode(parts)) > req.window:
                    parts["events"].pop()
            return dict(
                events=events,
                evidence=evidence,
                excluded=excluded,
                context=dict(
                    parts=parts,
                    input_tokens=engine.count(encode(parts)),
                    meter=engine.meter,
                ),
            )
        rows = [r for r in rows if req.start <= r["year"] <= req.end]
        visible = {(r["run"], r["evidence_id"]) for r in rows}
        ids = {r["object_id"] for r in rows}
        if req.operation == "trace_disclosure_versions":
            rows = [r for r in rows if r["year"] == req.end]
            ids = {r["object_id"] for r in rows}
        changes = {}
        if req.operation == "compare_entity_states":
            for uid in ids:
                changes[uid] = memory.compare_entity_states(
                    uid, req.start, req.end, lambda run, key: bank[run, key]
                )
        return dict(
            evidence=rows,
            changes=changes,
            excluded=excluded,
            unknown_disclosure_dates=getattr(memory, "unknown_dates", None),
            relationships=[
                dict(
                    event=o.event or "ambiguous",
                    run=o.run,
                    name=o.entity.name,
                    evidence_id=o.evidence_id,
                    period=o.period.year,
                )
                for o in memory.pending
                if req.start <= o.period.year <= req.end
            ],
            candidates=[
                vars(c)
                for c in memory.candidates
                if c.track in ids and (c.run, c.evidence_id) in visible
            ],
            pending=[
                o.evidence_id
                for o in memory.pending
                if req.start <= o.period.year <= req.end
            ],
            context=ContextEngine(db).temporal(rows, changes, req.window),
        )
    finally:
        memory.db.close()


@router.get("/workflow/research/{run_id}/memory")
def research_memory(
    run_id: str,
    x_session_id: str = Header(min_length=1, max_length=128),
    baseline: str | None = None,
):
    from app.agent.research_memory import timeline

    db = research_engine().db
    try:
        state = db.load(x_session_id, run_id)
        if not state.get("annual_report") or state["status"] != "completed":
            raise KeyError(run_id)
        return timeline(db, state, baseline)
    except KeyError as exc:
        raise HTTPException(404, "Unknown report, baseline or evidence") from exc


@router.get("/workflow/research/{run_id}/report")
def research_workspace(
    run_id: str,
    x_session_id: str = Header(min_length=1, max_length=128),
):
    from app.agent.report_delivery import workspace

    db = research_engine().db
    try:
        state = db.load(x_session_id, run_id)
        return workspace(state, lambda key: db.read(x_session_id, run_id, key))
    except KeyError as exc:
        raise HTTPException(404, "Unknown run, report or evidence") from exc


@router.get("/workflow/research/{run_id}")
async def research_status(
    run_id: str,
    x_session_id: str = Header(min_length=1, max_length=128),
    evidence_id: str | None = None,
):
    db = research_engine().db
    try:
        if evidence_id:
            return db.read(x_session_id, run_id, evidence_id)
        return db.load(x_session_id, run_id)
    except KeyError as exc:
        raise HTTPException(404, "Unknown research or evidence") from exc
