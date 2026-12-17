"""Local import journal: inputs, progress and every unverified step of each collection.

One SQLite file, created on first use. No service and no network. It lives in
INGEST_STATE_DIR, by default data/ingestion under the project, and is not committed.
"""

import os
import sqlite3
import time
from pathlib import Path

from app.config.settings import settings

OPEN, ACCEPTED, RESOLVED = "open", "accepted", "resolved"
PENDING, DONE, FAILED = "pending", "done", "failed"
# A unit is one report in one mode. These fields must match before it can be resumed.
INPUTS = ("company", "year", "pdf", "pdf_sha256", "markdown", "markdown_sha256")

SCHEMA = """
CREATE TABLE IF NOT EXISTS collections (
    name TEXT PRIMARY KEY,
    parser_version TEXT NOT NULL,
    dense_model TEXT NOT NULL,
    sparse_model TEXT NOT NULL,
    vector_size INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS units (
    collection TEXT NOT NULL,
    source TEXT NOT NULL,
    mode TEXT NOT NULL,
    company TEXT NOT NULL,
    year INTEGER NOT NULL,
    pdf TEXT NOT NULL,
    pdf_sha256 TEXT NOT NULL,
    markdown TEXT,
    markdown_sha256 TEXT,
    timestamp TEXT NOT NULL,
    points INTEGER,
    manifest TEXT,
    status TEXT NOT NULL,
    error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (collection, source, mode)
);
CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY,
    collection TEXT NOT NULL,
    source TEXT NOT NULL,
    company TEXT NOT NULL,
    year INTEGER NOT NULL,
    pdf TEXT NOT NULL,
    markdown TEXT,
    stage TEXT NOT NULL,
    reason TEXT NOT NULL,
    table_index INTEGER,
    row_index INTEGER,
    column_index INTEGER,
    subject TEXT,
    detail TEXT NOT NULL DEFAULT '',
    parser_version TEXT NOT NULL,
    status TEXT NOT NULL,
    runs INTEGER NOT NULL DEFAULT 1,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS issue_key ON issues (
    collection, source, stage, reason,
    ifnull(table_index, -1), ifnull(row_index, -1), ifnull(column_index, -1),
    ifnull(subject, '')
);
"""


def state_path():
    raw = os.getenv("INGEST_STATE_DIR")
    root = Path(raw) if raw else settings.PROJECT_ROOT / "data" / "ingestion"
    if not root.is_absolute():
        root = settings.PROJECT_ROOT / root
    return root / "journal.sqlite"


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def placeholders(values):
    return ",".join("?" for _ in values)


class JournalConflict(ValueError):
    """The target holds another parser, model or input version. Nothing was written."""


