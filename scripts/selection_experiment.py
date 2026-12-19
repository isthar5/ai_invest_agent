"""Fixed-pool offline comparison. Inputs and raw evaluation outputs stay local."""

import argparse
import json
import sqlite3
import time
from contextlib import closing
from decimal import Decimal
from pathlib import Path
import numpy as np
from tokenizers import Tokenizer
from app.agent.research_selection import order_pool, pack, terms
from app.retrieval.reranker import Reranker
from app.retrieval.embedder import _load_dense_model
from app.retrieval.financial import withheld


def library(db_path, snapshot):
    docs = {}
    with closing(
        sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        for (raw,) in db.execute("SELECT card FROM evidence ORDER BY id"):
            c = json.loads(raw)
            if c["evidence_type"] in ("fact", "passage"):
                docs[c["evidence_id"]] = c
    # Original filings and parent statement distractors are real annual cells.
    for r in json.loads(snapshot.read_text(encoding="utf8")):
        if r["type"] != "facts":
            continue
        section = r["section"]
        if not (section.startswith("母公司") or section == "主要会计数据"):
            continue
        for cell in r["facts"]:
            if cell["period"] != str(r["year"]) + "年" or not cell.get("value"):
                continue
            key = "|".join(
                map(
                    str,
                    (r["source"], section, r["metric"], cell["period"], cell["value"]),
                )
            )
            if any(
                c.get("source") == r["source"]
                and c.get("section") == section
                and c.get("metric") == r["metric"]
                and c.get("period") == cell["period"]
                for c in docs.values()
            ):
                continue
            docs[key] = dict(
                company=r["company"],
                report_year=r["year"],
                study_year=r["year"],
                section=section,
                source=r["source"],
                metric=r["metric"],
                period=cell["period"],
                value=cell["value"],
                unit=cell["unit"],
                scope="母公司" if section.startswith("母公司") else "合并",
                disclosure_version="原始披露",
                verification_status="source_cell",
                evidence_type="fact",
            )
    return docs


def render(c):
    fields = (
        "company",
        "report_year",
        "scope",
        "section",
        "metric",
        "period",
        "value",
        "unit",
        "disclosure_version",
        "source",
        "page_num",
    )
    text = " ".join(str(c[k]) for k in fields if c.get(k) is not None)
    body = c.get("content", "")
    return (
        text
        + "\n"
        + (body if c.get("card_type") == "verified_table" else withheld(body))
    )


def candidate_pool(query, docs, ranker, vectors):
    # Query-only prefilter, no expected IDs/amounts or compatibility labels.
    tokens = terms(query)
    names = {
        c["metric"] for c in docs.values() if c.get("metric") and c["metric"] in query
    }

    def relevance(k):
        c = docs[k]
        return len(tokens & c["terms"]) + 4 * (c.get("metric") in names)

    keys = sorted(docs, key=lambda k: (-relevance(k), k))[:48]
    ranked = ranker.rerank(
        query, [(k, {"metadata": {"text": docs[k]["text"]}}) for k in keys]
    )
    if any(m["reranker"] == "lexical" for _, m in ranked):
        raise RuntimeError("BGE required")
    pool = []
    for k, m in ranked:
        c = docs[k]
        pool.append(
            (
                k,
                dict(
                    c,
                    score=m["rerank_score"],
                    matches=[n for n in names if n in c["text"]],
                ),
            )
        )
    return pool, sorted(names), np.stack([vectors[k] for k, _ in pool])


def evaluate(selected, gold, conflicts, trust):
    keys = {k for k, _ in selected}
    hits = [bool(keys.intersection(ids)) for ids in gold]
    bad = keys & conflicts
    labels = [
        (c["company"], c.get("section"), c.get("metric"), c.get("period"))
        for _, c in selected
    ]
    return dict(
        covered=sum(hits),
        required=len(gold),
        complete=int(all(hits)),
        conflict=int(bool(bad)),
        bad_cards=len(bad),
        cards=len(keys),
        kept=len(keys & trust),
        trusted=len(trust),
        redundant=len(labels) - len(set(labels)),
        tokens=sum(c["tokens"] for _, c in selected),
    )


def calculate(selected, task):
    """Execute one specified subtraction and direction test. Abstain on ambiguity."""
    values = []
    for co, metric, period in task.get("operands", []):
        candidates = {
            Decimal(c["value"])
            for _, c in selected
            if (c.get("company"), c.get("metric"), c.get("period"))
            == (co, metric, period)
            and c.get("evidence_type") == "fact"
            and c.get("unit") == "元"
            and c.get("compatibility") != "unknown"
            and c.get("verification_status") == "exact"
        }
        if len(candidates) != 1:
            return None
        values.append(candidates.pop())
    if len(values) != 2:
        return None
    actual = values[0] - values[1]
    target = Decimal(task["expected"])
    return [
        int(actual == target),
        int((actual > 0) - (actual < 0) == (target > 0) - (target < 0)),
    ]


def run(args):
    docs = library(args.journal, args.snapshot)
    model = _load_dense_model()
    tok = Tokenizer.from_str(model.model.tokenizer.to_str())
    tok.no_padding()
    tok.no_truncation()
    for c in docs.values():
        text = render(c)
        c.update(
            text=text,
            terms=terms(text),
            tokens=len(tok.encode(text, add_special_tokens=False).ids) + 2,
        )
    matrix = np.asarray(list(model.embed([c["text"] for c in docs.values()])))
    matrix /= np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-9)
    vectors = dict(zip(docs, matrix))
    ranker = Reranker()
    if ranker.model is None:
        raise RuntimeError("Missing BGE")
    with args.output.open("x", encoding="utf8") as file:
        for i, t in enumerate(json.loads(args.tasks.read_text(encoding="utf8"))):
            q = t["query"]
            pool, names, vec = candidate_pool(q, docs, ranker, vectors)
            request = dict(t["request"], needs=names)
            # Reference matching is deliberately separate from the four rankers.
            gold = [
                [
                    k
                    for k, c in docs.items()
                    if all(c.get(f) == v for f, v in want.items())
                ]
                for want in t["gold"]
            ]
            if not all(gold):
                raise ValueError((i, [w for w, g in zip(t["gold"], gold) if not g]))
            conflicts = {
                k
                for k, c in pool
                if c["evidence_type"] == "fact"
                and (
                    c["scope"] != "合并"
                    or c["company"] not in request["companies"]
                    or c["period"] not in request["periods"]
                    or c["unit"] != "元"
                    or c["report_year"] not in request["reports"]
                    or c.get("incomparable")
                    or c.get("disclosure_version") == "调整前"
                )
            }
            trust = {
                k
                for k, c in pool
                if k not in conflicts
                and c.get("verification_status") == "exact"
                and c.get("company") in request["companies"]
                and c.get("report_year") in request["reports"]
            }
            row = dict(
                id=i,
                query=q,
                pool=[k for k, _ in pool],
                gold=gold,
                available=evaluate(pool, gold, conflicts, trust),
                runs=[],
            )
            for strategy in "ABCD":
                start = time.perf_counter()
                ordered = order_pool(pool, strategy, request, vec)
                sort_ms = (time.perf_counter() - start) * 1000
                for budget in (2048, 4096, 8192):
                    start = time.perf_counter()
                    chosen = pack(ordered, budget)
                    ms = sort_ms + (time.perf_counter() - start) * 1000
                    row["runs"].append(
                        dict(
                            strategy=strategy,
                            budget=budget,
                            ms=ms,
                            ids=[k for k, _ in chosen],
                            calc=calculate(chosen, t),
                            **evaluate(chosen, gold, conflicts, trust),
                        )
                    )
            print(json.dumps(row, ensure_ascii=False), file=file, flush=True)
            print(i + 1, flush=True)

    summarize(args.output, docs, args.output.with_suffix(".csv"))


