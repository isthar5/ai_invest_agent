"""Retrospective single-quarter workflow over reconciled T8.2 snapshots."""

import asyncio
import csv
from decimal import Decimal
import os
from pathlib import Path
import re

from app.retrieval.compute import change
from .research_binding import targets, OWNER, CORE, CASH
from .research_scan import REV


def resolve(req):
    goal = req.goal
    slots = set()
    for n in re.findall(r"[Qq]([1-4])(?!\d)|第?([一二三四1-4])季度", goal):
        label = "".join(n)
        slots.add(int(label) if label.isdigit() else "一二三四".index(label) + 1)
    if req.quarter:
        slots.add(req.quarter)
    if "TTM" in goal.upper() and req.quarter_mode != "ttm":
        raise ValueError("TTM需要quarter_mode=ttm")
    if (
        req.quarter_mode != "single"
        or req.joint
        or req.history_quarters > 1
        or req.expectation
    ):
        if (
            len(slots) != 1
            or len(req.years) != 1
            or len(req.companies) != 1
            or req.full_report
        ):
            raise ValueError("季度联合研究需要单企业与一个截止季度")
        if req.quarter_mode == "annual" and req.history_quarters > 1:
            raise ValueError("全年仅支持单年与同比")
        if "全年" in goal and req.quarter_mode != "annual":
            raise ValueError("全年请使用annual模式")
        if req.quarter_mode == "annual" and slots != {4}:
            raise ValueError("全年模式需要Q4")
        if req.expectation and req.quarter_mode != "single":
            raise ValueError("假设复核需要单季模式")
        if re.search("截至|调整前|调整后|半年报|年初至今", goal) or (
            re.search("累计|前三季|前[一二三四1-4]个?季度", goal)
            and req.quarter_mode != "ytd"
        ):
            raise ValueError("不支持历史可见性或混合口径")
        return slots.pop()
    if not slots:
        if re.search(r"单季|季度|[Qq]\d", goal):
            raise ValueError("请明确指定单季度")
        return None
    if (
        len(slots) != 1
        or len(req.years) != 1
        or len(req.companies) != 1
        or req.full_report
        or re.search(
            "累计|前三季|前[一二三四1-4]个?季度|半年|中报|截至|年初至|调整前|调整后|[Qq][05-9]|第五季度",
            goal,
        )
    ):
        raise ValueError("请指定一家企业和一个单季度，仅支持事后核验")
    return slots.pop()


def setup(s, q, enqueue, req):
    goal = s["goal"]
    wanted = targets(goal)
    if "营收" in goal or REV in goal:
        wanted.append(REV)
    if (
        req.joint
        or req.quarter_mode != "single"
        or req.history_quarters > 1
        or req.expectation
    ):
        from .quarter_state import metrics, STOCK, FLOWS, RATIOS

        if not os.getenv("QUARTERLY_STATE"):
            raise ValueError("需配置QUARTERLY_STATE")
        wanted = metrics(goal)
        h = req.expectation
        if h:
            if h.metric not in (*STOCK, *FLOWS, *RATIOS) or (h.year, h.quarter) > (
                req.years[0],
                q,
            ):
                raise ValueError("假设指标或提出期间无效")
            wanted = list(dict.fromkeys(wanted + [h.metric]))
        s.update(
            joint=True,
            mode=req.quarter_mode,
            history=req.history_quarters,
            hypothesis=h.model_dump() if h else None,
        )
    if not wanted:
        raise ValueError("请明确指定单季度财务指标")
    s.update(route="quarter", quarter=q, targets=wanted, focus=wanted, needs=[])
    enqueue(s, "quarter", s["companies"][0], s["years"][0])


def passages(root, report, wanted, quarter):
    if not root or quarter not in (1, 3) or Path(report).name != report:
        return []
    paths = [p for p in Path(root).rglob("*.pdf") if p.name == report]
    if len(paths) != 1:
        return []
    import pymupdf

    with pymupdf.open(paths[0]) as doc:
        for page in range(min(10, len(doc))):
            text = re.sub(r"\s+", "", doc[page].get_text())
            if "主要原因" not in text:
                continue
            body = text.split("主要原因", 1)[1].split("股东信息")[0]
            for metric in wanted:
                if metric not in (OWNER, CORE, CASH, REV):
                    continue
                label = re.escape(metric)
                suffix = r"[_：:]?本报告期" if quarter == 3 else r"(?:[_：:]?本报告期)?"
                hit = re.search(
                    label
                    + suffix
                    + r"[-−－+]?\d+(?:\.\d+)?%?((?:主要|系|因)[^。]{2,110}。)",
                    body,
                )
                if not hit:
                    continue
                raw = hit[0][len(metric) :].split(hit[1])[0]
                number = re.search(r"[-−－+]?\d+(?:\.\d+)?", raw)
                if (
                    not number
                    or Decimal(number[0].replace("−", "-").replace("－", "-"))
                    != wanted[metric]
                ):
                    continue
                if not re.search("累计|年初至|前三季|上半年|全年|本报告期", hit[1]):
                    return [(page + 1, metric, hit[0])]
    return []


def collect(state, task):
    company, y, q = task["company"], task["year"], state["quarter"]
    path = os.getenv("QUARTERLY_SNAPSHOT")
    if not path or not Path(path).is_file():
        return dict(cards=[], gaps=["未配置 QUARTERLY_SNAPSHOT"])
    rows = {}
    with open(path, encoding="utf-8-sig", newline="") as src:
        for row in csv.DictReader(src):
            if row["company"] == company and row["metric"] in state["targets"]:
                key = (row["metric"], int(row["year"]), int(row["quarter"]))
                rows.setdefault(key, []).append(row)
    cards = []
    gaps = []
    reports = set()

    def unique(key):
        hits = rows.get(key, [])
        return hits[0] if len(hits) == 1 else None

    def fact(metric, year, slot, role):
        row = unique((metric, year, slot))
        if (
            not row
            or row["verified"] != "True"
            or not row["annual_page"]
            or not row["pdf_page"]
        ):
            return None
        prev = unique((metric, year, slot - 1)) if slot > 1 else None
        if slot > 1 and (
            not prev
            or prev["report"] != row["previous_report"]
            or prev["ticker"] != row["ticker"]
        ):
            return None
        value = Decimal(row["annual_value"])
        if (
            not value.is_finite()
            or value != Decimal(row["derived"])
            or value
            != Decimal(row["cumulative"]) - (Decimal(prev["cumulative"]) if prev else 0)
        ):
            return None
        if not all(
            row[k].startswith(f"{company}_{row['ticker']}_{year}年")
            for k in ("annual_report", "report")
        ):
            return None
        if role == "current":
            reports.add(row["report"])
        return dict(
            evidence_id=f"{row['ticker']}/{year}Q{slot}/{metric}",
            company=company,
            study_year=y,
            report_year=year,
            period=f"{year}Q{slot}",
            scope="合并",
            disclosure_version="年报分季度披露",
            metric=metric,
            role=role,
            unit="元",
            value=str(value),
            source=row["annual_report"],
            page_num=int(row["annual_page"]),
            reconciliation=[(row["report"], row["pdf_page"], row["cumulative"])]
            + (
                [(prev["report"], prev["pdf_page"], prev["cumulative"])] if prev else []
            ),
            evidence_type="fact",
            verification_status="exact",
        )

    for m in state["targets"]:
        current = fact(m, y, q, "current")
        if not current:
            gaps.append(f"{m} 单季缺失、冲突或未通过勾稽，禁止替代")
            continue
        cards.append(current)
        for name, yy, slot in [
            ("同比", y - 1, q),
            ("环比", y if q > 1 else y - 1, q - 1 or 4),
        ]:
            if yy != y and unique((m, y, q))["basis_boundary"] != "False":
                gaps.append(m + name + "跨口径不可比")
                continue
            prior = fact(m, yy, slot, "prior")
            if (
                not prior
                or current["evidence_id"].split("/")[0]
                != prior["evidence_id"].split("/")[0]
            ):
                gaps.append(m + name + "基期缺失")
                continue
            cards.append(prior)
            for result in change(current, prior, ["amount", "rate"], name):
                if result["value"] is None:
                    gaps.append(m + result["missing"])
                    continue
                cards.append(
                    dict(
                        evidence_type="calculation",
                        role="derived",
                        company=company,
                        study_year=y,
                        report_year=y,
                        scope="合并",
                        source=current["source"],
                        disclosure_version=current["disclosure_version"],
                        period=current["period"],
                        evidence_id=current["evidence_id"]
                        + "/"
                        + name
                        + result["kind"],
                        inputs=[current["evidence_id"], prior["evidence_id"]],
                        periods=[current["period"], prior["period"]],
                        verification_status="exact",
                        metric=m
                        + name
                        + ("增减额" if result["kind"] == "amount" else "增长率"),
                        value=result["value"],
                        unit=result["unit"],
                        formula=result["formula"],
                    )
                )
    rates = {
        c["metric"].removesuffix("同比增长率"): Decimal(c["value"])
        for c in cards
        if c["metric"].endswith("同比增长率")
    }
    for report in reports:
        try:
            notes = passages(os.getenv("QUARTERLY_REPORT_ROOT"), report, rates, q)
        except (ImportError, OSError, RuntimeError, ValueError):
            notes = []
        for page, m, text in notes:
            cards.append(
                dict(
                    evidence_type="passage",
                    company=company,
                    study_year=y,
                    report_year=y,
                    period=f"{y}Q{q}",
                    scope="合并",
                    source=report,
                    page_num=page,
                    evidence_id=f"{report}/{page}/{m}",
                    metric=m,
                    content=text,
                    section="主要原因（单季同比）",
                    comparison="同比",
                )
            )
    if not any(c["evidence_type"] == "passage" for c in cards):
        gaps.append("缺少可定位的单季经营解释，仅可描述数值关系或提出假设")
    return dict(cards=cards, gaps=gaps)


async def quarter_tool(state, task):
    if state.get("joint"):
        from .quarter_state import investigate

        return await investigate(state, task)
    return await asyncio.to_thread(collect, state, task)


def period_label(s):
    return f"{s['years'][0]}Q{s['quarter']}"


def evidence(s, journal):
    out = {"facts": [], "calculations": [], "passages": []}
    for key, meta in s["index"].items():
        out[meta["evidence_type"] + "s"].append(
            journal.read(s["session_id"], s["run_id"], key)
        )
    return out


def build(engine, state, task, limit):
    from .research_context import encode

    cards = evidence(state, engine.journal)
    # Audit operands stay in the registry. The model sees single-quarter amounts only.
    for c in cards["facts"]:
        c.pop("reconciliation", None)
        c.pop("operands", None)
    current = {
        c["metric"]: c["evidence_id"] for c in cards["facts"] if c["role"] == "current"
    }
    co, y = state["companies"][0], state["years"][0]
    mapping = {m: current.get(m, "缺失") for m in state["targets"]}
    ctx = dict(
        goal=state["goal"],
        task=task,
        quarter=state["quarter"],
        year=y,
        operands=[[co, y, mapping, "只用指定单季，不可替代"]],
        gaps=state["gaps"],
        **cards,
    )
    if state.get("joint"):
        ctx["mode"] = state["mode"]
        ctx["operands"][0][-1] = (
            "按basis区分单季、期末、累计和滚动四季。仅用财务卡做计算。"
        )
        ctx["calculations"] = [
            c for c in cards["calculations"] if c["period"] == period_label(state)
        ]
        ctx["gaps"] = state["gaps"][:6]
        ctx["passages"] = cards["passages"][:4]
        if state.get("hypothesis"):
            ctx["expectation"] = {
                k: v
                for k, v in state["hypothesis"].items()
                if k not in ("support", "counter")
            }
    if state.get("joint"):
        while engine.count(encode(ctx)) > limit:
            if len(ctx["passages"]) > 1:
                ctx["passages"].pop()
            elif ctx["calculations"]:
                ctx["calculations"].pop()
            else:
                break
    text = encode(ctx)
    if engine.count(text) > limit:
        raise ValueError("context_budget")
    return text, dict(
        input_tokens=engine.count(text),
        meter=engine.meter,
        included_ids=[a["evidence_id"] for k in cards for a in ctx[k]],
        sections={k: engine.count(encode(v)) for k, v in ctx.items()},
    )


