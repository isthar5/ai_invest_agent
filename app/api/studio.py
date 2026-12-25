"""Read-only desktop report library. Only catalogued files are served."""

import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal
from decimal import Decimal
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from app.agent import quarter_state as q

router = APIRouter(prefix="/studio")
KEYS = [
    q.REV,
    q.NET,
    q.OWNER,
    "毛利率",
    "净利率",
    q.CASH,
    "短期借款",
    "长期借款",
    "资产负债率",
    "现金短债覆盖率",
    q.CAPEX,
    "在建工程",
    "营运资本",
    "自由现金流",
    "货币资金",
    "一年内到期的非流动负债",
]


def directory():
    if not os.getenv("STUDIO_REPORTS"):
        raise HTTPException(503, "尚未配置 STUDIO_REPORTS")
    return Path(os.environ["STUDIO_REPORTS"]).resolve()


@router.get("")
def catalog():
    root = directory()
    state = os.getenv("QUARTERLY_STATE")
    if not state or not Path(state).is_file():
        raise HTTPException(503, "未配置季度状态")
    out = {}
    for item in json.loads(Path(state).read_text("utf8")).values():
        co = item["company"]
        if Path(co).name != co or not co or co in (".", ".."):
            continue
        versions = {}
        for tag, end in [("初稿", ""), ("人工复核", "-复核")]:
            p = root / f"{co}{end}.md"
            if p.is_file() and p.resolve().parent == root:
                versions[tag] = p.read_text("utf8")
        out[co] = dict(ticker=item["ticker"], reports=versions)
    return out


def book(co):
    if co not in catalog():
        raise HTTPException(404)
    return q.database(os.environ["QUARTERLY_STATE"], co)


def read(path, sql, args=()):
    if not path or not Path(path).is_file():
        return []
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        return db.execute(sql, args).fetchall()


def project_pages(co,year):
    import pymupdf
    index=year*4+3
    db=book(co)
    if index not in db:
        return
    try:
        file=resolve_pdf(co,list(db).index(index))
    except HTTPException:
        return
    with pymupdf.open(file) as doc:
        for page in doc:
            text=page.get_text()
            if "投资协议" in "".join(text.split()):
                yield page.number+1,text


def projects(co):
    path = os.getenv("STUDIO_PROJECTS")
    rows = []
    for selection, graph in read(
        path, "select selection,graph from temporal_snapshots"
    ):
        if len(json.loads(selection)) != 3:
            continue
        session, company, kind = json.loads(selection)
        if (
            company != co
            or kind != "project"
            or session != os.getenv("STUDIO_PROJECT_SESSION")
        ):
            continue
        data = json.loads(graph)
        names = {t["id"]: t["entity"]["name"] for t in data["tracks"]}
        for tid, seg, run, ref, name, *_ in data["tables"]["Objects_Segments"]:
            res = read(
                path,
                "select card from temporal_labels where session=? and run=?"
                " and company=? and kind=? and name=? and evidence=?",
                (session, run, co, kind, name, ref),
            )
            if not res:
                continue
            card = json.loads(res[0][0])
            lines = (card.get("text") or card.get("content") or "").splitlines()
            idx = next((i for i, line in enumerate(lines) if name in line), None)
            if idx is None:
                continue
            start = idx
            while start and "|" in lines[start - 1]:
                start -= 1
            rows.append(
                dict(
                    title=names[tid],
                    year=card["report_year"],
                    ref=ref,
                    content="\n".join(dict.fromkeys([lines[start], lines[idx]])),
                    date=seg.split("/")[0],
                )
            )
    return sorted(rows, key=lambda r: (r["title"], r["year"]))


@router.get("/{co}")
def detail(co, mode: Literal["annual", "single", "ytd", "ttm"] = "annual"):
    db = book(co)
    history = []
    for i in sorted(db):
        if mode == "annual" and i % 4 != 3:
            continue
        cards, gaps = q.series(db, i, KEYS, 1, mode, co)
        current = {c["metric"]: c for c in cards if c["role"] == "current"}
        for c in current.values():
            c["plot"] = float(
                Decimal(c["value"]) / (100000000 if c["unit"] == "元" else 1)
            )
        history.append(
            dict(period=q.period(i), current=current, cards=cards, gaps=gaps)
        )
    refs = {}
    for (raw,) in read(
        directory() / "investigations.sqlite",
        "select card from evidence order by rowid",
    ):
        card = json.loads(raw)
        if card.get("company") == co and re.fullmatch(
            r"P\d+\.\d+", card["evidence_id"]
        ):
            refs[card["evidence_id"]] = dict(
                content=card["content"], year=card["study_year"]
            )
    hypotheses = []
    for (raw,) in read(os.getenv("STUDIO_HISTORY"), "select state from research"):
        s = json.loads(raw)
        if s.get("companies") == [co] and s.get("hypothesis"):
            hypotheses.append(s["hypothesis"])
    return dict(
        history=history,
        keys=KEYS,
        refs=refs,
        projects=projects(co),
        hypotheses=hypotheses,
        files=[r["source"] for r in db.values()],
    )


def resolve_pdf(co, index):
    files = list(book(co).values())
    if not 0 <= index < len(files) or not os.getenv("QUARTERLY_REPORT_ROOT"):
        raise HTTPException(404)
    root = Path(os.environ["QUARTERLY_REPORT_ROOT"]).resolve()
    name = files[index]["source"]
    if Path(name).name != name or not name.lower().endswith(".pdf"):
        raise HTTPException(404)
    for path in [root / co / name, root / co / '季度及半年报告' / name, root / name]:
        dest = path.resolve()
        if dest.is_relative_to(root) and dest.is_file():
            return dest
    raise HTTPException(404, "原始 PDF 未挂载")


@router.get("/{co}/pdf/{index}")
def pdf(co, index: int):
    return FileResponse(resolve_pdf(co, index), media_type="application/pdf")


@router.get("/{co}/pdf/{index}/{page}")
def excerpt(co, index: int, page: int):
    import pymupdf

    with pymupdf.open(resolve_pdf(co, index)) as doc:
        if not 1 <= page <= len(doc):
            raise HTTPException(404, "页码超出原件")
        return {"text": doc[page - 1].get_text()[:6000]}


@router.post("/investigate/run")
async def investigate(payload: dict):
    from app.api.workflow import ResearchRequest, start_research, research_engine
    from fastapi.responses import StreamingResponse
    from uuid import uuid4
    from pydantic import ValidationError

    try:
        req = ResearchRequest(**payload)
    except ValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    if (
        not req.joint
        or not req.quarter
        or len(req.companies) != 1
        or len(req.years) != 1
    ):
        raise HTTPException(422, "请指定单一企业及期间")
    if req.years[0] * 4 + req.quarter - 1 not in book(req.companies[0]):
        raise HTTPException(404)
    from app.agent.research import local_policy

    engine = research_engine()
    if engine.policy is not local_policy or req.full_report or req.review_run:
        raise HTTPException(422, "工作台仅允许本地季度工具")
    session = uuid4().hex
    s = await start_research(req, session, 0)

    async def stream():
        yield (
            "data: "
            + json.dumps(
                {"progress": "正在核验财务原表与经营证据", "tasks": s["tasks"]}
            )
            + "\n\n"
        )
        result = await engine.run(session, s["run_id"], 2)
        yield (
            "data: "
            + json.dumps(
                {
                    "result": result.get("conclusion"),
                    "calls": result["calls"],
                    "status": result["status"],
                },
                default=str,
            )
            + "\n\n"
        )

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )
