"""Six paired attribution cases. Annual extracts and responses stay outside git."""

import json
import argparse
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from scripts.generation_replay import read, context, library, render
from scripts.grounded_replay import FREE, BOUND, bind, compute, PROMPT
from app.agent.research_claims import typed
from app.agent.research_selection import terms
from scripts.research_live import Client, append

TYPED = (
    PROMPT
    + """只返回JSON {"claims":[{"id":"H1","type":"operating","kind":"管理层解释","text":"短句","refs":["C1","E1"],"depends":[],"counter":[],"alternatives":[]}]}。最多三条，注明财务指标与方向。operating经营原因必须引用变动额C1和直接披露，accounting会计桥接须有计算，fact原文事实，judgment推断，risk未决风险。不要写数字。区分会计差额与经营原因。counter只列直接反证ID，alternatives列可能的其他解释。"""
)


def cases(w):
    d = library(w / "m653b-live/journal.db", w / "m65-live/snapshot.tmp")
    prev = {r["id"]: r["answer"] for r in read(w / "m655/A/answers.jsonl")}
    for i, r in enumerate(read(w / "m654/extra.jsonl")[16:20], 17):
        ids = next(
            x["ids"] for x in r["runs"] if x["budget"] == 4096 and x["strategy"] == "A"
        )
        yield (
            r["query"],
            [d[k] for k in ids],
            prev[f"{i}-4096"],
            [d[k] for k in r["pool"] if k not in ids and d[k].get("content")],
        )
    new = json.loads((w / "m657/new.json").read_text(encoding="utf-8-sig"))
    yield from extracts(new)


def extracts(new):
    year = new["year"]
    for metric, x, y, line, q in new["items"]:
        base = dict(
            company=new["company"], report_year=year, source=new["source"], scope="合并"
        )
        cards = [
            dict(
                base,
                metric=metric,
                value=v,
                unit="元",
                period=f"{year - i}年",
                disclosure_version="比较栏" if i else "原始披露",
                verification_status="exact",
                evidence_type="fact",
            )
            for i, v in enumerate([x, y])
        ]
        cards.extend(dict(base, content=row[3]) for row in new["items"])
        yield (
            f"{new['company']}{year}年{metric}同比差额。" + q,
            cards,
            dict(left="E1", right="E2"),
            [],
        )


def run(w, budget):
    out = w / "m657"
    path = out / "raw.jsonl"
    saved = {r["key"]: r["answer"] for r in read(path)}
    api = (
        Client(
            SimpleNamespace(
                out=out,
                config=Path.home() / ".cheminvest/deepseek.json",
                budget=budget,
                window=16000,
            )
        )
        if budget
        else None
    )

    def ask(key, system, ctx):
        if key in saved:
            return saved[key]
        if not api:
            raise ValueError("offline response missing")
        api.run = key
        answer = api.ask(system, ctx, True, len)
        append(path, dict(key=key, answer=answer))
        return answer

    results = []
    for i, (q, cards, a, extra) in enumerate(cases(w), 1):
        bank = {f"E{j}": c for j, c in enumerate(cards, 1)}
        lock = compute(a, bank)
        ctx = context(q, list(bank), bank)
        ctx["locked"] = lock
        left = bank[lock["left"]]
        change = left["metric"] == bank[lock["right"]]["metric"]
        bank["C1"] = dict(
            left,
            formula="current - base" if change else "left - right",
            inputs=[lock["left"], lock["right"]],
            value=lock["delta"],
        )
        ctx["evidence"]["C1"] = (
            left["metric"]
            + " "
            + bank["C1"]["formula"]
            + " "
            + str(lock["delta"])
            + "元"
        )
        first = ask(f"A{i}", FREE, ctx)
        strict = bind(ask(f"B{i}", BOUND, ctx), ctx["evidence"])
        rows = ask(f"C{i}", TYPED, ctx)["claims"]

        def check(rows):
            for row in rows:
                row.setdefault("kind", "推断")
                if any(k not in bank for k in row["refs"]):
                    row["kind"] = "待验证"
                    row["refs"] = [k for k in row["refs"] if k in bank]
            return typed(rows, bank)

        c, graph = check(rows)
        bad = [j for j, node in enumerate(graph.values()) if not node["valid"]]
        added = []
        final = c
        final_graph = graph
        if bad:
            query = terms(
                q + " 反证 其他原因 " + " ".join(rows[j]["text"] for j in bad)
            )
            for card in sorted(extra, key=lambda x: -len(terms(render(x)) & query)):
                if (
                    card.get("company") == left["company"]
                    and card.get("report_year") == left["report_year"]
                ):
                    k = f"P{len(added) + 1}"
                    ctx["evidence"][k] = render(card)[:450]
                    bank[k] = dict(card, content=ctx["evidence"][k])
                    added.append(k)
                    if len(added) == 2:
                        break
            ctx["repair"] = [
                dict(claim=rows[j], issues=list(graph.values())[j]["limits"])
                for j in bad
            ]
            patch = ask(
                f"D{i}", TYPED + "只修复repair中的条目，保留id，寻找反证。", ctx
            )["claims"]
            fixes = {x["id"]: x for x in patch}
            final, final_graph = check(
                [fixes.get(r["id"], r) if j in bad else r for j, r in enumerate(rows)]
            )
        results.append(
            dict(
                q=q,
                locked=lock,
                A=first,
                B=strict,
                C=c,
                D=final,
                final_graph=final_graph,
                graph=graph,
                added=added,
                evidence=ctx["evidence"],
            )
        )
        print(i, lock["delta"], bad, added, flush=True)
    (out / "paired.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8"
    )
    if api:
        api.http.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("--budget", type=Decimal)
    a = p.parse_args()
    run(a.root, a.budget)
