"""State hits promote whole tracks before top-k, inspired by microsoft/RAFT
a1af6c7 (MIT), src/raft/retrieval/{local,ranking}.py and pipeline.py.
Independent implementation with RapidFuzz instead of a separate BM25 index.
"""

import json
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from rapidfuzz.fuzz import WRatio

from app.retrieval.table_evidence import restore
from .temporal import semantic
from .entity_discovery import normalize

SCALE = {"元": 1, "万元": 10000, "亿元": 100000000}
MONEY = {
    "预算数": "预算",
    "投资预算": "预算",
    "项目预算": "预算",
    "累计投资": "累计投资",
    "累计投资金额": "累计投资",
    "累计实际投入金额": "累计投资",
    "本年投入金额": "本年投入",
    "本期增加金额": "本期增加",
    "本期转入固定资产金额": "转固",
    "本期其他减少金额": "其他减少",
    "期末余额": "在建余额",
}


def cells_for(row, card):
    header = []
    for i, line in enumerate((card.get("content") or "").splitlines(), 1):
        cells = [x.strip() for x in line.strip().split("|")]
        if len(cells) > 2 and cells[0] == cells[-1] == "":
            cells = cells[1:-1]
        if cells[0] in ("项目名称", "工程名称", "在建工程项目"):
            header = cells
            continue
        if cells[0] != row["name"] or len(header) != len(cells):
            continue
        for j, (col, raw) in enumerate(zip(header, cells), 1):
            label = normalize(col)
            unit_match = re.search(r"\((亿元|万元|元)\)$", label)
            unit = unit_match[1] if unit_match else card.get("unit")
            base = label.split("(")[0] if unit_match else label
            key = MONEY.get(base)
            if key == "在建余额" and not any("转入固定资产" in h for h in header):
                continue
            if label in ("工程累计投入占预算比例", "工程累计投入占预算比例(%)"):
                key = "投入比例"
                unit = "%" if "%" in label or raw.endswith(("%", "％")) else None
            if not key or not re.fullmatch(
                r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?[%％]?", raw
            ):
                continue
            if raw.endswith(("%", "％")) and key != "投入比例":
                continue
            value = Decimal(raw.rstrip("%％").replace(",", ""))
            normalized = (
                str(value * SCALE[unit])
                if unit in SCALE
                else str(value)
                if unit == "%"
                else None
            )
            yield dict(
                field=key,
                raw=raw,
                unit=unit,
                normalized=normalized,
                standard_unit="元" if unit in SCALE else unit,
                column=col,
                line=card.get("parent_ref", {}).get("line", i),
                index=j,
                evidence_id=row["evidence_id"],
                run=row["run"],
                source=card.get("source"),
                verified=bool(
                    normalized
                    and (
                        card.get("verification_status") == "exact"
                        or col in card.get("balanced_columns", [])
                    )
                    and card.get("scope") == "合并"
                    and not card.get("conflict")
                    and not card.get("incomparable")
                ),
            )


def indexed(path, session, rows, bank):
    from .project_events import extract

    records = []
    documents = {}
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS project_states "
            "(identity TEXT PRIMARY KEY, data TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS project_documents "
            "(id INTEGER PRIMARY KEY, content TEXT UNIQUE)"
        )
        for r in rows:
            original = bank[r["run"], r["evidence_id"]]
            card = restore(
                {
                    k: v
                    for k, v in original.items()
                    if k not in ("parent_ref", "balanced_columns")
                },
                r,
            )
            content = card.get("content") or ""
            if content not in documents:
                db.execute(
                    "INSERT OR IGNORE INTO project_documents(content) VALUES (?)",
                    (content,),
                )
                documents[content] = db.execute(
                    "SELECT id FROM project_documents WHERE content=?", (content,)
                ).fetchone()[0]
            identity = json.dumps(
                [
                    session,
                    r["object_id"],
                    r["name"],
                    r["year"],
                    r["disclosed"],
                    r["version"],
                    r["run"],
                    r["evidence_id"],
                    card.get("unit"),
                    card.get("verification_status"),
                    card.get("source"),
                    documents[content],
                    card.get("parent_ref"),
                    card.get("balanced_columns"),
                    card.get("scope"),
                    card.get("conflict"),
                    card.get("incomparable"),
                    r["company"],
                    r["scope"],
                    r["perimeter"],
                ],
                ensure_ascii=False,
            )
            hit = db.execute(
                "SELECT data FROM project_states WHERE identity=?", (identity,)
            ).fetchone()
            if hit:
                records.append(json.loads(hit[0]))
                continue
            item = {
                k: r[k]
                for k in (
                    "object_id",
                    "company",
                    "name",
                    "year",
                    "disclosed",
                    "version",
                    "run",
                    "evidence_id",
                    "scope",
                    "perimeter",
                )
            }
            if card.get("parent_ref"):
                item["parent_ref"] = card["parent_ref"]
            item["cells"] = list(cells_for(r, card))
            item["attributes"] = [list(pair) for pair in extract(r, card)]
            db.execute(
                "INSERT OR IGNORE INTO project_states VALUES (?,?)",
                (identity, json.dumps(item, ensure_ascii=False)),
            )
            records.append(item)
    return records


def retrieve(records, req, vectors=semantic):
    entries = [
        r
        for r in records
        if r["company"] == req.company
        and r["disclosed"] <= req.as_of.isoformat()
        and req.start <= r["year"] <= req.end
        and (not req.entity_id or r["object_id"] == req.entity_id)
    ]
    if not entries:
        return []
    q = normalize(req.query)
    texts = [
        " ".join(
            [r["name"], str(r["year"]), r["scope"], r["perimeter"]]
            + [x["field"] for x in r["cells"]]
            + [v for k, v in r["attributes"] if k in ("状态", "描述")]
        )
        for r in entries
    ]
    lex = [
        max(WRatio(q, normalize(t)), WRatio(q, normalize(r["name"])))
        for r, t in zip(entries, texts)
    ]
    scores = [lex]
    if q and req.match_mode == "hybrid":
        x = vectors([req.query] + texts)
        if x is not None:
            scores.append(x[1:] @ x[0])
    ranks = [0.0] * len(entries)
    for channel in scores:
        values = sorted(set(channel), reverse=True)
        rank = {v: i for i, v in enumerate(values, 1)}
        for i, v in enumerate(channel):
            ranks[i] += 1 / (60 + rank[v])
    result = {}

    def exact(i):
        return (
            req.query.strip() == entries[i]["name"]
            or entries[i]["object_id"] == req.entity_id
        )

    for i in sorted(
        range(len(entries)),
        key=lambda i: (not exact(i), -ranks[i], entries[i]["object_id"]),
    ):
        uid = entries[i]["object_id"]
        if uid in result or (
            q
            and not exact(i)
            and (
                req.match_mode == "exact"
                or (lex[i] < 50 and (len(scores) == 1 or scores[1][i] < 0.65))
            )
        ):
            continue
        history = [
            r
            for r in records
            if r["object_id"] == uid
            and r["company"] == req.company
            and r["disclosed"] <= req.as_of.isoformat()
        ]
        result[uid] = dict(
            entity_id=uid,
            aliases=sorted({r["name"] for r in history}),
            matched=entries[i]["evidence_id"],
            match="candidate" if q and not exact(i) else "track",
            history=history,
        )
        if len(result) >= req.top_k:
            break
    return list(result.values())
