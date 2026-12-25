"""Single-process Studio queue. SQLite state and versioned SSE."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from app.agent.research_context import encode
from app.api import studio

router = APIRouter(prefix="/studio/tasks")
worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="studio")
boot = uuid4().hex
ACTIVE = ("queued", "running")
LIMITS = {"local": (0, 1), "quick": (1, 1), "deep": (2, 3), "full": (2, 3)}


class Job(BaseModel):
    request_id: UUID
    company: str
    period: str = Field(pattern=r"^20[0-9]{2}Q[1-4]$")
    mode: Literal["single", "ytd", "annual", "ttm"]
    strategy: Literal["local", "quick", "deep", "full"]
    blueprint: Literal["generic", "earnings", "event"] = "generic"
    project: str = Field(default="", max_length=300)
    goal: str = Field(min_length=1, max_length=600)
    budget: Decimal = Field(default=Decimal(0), ge=0, le=1, decimal_places=2)


def path():
    return Path(os.getenv("RESEARCH_DB") or Path.home() / ".cheminvest/research.sqlite")


@contextmanager
def transaction():
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(p, timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS studio_jobs("
            "id TEXT PRIMARY KEY, session TEXT, data TEXT)"
        )
        yield db


def write(db, j):
    # A concurrent cancellation can advance the stored revision past the worker.
    row = db.execute(
        "SELECT json_extract(data,'$.sequence') FROM studio_jobs WHERE id=?",
        (j["id"],),
    ).fetchone()
    j["sequence"] = (row[0] if row else 0) + 1
    db.execute(
        "INSERT INTO studio_jobs VALUES(?,?,?) ON CONFLICT(id) DO UPDATE "
        "SET data=excluded.data",
        (j["id"], j["session"], encode(j)),
    )


def read(db, uid, session):
    row = db.execute(
        "SELECT data FROM studio_jobs WHERE id=? AND session=?", (uid, session)
    ).fetchone()
    if not row:
        raise HTTPException(404, "任务不存在")
    j = json.loads(row[0])
    if j["status"] in ACTIVE and j["boot"] != boot:
        j.update(status="interrupted", stage="服务中断，待恢复")
        write(db, j)
    return j


def public(j):
    return {
        k: v
        for k, v in j.items()
        if not k.startswith("_") and k not in ("session", "boot")
    }


class Halt(Exception):
    pass


def step(j, stage, **fields):
    with transaction() as db:
        current = read(db, j["id"], j["session"])
        if current["cancel"] or current["boot"] != boot:
            raise Halt("已停止")
        j.update(stage=stage, **fields)
        write(db, j)


def cap():
    return int(Decimal(os.getenv("STUDIO_LIVE_TOTAL_RMB", "0")) * 1000000)


def config():
    return Path(
        os.getenv("STUDIO_MODEL_CONFIG") or Path.home() / ".cheminvest/deepseek.json"
    )


def authorize(request):
    origin = request.headers.get("origin", "")
    if (
        not request.client
        or request.client.host not in ("127.0.0.1", "::1", "testclient")
        or (
            origin
            and urlsplit(origin).hostname not in ("localhost", "127.0.0.1", "::1")
        )
    ):
        raise HTTPException(403, "付费模式仅支持本机工作台")
    if cap() <= 0:
        raise HTTPException(403, "服务端未设置付费总额度")
    from scripts.research_live import load_deepseek

    try:
        if load_deepseek(config())[0] != "deepseek-flash":
            raise ValueError()
    except ValueError:
        raise HTTPException(422, "需配置服务端 DeepSeek Flash") from None


def reserve(j, amount):
    with transaction() as db:
        now = read(db, j["id"], j["session"])
        if now["cancel"] or now["boot"] != boot:
            raise Halt("已取消")
        total = db.execute(
            "SELECT coalesce(sum(json_extract(data,'$.micro')),0) FROM studio_jobs"
        ).fetchone()[0]
        if j["micro"] + amount > j["budget_micro"] or total + amount > cap():
            raise Halt("预算不足，已停止后续模型调用")
        j.update(
            micro=j["micro"] + amount, waiting=True, model_calls=j["model_calls"] + 1
        )
        write(db, j)


class Meter:
    """Reuse the Flash client with per-request reservations."""

    def __init__(self, j):
        from scripts.research_live import Client

        self.j = j
        folder = path().parent / "studio-runs" / j["id"]
        folder.mkdir(parents=True, exist_ok=True)
        self.client = Client(
            SimpleNamespace(
                config=config(),
                out=folder,
                window=16000,
                budget=Decimal(j["budget_micro"]) / 1000000,
            )
        )
        self.client.run = j["id"]
        self.path = self.client.path

    def ask(self, system, ctx, planning, count):
        j = self.j
        key = "plan" if planning else "answer"
        if j["strategy"] == "full":
            ctx = dict(ctx, goal=j["goal"])
        prompt = encode(ctx)
        cached = j["_cache"].get(key)
        if cached:
            if cached["prompt"] != prompt or cached["system"] != system:
                raise Halt("输入已变更，禁止重复付费")
            self.last = cached["usage"]
            return json.loads(cached["reply"])
        if j["waiting"] or j["model_calls"] >= j["max_models"]:
            raise Halt("调用未确认或已达上限")
        size = len(system.encode()) + len(prompt.encode()) + 512
        maximum = 1400 if planning else 2600
        if size > 48000 or count(system) + count(prompt) > 16000:
            raise Halt("输入超出上下文预算")
        step(j, "DeepSeek 制定调查计划" if planning else "DeepSeek 分析与引用核验")
        amount = 2 * size + 8 * maximum
        reserve(j, amount)
        answer = self.client.ask(system, ctx, planning, count)
        self.last = self.client.last
        j["micro"] += self.client.logs[-1]["micro"] - amount
        j["input_tokens"] += self.last["input_tokens"]
        j["output_tokens"] += self.last["output_tokens"]
        j["waiting"] = False
        j["_cache"][key] = dict(
            prompt=prompt, system=system, reply=encode(answer), usage=self.last
        )
        if planning:
            j["plan"] = {
                k: str(answer[k])[:100]
                for k in ("support", "counter", "credit")
                if isinstance(answer.get(k), str)
            }
        # Commit paid results before honouring cancellation.
        with transaction() as db:
            j["cancel"] = read(db, j["id"], j["session"])["cancel"]
            write(db, j)
        step(j, "已保存模型检查点")
        return answer


def params(j):
    from app.agent.research import Request as ResearchRequest

    from app.agent.quarter_state import metrics

    goal = j["goal"]
    if j["strategy"] != "local" and not metrics(goal):
        goal += " · 营业收入、净利润、经营现金流净额"
    return ResearchRequest(
        companies=[j["company"]],
        years=[int(j["period"][:4])],
        quarter=int(j["period"][-1]),
        quarter_mode=j["mode"],
        joint=True,
        goal=goal,
        window=12000,
        max_calls=j["max_tools"],
        memory=False,
    )


def annual(j, meter):
    from scripts.credit_report import report

    co = j["company"]
    year = int(j["period"][:4])
    db = studio.book(co)
    pdf = studio.resolve_pdf(co, list(db).index(year * 4 + 3))

    def progress(task, cards):
        j["calls"].append(
            dict(
                tool="年报回查",
                topic=task["topic"],
                refs=[c["evidence_id"] for c in cards],
            )
        )
        for c in cards:
            j["refs"][c["evidence_id"]] = dict(content=c["content"], year=year)
        step(j, "已查阅年报 · " + task["topic"])

    meter.progress = progress
    step(j, "构建财务表与原始引用")
    kind = j.get("blueprint", "generic")
    if kind != "generic":
        from scripts.report_blueprint import generate

        result, j["papers"] = generate(
            db,
            co,
            year,
            pdf,
            meter,
            kind,
            j["goal"],
            project=j["project"],
            rows=studio.projects(co) if kind == "event" else [],
            prior=lambda y: studio.project_pages(co, y),
        )
    else:
        result = report(db, co, year, pdf, meter)
    j["markdown"] = result
    j["warning"] = "模型草稿，引用仅验证来源定位，经营推断仍需人工复核"
    if "## 调查限制" in result:
        j["warning"] = "模型专项判断未通过引用检查，仅保留可核验内容"


async def run_engine(j, meter):
    from app.api.workflow import research_engine
    from app.agent.research_model import ModelPolicy
    from app.agent.quarter_state import search
    from app.agent.quarterly import evidence

    engine = research_engine()
    if meter:
        engine.policy = ModelPolicy(meter, engine.context.count, 12000)
    if not j.get("run"):
        s = engine.create(j["session"], params(j))
        step(j, "建立研究计划", run=s["run_id"])
    else:
        s = engine.db.load(j["session"], j["run"])
        if s["status"] != "completed":
            # Interrupted reads are not completed tools. Preserve the audit trail
            # separately so they do not exhaust the next checkpoint's call slot.
            failed = [c for c in s["calls"] if c["status"] == "failed"]
            s.setdefault("previous_attempts", []).extend(failed)
            s["calls"] = [c for c in s["calls"] if c["status"] != "failed"]
            for t in s["tasks"]:
                if t["status"] == "failed":
                    gap = t["id"] + " " + t.pop("error", "")
                    s["gaps"] = [g for g in s["gaps"] if g != gap]
                    t["status"] = "pending"
            s.update(leased_until=0, status="paused")
            engine.db.save(s, "studio_resume")
    original = engine.tools.registry["quarter"]

    async def investigate(state, task):
        step(j, "核对财务原表与经营披露")
        result = j.get("_base")
        if not result:
            result = await original(state, task)
            groups = {"facts": [], "passages": [], "calculations": []}
            for card in result["cards"]:
                groups[card["evidence_type"] + "s"].append(card)
            step(
                j,
                "财务工具已完成",
                result=dict(
                    bound_evidence=groups, verified_findings=[], pending=result["gaps"]
                ),
                _base=result,
                calls=[
                    dict(
                        tool="季度财务核验",
                        refs=[c["evidence_id"] for c in result["cards"]],
                    )
                ],
            )
        cards = list(result["cards"])
        if j["strategy"] == "deep" and any(c.get("value") for c in cards):
            from scripts.credit_inquiry import PLAN

            plan = meter.ask(
                PLAN + " 当前为季度研究，仅返回 support、counter，紧扣目标期间。",
                dict(
                    task=dict(
                        tool="plan",
                        goal=j["goal"],
                        company=j["company"],
                        period=j["period"],
                        basis=j["mode"],
                    ),
                    facts=[
                        {
                            k: c.get(k)
                            for k in ("metric", "value", "unit", "period", "basis")
                        }
                        for c in cards
                        if c.get("value")
                    ],
                ),
                True,
                engine.context.count,
            )
            seen = set()
            for side in ("support", "counter"):
                topic = plan.get(side)
                if not isinstance(topic, str) or not topic.strip() or topic in seen:
                    continue
                seen.add(topic)
                step(j, "调查支持线索" if side == "support" else "调查竞争解释与反证")
                if side not in j["_extra"]:
                    found = await search(
                        j["company"],
                        int(j["period"][:4]) * 4 + int(j["period"][-1]) - 1,
                        topic[:80],
                        os.environ["QUARTERLY_COLLECTION"],
                        int(j["period"][:4]),
                    )
                    j["_extra"][side] = found
                    j["calls"].append(
                        dict(
                            tool=side,
                            topic=topic[:80],
                            refs=[c["evidence_id"] for c in found],
                        )
                    )
                    step(j, "已记录调查证据")
                cards.extend(j["_extra"][side])
        return dict(result, cards=list({c["evidence_id"]: c for c in cards}.values()))

    async def cancellable(state, task):
        try:
            return await investigate(state, task)
        except Halt as exc:
            # Research.run treats ordinary exceptions as exhausted tool calls.
            raise asyncio.CancelledError() from exc

    engine.tools.registry["quarter"] = cancellable
    try:
        s = await engine.run(j["session"], j["run"], 2)
    except asyncio.CancelledError as exc:
        raise Halt(str(exc.__cause__ or "已停止")) from None
    finally:
        s = engine.db.load(j["session"], j["run"])
        if s.get("index"):
            j["result"] = dict(
                bound_evidence=evidence(s, engine.db),
                verified_findings=[],
                pending=s["gaps"],
            )
    if s["status"] != "completed":
        raise Halt("任务未完成，请核对期间、证据或预算")
    result = s["conclusion"]
    report = result.pop("model_report", None)
    j["result"] = result
    if meter:
        if not report:
            raise Halt("没有可用模型结论，保留工具结果")
        j["claims"] = [
            dict(
                kind=c.get("kind"),
                text=c["text"],
                refs=[
                    report["sources"][k]["evidence_id"]
                    for k in c["refs"]
                    if k in report["sources"]
                ],
            )
            for c in report["claims"]
        ]
        j["warning"] = "；".join(report.get("limitations", []))
        if not j["claims"]:
            j["warning"] = "模型判断未通过校验，以下仅为工具结果"


def execute(uid, session):
    with transaction() as db:
        j = read(db, uid, session)
        if j["status"] != "queued":
            return
        j.update(status="running", stage="准备研究材料")
        write(db, j)
    meter = None
    try:
        step(j, "读取财务状态")
        if j["strategy"] != "local":
            meter = Meter(j)
        if j["strategy"] == "full":
            annual(j, meter)
        else:
            asyncio.run(run_engine(j, meter))
        status, msg = "completed", "研究完成"
    except Halt as exc:
        status, msg = "failed", str(exc)
    except Exception as exc:
        status, msg = "failed", "执行失败 · " + type(exc).__name__
    finally:
        if meter:
            meter.client.http.close()
    with transaction() as db:
        if read(db, uid, session)["cancel"]:
            status, msg = "cancelled", "任务已停止"
        if j["waiting"]:
            msg += " · 调用结果未确认，按预留额冻结，禁止重发"
        j.update(status=status, stage=msg, cancel=False)
        write(db, j)


@router.post("")
def create(body: Job, request: Request, x_session_id: UUID = Header()):
    from app.agent.research import initialize

    uid, session = str(body.request_id), str(x_session_id)
    paid = body.strategy != "local"
    if paid:
        authorize(request)
        if body.budget <= 0:
            raise HTTPException(422, "请设置预算")
    i = int(body.period[:4]) * 4 + int(body.period[-1]) - 1
    if i not in studio.book(body.company):
        raise HTTPException(422, "无财报")
    if not body.goal.strip():
        raise HTTPException(422, "研究问题不能为空")
    if body.strategy == "full" and body.mode != "annual":
        raise HTTPException(422, "完整报告请选择年度")
    if body.strategy == "deep" and i % 4 == 3:
        raise HTTPException(422, "年报请用完整报告，深度补检支持一至三季")
    if body.blueprint != "generic" and body.strategy != "full":
        raise HTTPException(422, "请使用完整报告模式")
    if body.blueprint == "event" and not any(
        r["title"] == body.project and r["year"] <= i // 4
        for r in studio.projects(body.company)
    ):
        raise HTTPException(422, "请选择该期间已有项目")
    n, t = LIMITS[body.strategy]
    j = dict(
        id=uid,
        session=session,
        boot=boot,
        company=body.company,
        period=body.period,
        goal=body.goal,
        mode=body.mode,
        strategy=body.strategy,
        blueprint=body.blueprint,
        project=body.project,
        status="queued",
        cancel=False,
        sequence=0,
        stage="排队中",
        max_models=n,
        max_tools=t,
        model_calls=0,
        input_tokens=0,
        output_tokens=0,
        budget_micro=int(body.budget * 1000000),
        micro=0,
        waiting=False,
        calls=[],
        refs={},
        _cache={},
        _extra={},
    )
    try:
        initialize(session, params(j), "studio")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    with transaction() as db:
        for (key,) in db.execute(
            "SELECT id FROM studio_jobs WHERE session=?", (session,)
        ).fetchall():
            old = read(db, key, session)
            if uid == key or (
                old["status"] in ACTIVE
                and all(
                    j[k] == old.get(k, "generic" if k == "blueprint" else "")
                    for k in (
                        "company",
                        "goal",
                        "mode",
                        "period",
                        "strategy",
                        "blueprint",
                        "project",
                    )
                )
            ):
                return public(old)
        if db.execute("SELECT 1 FROM studio_jobs WHERE id=?", (uid,)).fetchone():
            raise HTTPException(409)
        write(db, j)
    worker.submit(execute, uid, session)
    return public(j)


@router.get("")
def listing(company: str, x_session_id: UUID = Header()):
    with transaction() as db:
        ids = db.execute(
            "SELECT id FROM studio_jobs WHERE session=? AND "
            "json_extract(data,'$.company')=? ORDER BY rowid DESC",
            (str(x_session_id), company),
        ).fetchall()
        return [public(read(db, k, str(x_session_id))) for (k,) in ids]


@router.get("/{uid}")
def get(uid: str, x_session_id: UUID = Header()):
    with transaction() as db:
        return public(read(db, uid, str(x_session_id)))


@router.post("/{uid}/{action}")
def control(
    uid: str,
    action: Literal["cancel", "resume"],
    request: Request,
    x_session_id: UUID = Header(),
):
    session = str(x_session_id)
    with transaction() as db:
        j = read(db, uid, session)
        if action == "cancel":
            if j["status"] == "queued":
                j.update(status="cancelled", stage="排队已取消")
            elif j["status"] == "running":
                j.update(cancel=True, stage="已请求取消，等待当前调用结束")
        else:
            if (
                j["status"] not in ("failed", "interrupted", "cancelled")
                or j["waiting"]
            ):
                raise HTTPException(409, "无法安全恢复")
            if j["strategy"] != "local":
                authorize(request)
            j.update(
                status="queued",
                boot=boot,
                cancel=False,
                stage="恢复检查点",
                calls=[] if j["strategy"] == "full" else j["calls"],
            )
        write(db, j)
    if action == "resume":
        worker.submit(execute, uid, session)
    return public(j)


@router.get("/{uid}/events/stream")
async def events(uid: str, x_session_id: UUID = Header()):
    get(uid, x_session_id)

    async def stream():
        last = -1
        while True:
            j = await asyncio.to_thread(get, uid, x_session_id)
            if j["sequence"] != last:
                yield "data: " + encode(j) + "\n\n"
                last = j["sequence"]
            if j["status"] not in ACTIVE:
                return
            await asyncio.sleep(0.5)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )
