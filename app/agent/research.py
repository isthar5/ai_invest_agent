"""Single-controller annual research workflow with durable, bounded read-only steps.

Mechanism references (no vendored source):
- deepseek-harness bb6cdc38 packages/core/agent-loop/src/agent.ts preStep/step,
  packages/core/session/src/session.ts append, compaction-basic/src/region.ts.
- ZCode 82a618d4 apps/zcode-cli/packages/core/src/compact/microcompact.ts and
  tool/executor/call-runner.ts executeToolCall.
- FINCARDS b583128 pipeline/stage2_card_rerank.py process_query_stage2.
"""

import asyncio
import json
import time
from copy import deepcopy
import uuid

from pydantic import BaseModel, Field, ConfigDict
from typing import Literal

from app.agent.research_context import ContextEngine, StaleRun, encode
from app.agent.research_scan import DEFAULTS
from app.agent.research_tools import FinanceTools
from app.config.stock_pool import CHEMICAL_STOCK_POOL
from app.retrieval.financial import companies as named_companies, requested_version


class Expectation(BaseModel):
    metric: str
    year: int = Field(ge=2000, le=2099)
    quarter: int = Field(ge=1, le=4)
    expected: Literal["上升", "下降"]
    hypothesis: str = Field(min_length=1, max_length=160)


class Request(BaseModel):
    quarter_mode: Literal["single", "ttm", "annual", "ytd"] = "single"
    history_quarters: int = Field(default=1, ge=1, le=8)
    expectation: Expectation | None = None
    review_run: str | None = Field(default=None, min_length=1, max_length=128)
    joint: bool = False
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    quarter: int | None = Field(default=None, ge=1, le=4)
    adaptive_inquiry: bool = False
    full_report: bool = False
    memory: bool = True
    goal: str = Field(min_length=1, max_length=600)
    companies: list[str] = Field(min_length=1, max_length=4)
    years: list[int] = Field(min_length=1, max_length=4)
    basis: Literal["comparable", "original"] = "comparable"
    max_calls: int = Field(default=16, ge=1, le=80)
    seconds: float = Field(default=180, gt=0, le=900)
    tokens: int = Field(default=24000, ge=1, le=128000)
    window: int = Field(default=4000, ge=1, le=16000)
    thresholds: dict[str, float] = Field(default_factory=dict)
    industry: dict[str, dict[str, float]] = Field(default_factory=dict)


def enqueue(s, tool, company, year, topic="", priority=100, issue=None):
    key = f"{tool}/{company}/{year}/{topic}"
    if all(t["id"] != key for t in s["tasks"]):
        s["tasks"].append(
            dict(
                id=key,
                tool=tool,
                company=company,
                year=year,
                topic=topic,
                priority=priority,
                issue=issue,
                cost=1 if tool != "search" else 2,
                status="pending",
            )
        )


def initialize(session, req, collection):
    import re

    from .quarterly import resolve, setup

    quarter = resolve(req)
    pool = {item["name"]: item["tag"] for item in CHEMICAL_STOCK_POOL.values()}
    names = list(dict.fromkeys(req.companies))
    years = sorted(set(req.years), reverse=True)
    if (
        not session.strip()
        or not req.goal.strip()
        or set(names) - pool.keys()
        or set(named_companies(req.goal)) - set(names)
        or set(map(int, re.findall(r"20\d{2}", req.goal))) - set(years)
        or not all(2000 <= y <= 2099 for y in years)
        or "母公司" in req.goal
        or (not quarter and re.search("季度|半年|中报|[Qq][1-4]", req.goal))
        or requested_version(req.goal) not in ("default", req.basis)
    ):
        raise ValueError("请提供一致的企业、年度和合并年报口径")
    for limits in [req.thresholds, *req.industry.values()]:
        if set(limits) - DEFAULTS.keys() or any(v < 0 for v in limits.values()):
            raise ValueError("invalid scan threshold")
    s = dict(
        run_id=uuid.uuid4().hex,
        revision=0,
        session_id=session,
        collection=collection,
        goal=req.goal,
        companies=names,
        years=years,
        basis=req.basis,
        scope="合并",
        memory_enabled=req.memory,
        adaptive_inquiry=req.adaptive_inquiry,
        thresholds={
            c: {**DEFAULTS, **req.thresholds, **req.industry.get(pool[c], {})}
            for c in names
        },
        budget=dict(
            calls=req.max_calls,
            seconds=req.seconds,
            tokens=req.tokens,
            window=req.window,
        ),
        elapsed=0.0,
        input_tokens=0,
        output_tokens=0,
        contexts=[],
        tasks=[],
        calls=[],
        signals=[],
        index={},
        conflicts=[],
        gaps=[],
        status="ready",
        conclusion=None,
    )
    if quarter:
        setup(s, quarter, enqueue, req)
        return s
    from .research_focus import route

    s.update(route(s))
    from .research_binding import targets

    if metrics := targets(req.goal):
        s["targets"] = metrics
        s["focus"] = list(dict.fromkeys(metrics + list(s.get("focus", []))))
    if req.full_report:
        from .research_focus import NEEDS
        from .research_report import SECTIONS

        if len(names) != 1 or len(years) != 1 or req.basis != "comparable":
            raise ValueError("完整报告使用一家企业的单份可比年报")
        s.update(
            full_report=True,
            chapters=list(SECTIONS),
            route="research",
            needs=list(NEEDS),
            focus=list(dict.fromkeys(m for n in NEEDS.values() for m in n[4])),
        )
    if s["route"] == "direct":
        enqueue(s, "facts", names[0], years[0])
        return s
    for year in years:
        for c in names:
            for tool in ("reports", "facts", "compare", "scan"):
                enqueue(s, tool, c, year)
        if len(names) > 1:
            enqueue(s, "peers", names[0], year)
    return s


def local_policy(prompt):
    """Offline model substitute. Only selects references from the supplied context."""
    ctx = json.loads(prompt)
    if ctx["task"]["tool"] == "plan":
        return {
            "topics": list(dict.fromkeys(a["topic"] for a in ctx.get("signals", [])))[
                :2
            ]
        }
    return {
        "facts": [
            c["evidence_id"]
            for c in ctx.get("facts", [])
            if c.get("role") == "current" or c.get("disclosure_version") == "调整后"
        ][:8],
        "passages": [c["evidence_id"] for c in ctx.get("passages", [])][:5],
        "leads": [a["metric"] for a in ctx.get("signals", [])],
    }


class Research:
    def __init__(self, journal, pipeline, tokenizer=None, policy=local_policy):
        self.db = journal
        self.tools = FinanceTools(journal, pipeline)
        self.context = ContextEngine(journal, tokenizer)
        self.policy = policy

    def model_decisions(self):
        from .research_model import ModelPolicy

        return isinstance(self.policy, ModelPolicy)

    def create(self, session, req):
        if req.review_run:
            try:
                previous = self.db.load(session, req.review_run)
            except KeyError as exc:
                raise ValueError("未找到本会话的历史假设") from exc
            prior = previous.get("hypothesis")
            if (
                not prior
                or previous["status"] != "completed"
                or req.expectation
                or req.companies != previous["companies"]
                or not req.quarter
                or (req.years[0], req.quarter)
                <= (previous["years"][0], previous["quarter"])
            ):
                raise ValueError("需要同一企业、更晚季度及已完成的历史研究")
            req = req.model_copy(
                update={"expectation": Expectation.model_validate(prior)}
            )
        s = initialize(session, req, self.tools.p.COLLECTION_NAME)
        if req.review_run:
            s["review_run"] = req.review_run
        if s["route"] == "research":
            from .research_focus import seed

            seed(s, enqueue)
            if req.full_report:
                from .research_report import SECTIONS

                for topic, _ in SECTIONS.values():
                    if topic:
                        enqueue(
                            s,
                            "search",
                            req.companies[0],
                            req.years[0],
                            topic,
                            priority=90,
                        )
        self.db.save(s, "created")
        return s

    def decide(self, s, task):
        remaining = s["budget"]["tokens"] - s["input_tokens"] - s["output_tokens"]
        text, stats = self.context.build(s, task, min(s["budget"]["window"], remaining))
        if self.model_decisions():
            self.policy.remaining = remaining - (
                1400 if task["tool"] == "plan" else 2600
            )
        choice = self.policy(text)
        if self.model_decisions():
            stats.update(self.policy.client.last)

        if not isinstance(choice, dict):
            raise ValueError("invalid policy result")
        ctx = json.loads(text)
        for group in ("facts", "passages"):
            keys = {c["evidence_id"] for c in ctx.get(group, [])}
            if not isinstance(choice.get(group, []), list) or any(
                not isinstance(k, str) or k not in keys for k in choice.get(group, [])
            ):
                raise ValueError("unseen evidence")
        if not isinstance(choice.get("topics", []), list) or not all(
            isinstance(v, str) for v in choice.get("topics", [])
        ):
            raise ValueError("invalid topics")
        size = stats.pop("output_tokens", self.context.count(encode(choice)))
        if size + stats["input_tokens"] > remaining:
            raise ValueError("token_budget")
        s["contexts"].append(dict(task=task, **stats, output_tokens=size))
        s["input_tokens"] += stats["input_tokens"]
        s["output_tokens"] += size
        return choice

    def finish(self, s, stop):
        if s.get("quarter"):
            from .quarterly import finish

            return finish(self, s, stop)
        refs = {}
        if not stop and self.model_decisions():
            self.policy.steps = list(s.get("decisions", []))
        if s.get("route") == "direct":
            refs = {"facts": list(s["index"])}
        elif not stop:
            try:
                refs = self.decide(s, {"tool": "conclude"})
            except ValueError as exc:
                stop = (
                    "token_budget"
                    if str(exc).endswith("_budget")
                    else "invalid_decision"
                )
        if s.get("full_report") and any(
            t["tool"] == "facts" and t["status"] != "done" for t in s["tasks"]
        ):
            stop = stop or "annual_facts_failed"
        s["status"] = "stopped" if stop else "completed"
        s["stop_reason"] = stop
        if stop:
            refs = {
                "facts": [
                    k
                    for k, m in sorted(
                        s["index"].items(),
                        key=lambda pair: pair[1]["metric"] != "营业收入",
                    )
                    if m["evidence_type"] == "fact" and m["role"] == "current"
                ][:8],
                "passages": [
                    k for k, m in s["index"].items() if m["evidence_type"] == "passage"
                ][:5],
            }
        facts = []
        for key in refs.get("facts", []):
            if s["index"].get(key, {}).get("evidence_type") == "fact":
                c = self.db.read(s["session_id"], s["run_id"], key)
                facts.append(
                    {
                        k: c[k]
                        for k in (
                            "company",
                            "period",
                            "metric",
                            "value",
                            "unit",
                            "scope",
                            "disclosure_version",
                            "source",
                            "page_num",
                            "report_year",
                            "evidence_id",
                        )
                    }
                )
        passages = [k for k in refs.get("passages", []) if k in s["index"]]
        comparisons = []
        for call in s["calls"]:
            if call["tool"] not in ("compare", "peers"):
                continue
            for key in call["refs"]:
                item = s["index"][key]
                if item["metric"] not in (
                    "营业收入",
                    "净利润",
                    "经营活动产生的现金流量净额",
                    "同行净利率差",
                ):
                    continue
                if item["verification_status"] == "exact":
                    comparisons.append(self.db.read(s["session_id"], s["run_id"], key))
        leads = []
        for issue in s.get("issues", []):
            linked = list(
                dict.fromkeys(
                    k
                    for h in issue["candidates"]
                    for side in ("support", "counter")
                    for k in h[side]
                )
            )
            leads.append(
                dict(
                    **issue,
                    hypothesis=issue["name"] + "变化原因待核验",
                    disclosure_ids=linked,
                    assessment="方向性线索，因果未核验" if linked else "缺少直接解释",
                )
            )
        series = {}
        for key, m in s["index"].items():
            if m.get("role") == "current" and m["evidence_type"] == "fact":
                series.setdefault(m["company"], {}).setdefault(m["metric"], {})[
                    str(m["study_year"])
                ] = key
        s["conclusion"] = dict(
            **({"model_report": self.policy.report} if self.model_decisions() else {}),
            facts=facts,
            passages=passages,
            risk_leads=leads,
            annual_series=series,
            trend_ids=[
                k
                for k, m in s["index"].items()
                if k.startswith("compare/") and m["verification_status"] == "exact"
            ],
            unresolved_hypotheses=[
                dict(
                    company=a["company"],
                    year=a["year"],
                    hypothesis=h["hypothesis"],
                    missing=h["missing"],
                )
                for a in leads
                for h in a["candidates"]
                if h["missing"]
            ],
            analysis_ids=[
                k
                for k, m in s["index"].items()
                if m["evidence_type"] == "calculation" and k.startswith("scan/")
            ],
            conflicts=len(s["conflicts"]),
            comparisons=comparisons,
            research_status="incomplete"
            if stop or s["conflicts"] or s["gaps"]
            else "covered",
            inference=(
                "；".join(
                    f"{a['company']}{a['year']}年{a['name']}"
                    for a in leads
                    if a["signals"]
                )
                + "。以上仅为阈值触发的研究线索，需对照历史、同行及附注复核。"
            )
            if s["signals"]
            else (
                "证据或预算不足，无法完成筛查。"
                if stop or not facts
                else "现有可比证据未触发阈值，不能排除其他风险。"
            ),
            pending=list(
                dict.fromkeys(
                    s["gaps"]
                    + [
                        f"{v['company']}{v['year']}年{v['metric']}需确认披露版本"
                        for v in s["conflicts"]
                    ]
                    + [a["hypothesis"] for a in leads if not a["disclosure_ids"]]
                    + [t["id"] for t in s["tasks"] if t["status"] != "done"]
                )
            ),
        )

        if s.get("targets"):
            from .research_binding import delivery

            s["conclusion"]["bound_evidence"] = delivery(s, self.db)
        if s.get("route") == "direct":
            s["conclusion"]["inference"] = (
                "单项年报事实查询" if facts else "未找到可核验的单项事实"
            )
        if s.get("needs"):
            from .research_focus import gaps

            missing = gaps(s)
            uncited = [g for g in gaps(s, set(passages)) if g not in missing]
            conclusion = s["conclusion"]
            conclusion["evidence_gaps"] = dict(not_retrieved=missing, not_cited=uncited)
            conclusion["pending"].extend(g + "未检索到相关原文" for g in missing)
            conclusion["pending"].extend(
                g + "已检索到候选原文但未引用" for g in uncited
            )
            if missing or uncited:
                conclusion["research_status"] = "incomplete"

        if s.get("full_report") and not stop:
            from .research_report import build, render_report

            def read(key):
                return self.db.read(s["session_id"], s["run_id"], key)

            try:
                data = build(s, read)
            except ValueError as exc:
                s["conclusion"]["report_gap"] = str(exc)
            else:
                s["conclusion"]["report_markdown"] = render_report(s, data, [])

    def consume(self, s, t, result):
        c, y, tool = t["company"], t["year"], t["tool"]
        if tool == "quarter" and result.get("hypothesis"):
            s["hypothesis"] = result["hypothesis"]
        if tool == "detect_changes":
            from .change_research import follow_up

            follow_up(s, t, result.get("detection", {}), enqueue)
        cards = result.get("cards", [])
        if s.get("full_report"):
            shared = {}
            for card in cards:
                key = card["evidence_id"]
                prev = shared.get(key)
                if prev is None and key in s["index"]:
                    prev = self.db.read(s["session_id"], s["run_id"], key)
                if prev and prev != card:
                    # Legacy chunk offsets and recovered chapter titles can label the same passage.
                    if not (
                        card["evidence_type"] == "passage"
                        and any(
                            str(c.get("section")).startswith("Markdown 字符 ")
                            for c in (card, prev)
                        )
                        and dict(card, section=prev.get("section")) == prev
                    ):
                        raise ValueError("Evidence changed within run")
                    card = prev
                shared[key] = card
            cards = list(shared.values())
        if result.get("audit"):
            s.setdefault("table_audit", {})[t["id"]] = result["audit"]
        for i, calc in enumerate(result.get("calculations", [])):
            if any(key not in s["index"] for key in calc["inputs"]):
                raise ValueError("unknown calculation input")
            cards.append(
                dict(
                    evidence_id=f"{t['id']}#{i}",
                    company=c,
                    study_year=y,
                    report_year=y,
                    period=f"{y}年",
                    scope="合并",
                    disclosure_version=s["basis"],
                    evidence_type="calculation",
                    verification_status="exact"
                    if calc["value"] is not None
                    else "unverified",
                    **calc,
                )
            )
        gaps = result.get("gaps", [])
        s["gaps"].extend(f"{c}{y}年 {t['topic']} {g}" for g in gaps)
        s["conflicts"].extend(
            dict(company=c, year=y, **v) for v in result.get("conflicts", [])
        )
        s.setdefault("resolutions", []).extend(
            dict(company=c, year=y, **v) for v in result.get("resolutions", [])
        )
        if tool == "facts" and s.get("adaptive_inquiry") and s.get("targets"):
            from .research_binding import bind

            bound = bind({"facts": cards}, s["targets"], c, y)
            missing = [m for m, key in bound.items() if key in ("缺失", "冲突")]
            if missing:
                enqueue(
                    s, "note", c, y, "合并报表核对 " + " ".join(missing), priority=101
                )
        if tool == "reports":
            t["source"] = result["report"]
        if tool == "reports" and not result["report"]:
            for pending in s["tasks"]:
                if (
                    pending["company"] == c
                    and pending["year"] == y
                    and pending["status"] == "pending"
                    and pending["tool"] != "peers"
                ):
                    pending["status"] = "skipped"
        if tool == "scan":
            signals = result["signals"]
            s["signals"].extend(dict(company=c, year=y, **a) for a in signals)
            if self.model_decisions():
                return cards
            options = {a["topic"] for a in signals}
            if options:
                decision = self.decide(s, dict(tool="plan", company=c, year=y))
                topics = [v for v in decision.get("topics", []) if v in options][:2]
                if not topics:
                    topics = [signals[0]["topic"]]
            else:
                topics = ["主要经营风险"]
            from .research_questions import plan

            plan(s, c, y, signals, topics, enqueue)
            if s.get("full_report"):
                from .research_memory import follow_up

                follow_up(self.db, s, enqueue)
        if tool in ("search", "note"):
            from .research_questions import update

            update(s, t, cards, enqueue)
        return cards

    def verify_report(self, session, run_id, ask):
        """Explicit opt-in only. ask is supplied by the budgeted model caller."""
        from .research_probes import revise

        s = self.db.load(session, run_id)
        if "verification" in s:
            return s["verification"]
        if s["status"] != "completed" or not s["conclusion"].get("model_report"):
            raise ValueError("completed model report required")
        result = revise(
            s,
            s["conclusion"]["model_report"],
            lambda key: self.db.read(session, run_id, key),
            ask,
        )
        s["verification"] = result
        self.db.save(s, "report_verified")
        return result

    async def run(self, session, run_id, steps=None):
        s = self.db.load(session, run_id)
        if s["status"] in ("completed", "stopped"):
            return s
        if s["collection"] != self.tools.p.COLLECTION_NAME:
            raise ValueError("collection changed")
        if s.get("leased_until", 0) > time.time():
            raise StaleRun("already running")
        for task in s["tasks"]:
            if task["status"] == "running":
                task["status"] = "pending"  # only uncommitted reads are replayable
        start = time.monotonic()
        elapsed = s["elapsed"]
        limit = s["budget"]

        def update():
            s["elapsed"] = elapsed + time.monotonic() - start
            return limit["seconds"] - s["elapsed"]

        while True:
            task = max(
                (t for t in s["tasks"] if t["status"] == "pending"),
                key=lambda t: t.get("priority", 100) / t.get("cost", 1),
                default=None,
            )
            reason = None
            if update() <= 0:
                reason = "time_budget"
            elif task and len(s["calls"]) >= limit["calls"]:
                reason = "call_budget"
            elif s["input_tokens"] + s["output_tokens"] >= limit["tokens"]:
                reason = "token_budget"
            if (
                not reason
                and not task
                and self.model_decisions()
                and s.get("route") not in ("direct", "quarter")
                and len(s.get("decisions", [])) < (1 if s.get("needs") else 2)
                and s["index"]
                and len(s["calls"]) < limit["calls"]
            ):
                from .research_model import queue

                s["leased_until"] = time.time() + max(0, update()) + 1
                self.db.save(s, "planning")
                self.policy.steps = list(s.get("decisions", []))
                try:
                    decision = self.decide(
                        s, dict(tool="plan", round=len(s.get("decisions", [])) + 1)
                    )
                    added = queue(s, decision, enqueue)
                    if not added and self.policy.auto_repair:
                        from .research_probes import reflect

                        added = reflect(s, decision, enqueue)
                except Exception:
                    s["leased_until"] = 0
                    s["status"] = "paused"
                    update()
                    self.db.save(s, "decision_failed")
                    raise
                s.setdefault("decisions", []).append(decision)
                s["leased_until"] = 0
                self.db.save(s, "decision")
                if added:
                    continue
                if update() <= 0:
                    reason = "time_budget"
            if (
                not reason
                and not task
                and self.model_decisions()
                and self.policy.auto_repair
                and s.get("decisions")
            ):
                from .research_probes import reflect

                if reflect(s, s["decisions"][-1], enqueue):
                    self.db.save(s, "follow_up")
                    continue
            if reason or not task:
                self.finish(s, reason)
                update()
                self.db.save(s, s["status"])
                return s
            if steps == 0:
                s["status"] = "paused"
                self.db.save(s, "paused")
                return s
            s["status"] = "running"
            task["status"] = "running"
            s["leased_until"] = time.time() + max(0, update()) + 1
            self.db.save(s, task["id"])
            began = time.monotonic()
            cards = []
            stop = None
            try:
                result = await asyncio.wait_for(
                    self.tools.execute(s, task), timeout=max(0, update())
                )
                before = deepcopy(s)
                try:
                    cards = self.consume(s, task, result)
                except Exception:
                    s = before
                    task = next(t for t in s["tasks"] if t["id"] == task["id"])
                    raise
                for card in cards:
                    s["index"][card["evidence_id"]] = {
                        k: card.get(k)
                        for k in (
                            "company",
                            "metric",
                            "report_year",
                            "study_year",
                            "evidence_type",
                            "role",
                            "verification_status",
                            "adjustment_reason",
                            "card_type",
                            "scope",
                            "section",
                            "incomparable",
                            "conflict",
                        )
                    }
                    if card["evidence_type"] == "passage":
                        from .research_focus import NEEDS, detail_hits
                        import re

                        s["index"][card["evidence_id"]]["details"] = detail_hits(
                            s.get("needs", []), card.get("content") or ""
                        )

                        s["index"][card["evidence_id"]]["matches"] = [
                            n
                            for n in s.get("needs", [])
                            if re.search(NEEDS[n][3], card.get("content") or "")
                        ]
                from .research_focus import refresh_tables

                refresh_tables(s)
                task["status"] = "done"
            except asyncio.CancelledError:
                s["leased_until"] = 0
                task["status"] = "pending"
                s["status"] = "paused"
                update()
                self.db.save(s, "cancelled")
                raise
            except Exception as exc:
                task["status"] = "failed"
                task["error"] = type(exc).__name__
                s["gaps"].append(task["id"] + " " + task["error"])
                if task["tool"] == "search" and not isinstance(
                    exc, asyncio.TimeoutError
                ):
                    enqueue(s, "note", task["company"], task["year"], task["topic"])
                if isinstance(exc, asyncio.TimeoutError):
                    stop = "time_budget"
                elif str(exc) in ("context_budget", "token_budget"):
                    stop = "token_budget"
            s["calls"].append(
                dict(
                    **task,
                    seconds=round(time.monotonic() - began, 4),
                    refs=[c["evidence_id"] for c in cards],
                )
            )
            s["leased_until"] = 0
            update()
            self.db.save(s, task["status"], cards)
            if stop:
                self.finish(s, stop)
                self.db.save(s, stop)
                return s
            if steps is not None:
                steps -= 1
