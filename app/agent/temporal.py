"""Disclosure ordered annual tracking. Upstream adaptations: third_party/temporal."""

from dataclasses import dataclass, field, replace
from datetime import date
import json
import re
import sqlite3
from uuid import uuid5, NAMESPACE_URL

import numpy as np

from app.retrieval.compute import amounts
from .entity_discovery import identity_name
from .track_assignment import linear_assignment


@dataclass(frozen=True)
class FinancialPeriod:
    year: int
    disclosed: date | None


@dataclass(frozen=True)
class FinancialEntity:
    company: str
    kind: str
    name: str
    scope: str
    definition: str = ""
    stable_id: str = ""
    perimeter: str = ""


@dataclass(frozen=True)
class EntityObservation:
    entity: FinancialEntity
    period: FinancialPeriod
    evidence_id: str
    version: str
    source: str
    page: int | None = None
    event: str = ""
    run: str = ""


@dataclass
class EntityTrack:
    id: str
    entity: FinancialEntity
    state: str = "new"
    history: list = field(default_factory=list)


@dataclass(frozen=True)
class AssociationCandidate:
    track: str
    evidence_id: str
    score: float
    reason: str
    run: str
    target_name: str = ""


def compatible(a, b):
    return (a.company, a.kind, a.scope, a.perimeter) == (
        b.company,
        b.kind,
        b.scope,
        b.perimeter,
    ) and all(
        not x or not y or x == y
        for x, y in ((a.stable_id, b.stable_id), (a.definition, b.definition))
    )


def semantic(names):
    from app.retrieval.embedder import _load_dense_model

    model = _load_dense_model()
    if model is None:
        return None
    x = np.array(list(model.embed(names)))
    return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-9)


