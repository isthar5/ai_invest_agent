"""Annual viewpoint history derived from immutable run evidence."""

import json
import sqlite3
from contextlib import closing
from decimal import Decimal
from app.retrieval.financial import withheld
from app.retrieval.disclosure import usable

from .research_hypotheses import SEARCHES
from .research_questions import TOPICS, update
from .report_delivery import workspace


def history(db, s):
    with closing(sqlite3.connect(db.path)) as conn:
        rows = conn.execute(
            """
            SELECT run, json_extract(state,'$.years[0]'),json_extract(state,'$.goal')
            FROM research WHERE session=? AND run<>?
              AND json_extract(state,'$.status')='completed'
              AND json_extract(state,'$.full_report')=1
              AND json_extract(state,'$.annual_report.markdown') IS NOT NULL
              AND json_array_length(state,'$.companies')=1
              AND json_extract(state,'$.companies[0]')=?
              AND json_array_length(state,'$.years')=1
              AND json_extract(state,'$.years[0]')<?
              AND json_extract(state,'$.scope')=?
              AND json_extract(state,'$.basis')=?
            ORDER BY 2 DESC,run
        """,
            (
                s["session_id"],
                s["run_id"],
                s["companies"][0],
                s["years"][0],
                s["scope"],
                s["basis"],
            ),
        )
        return [dict(run=r, year=y, goal=g) for r, y, g in rows]


def baseline(options, requested=None):
    if requested:
        if not any(x["run"] == requested for x in options):
            raise KeyError(requested)
        return requested
    if options and (len(options) == 1 or options[0]["year"] != options[1]["year"]):
        return options[0]["run"]


def follow_up(db, s, enqueue):
    """Carry the prior report into the existing budgeted queue."""
    if (
        not s.get("full_report")
        or not s.get("memory_enabled", True)
        or not hasattr(db, "path")
        or "memory_review" in s
    ):
        return
    prior = baseline(history(db, s))
    s["memory_review"] = dict(run=prior)
    if not prior:
        return
    old = db.load(s["session_id"], prior)
    if old["annual_report"].get("delivery", {}).get("status") == "blocked":
        return
    if old.get("hypotheses") and carry(s, old, prior, enqueue):
        return
    for issue in sorted(
        old.get("issues", []), key=lambda x: x["priority"], reverse=True
    ):
        name = issue["name"]
        if name not in TOPICS:
            continue
        for h in issue["candidates"]:
            if not (h["support"] or h["counter"]):
                continue
            topic = TOPICS[name][3] if h["support"] else TOPICS[name][2]
            enqueue(s, "search", s["companies"][0], s["years"][0], topic, priority=25)
            s["memory_review"].update(topic=topic, hypothesis=h["hypothesis"])
            return


def carry(s, old, run, enqueue):
    """Load the prior report's hypotheses and search for both sides of each."""
    co, year = s["companies"][0], s["years"][0]
    s["memory"] = dict(
        run=run, year=old["years"][0], hypotheses=old["hypotheses"], tasks={}
    )
    left = SEARCHES
    for h in old["hypotheses"]:
        for topic in (h["search"], h["against"]):
            key = f"search/{co}/{year}/{topic}"
            fresh = not any(t["id"] == key for t in s["tasks"])
            if fresh and not left:
                continue
            enqueue(s, "search", co, year, topic, priority=30)
            tasks = s["memory"]["tasks"].setdefault(h["id"], [])
            if key not in tasks:
                tasks.append(key)
            left -= fresh
    return True


def snapshot(db, s, tracked):
    company, year = s["companies"][0], s["years"][0]
    with closing(sqlite3.connect(db.path)) as conn:
        bank = {
            key: json.loads(card)
            for key, card in conn.execute(
                "SELECT id,card FROM evidence JOIN research USING(run) "
                "WHERE session=? AND run=?",
                (s["session_id"], s["run_id"]),
            )
        }
    read = bank.__getitem__

    report = workspace(s, read)
    quality = report["quality"]["status"]
    if quality == "blocked":
        return {}, {}, quality
    issues = []
    for name in sorted(tracked):
        if name not in TOPICS:
            continue
        issues.append(
            dict(
                company=company,
                year=year,
                name=name,
                seen=[],
                candidates=[
                    dict(
                        hypothesis=x.split("|")[0] + pos.split("|")[0],
                        support=[],
                        counter=[],
                    )
                    for x, pos, _ in TOPICS[name][-1]
                ],
            )
        )
    passages = []
    for key in s["index"]:
        c = read(key)
        if (
            c.get("evidence_type") == "passage"
            and c.get("company") == company
            and c.get("report_year") == year
            and c.get("study_year") == year
            and c.get("scope") in ("合并", None, "")
            and not c.get("conflict")
            and not c.get("incomparable")
            and c.get("evidence_id") == key
        ):
            passages.append(c)
    # No task issue set: reuse the same detector without scheduling any tools.
    update(
        dict(issues=issues), dict(topic="", company=company, year=year), passages, None
    )
    views = {}
    for issue in issues:
        for h in issue["candidates"]:
            item = {"pending": []}
            for side in ("support", "counter"):
                item[side] = [
                    dict(
                        id=k,
                        page=read(k).get("page_num"),
                        section=read(k).get("section"),
                        run=s["run_id"],
                        text=withheld(read(k)["content"]),
                    )
                    for k in h[side]
                ]
                for clue in item[side]:
                    if not usable(read(clue["id"])):
                        item["pending"].append(dict(clue, direction=side))
                item[side] = [v for v in item[side] if usable(read(v["id"]))]
            item["status"] = (
                "线索冲突"
                if item["support"] and item["counter"]
                else "有支持线索"
                if item["support"]
                else "有反证线索"
                if item["counter"]
                else "未核实"
            )
            views[issue["name"], h["hypothesis"]] = item
    facts = {
        (c["metric"], c["period"]): dict(c, id=k) for k, c in report["inputs"].items()
    }
    return views, facts, quality


def timeline(db, s, requested=None):
    options = history(db, s)
    prior = baseline(options, requested)
    old = db.load(s["session_id"], prior) if prior else {}

    def topics(state):
        return {
            i["name"]
            for i in state.get("issues", [])
            if i["company"] == s["companies"][0] and i["year"] == state["years"][0]
        }

    now_topics = topics(s)
    old_topics = topics(old)
    before, original, grade = snapshot(db, old, old_topics) if old else ({}, {}, None)
    current, facts, status = snapshot(db, s, now_topics | old_topics)
    views = []
    for (name, h), value in current.items():
        prev = before.get((name, h))
        change = "首次跟踪"
        if prev:
            if not value["support"] and not value["counter"]:
                change = "本期未核实"
            elif value["counter"] and not prev["counter"]:
                change = "新增反证线索"
            elif value["support"] and not prev["support"]:
                change = "新增支持线索"
            elif value["status"] != prev["status"]:
                change = "线索变化"
            else:
                change = "方向一致"
        views.append(
            dict(topic=name, hypothesis=h, previous=prev, current=value, change=change)
        )
    differences = []
    for key, first in original.items():
        second = facts.get(key)
        if not second:
            continue
        if (
            Decimal(first["yuan"]) != Decimal(second["yuan"])
            or first["disclosure_version"] != second["disclosure_version"]
        ):
            differences.append(dict(previous=first, current=second))
    resolutions = {
        (v["company"], v["year"], v["metric"], v["period"]): v
        for v in s.get("resolutions", [])
    }
    for d in differences:
        v = resolutions.get(
            (
                s["companies"][0],
                s["years"][0],
                d["current"]["metric"],
                d["current"]["period"],
            )
        )
        if v:
            d.update(reason=v.get("reason"), method=v.get("method"))
    memory = s.get("memory") or {}
    if memory.get("run") != prior or status == "blocked" or grade == "blocked":
        memory = {}
    earlier = old.get("annual_report", {}).get("evidence", {})
    hypotheses = [
        dict(
            **{
                k: r[k]
                for k in (
                    "id",
                    "period",
                    "statement",
                    "question",
                    "expect",
                    "status",
                    "note",
                    "open",
                    "side",
                )
            },
            observations=[
                dict(
                    metric=o["metric"],
                    expected=o["direction"],
                    observed=o["observed"],
                    key=o["key"],
                )
                for o in r["observations"]
            ],
            support=r["support"],
            counter=r["counter"],
            previous=[
                dict(
                    key=k,
                    content=earlier[k]["content"],
                    page=earlier[k].get("page_num"),
                    kind=earlier[k]["kind"],
                )
                for k in r["evidence"]
                if k in earlier
            ],
        )
        for r in memory.get("review", [])
    ]
    return dict(
        options=options,
        baseline=prior,
        year=s["years"][0],
        previous_quality=grade,
        quality=status,
        views=views,
        differences=differences,
        review=s.get("memory_review"),
        hypotheses=hypotheses,
        memory=dict(
            run=memory.get("run"),
            year=memory.get("year"),
            searches=sum(len(v) for v in memory.get("tasks", {}).values()),
            error=memory.get("review_error"),
        ),
    )