def inspect_run(row, run, docs):
    """Recheck saved IDs independently of ranking scores and selector flags."""
    keys = set(run["ids"])
    pool = set(row["pool"])
    if (
        not keys <= pool
        or len(keys) != len(run["ids"])
        or run["tokens"] > run["budget"]
    ):
        raise ValueError("invalid selection or token budget")
    groups = [set(ids) for ids in row["gold"]]
    missing = sum(not pool.intersection(g) for g in groups)
    skipped = sum(bool(pool & g) and not keys.intersection(g) for g in groups)
    if len(groups) - missing - skipped != run["covered"]:
        raise ValueError("coverage mismatch")

    # Use only the independently labelled reference cells. An alternative
    # disclosure counts as exposure, not necessarily as an incorrect answer.
    def slot(c):
        return c["company"], c["period"], c["metric"]

    gold = {}
    for k in set().union(*groups):
        c = docs[k]
        if c["evidence_type"] == "fact":
            gold.setdefault(slot(c), set()).add(
                (
                    c.get("scope"),
                    c.get("report_year"),
                    c.get("unit"),
                    c.get("disclosure_version"),
                )
            )
    exposed = False
    for k in keys:
        c = docs[k]
        if c["evidence_type"] != "fact" or slot(c) not in gold:
            continue
        if (
            c.get("scope"),
            c.get("report_year"),
            c.get("unit"),
            c.get("disclosure_version"),
        ) not in gold[slot(c)]:
            exposed = True
    return missing, skipped, int(exposed)


