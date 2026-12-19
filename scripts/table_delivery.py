"""Read-only audit of verified table delivery. No model calls or answer keys."""

import argparse
import json
import sqlite3
from pathlib import Path
from contextlib import closing


def trace_requirement(candidate, verification, included, cited, supported=None):
    """No citation or unreviewed citation is automatically counted as support."""
    if verification == "explicit_nondisclosure":
        stage = "explicit_nondisclosure"
    elif not candidate:
        stage = "retrieval_failure"
    elif verification != "verified":
        stage = (
            "parse_failure"
            if verification == "parse_failed"
            else "verification_failure"
        )
    elif not included:
        stage = "selection_failure"
    elif not cited or supported is False:
        stage = "generation_failure"
    else:
        stage = "supported" if supported is True else "needs_review"
    return dict(
        candidate=candidate,
        verification=verification,
        in_context=included,
        cited=cited,
        support=supported,
        outcome=stage,
    )


def diagnose(state, cards, report, assessments=None):
    used = {
        report["sources"][ref]["evidence_id"]
        for claim in report["final"]["claims"]
        for ref in claim["refs"]
    }
    included = {
        key
        for ctx in state["contexts"]
        if ctx["task"]["tool"] == "conclude"
        for key in ctx.get("included_ids", [])
    }
    results = []
    for task, checks in state.get("table_audit", {}).items():
        _, company, year, _ = task.split("/", 3)
        for kind, stage in checks.items():
            key = next(
                (
                    c["evidence_id"]
                    for c in cards
                    if c.get("card_type") == "verified_table"
                    and c["company"] == company
                    and c["study_year"] == int(year)
                    and c["metric"] == kind
                ),
                None,
            )
            verdict = stage
            if key:
                verdict = (
                    "cited"
                    if key in used
                    else "unused"
                    if key in included
                    else "context_omission"
                )
            candidate = stage != "not_retrieved" or key is not None
            check = (assessments or {}).get(key)
            revision_input = any(
                c.get("evidence_id") == key for c in report["sources"].values()
            )
            trace = trace_requirement(
                candidate, stage, key in included or revision_input, key in used, check
            )
            results.append(
                dict(
                    task=task,
                    trace=trace,
                    table=kind,
                    stage=verdict,
                    in_draft_context=key in included,
                )
            )
    return results


def main(drafts, final, assessments=None):
    uri = (drafts / "journal.db").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for path in sorted(final.glob("*C.json")):
            report = json.loads(path.read_text(encoding="utf-8"))
            states = [
                json.loads(row[0]) for row in db.execute("select state from research")
            ]
            (state,) = [
                s
                for s in states
                if s["goal"] == report["query"] and s["status"] == "completed"
            ]
            cards = [
                json.loads(row[0])
                for row in db.execute(
                    "select card from evidence where run=?", (state["run_id"],)
                )
            ]
            print(
                json.dumps(
                    dict(
                        case=path.stem,
                        tables=diagnose(
                            state, cards, report, (assessments or {}).get(path.stem)
                        ),
                    ),
                    ensure_ascii=False,
                )
            )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("drafts", type=Path)
    cli.add_argument("final", type=Path)
    cli.add_argument("--assessments", type=Path)
    args = cli.parse_args()
    main(
        args.drafts,
        args.final,
        json.loads(args.assessments.read_text(encoding="utf8"))
        if args.assessments
        else None,
    )
