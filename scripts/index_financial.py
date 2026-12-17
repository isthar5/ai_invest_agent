"""Index reports into a fresh isolated collection; --append resumes or extends a journaled one.

Each report is stored as two units, text and facts, recorded in a local journal together
with the hashes of its inputs. Re-running the same command with --append skips the units
that are complete and redoes the rest, so an interrupted or incremental import ends up
identical to a clean one. Whatever could not be verified stays in the journal with a
review status; see --issues. A collection built by another parser or embedding model, or
without a journal, is refused.
"""

import argparse
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from qdrant_client import models

from scripts.ingestion.embed_and_store import (
    create_collection,
    get_client,
    make_key_point_id,
    parse_company,
    store_chunks,
)
from scripts.ingestion.financial import PARSER_VERSION, Issue, Report
from scripts.ingestion.journal import DONE, FAILED, Journal, JournalConflict, show
from app.config.stock_pool import CHEMICAL_STOCK_POOL
from app.config.settings import settings
from app.retrieval.embedder import DENSE_MODEL_NAME, SPARSE_MODEL_NAME

BATCH = 128
# What a point of a unit must say. Vectors, timestamps and bookkeeping fields are not part of it.
UNIT_FIELDS = (
    "text", "page_num", "section", "metric", "facts", "row_index", "table_index",
    "company", "ticker", "year", "source", "type", "doc_id", "pdf_file",
    "parser_version", "pdf_sha256", "markdown_sha256",
)


class Interrupted(BaseException):
    """Stops a run like a lost process: no final status is written, so resume redoes the unit."""