def validate_matrix(data, docs):
    expected = {(s, b) for s in "ABCD" for b in (2048, 4096, 8192)}
    if not data or len({x["id"] for x in data}) != len(data):
        raise ValueError("empty or duplicate tasks")
    for row in data:
        runs = row["runs"]
        if (
            len(runs) != len(expected)
            or {(r["strategy"], r["budget"]) for r in runs} != expected
        ):
            raise ValueError("incomplete experiment matrix")
        for r in runs:
            r["miss"], r["skip"], r["exposed"] = inspect_run(row, r, docs)
            if bool(r["complete"]) != (r["miss"] + r["skip"] == 0):
                raise ValueError("complete set mismatch")


def summarize(output, docs, destination):
    """Count alternative amounts separately from request-filter violations."""
    import csv

    data = [json.loads(line) for line in output.read_text(encoding="utf8").splitlines()]

    validate_matrix(data, docs)

    def alternatives(ids):
        groups = {}
        for key in ids:
            c = docs[key]
            if c.get("evidence_type") != "fact":
                continue
            name = (c["company"], c["period"], c["metric"])
            groups.setdefault(name, set()).add((Decimal(c["value"]), c.get("unit")))
        return int(any(len(v) > 1 for v in groups.values()))

    with destination.open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                "题数",
                "预算",
                "策略",
                "必要证据覆盖",
                "完整命中",
                "含不同金额版本的题数",
                "含范围外事实的题数",
                "可信证据保留",
                "差额正确/可答/总题",
                "方向正确",
                "平均证据Token",
                "重复标签占比",
                "选择耗时ms",
                "必要事实口径混入率",
                "候选缺失条数",
                "选择漏选条数",
                "计算弃答题数",
                "较A完整新增",
                "较A完整丢失",
            ]
        )
        for budget in (2048, 4096, 8192):
            for strategy in "ABCD":
                runs = [
                    run
                    for row in data
                    for run in row["runs"]
                    if run["budget"] == budget and run["strategy"] == strategy
                ]
                n = len(runs)

                def total(name):
                    return sum(r[name] for r in runs)

                def ratio(num, den):
                    return f"{num / den:.1%} ({num}/{den})" if den else "N/A"

                base = [
                    next(
                        r
                        for r in row["runs"]
                        if r["strategy"] == "A" and r["budget"] == budget
                    )
                    for row in data
                ]
                answers = [r["calc"] for r in runs if r["calc"] is not None]
                writer.writerow(
                    [
                        n,
                        budget,
                        strategy,
                        ratio(total("covered"), total("required")),
                        ratio(total("complete"), n),
                        sum(alternatives(r["ids"]) for r in runs),
                        total("conflict"),
                        ratio(total("kept"), total("trusted")),
                        f"{sum(x[0] for x in answers)}/{len(answers)}/{n}"
                        if answers
                        else "N/A",
                        sum(x[1] for x in answers) if answers else "N/A",
                        round(total("tokens") / n),
                        ratio(total("redundant"), total("cards")),
                        round(total("ms") / n, 3),
                        ratio(total("exposed"), n),
                        total("miss"),
                        total("skip"),
                        n - len(answers) if answers else "N/A",
                        sum(
                            r["complete"] and not a["complete"]
                            for a, r in zip(base, runs)
                        ),
                        sum(
                            a["complete"] and not r["complete"]
                            for a, r in zip(base, runs)
                        ),
                    ]
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("journal", "snapshot", "tasks", "output"):
        parser.add_argument(name, type=Path)
    run(parser.parse_args())
