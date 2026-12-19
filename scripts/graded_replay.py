"""Paired replay of baseline and graded analysis using the same source cards."""

import argparse
import json
from types import SimpleNamespace
from pathlib import Path
from decimal import Decimal
from scripts.attribution_replay import (
    cases,
    extracts,
    FREE,
    read,
    Client,
    append,
    compute,
    context,
)
from app.agent.research_claims import graded
from app.agent.research_analysis import analyze


def all_cases(w):
    yield from cases(w)
    for company in json.loads((w / "m658/new.json").read_text(encoding="utf-8-sig")):
        yield from extracts(company)


def run(w, budget):
    out = w / "m658"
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
    for i, (q, cards, a, extra) in enumerate(all_cases(w), 1):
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

        baseline = ask(f"A{i}", FREE, ctx)
        facts = []
        for k, c in bank.items():
            if (
                k == "C1"
                or c.get("verification_status") != "exact"
                or c.get("evidence_type") != "fact"
                or c.get("unit") != "元"
                or c.get("scope") != "合并"
                or c["company"] != left["company"]
                or c.get("report_year") != left["report_year"]
            ):
                continue
            for off, role in enumerate(("current", "prior")):
                if c.get("period") == str(left["report_year"] - off) + "年":
                    facts.append(dict(c, evidence_id=k, role=role, yuan=c["value"]))
        ctx["computed"] = analyze(facts)[0]
        for k, c in bank.items():
            if c.get("card_type") == "verified_table":
                import re

                m = re.search(
                    r"经营现金流-净利润（本期、上期）=([-0-9.]+)/([-0-9.]+)",
                    c.get("content", ""),
                )
                if m:
                    x, y = map(Decimal, m.groups())
                    ctx["computed"].append(
                        dict(
                            metric="现金流与净利润差额变动",
                            value=str(x - y),
                            unit="元",
                            inputs=[k],
                            direction="扩大"
                            if abs(x) > abs(y)
                            else "缩小"
                            if abs(x) < abs(y)
                            else "持平",
                        )
                    )
        raw = ask(
            f"B{i}",
            FREE.split("只返回JSON")[0]
            + """引用预计算结果说明方向，不要自行填写金额。管理层披露单列，无需证明定量贡献。区别利润表桥接和经营背景，注明推断限制与反证。仅返回JSON {"claims":[{"kind":"管理层解释或事实或推断或待验证","text":"单条中文结论","refs":["E1"]}]}，合计150字以内。""",
            ctx,
        )
        final = [
            graded(r, bank)
            if r.get("refs") and all(k in bank for k in r["refs"])
            else dict(kind="待验证", text="引文缺失")
            for r in raw["claims"]
        ]
        results.append(
            dict(
                q=q, delta=lock["delta"], A=baseline, B=final, computed=ctx["computed"]
            )
        )
        print(i, lock["delta"], len(final), flush=True)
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