class TemporalMemory:
    """A request-local projection of journal evidence, rebuilt as of the cutoff."""

    def __init__(self, observations, as_of, vectors=semantic):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        # VideoAgent database.py: objects, segments and many-to-many provenance.
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE Objects(
                object_id TEXT PRIMARY KEY, company TEXT, category TEXT);
            CREATE TABLE Segments(
                segment_id TEXT PRIMARY KEY, year INTEGER, disclosed TEXT);
            CREATE TABLE Objects_Segments(
              object_id TEXT REFERENCES Objects, segment_id TEXT REFERENCES Segments,
              run TEXT, evidence_id TEXT, name TEXT, version TEXT, source TEXT,
              page INTEGER, state TEXT, reason TEXT, event TEXT,
              PRIMARY KEY(object_id,segment_id,run,evidence_id,version));
        """)
        self.tracks = {}
        self.candidates = []
        self.pending = []
        self.extend(observations, as_of, vectors)

    def extend(self, observations, as_of, vectors=semantic):
        groups = {}
        for o in observations:
            d = o.period.disclosed
            if not d or d > as_of or not o.evidence_id or not o.entity.scope:
                continue
            if o.event in ("split", "merge", "scope_change"):
                self.pending.append(o)
                continue
            groups.setdefault(
                (d, o.period.year, o.entity.company, o.entity.kind), []
            ).append(o)
        for key, items in sorted(groups.items()):
            self._step(key, items, vectors)

    def _step(self, key, items, vectors):
        d, y, company, kind = key
        segment = f"{d}/{y}"
        self.db.execute(
            "INSERT OR IGNORE INTO Segments VALUES (?, ?, ?)",
            (segment, y, d.isoformat()),
        )
        pool = [
            t
            for t in self.tracks.values()
            if t.state != "ended"
            and (t.entity.company, t.entity.kind) == (company, kind)
        ]
        grouped = {}
        for o in items:
            grouped.setdefault(
                replace(o.entity, name=identity_name(o.entity)), []
            ).append(o)
        entities = list(grouped)
        costs = np.full((len(pool), len(entities)), 2.0)
        for i, t in enumerate(pool):
            for j, e in enumerate(entities):
                a = t.entity
                if not compatible(a, e):
                    continue
                if (
                    a.stable_id
                    and a.stable_id == e.stable_id
                    and a.definition == e.definition
                ):
                    costs[i, j] = 0
                elif (
                    identity_name(a) == e.name
                    and a.definition == e.definition
                    and bool(a.stable_id) == bool(e.stable_id)
                ):
                    costs[i, j] = 0.05
        # Ties have no business basis. Never let row ordering settle them.
        ambiguous = set()
        for i, row in enumerate(costs):
            tied = np.where(row == row.min())[0]
            if row.min() < 1 and len(tied) > 1:
                ambiguous.update(tied)
        for j, col in enumerate(costs.T):
            if len(col) and col.min() < 1 and sum(col == col.min()) > 1:
                ambiguous.add(j)
        for j in ambiguous:
            self.pending.extend(grouped[entities[j]])
            costs[:, j] = 2
        pairs, lost, unused = linear_assignment(costs, 0.1)
        for i, j in pairs:
            t = pool[i]
            state = (
                "recovered"
                if t.state == "lost" or y > max(t.history) + 1
                else "tracked"
            )
            self._record(
                t,
                grouped[entities[j]],
                segment,
                state,
                "stable_id" if costs[i, j] == 0 else "name_definition",
            )
        unused = [j for j in unused if j not in ambiguous]
        # ByteTrack second pass: no low-score assignment mutates a trusted track.
        viable = [
            (i, j)
            for i in lost
            for j in unused
            if compatible(pool[i].entity, entities[j])
        ]
        if viable and vectors:
            from .entity_discovery import compare

            names = [t.entity.name for t in pool] + [e.name for e in entities]
            x = vectors(names)
            distance = np.full(costs.shape, 2.0)
            reasons = {}
            for i, j in viable:
                cosine = float(x[i] @ x[len(pool) + j]) if x is not None else 0.0
                pair = compare(
                    pool[i].entity,
                    entities[j],
                    cosine,
                    max(0, y - max(pool[i].history) - 1),
                )
                if pair:
                    score, reasons[i, j] = pair
                    distance[i, j] = 1 - score
            for i, j in linear_assignment(distance, 0.24)[0]:
                o = grouped[entities[j]][0]
                self.candidates.append(
                    AssociationCandidate(
                        pool[i].id,
                        o.evidence_id,
                        round(1 - distance[i, j], 5),
                        reasons[i, j],
                        o.run,
                        o.entity.name,
                    )
                )
        for i in lost:
            if y > max(pool[i].history):
                pool[i].state = "lost"
        for j in unused:
            e = entities[j]
            token = json.dumps(
                [
                    company,
                    kind,
                    ("id", e.stable_id) if e.stable_id else ("name", e.name),
                    e.scope,
                    e.definition,
                    e.perimeter,
                ],
                ensure_ascii=False,
            )
            uid = str(uuid5(NAMESPACE_URL, token))
            if uid in self.tracks:
                uid = str(uuid5(NAMESPACE_URL, token + segment + e.name))
            t = self.tracks[uid] = EntityTrack(uid, e)
            self.db.execute("INSERT INTO Objects VALUES (?,?,?)", (uid, company, kind))
            self._record(t, grouped[e], segment, "new", "initial")

    def _record(self, t, items, segment, state, reason):
        previous = t.entity.name
        e = items[0].entity
        if e.stable_id or not t.entity.stable_id:
            t.entity = e
        t.state = "ended" if any(o.event == "end" for o in items) else state
        for o in items:
            t.history.append(o.period.year)
            self.db.execute(
                "INSERT OR IGNORE INTO Objects_Segments VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    t.id,
                    segment,
                    o.run,
                    o.evidence_id,
                    o.entity.name,
                    o.version,
                    o.source,
                    o.page,
                    t.state,
                    "typography"
                    if reason != "stable_id" and o.entity.name != previous
                    else reason,
                    o.event,
                ),
            )

    def search_temporal_evidence(self, company, start, end, track=None):
        def expand(row):
            t = self.tracks[row["object_id"]]
            return dict(
                row,
                scope=t.entity.scope,
                perimeter=t.entity.perimeter,
                definition=t.entity.definition,
                stable_id=t.entity.stable_id,
                track_state=t.state,
                missing_observation_years=sorted(
                    set(range(min(t.history), max(t.history))) - set(t.history)
                ),
            )

        return [
            expand(row)
            for row in self.db.execute(
                """
            SELECT * FROM Objects JOIN Objects_Segments USING(object_id)
            JOIN Segments USING(segment_id)
            WHERE company=? AND year BETWEEN ? AND ? AND (? IS NULL OR object_id=?)
            ORDER BY year,disclosed,version,evidence_id
        """,
                (company, start, end, track, track),
            )
        ]

    def get_entity_history(self, track):
        t = self.tracks[track]
        return self.search_temporal_evidence(t.entity.company, 0, 9999, track)

    def trace_disclosure_versions(self, track, year):
        return [r for r in self.get_entity_history(track) if r["year"] == year]

    def compare_entity_states(self, track, start, end, read):
        t = self.tracks[track]
        if t.entity.kind != "metric" or t.entity.scope != "合并" or start >= end:
            return None
        pair = []
        for y in (start, end):
            rows = self.trace_disclosure_versions(track, y)
            cells = []
            for r in rows:
                c = read(r["run"], r["evidence_id"])
                if (
                    c.get("evidence_id") != r["evidence_id"]
                    or c.get("source") != r["source"]
                    or c.get("verification_status") != "exact"
                    or c.get("incomparable")
                    or c.get("conflict")
                    or c.get("company") != t.entity.company
                    or c.get("scope") != t.entity.scope
                    or c.get("metric") != r["name"]
                    or c.get("period") not in (f"{y}年", f"{y}年末")
                    or r["version"] in ("调整前", "未知")
                    or c.get("disclosure_version") != r["version"]
                ):
                    return None
                cells.append(c)
            if not cells:
                return None
            numbers, _ = amounts(cells)
            if (
                not numbers
                or not all(n.is_finite() for n in numbers)
                or len(set(numbers)) != 1
            ):
                return None
            pair.append(cells[0])
        values, unit = amounts(pair)
        if not values or pair[0]["period"][4:] != pair[1]["period"][4:]:
            return None
        return dict(
            delta=str(values[1] - values[0]),
            unit=unit,
            inputs=[c["evidence_id"] for c in pair],
            formula="期末值减基期值",
        )


def observation(c, run, dates, kind="metric", name=None):
    """Use metadata or a source manifest. Never guess disclosure dates."""
    source = c.get("source")
    stamp = c.get("disclosed_at") or c.get("publish_date") or dates.get(source)
    period = c.get("period") if kind == "metric" else str(c.get("report_year")) + "年"
    if not source or not stamp or not re.fullmatch(r"\d{4}年末?", period or ""):
        return None
    if kind == "metric" and (
        c.get("verification_status") != "exact" or c.get("scope") != "合并"
    ):
        return None
    if c.get("conflict") or c.get("incomparable"):
        return None
    try:
        disclosed = date.fromisoformat(str(stamp)[:10])
    except ValueError:
        return None
    entity = FinancialEntity(
        c["company"],
        kind,
        name or c["metric"],
        c.get("scope") or "未标明",
        c.get("definition") or (period[4:] if kind == "metric" else ""),
        c.get("stable_id") or "",
        c.get("perimeter") or "",
    )
    return EntityObservation(
        entity,
        FinancialPeriod(int(period[:4]), disclosed),
        c["evidence_id"],
        c.get("disclosure_version") or "未知",
        source,
        c.get("page_num"),
        c.get("event") or "",
        run,
    )


def project(journal, session, runs, company, as_of, dates, kind, names):
    """Session-scoped, opt-in query over annual research runs."""
    from app.retrieval.financial import withheld

    from .entity_index import EntityIndex

    index = EntityIndex(journal.path)
    for run in dict.fromkeys(runs):
        if run.startswith("qdrant:"):
            continue
        state = journal.load(session, run)
        if company not in state["companies"] or state["status"] != "completed":
            raise KeyError(run)

        def evidence():
            for key, meta in state["index"].items():
                if meta.get("company") == company:
                    c = journal.read(session, run, key)
                    if c.get("evidence_id") == key:
                        yield c

        index.ingest(session, run, company, evidence(), state["revision"])
    memory, rows, bank, unknown = index.load(session, runs, company, kind, as_of, dates)
    try:
        if names:
            known = {r["name"] for r in rows}
            if not set(names) <= known and all(
                not r.startswith("qdrant:") for r in runs
            ):
                memory.db.close()
                return explicit_project(
                    journal, session, runs, company, as_of, dates, kind, names
                )
            wanted = set(names)
            visible = {r["object_id"] for r in rows if r["name"] in wanted}
            rows = [r for r in rows if r["object_id"] in visible]
        for row in rows:
            c = bank[row["run"], row["evidence_id"]]
            if kind == "metric":
                row.update(value=c["value"], unit=c["unit"], period=c["period"])
            else:
                row["section"] = c.get("section")
                text = c.get("content") or ""
                pos = max(0, text.find(row["name"]))
                row["excerpt"] = withheld(text[max(0, pos - 60) : pos + 120])
        return memory, rows, bank, unknown
    except Exception:
        memory.db.close()
        raise


def explicit_project(journal, session, runs, company, as_of, dates, kind, names):
    """Session-scoped, opt-in query over annual research runs."""
    from app.retrieval.financial import withheld

    observations = []
    unknown = 0
    bank = {}
    for run in dict.fromkeys(runs):
        state = journal.load(session, run)
        if company not in state["companies"] or state["status"] != "completed":
            raise KeyError(run)
        for key, meta in state["index"].items():
            if meta.get("company") != company:
                continue
            if meta.get("evidence_type") != ("fact" if kind == "metric" else "passage"):
                continue
            c = journal.read(session, run, key)
            if c.get("company") != company or c.get("evidence_id") != key:
                continue
            if kind == "metric":
                matched = [c["metric"]] if c.get("metric") in names else []
            else:
                pattern = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
                matched = set(re.findall(pattern, c.get("content") or ""))
            for n in matched:
                o = observation(c, run, dates, kind, n)
                if o is None:
                    unknown += 1
                elif o.period.disclosed <= as_of:
                    observations.append(o)
                    bank[run, key] = c
    memory = TemporalMemory(observations, as_of)
    try:
        rows = memory.search_temporal_evidence(company, 0, 9999)
        for row in rows:
            c = bank[row["run"], row["evidence_id"]]
            if kind == "metric":
                row.update(value=c["value"], unit=c["unit"], period=c["period"])
            else:
                text = c["content"]
                pos = text.index(row["name"])
                row["excerpt"] = withheld(text[max(0, pos - 60) : pos + 120])
        return memory, rows, bank, unknown
    except Exception:
        memory.db.close()
        raise
