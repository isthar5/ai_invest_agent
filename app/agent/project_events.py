"""Financial adaptation of lingcco/EventMemAgent (Apache-2.0, see third_party/temporal).
203e635b4663734716cd509fd47f9131933f3a37: memory/builder.py process_video,
memory/preprocess.py Event and agent/tools.py _search_memory under eventmemagent/.
Modified for annual observations, deterministic captions and disclosure-time links.
"""

import json
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from itertools import groupby
from uuid import NAMESPACE_URL, uuid5

from .temporal import semantic

FIELDS = {
    "预算数": "预算",
    "投资预算": "预算",
    "本期转入固定资产金额": "转固",
    "累计投资": "累计投资",
    "工程进度": "进度",
    "期末余额": "在建余额",
    "建设状态": "状态",
    "项目状态": "状态",
    "项目进展": "描述",
}
STATUS = {
    "开工": "启动",
    "已开工": "启动",
    "在建": "持续建设",
    "建设中": "持续建设",
    "已投产": "投产",
    "投产": "投产",
    "已暂停": "暂停",
    "暂停": "暂停",
    "终止": "终止",
    "已终止": "终止",
    "延期": "延期",
    "已延期": "延期",
}


def extract(row, card):
    header = []
    for line in (card.get("content") or "").splitlines():
        cells = [v.strip() for v in line.strip().split("|")]
        if len(cells) > 2 and cells[0] == "" and cells[-1] == "":
            cells = cells[1:-1]
        if cells[0] in ("项目名称", "工程名称", "在建工程项目"):
            header = cells
            continue
        if cells[0] != row["name"]:
            continue
        # A clipped right edge is safe only for an anchored percentage column.
        if len(header) > len(cells) and "工程进度" in header:
            i = header.index("工程进度")
            if (
                i > 1
                and i < len(cells) - 1
                and "投入占预算" in header[i - 1]
                and re.fullmatch(r"\d+(?:\.\d+)?[%％]", cells[i])
                and Decimal(cells[i][:-1]) <= 100
            ):
                yield "进度", cells[i][:-1]
            continue
        if len(header) != len(cells):
            continue
        for col, raw in zip(header, cells):
            key = FIELDS.get(col.replace("（%）", "").replace("(%)", ""))
            if not key or not raw:
                continue
            if key in ("状态", "描述", "进度") and raw in STATUS:
                yield "状态", STATUS[raw]
                continue
            if key == "描述":
                if len(raw) <= 120 and not re.search(r"\d", raw):
                    yield key, raw
                continue
            if key == "状态":
                continue
            if key == "进度":
                if not (raw.endswith(("%", "％")) or "%" in col or "％" in col):
                    if re.fullmatch(r"\d+(?:\.\d+)?", raw) and Decimal(raw) <= 100:
                        yield "原列进度(单位未明)", raw
                    continue
                raw = raw.rstrip("%％")
            elif "工程进度" not in "".join(header) and "转入固定资产" not in "".join(
                header
            ):
                continue
            if not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", raw):
                continue
            value = Decimal(raw.replace(",", ""))
            if key == "进度":
                if value <= 100:
                    yield key, str(value.normalize() if value % 1 else int(value))
            elif key == "转固" and value > 0:
                yield "转固披露", "是"
            if (
                key != "进度"
                and card.get("verification_status") == "exact"
                and card.get("unit") in ("元", "万元", "亿元")
                and card.get("scope") == "合并"
            ):
                yield key, str(value)


def states(rows, bank, cache=None):
    for year, items in groupby(rows, lambda r: r["year"]):
        fields = {}
        sources = []
        parents = []
        versions = set()
        for r in items:
            card = bank[r["run"], r["evidence_id"]]
            from .project_states import cells_for

            rec = (
                cache.get((r["object_id"], r["run"], r["evidence_id"], r["name"]))
                if cache
                else None
            )
            pairs = [
                (k, v)
                for k, v in (rec["attributes"] if rec else extract(r, card))
                if k not in ("预算", "在建余额", "累计投资", "转固")
            ]
            for cell in rec["cells"] if rec else cells_for(r, card):
                if cell["verified"]:
                    pairs.append(
                        (cell["field"], (cell["normalized"], cell["standard_unit"]))
                    )
            if not pairs:
                continue
            sources.append([r["run"], r["evidence_id"]])
            parent = rec.get("parent_ref") if rec else None
            if parent:
                parents.append(parent)
            versions.add(parent["version"] if parent else r["version"])
            for k, v in pairs:
                fields.setdefault(k, set()).add(v)
        if not sources or len(versions) != 1:
            continue
        state = {k: next(iter(v)) for k, v in fields.items() if len(v) == 1}
        if state:
            yield dict(
                state,
                year=year,
                version=versions.pop(),
                sources=sources,
                parents=parents,
            )