def allowed(row, refs):
    if not isinstance(row, dict) or not isinstance(row.get("refs"), list):
        return False
    if any(not isinstance(k, str) or k not in refs for k in row["refs"]):
        return False
    cited = [refs[k] for k in row["refs"]]
    if row.get("type") == "calculation":
        return len(cited) == 1 and cited[0]["evidence_type"] == "calculation"
    text = row.get("text")
    if not isinstance(text, str) or re.search(
        r"\d|百分之|[一二三四五六七八九十]+[成倍亿万]|累计|全年|上半年|前三季度", text
    ):
        return False
    if "未披露" in text or "没有披露" in text:
        return False
    if row.get("kind") == "待验证":
        return True
    if any(c["evidence_type"] == "passage" for c in cited) and "环比" in text:
        return False
    labels = targets(text)
    if REV in text or "营收" in text:
        labels.append(REV)
    if any(not any(c["metric"].startswith(m) for c in cited) for m in labels):
        return False
    if row.get("kind") == "管理层解释" or re.search(
        "导致|源于|由于|归因|主要系|造成|驱动|因为", text
    ):
        return any(
            c["evidence_type"] == "passage"
            and text.rstrip("。") in c["content"]
            and c.get("comparison") == "同比"
            and "环比" not in text
            for c in cited
        )
    return bool(cited)


def publish(cards, goal):
    """Use signed Python results and verbatim disclosures even without a model."""
    rows = []
    for c in cards["calculations"]:
        if c["unit"] == "元" and any(
            r["metric"] == c["metric"].removesuffix("增减额") + "增长率"
            for r in cards["calculations"]
        ):
            continue
        basis = {
            "single": "单季",
            "ttm": "滚动四季",
            "ytd": "累计",
            "annual": "全年",
            "期末": "期末",
        }.get(c.get("basis"), "")
        lead = "同比" if "同比" in c["metric"] else "环比"
        if ("同比" in goal or "环比" in goal) and lead not in goal:
            continue
        rows.append(
            dict(
                kind="确定性计算",
                text=f"{c['period']} {basis}{c['metric']} {c['value']}{c['unit']}",
                refs=[c["evidence_id"], *c["inputs"]],
            )
        )
    for c in cards["passages"]:
        if c.get("comparison") != "同比":
            continue
        rows.append(
            dict(
                kind="原文披露",
                text=f"{c['period']} 仅适用于同比：{c['content']}",
                refs=[c["evidence_id"]],
            )
        )
    return rows


def finish(agent, s, stop):
    cards = evidence(s, agent.db)
    if any(t["status"] == "failed" for t in s["tasks"]):
        stop = stop or "quarter_tool_failed"
    if not stop and cards["facts"]:
        try:
            agent.decide(s, dict(tool="conclude", quarter=s["quarter"]))
        except ValueError as exc:
            stop = str(exc)
    s["status"] = "stopped" if stop else "completed"
    s["stop_reason"] = stop
    s["conclusion"] = dict(
        period=f"{s['years'][0]}Q{s['quarter']}",
        bound_evidence=cards,
        verified_findings=publish(cards, s["goal"]),
        missing_reason="仅作证据线索，未验证单季经营原因" if s.get("joint") else None,
        analysis_basis="事后分析，披露日期未完整核验",
        mode=s.get("mode", "single"),
        hypothesis=s.get("hypothesis"),
        research_status="incomplete" if stop or s["gaps"] else "complete",
        pending=s["gaps"],
        model_report=agent.policy.report
        if agent.model_decisions() and not stop and cards["facts"]
        else None,
    )
