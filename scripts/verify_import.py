"""Import once in full, once with an interruption and resume, then once more. Compare all three.

Only the two collections created here are written; --baseline is read. Exit status is
non-zero when a resumed or repeated import differs from the clean one.
"""

import argparse
from collections import Counter
from uuid import uuid4

from qdrant_client import QdrantClient

from app.config.settings import settings
from scripts.index_financial import Interrupted, import_reports, profile
from scripts.ingestion.embed_and_store import create_collection
from scripts.ingestion.journal import DONE, PENDING, Journal


def contents(client, name):
    """Point ID and payload of everything stored in a collection."""
    rows, offset = client.scroll(name, limit=100000, with_payload=True)
    assert offset is None, "Sample larger than expected"
    return {str(row.id): row.payload for row in rows}


def fact_cells(payloads):
    """Business key of each numeric cell: company, year, statement, metric, period, amount, unit, page."""
    return Counter(
        (
            p["company"], p["year"], p["section"], p["metric"],
            f["period"], f["raw"], f["unit"], p.get("page_num"),
        )
        for p in payloads.values()
        if p.get("type") == "facts"
        for f in p["facts"]
    )


def passages(payloads):
    return Counter(
        (p["source"], p.get("page_num"), p["text"])
        for p in payloads.values()
        if p.get("type") == "text"
    )


def duplicated(cells):
    return {key: n for key, n in cells.items() if n > 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report",
        action="append",
        nargs="+",
        required=True,
        metavar="CODE YEAR PDF [MARKDOWN]",
        help="code year pdf [markdown]; repeat for each report",
    )
    parser.add_argument("--mode", choices=["text", "facts", "both"], default="both")
    parser.add_argument("--local", metavar="PATH", help="Qdrant database file instead of the server")
    parser.add_argument("--state", metavar="PATH", help="Journal file to write")
    parser.add_argument(
        "--fail-after", type=int, default=3, help="Stored batches before the interruption"
    )
    parser.add_argument("--baseline", metavar="NAME", help="Collection to compare facts with")
    parser.add_argument("--keep", action="store_true", help="Keep the collections created here")
    args = parser.parse_args()
    modes = ["text", "facts"] if args.mode == "both" else [args.mode]
    reports = [(entry[0], entry[1], *entry[2:]) for entry in args.report]

    def connect():
        if args.local:
            return QdrantClient(path=args.local)
        return QdrantClient(**settings.qdrant_options())

    def status(units):
        return dict(Counter(unit["status"] for unit in units))

    journal = Journal(args.state)
    full, resumed = f"cheminvest_m3_full_{uuid4().hex}", f"cheminvest_m3_full_{uuid4().hex}"
    client = connect()
    problems = []
    try:
        for name in (full, resumed):
            create_collection(client, name)
            journal.register(name, profile())
        print("full    ", full, flush=True)
        failed = import_reports(client, journal, full, reports, modes)
        units = status(journal.units(full))
        print(f"full     points {client.count(full, exact=True).count} units {units} failed {failed}")
        if failed:
            problems.append(f"clean import failed for {failed} reports")

        print("resumed ", resumed, flush=True)
        try:
            import_reports(client, journal, resumed, reports, modes, fail_after=args.fail_after)
        except Interrupted:
            pass
        else:
            problems.append("no interruption happened; lower --fail-after")
        units = status(journal.units(resumed))
        print(f"resumed  interrupted: points {client.count(resumed, exact=True).count} units {units}")
        if PENDING not in units:
            problems.append("interruption left no pending unit; lower --fail-after")
        client.close()
        journal.close()
        client, journal = connect(), Journal(args.state)  # a new process keeps only the files
        failed |= import_reports(client, journal, resumed, reports, modes)
        print(f"resumed  completed:  points {client.count(resumed, exact=True).count} units {status(journal.units(resumed))}")

        expected, actual = contents(client, full), contents(client, resumed)
        same = actual == expected
        print(f"compare  resumed equals clean import: {same}")
        if not same:
            shared = expected.keys() & actual.keys()
            problems.append(
                f"resumed differs: {len(set(expected) ^ set(actual))} point IDs,"
                f" {sum(expected[k] != actual[k] for k in shared)} payloads"
            )
        again = import_reports(client, journal, resumed, reports, modes)
        repeated = contents(client, resumed)
        print(f"repeat   unchanged: {repeated == actual}; failed {again}")
        if repeated != actual or again:
            problems.append("repeated import changed the collection")
        cells = fact_cells(actual)
        duplicates = {
            name: len(duplicated(fact_cells(contents(client, name)))) for name in (full, resumed)
        }
        rows = len({key[:4] + key[7:] for key in cells})
        print(f"facts    cells {sum(cells.values())} rows {rows} duplicate cells {duplicates}")
        if len(set(duplicates.values())) > 1:
            problems.append("duplicate facts differ between the collections")

        if args.baseline:
            base = contents(client, args.baseline)
            old, new = set(fact_cells(base)), set(cells)
            old_passages, new_passages = set(passages(base)), set(passages(actual))
            print(f"baseline {args.baseline}: fact cells {sum(fact_cells(base).values())} vs {sum(cells.values())},"
                  f" only there {len(old - new)}, only in rebuild {len(new - old)},"
                  f" duplicate cells there {len(duplicated(fact_cells(base)))};"
                  f" passages {len(old_passages)} vs {len(new_passages)}, equal {old_passages == new_passages}")
            if old != new or old_passages != new_passages:
                problems.append("rebuild does not reproduce the baseline")
        print("RESULT", "PASS" if not problems else "FAIL")
        for problem in problems:
            print("  ", problem)
    finally:
        if not args.keep:
            for name in (full, resumed):
                client.delete_collection(name)
        client.close()
        journal.close()
    raise SystemExit(1 if problems else 0)


if __name__ == "__main__":
    main()
