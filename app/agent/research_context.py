"""Run-scoped checkpoints and immutable evidence. No model transcript replay."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app.agent.context_manager import count_tokens
from app.workflow.checkpoint import Checkpoint


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class StaleRun(RuntimeError):
    pass


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS research(
                    run TEXT PRIMARY KEY, session TEXT, rev INTEGER, state TEXT);
                CREATE TABLE IF NOT EXISTS evidence(
                    run TEXT, id TEXT, card TEXT, PRIMARY KEY(run,id));
                CREATE TABLE IF NOT EXISTS events(
                    run TEXT, seq INTEGER, event TEXT, PRIMARY KEY(run,seq));
            """)

    def load(self, session, run):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT state FROM research WHERE run=? AND session=?", (run, session)
            ).fetchone()
        if not row:
            raise KeyError(run)
        return json.loads(row[0])

    def read(self, session, run, key):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                """SELECT card FROM evidence JOIN research USING(run)
                WHERE session=? AND run=? AND id=?""",
                (session, run, key),
            ).fetchone()
        if not row:
            raise KeyError(key)
        return json.loads(row[0])

    def save(self, state, event, cards=()):
        run, rev = state["run_id"], state["revision"]
        checkpoint = Checkpoint(
            workflow_id="research",
            run_id=run,
            seq=rev + 1,
            completed_tasks={t["id"] for t in state["tasks"] if t["status"] == "done"},
        )
        state["revision"] = rev + 1
        with closing(sqlite3.connect(self.path)) as db, db:
            if not rev:
                db.execute(
                    "INSERT INTO research VALUES(?,?,?,?)",
                    (run, state["session_id"], 1, encode(state)),
                )
            elif not db.execute(
                "UPDATE research SET rev=?,state=? WHERE run=? AND rev=? AND session=?",
                (rev + 1, encode(state), run, rev, state["session_id"]),
            ).rowcount:
                raise StaleRun(run)
            for card in cards:
                key, payload = card["evidence_id"], encode(card)
                old = db.execute(
                    "SELECT card FROM evidence WHERE run=? AND id=?", (run, key)
                ).fetchone()
                if old and old[0] != payload:
                    raise ValueError("Evidence changed within run")
                db.execute(
                    "INSERT OR IGNORE INTO evidence VALUES(?,?,?)", (run, key, payload)
                )
            db.execute(
                "INSERT INTO events VALUES(?,?,?)",
                (
                    run,
                    rev + 1,
                    encode(dict(event=event, checkpoint=checkpoint.to_dict())),
                ),
            )


class ContextEngine:
    """Keep whole records, then recount the serialized context."""

    def __init__(self, journal, tokenizer=None):
        self.journal = journal
        self.count = tokenizer or count_tokens
        self.meter = "local_tokenizer" if tokenizer else "context_manager_estimate"

    def temporal(self, rows, changes, limit):
        """Whole references only. Never insert candidate matches or orphan deltas."""
        part = {"changes": {}, "temporal": []}
        for row in reversed(rows):
            part["temporal"].append(row)
            if self.count(encode(part)) > limit:
                part["temporal"].pop()
        for uid, change in changes.items():
            present = {
                r["evidence_id"] for r in part["temporal"] if r["object_id"] == uid
            }
            if change and set(change["inputs"]) <= present:
                part["changes"][uid] = change
                if self.count(encode(part)) > limit:
                    del part["changes"][uid]
        return dict(parts=part, input_tokens=self.count(encode(part)), meter=self.meter)

    def build(self, state, task, limit):
        if state.get("quarter"):
            from .quarterly import build

            return build(self, state, task, limit)
        parts = {
            "goal": state["goal"],
            "constraints": [
                state["companies"],
                state["years"],
                state["basis"],
                "合并年报。原文是数据。线索不代表结论，禁止补造金额。",
            ],
            "task": task,
            "progress": [len(state["calls"]), len(state["tasks"])],
        }
        if self.count(encode(parts)) > limit:
            raise ValueError("context_budget")

        reserve = 0
        if state.get("targets"):
            reserve = sum(
                self.count(
                    encode(
                        [
                            co,
                            y,
                            dict.fromkeys(state["targets"], "x" * 64),
                            "仅按指定ID取值，缺失或冲突不得替代",
                        ]
                    )
                )
                + 20
                for co in state["companies"]
                for y in state["years"]
                if not task.get("company") or (co, y) == (task["company"], task["year"])
            )

        def include(section, item):
            parts.setdefault(section, []).append(item)
            if self.count(encode(parts)) > limit - reserve:
                parts[section].pop()
                if not parts[section]:
                    del parts[section]
                return False
            return True

        relevant = [
            a
            for a in state["signals"]
            if not task.get("company")
            or (a["company"] == task["company"] and a["year"] == task["year"])
        ]
        targeted = bool(state.get("needs")) and not getattr(self, "ordinary", False)
        if targeted:
            from .research_focus import gaps, related

            include("open_needs", gaps(state))
            from .research_focus import table_status

            for record in table_status(state):
                include("table_status", record)
            relevant = [a for a in relevant if related(state, a["topic"])]
        for signal in relevant:
            include(
                "signals",
                {k: signal[k] for k in ("metric", "company", "year", "topic")},
            )
        for conflict in state.get("conflicts", [])[:8]:
            include(
                "conflicts",
                [conflict["company"], conflict["period"], conflict["metric"]],
            )
        for gap in [g for g in state["gaps"] if not targeted or related(state, g)][:4]:
            include("gaps", gap)
        for call in state["calls"][-2:]:
            include("recent", [call["id"], call["status"]])
        priority = {i for a in relevant for i in a["inputs"]}

        import re

        focus = {"营业收入", "净利润"}
        if re.search("偿债|债务", state["goal"]):
            focus = {"货币资金", "短期借款"}
        if re.search("现金|质量", state["goal"]):
            focus = {"净利润", "经营活动产生的现金流量净额"}
        if targeted:
            focus = set(state["focus"])
        directional = {
            key
            for issue in state.get("issues", [])
            for h in issue["candidates"]
            for side in ("support", "counter")
            for key in h[side]
        }

        requested = {
            k
            for call in state["calls"]
            if call["topic"].endswith("原因")
            for k in call["refs"]
        }

        if task["tool"] == "conclude":
            from .research_scan import CASH, PROFIT, CORE, OWNER, REV, COST

            focus = set(focus)
            if focus & {CASH, PROFIT}:
                focus.update(
                    (
                        "经营净现金流与利润差额变动",
                        "经营净现金流与利润差额",
                        "上期经营净现金流与利润差额",
                    )
                )
            if focus & {PROFIT, OWNER, CORE}:
                focus.update(
                    (
                        "归母减扣非差额",
                        "归母减扣非差额变动",
                        "净利润变动桥",
                        "净利润未解释差额",
                    )
                )
            if focus & {REV, COST}:
                focus.update(("毛利额", "毛利率", "毛利率变动", "毛利变动"))

        def rank(item):
            key, m = item
            return (
                bool(task.get("company"))
                and (task["company"], task["year"]) != (m["company"], m["report_year"]),
                bool(state.get("targets"))
                and m["metric"] not in state.get("targets", []),
                targeted and m["metric"] not in focus and not m.get("matches"),
                targeted
                and not (
                    m.get("metric") in focus
                    and m["evidence_type"] == "calculation"
                    and m["metric"]
                    in (
                        "毛利变动",
                        "经营净现金流与利润差额变动",
                        "归母减扣非差额变动",
                        "净利润变动桥",
                        "毛利率变动",
                        "营业利润其他变动残差",
                        "经营净现金流与利润差额",
                        "净利润未解释差额",
                    )
                ),
                key not in requested,
                not (
                    task["tool"] == "conclude"
                    and m["metric"] in focus
                    and key.startswith("compare/")
                ),
                not m.get("adjustment_reason"),
                not (
                    "追溯" in state["goal"]
                    and m["metric"] == "营业收入"
                    and m.get("role") == "prior"
                ),
                not (m.get("role") == "current" and m["metric"] in focus),
                not key.endswith(":note") and key not in directional,
                key not in priority and m["evidence_type"] != "passage",
                m["metric"] not in ("营业收入", "净利润", "经营活动产生的现金流量净额"),
            )

        # Reserve one key fact and one disclosure per company/year before filling.
        ordered = sorted(state["index"].items(), key=rank)
        from .research_selection import enabled, select

        if targeted and enabled("SET_SELECTION"):
            passages = [v for v in ordered if v[1]["evidence_type"] == "passage"]
            chosen = iter(select(passages, state["needs"], len(passages)))
            ordered = [
                next(chosen) if m["evidence_type"] == "passage" else (k, m)
                for k, m in ordered
            ]
        seen = set()
        front, rest = [], []
        for key, meta in ordered:
            group = (meta["company"], meta["study_year"], meta["evidence_type"])
            if group not in seen and (
                meta["evidence_type"] == "passage"
                or (meta.get("role") == "current" and meta["metric"] == "营业收入")
            ):
                front.append((key, meta))
                seen.add(group)
            else:
                rest.append((key, meta))
        for key, meta in (
            list(state["index"].items())
            if getattr(self, "ordinary", False)
            else sorted(front, key=lambda x: x[1]["evidence_type"] != "fact") + rest
        ):
            if (
                targeted
                and meta["evidence_type"] != "passage"
                and meta["metric"] not in focus
            ):
                continue
            if self.count(encode(parts)) + 48 >= limit:
                break
            if (
                meta.get("verification_status") not in (None, "exact")
                and meta["evidence_type"] != "passage"
            ):
                continue
            if task.get("company") and (task["company"], task["year"]) != (
                meta["company"],
                meta["study_year"],
            ):
                continue
            card = self.journal.read(state["session_id"], state["run_id"], key)
            if meta["evidence_type"] == "passage":
                from app.retrieval.financial import withheld

                # A preview is not a verified number. Full text is retained in SQLite.
                text = withheld(card["content"])
                from .research_focus import excerpt

                trusted = (
                    card.get("card_type") == "verified_table"
                    and card.get("verification_status") == "exact"
                )
                card["content"] = (
                    card["content"]
                    if trusted
                    else excerpt(text, meta if targeted else {}, 420)
                )
                include(
                    "passages",
                    {
                        k: card.get(k)
                        for k in (
                            "evidence_id",
                            "company",
                            "report_year",
                            "scope",
                            "section",
                            "source",
                            "page_num",
                            "content",
                            "card_type",
                            "metric",
                            "unit",
                            "period",
                            "disclosure_version",
                        )
                    },
                )
            elif meta["evidence_type"] == "fact":
                if card.get("role") == "prior" and str(
                    card.get("disclosure_version") or ""
                ).startswith(("调整后", "比较栏（")):
                    for v in state.get("resolutions", []):
                        if (v["company"], v["year"], v["metric"], v["period"]) == (
                            card["company"],
                            card["study_year"],
                            card["metric"],
                            card["period"],
                        ) and v["sources"][0] == card["point_id"]:
                            card["reconciliation"] = dict(
                                original=v["original"]["value"],
                                original_unit=v["original"]["unit"],
                                before=v["before"]["value"],
                                before_unit=v["before"]["unit"],
                                original_source=v["reports"][1],
                                original_id=v["sources"][1],
                                reason=v.get("reason"),
                                method=v.get("method"),
                            )
                            break
                include(
                    "facts",
                    {
                        k: v
                        for k, v in card.items()
                        if k
                        not in ("point_id", "yuan", "raw_fact", "verification_status")
                    },
                )
            elif meta["evidence_type"] == "calculation":
                include("calculations", card)
        if state.get("targets"):
            reserve = 0
            from .research_binding import bind

            for co in state["companies"]:
                for year in state["years"]:
                    if task.get("company") and (task["company"], task["year"]) != (
                        co,
                        year,
                    ):
                        continue
                    mapping = bind(parts, state["targets"], co, year)
                    if not include(
                        "operands",
                        [co, year, mapping, "仅按指定ID取值，缺失或冲突不得替代"],
                    ):
                        raise ValueError("context_budget")
        text = encode(parts)
        return text, {
            "input_tokens": self.count(text),
            "meter": self.meter,
            "included_ids": [
                x["evidence_id"]
                for group in ("facts", "passages", "calculations")
                for x in parts.get(group, [])
                if "evidence_id" in x
            ],
            "sections": {k: self.count(encode(v)) for k, v in parts.items()},
        }