def boundary(a, b, vectors):
    from app.retrieval.table_evidence import continuity

    check = continuity(a, b)

    types = [check] if check and check not in ("一致", "舍入范围内") else []
    changes = {}
    if b.get("状态") and (
        not a or a.get("状态") != b["状态"] or b["状态"] == "持续建设"
    ):
        types.append(b["状态"])
    if "转固披露" in b:
        types.append("发生转固")
    if a and a["version"] == b["version"]:
        field = "原列进度(单位未明)"
        if field in a and field in b and Decimal(a[field]) != Decimal(b[field]):
            types.append("进度列变化待核")
        for k in (
            "进度",
            "预算",
            "在建余额",
            "累计投资",
            "转固",
            "其他减少",
            "本期增加",
            "本年投入",
            "投入比例",
        ):
            if k not in a or k not in b:
                continue
            if k == "进度":
                x, y, u = a[k], b[k], "百分点"
            else:
                if check and check not in ("一致", "舍入范围内"):
                    continue
                (x, u), (y, v) = a[k], b[k]
                if u == v == "%":
                    u = v = "百分点"
                if u != v or b["version"] == "未知":
                    continue
            delta = Decimal(y) - Decimal(x)
            if delta:
                changes[k] = [str(delta), u]
                types.append(
                    {"进度": "进度变化", "预算": "预算调整"}.get(k, k + "变化")
                )
        if a.get("描述") and b.get("描述") and a["描述"] != b["描述"]:
            x = vectors([a["描述"], b["描述"]])
            if x is not None and float(x[0] @ x[1]) < 0.75:
                types.append("描述变化待核")
    return types, changes


def timeline(rows, bank, vectors=semantic, cache=None):
    from app.retrieval.table_evidence import continuity

    events = []
    previous = None
    lookup = {(r["run"], r["evidence_id"]): r for r in rows}
    for current in states(rows, bank, cache):
        types, changes = boundary(previous, current, vectors)
        if types:
            refs = (previous or {}).get("sources", []) + current["sources"]
            raw = [lookup[tuple(ref)] for ref in refs]
            last = raw[-1]
            uid = last["object_id"]
            caption = "、".join(types)
            event = dict(
                event_id=str(uuid5(NAMESPACE_URL, json.dumps([uid, refs, caption]))),
                entity_id=uid,
                name=last["name"],
                company=last["company"],
                event_type=caption,
                previous_state=previous,
                current_state=current,
                period_start=(previous or current)["year"],
                period_end=current["year"],
                disclosed_at=max(r["disclosed"] for r in raw),
                numeric_changes=changes,
                balance_check=continuity(previous, current),
                evidence_ids=list(dict.fromkeys(r["evidence_id"] for r in raw)),
                scope=last["scope"],
                perimeter=last["perimeter"],
                change_from_previous=None,
                change_to_next=None,
                confidence="待核" if "待核" in caption else "表格观测",
            )
            if events:
                prev = events[-1]
                link = dict(
                    before=prev["event_id"],
                    after=event["event_id"],
                    description=prev["event_type"] + " → " + caption,
                )
                prev["change_to_next"] = link
                event["change_from_previous"] = link
            events.append(event)
        previous = current
    return events


def query_events(path, session, rows, bank, req):
    """Cache only changed tracks. Scope each projection to the visible input history."""
    from .project_states import indexed

    visible = [r for r in rows if r["disclosed"] <= req.as_of.isoformat()]
    cache = {
        (r["object_id"], r["run"], r["evidence_id"], r["name"]): r
        for r in indexed(path, session, visible, bank)
    }
    out = []
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS financial_events "
            "(projection TEXT PRIMARY KEY, events TEXT)"
        )
        for uid, group in groupby(
            sorted(rows, key=lambda r: (r["object_id"], r["year"], r["disclosed"])),
            lambda r: r["object_id"],
        ):
            track = [r for r in group if r["disclosed"] <= req.as_of.isoformat()]
            if not track:
                continue
            key = json.dumps(
                [
                    "t5",
                    session,
                    uid,
                    [
                        (
                            r["run"],
                            r["evidence_id"],
                            r["disclosed"],
                            r["version"],
                            r["name"],
                        )
                        for r in track
                    ],
                    list(states(track, bank, cache)),
                ],
                ensure_ascii=False,
            )
            prior = db.execute(
                "SELECT events FROM financial_events WHERE projection=?", (key,)
            ).fetchone()
            if prior:
                events = json.loads(prior[0])
            else:
                events = timeline(track, bank, cache=cache)
                db.execute(
                    "INSERT OR IGNORE INTO financial_events VALUES (?,?)",
                    (key, json.dumps(events, ensure_ascii=False)),
                )
            for e in events:
                if (
                    req.start <= e["period_end"] <= req.end
                    and (not req.entity_id or uid == req.entity_id)
                    and (not req.event_type or req.event_type in e["event_type"])
                ):
                    if (
                        req.operation != "get_event_transitions"
                        or e["change_from_previous"]
                    ):
                        out.append(json.loads(json.dumps(e)))
    return sorted(out, key=lambda e: e["period_end"])


def report_event(event):
    """Keep unscaled source cells outside the model context."""
    result = dict(event)
    for key in ("previous_state", "current_state"):
        if event[key]:
            result[key] = {
                k: v for k, v in event[key].items() if k != "原列进度(单位未明)"
            }
    return result
