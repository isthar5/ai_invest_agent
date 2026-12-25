"""Incremental projections in the Journal SQLite file. No external database."""

import json
from contextlib import closing
from dataclasses import asdict
import sqlite3

from .entity_discovery import aggregate_label, discover, normalize
from .temporal import (
    AssociationCandidate,
    EntityTrack,
    FinancialEntity,
    TemporalMemory,
    observation,
    semantic,
)


def dump(m):
    return json.dumps(
        dict(
            tracks=[asdict(t) for t in m.tracks.values()],
            candidates=[asdict(c) for c in m.candidates],
            tables={
                table: [list(row) for row in m.db.execute("SELECT * FROM " + table)]
                for table in ("Objects", "Segments", "Objects_Segments")
            },
        ),
        ensure_ascii=False,
    )


def restore(blob, cutoff):
    m = TemporalMemory([], cutoff)
    data = json.loads(blob)
    for item in data["tracks"]:
        item["entity"] = FinancialEntity(**item["entity"])
        m.tracks[item["id"]] = EntityTrack(**item)
    m.candidates = [AssociationCandidate(**c) for c in data["candidates"]]
    for table in ("Objects", "Segments", "Objects_Segments"):
        rows = data["tables"][table]
        if rows:
            slots = ",".join("?" for _ in rows[0])
            m.db.executemany(f"INSERT INTO {table} VALUES ({slots})", rows)
    return m


class EntityIndex:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS temporal_sources(
              session TEXT, run TEXT, company TEXT, revision TEXT,
              PRIMARY KEY(session,run,company));
            CREATE TABLE IF NOT EXISTS temporal_labels(
              session TEXT,run TEXT,company TEXT,kind TEXT,name TEXT,
              evidence TEXT,version TEXT,card TEXT,basis TEXT,
              PRIMARY KEY(session,run,company,kind,name,evidence,version));
            CREATE TABLE IF NOT EXISTS temporal_snapshots(
              selection TEXT PRIMARY KEY, inputs TEXT, last_day TEXT, graph TEXT);
            """)

    def ingest(self, session, run, company, cards, revision=None):
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            key = session, run, company
            db.execute("BEGIN IMMEDIATE")
            if (
                revision is not None
                and db.execute(
                    "SELECT 1 FROM temporal_sources"
                    " WHERE session=? AND run=? AND company=? AND revision=?",
                    (*key, str(revision)),
                ).fetchone()
            ):
                return 0
            count = 0
            for c in cards:
                if c.get("company") != company or not c.get("evidence_id"):
                    continue
                for kind, name, basis in discover(c):
                    row = (
                        *key,
                        kind,
                        name,
                        c["evidence_id"],
                        c.get("disclosure_version") or "未知",
                    )
                    count += db.execute(
                        "INSERT OR IGNORE INTO temporal_labels"
                        " VALUES(?,?,?,?,?,?,?,?,?)",
                        (*row, json.dumps(c, ensure_ascii=False), basis),
                    ).rowcount
            db.execute(
                "INSERT OR REPLACE INTO temporal_sources VALUES(?,?,?,?)",
                (*key, str(revision)),
            )
            return count

    def load(self, session, runs, company, kind, cutoff, dates, vectors=semantic):
        bank = {}
        items = {}
        unknown = 0
        missing_dates = 0
        with closing(sqlite3.connect(self.path, timeout=60)) as db, db:
            for run in sorted(set(runs)):
                for rid, name, raw in db.execute(
                    "SELECT rowid,name,card FROM temporal_labels"
                    " WHERE session=? AND run=? AND company=? AND kind=?"
                    " ORDER BY rowid",
                    (session, run, company, kind),
                ):
                    if aggregate_label(kind, name):
                        continue
                    c = json.loads(raw)
                    o = observation(c, run, dates, kind, name)
                    if o is None:
                        unknown += 1
                        if not (
                            c.get("disclosed_at")
                            or c.get("publish_date")
                            or dates.get(c.get("source"))
                        ):
                            missing_dates += 1
                    elif o.period.disclosed <= cutoff:
                        items[str(rid)] = o
                        bank[run, o.evidence_id] = c
            selection = json.dumps(["t3", session, company, kind])
            prior = db.execute(
                "SELECT inputs,last_day,graph FROM temporal_snapshots"
                " WHERE selection=?",
                (selection,),
            ).fetchone()
            ids = {k: o.period.disclosed.isoformat() for k, o in items.items()}
            previous = json.loads(prior[0]) if prior else {}
            added = set(ids) - set(previous)
            extend = (
                prior
                and previous.items() <= ids.items()
                and all(ids[k] > prior[1] for k in added)
            )
            if extend:
                m = restore(prior[2], cutoff)
                m.extend([o for k, o in items.items() if k in added], cutoff, vectors)
            else:
                m = TemporalMemory(items.values(), cutoff, vectors)
            if (not extend or added) and not m.pending and (vectors is not None):
                db.execute(
                    "INSERT OR REPLACE INTO temporal_snapshots VALUES(?,?,?,?)",
                    (
                        selection,
                        json.dumps(ids),
                        max(ids.values(), default=""),
                        dump(m),
                    ),
                )
            m.unknown_dates = missing_dates
            rows = m.search_temporal_evidence(company, 0, 9999)
            for row in rows:
                row["normalized_name"] = normalize(row["name"])
            return m, rows, bank, unknown