class Journal:
    def __init__(self, path=None):
        self.path = Path(path or state_path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        # A journal written before a column existed keeps its rows and gains the column.
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(units)")}
        for column in ("manifest",):
            if column not in columns:
                with self.db:
                    self.db.execute(f"ALTER TABLE units ADD COLUMN {column} TEXT")

    def close(self):
        self.db.close()

    def collections(self):
        rows = self.db.execute(
            "SELECT name, parser_version, dense_model, created_at FROM collections"
            " ORDER BY created_at, name"
        )
        return [dict(row) for row in rows]

    def profile(self, collection):
        row = self.db.execute(
            "SELECT * FROM collections WHERE name = ?", (collection,)
        ).fetchone()
        return dict(row) if row else None

    def register(self, collection, profile):
        """Bind a collection to one parser and embedding profile before anything is written."""
        row = self.profile(collection)
        if row is None:
            with self.db:
                self.db.execute(
                    "INSERT INTO collections VALUES (?,?,?,?,?,?)",
                    (collection, profile["parser_version"], profile["dense_model"],
                     profile["sparse_model"], profile["vector_size"], now()),
                )
            return
        changed = {k: (row[k], v) for k, v in profile.items() if row[k] != v}
        if changed:
            raise JournalConflict(f"{collection} was built with {changed}; use a new collection")

    def unit(self, collection, source, mode):
        row = self.db.execute(
            "SELECT * FROM units WHERE collection = ? AND source = ? AND mode = ?",
            (collection, source, mode),
        ).fetchone()
        return dict(row) if row else None

    def units(self, collection):
        rows = self.db.execute(
            "SELECT * FROM units WHERE collection = ? ORDER BY source, mode", (collection,)
        )
        return [dict(row) for row in rows]

    def start(self, collection, source, mode, inputs, timestamp, held=None):
        """Return None when the unit is already complete, else (timestamp, repair).

        held is (count, digest) of what the collection holds for the unit, read back from it.
        A unit counts as complete only when both match what was verified when it was stored,
        so a lost, edited or foreign point makes it run again. repair is True when such a
        unit, or one that failed that verification before, runs again: it is then written
        in full, which restores altered points.
        """
        # A report is one document: every unit of it, in any mode, must come from the same
        # inputs. Checking the other modes too keeps a changed file from joining the text
        # or facts an earlier run already stored.
        siblings = self.db.execute(
            "SELECT * FROM units WHERE collection = ? AND source = ?", (collection, source)
        ).fetchall()
        for other in siblings:
            changed = [k for k in INPUTS if other[k] != inputs[k]]
            if changed:
                raise JournalConflict(
                    f"{source} {mode}: {changed[0]} differs from the version already"
                    f" stored as {other['mode']}; a report cannot mix input versions,"
                    " use a new collection"
                )
        row = self.unit(collection, source, mode)
        if (
            row is not None
            and row["status"] == DONE
            and row["manifest"] is not None
            and held is not None
            and (row["points"], row["manifest"]) == held
        ):
            return None
        # Stored before and not what it should be: write it again in full, so that altered
        # points are restored. An interrupted or failed unit keeps its valid points.
        repair = row is not None and (row["status"] == DONE or (row["error"] or "").startswith("point_"))
        with self.db:
            if row is None:
                # One time per report: the PDF's when it was first imported, not when resumed.
                timestamp = siblings[0]["timestamp"] if siblings else timestamp
                self.db.execute(
                    "INSERT INTO units (collection, source, mode, company, year, pdf,"
                    " pdf_sha256, markdown, markdown_sha256, timestamp, status, updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (collection, source, mode, *(inputs[k] for k in INPUTS), timestamp,
                     PENDING, now()),
                )
            else:
                self.db.execute(
                    f"UPDATE units SET status = '{PENDING}', error = NULL, updated_at = ?"
                    " WHERE collection = ? AND source = ? AND mode = ?",
                    (now(), collection, source, mode),
                )
        return (row["timestamp"] if row else timestamp), repair

    def finish(self, collection, source, mode, status, points=None, manifest=None, error=None):
        """Record the outcome of one unit in a single committed write.

        manifest is the digest verified in the collection; a failed unit keeps none, so it
        is never mistaken for complete.
        """
        with self.db:
            self.db.execute(
                "UPDATE units SET status = ?, points = ?, manifest = ?, error = ?, updated_at = ?"
                " WHERE collection = ? AND source = ? AND mode = ?",
                (status, points, manifest, error, now(), collection, source, mode),
            )

    def record_issues(
        self, collection, source, meta, issues, parser_version, resolve=False, scope=None
    ):
        """Upsert what one run saw.

        With resolve, the issues of this source that the run did not see again are closed.
        scope limits that to the given stages, so finishing one unit never closes what
        another unit of the same report still has.
        """
        stamp = now()
        seen = []
        with self.db:
            for issue in issues:
                row = self.db.execute(
                    "SELECT id, status FROM issues WHERE collection = ? AND source = ?"
                    " AND stage = ? AND reason = ? AND table_index IS ?"
                    " AND row_index IS ? AND column_index IS ? AND subject IS ?",
                    (collection, source, issue.stage, issue.reason, issue.table,
                     issue.row, issue.column, issue.subject),
                ).fetchone()
                if row is None:
                    seen.append(self.db.execute(
                        "INSERT INTO issues (collection, source, company, year, pdf, markdown,"
                        " stage, reason, table_index, row_index, column_index, subject, detail,"
                        " parser_version, status, first_seen, last_seen)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (collection, source, meta["company"], meta["year"], meta["pdf"],
                         meta["markdown"], issue.stage, issue.reason, issue.table,
                         issue.row, issue.column, issue.subject, issue.detail,
                         parser_version, OPEN, stamp, stamp),
                    ).lastrowid)
                else:
                    seen.append(row["id"])
                    status = OPEN if row["status"] == RESOLVED else row["status"]
                    self.db.execute(
                        "UPDATE issues SET detail = ?, parser_version = ?, status = ?,"
                        " runs = runs + 1, last_seen = ? WHERE id = ?",
                        (issue.detail, parser_version, status, stamp, row["id"]),
                    )
            if resolve:
                unseen = f" AND id NOT IN ({placeholders(seen)})" if seen else ""
                stages = f" AND stage IN ({placeholders(scope)})" if scope else ""
                self.db.execute(
                    f"UPDATE issues SET status = '{RESOLVED}' WHERE collection = ?"
                    f" AND source = ? AND status != '{RESOLVED}'{unseen}{stages}",
                    (collection, source, *seen, *(scope or ())),
                )
        return seen

    def issues(self, collection, status=OPEN):
        """Open issues by default; status=None lists every one."""
        rows = self.db.execute(
            "SELECT * FROM issues WHERE collection = ? AND (status = ? OR ? IS NULL)"
            " ORDER BY source, stage, id",
            (collection, status, status),
        )
        return [dict(row) for row in rows]

    def accept(self, collection, ids):
        """Mark issues as reviewed. They stay recorded and are not raised again."""
        with self.db:
            cursor = self.db.execute(
                f"UPDATE issues SET status = '{ACCEPTED}' WHERE collection = ?"
                f" AND status = '{OPEN}' AND id IN ({placeholders(ids)})",
                (collection, *ids),
            )
        return cursor.rowcount

    def summary(self, collection):
        issues = {
            row["status"]: row["n"]
            for row in self.db.execute(
                "SELECT status, COUNT(*) AS n FROM issues WHERE collection = ?"
                " GROUP BY status",
                (collection,),
            )
        }
        open_reasons = [
            f"{row['reason']}={row['n']}"
            for row in self.db.execute(
                "SELECT reason, COUNT(*) AS n FROM issues WHERE collection = ?"
                " AND status = ? GROUP BY reason ORDER BY n DESC, reason",
                (collection, OPEN),
            )
        ]
        units = {
            row["status"]: row["n"]
            for row in self.db.execute(
                "SELECT status, COUNT(*) AS n FROM units WHERE collection = ?"
                " GROUP BY status",
                (collection,),
            )
        }
        return dict(units=units, issues=issues, open_reasons=open_reasons)


def show(collection, units, rows, summary):
    print(f"{collection}: units {summary['units']} issues {summary['issues']}")
    for unit in units:
        if unit["status"] != DONE:
            print(f"  {unit['status']} {unit['source']} {unit['mode']} {unit['error'] or ''}")
    for reason in summary["open_reasons"]:
        print("  open", reason)
    for row in rows:
        where = " ".join(
            f"{name}={row[name]}"
            for name in ("table_index", "row_index", "column_index", "subject")
            if row[name] is not None
        )
        print(
            f"  [{row['id']}] {row['status']} {row['source']} {row['stage']}"
            f" {where} {row['reason']} {row['detail']}"
        )