def digest(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def chunk_key(chunk, mode):
    """Business identity of a fact or passage: what it states and where, not its position."""
    if mode == "facts":
        cells = [[f["period"], f["raw"], f["unit"]] for f in chunk["facts"]]
        body = [chunk["section"], chunk["metric"], chunk["page_num"], cells]
        return "facts:" + json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    return f"text:{chunk['page_num']}:{chunk['text']}"


def unit_filter(source, mode):
    return models.Filter(
        must=[
            models.FieldCondition(key="source", match=models.MatchValue(value=source)),
            models.FieldCondition(key="type", match=models.MatchValue(value=mode)),
        ]
    )


def unit_points(chunks, mode):
    """The points a unit must hold: the first chunk of every business key."""
    unique = {}
    for chunk in chunks:
        unique.setdefault(chunk_key(chunk, mode), chunk)
    return unique


def points_digest(points):
    """Digest of which points are held and what they say. Order does not matter."""
    lines = sorted(
        f"{point_id}|{json.dumps({k: payload.get(k) for k in UNIT_FIELDS}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}"
        for point_id, payload in points
    )
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def expected_points(source, mode, unique, identity):
    """(count, digest) of what the collection must hold once the unit is stored."""
    return (
        len(unique),
        points_digest(
            (make_key_point_id(source, key), {**chunk, **identity, "source": source, "type": mode})
            for key, chunk in unique.items()
        ),
    )


def held_points(client, name, source, mode):
    """(count, digest) of what the collection holds for a unit, read back from the collection."""
    points, offset = [], None
    while True:
        rows, offset = client.scroll(
            name, scroll_filter=unit_filter(source, mode), limit=1000, offset=offset
        )
        points.extend((str(row.id), row.payload) for row in rows)
        if offset is None:
            return len(points), points_digest(points)


def profile():
    """What the vectors and parsed facts of a collection were produced by."""
    return dict(
        parser_version=PARSER_VERSION,
        dense_model=DENSE_MODEL_NAME,
        sparse_model=SPARSE_MODEL_NAME,
        vector_size=settings.DENSE_VECTOR_SIZE,
    )


def import_reports(client, journal, name, reports, modes, fail_after=None):
    """Store every report and record what could not be verified.

    One failure never stops the rest. Units already complete are skipped, so the same
    command with --append resumes an interrupted or incremental import. fail_after raises
    Interrupted once that many batches were stored; it exists for tests and verification.
    """
    failed = 0
    batches = 0
    for code, year, pdf, *md in reports:
        year = int(year)
        company = CHEMICAL_STOCK_POOL.get(code, {}).get("name", code)
        source = f"{code}_{company}_{year}年年度报告.pdf"
        meta = dict(
            company=company,
            year=year,
            pdf=Path(pdf).name,
            markdown=Path(md[0]).name if md else None,
        )
        try:
            report = Report.read(code, company, year, Path(pdf), *(Path(m) for m in md))
        except Exception as exc:
            journal.record_issues(
                name,
                source,
                meta,
                [Issue("read_failed", "read", detail=f"{type(exc).__name__}: {exc}")],
                PARSER_VERSION,
            )
            failed += 1
            print(source, "read failed", type(exc).__name__, flush=True)
            continue
        # Readable now: close an earlier read failure, then record a missing Markdown.
        raised = [] if md else [Issue("markdown_missing", "read")]
        journal.record_issues(
            name, source, meta, raised, PARSER_VERSION, resolve=True, scope=["read"]
        )
        try:
            inputs = dict(
                **meta,
                pdf_sha256=digest(pdf),
                markdown_sha256=digest(md[0]) if md else None,
            )
            timestamp = str(int(Path(pdf).stat().st_mtime))
        except (OSError, ValueError) as exc:
            # Read a moment ago and not hashable now, locked by another process say.
            # Nothing of this report is written; the other reports go on.
            journal.record_issues(
                name,
                source,
                meta,
                [Issue("input_unreadable", "read", detail=f"{type(exc).__name__}: {exc}")],
                PARSER_VERSION,
            )
            failed += 1
            print(source, "input unreadable", type(exc).__name__, flush=True)
            continue
        extra = dict(
            parser_version=PARSER_VERSION,
            pdf_sha256=inputs["pdf_sha256"],
            markdown_sha256=inputs["markdown_sha256"],
        )
        _, ticker = parse_company(source, "", "")
        identity = dict(extra, company=company, ticker=ticker, year=year, doc_id=Path(source).stem)
        failed_units = 0
        for mode in modes:
            try:
                started = journal.start(
                    name, source, mode, inputs, timestamp,
                    held_points(client, name, source, mode),
                )
            except JournalConflict as exc:
                journal.record_issues(
                    name, source, meta,
                    [Issue("input_changed", mode, detail=str(exc))], PARSER_VERSION,
                )
                failed_units += 1
                print(source, mode, "refused", exc, flush=True)
                continue
            if started is None:
                print(source, mode, "already stored", flush=True)
                continue
            resume, repair = started
            try:
                chunks = list(report.chunks(mode))
                print(source, mode, len(chunks), flush=True)
                for i in range(0, len(chunks), BATCH):
                    part = chunks[i : i + BATCH]
                    count = store_chunks(
                        client, name, part, source, doc_type=mode, offset=i,
                        timestamp=resume, skip_existing=not repair,
                        keys=[chunk_key(chunk, mode) for chunk in part], extra=extra,
                    )
                    batches += 1
                    print(i, count, flush=True)
                    if fail_after is not None and batches >= fail_after:
                        raise Interrupted(f"{source} {mode} after batch at {i}")
            except Interrupted:
                raise
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            else:
                error = None
            # Taken after parsing: this is where parsing reports what it could not verify.
            seen = [issue for issue in report.issues if issue.stage == mode]
            if error:
                journal.finish(name, source, mode, FAILED, error=error)
                journal.record_issues(
                    name, source, meta, seen + [Issue("unit_failed", mode, detail=error)],
                    PARSER_VERSION,
                )
                failed_units += 1
                print(source, mode, "failed", error, flush=True)
                continue
            # Read back from the collection: only what is really held may count as stored.
            target = expected_points(source, mode, unit_points(chunks, mode), identity)
            actual = held_points(client, name, source, mode)
            reason = None
            if actual[0] != target[0]:
                reason = "point_count_mismatch"
                detail = f"expected {target[0]} points, the collection holds {actual[0]}"
            elif actual[1] != target[1]:
                reason = "point_content_mismatch"
                detail = "the collection holds the expected number of points, but not the expected ones"
            if reason:
                journal.finish(name, source, mode, FAILED, error=f"{reason}: {detail}")
                journal.record_issues(
                    name, source, meta, seen + [Issue(reason, mode, detail=detail)], PARSER_VERSION
                )
                failed_units += 1
                print(source, mode, "verification failed:", detail, flush=True)
                continue
            journal.finish(name, source, mode, DONE, points=target[0], manifest=target[1])
            journal.record_issues(
                name, source, meta, seen, PARSER_VERSION, resolve=True, scope=[mode]
            )
        failed += failed_units > 0
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report",
        action="append",
        nargs="+",
        metavar="CODE YEAR PDF [MARKDOWN]",
        help="code year pdf [markdown]; repeat for each report",
    )
    parser.add_argument("--mode", choices=["text", "facts", "both"], default="both")
    parser.add_argument(
        "--append",
        metavar="NAME",
        help="Resume or extend a collection this importer created",
    )
    parser.add_argument(
        "--issues",
        nargs="?",
        const="*",
        metavar="NAME",
        help="Show the issues recorded for a collection, or list collections, and exit",
    )
    parser.add_argument(
        "--accept",
        nargs="+",
        type=int,
        metavar="ID",
        help="With --issues NAME: mark these issue IDs as reviewed",
    )
    args = parser.parse_args()
    for entry in args.report or []:
        if not 3 <= len(entry) <= 4 or not entry[1].isdigit():
            parser.error("--report needs: code year pdf [markdown]")
    journal = Journal()
    try:
        if args.issues is not None:
            names = [c["name"] for c in journal.collections()]
            for collection in names if args.issues == "*" else [args.issues]:
                if args.accept:
                    journal.accept(collection, args.accept)
                show(
                    collection,
                    journal.units(collection),
                    journal.issues(collection),
                    journal.summary(collection),
                )
            return
        if not args.report:
            parser.error("--report is required")
        name = args.append or f"cheminvest_m3_full_{uuid4().hex}"
        client = get_client()
        try:
            if args.append:
                if not client.collection_exists(name):
                    raise JournalConflict(f"{name} does not exist")
                if journal.profile(name) is None:
                    raise JournalConflict(
                        f"{name} has no import record in {journal.path}. It predates the"
                        " journal or uses another state directory: rebuild it in a new collection."
                    )
            else:
                create_collection(client, name)
            journal.register(name, profile())
            print(name, flush=True)
            modes = ["text", "facts"] if args.mode == "both" else [args.mode]
            failed = import_reports(client, journal, name, args.report, modes)
            print("total", client.count(name, exact=True).count)
            show(name, journal.units(name), journal.issues(name), journal.summary(name))
        except KeyboardInterrupt:
            raise SystemExit(f"Interrupted. Resume with --append {name}")
        finally:
            client.close()
        raise SystemExit(1 if failed else 0)
    except JournalConflict as exc:
        raise SystemExit(f"Refused: {exc}")
    finally:
        journal.close()


if __name__ == "__main__":
    main()
