"""Parent lookup and cell lineage for parsed financial tables.

Independent implementation inspired by Docling Core 0d3ae38f TableData (MIT),
MinerU 6ce7fe5c backend/postprocess/table_merge (custom license; no copied code)
and LlamaIndex 84453fa8 AutoMergingRetriever._get_parents_and_merge (MIT).
"""

from decimal import Decimal
from functools import lru_cache
import json
import os
from pathlib import Path
import re


def split(line):
    cells = [s.strip() for s in line.split("|")]
    return cells[1:-1] if len(cells) > 2 and cells[0] == cells[-1] == "" else cells


def headers(levels):
    if not levels or len({len(row) for row in levels}) != 1:
        return []
    return ["/".join(dict.fromkeys(x for x in col if x)) for col in zip(*levels)]


def continuation(parent, child):
    """Explicit ordered fragments only. No joins by page proximity alone."""
    if any(c.get("conflict") or c.get("incomparable") for c in (parent, child)):
        return None
    keys = (
        "company",
        "report_year",
        "source",
        "table_id",
        "scope",
        "disclosure_version",
    )
    if any(not parent.get(k) or parent[k] != child.get(k) for k in keys):
        return None
    if parent.get("unit") not in ("元", "万元", "亿元") or child.get("unit") not in (
        None,
        parent["unit"],
    ):
        return None
    if (
        not parent.get("evidence_id")
        or not isinstance(parent.get("part"), int)
        or child.get("part") != parent["part"] + 1
    ):
        return None
    head = headers(parent.get("header_rows", []))
    lines = [split(s) for s in child.get("content", "").splitlines() if s.strip()]
    if not lines or not head or any(len(s) != len(head) for s in lines):
        return None
    return dict(
        child,
        unit=parent["unit"],
        header_rows=parent["header_rows"],
        header_evidence=parent["evidence_id"],
        content="\n".join("|".join(s) for s in [head] + lines),
    )


@lru_cache(maxsize=4)
def catalog(file, stamp):
    return json.loads(Path(file).read_text("utf-8-sig"))


@lru_cache(maxsize=16)
def parents(path, stamp, company, year):
    from scripts.ingestion.temporal_tables import temporal_tables

    index = {}
    for t in temporal_tables(path, company, year):
        lines = t["content"].splitlines()
        if not lines or not lines[0].startswith(
            ("项目名称|", "工程名称|", "在建工程项目|")
        ):
            continue
        head = split(lines[0])
        for i, line in enumerate(lines[1:], 2):
            cells = split(line)
            if cells[0] and len(cells) == len(head):
                index.setdefault(cells[0], []).append((t, i, head, cells))
    return index


def restore(card, row):
    """Manifest maps exact source to a local MinerU export and disclosure version."""
    file = os.getenv("FINANCIAL_TABLE_MANIFEST")
    if not file or card.get("conflict") or card.get("incomparable"):
        return card
    try:
        meta = catalog(file, Path(file).stat().st_mtime_ns).get(card.get("source"))
        if not meta or meta["company"] != row["company"] or meta["year"] != row["year"]:
            return card
        if row["version"] not in ("未知", meta["version"]) or not meta["version"]:
            return card
        path = Path(file).parent / meta["path"]
        candidates = parents(
            path, path.stat().st_mtime_ns, row["company"], row["year"]
        ).get(row["name"], [])
    except (OSError, ValueError, KeyError, TypeError):
        return card
    hits = []
    for line in (card.get("content") or "").splitlines():
        fragment = split(line)
        if fragment[0] != row["name"]:
            continue
        for table, i, head, cells in candidates:
            if table.get("scope") != "合并" or row["scope"] not in ("合并", "未标明"):
                continue
            if card.get("scope") not in (None, "", "合并", "未标明"):
                continue
            if card.get("unit") and card["unit"] != table.get("unit"):
                continue
            if len(fragment) > len(cells) or cells[: len(fragment)] != fragment:
                continue
            if sum(bool(re.search(r"\d", x)) for x in fragment[1:]) < 2:
                continue
            hits.append((table, i, head, cells))
    if len(hits) != 1:
        return card
    table, i, head, cells = hits[0]
    balanced = reconcile_project(head, cells)
    precision = {}
    if balanced and table.get("unit") in ("元", "万元", "亿元"):
        factor = {"元": 1, "万元": 10000, "亿元": 100000000}[table["unit"]]
        for k in ("期初余额", "期末余额"):
            v = Decimal(cells[head.index(k)].replace(",", ""))
            precision[k] = [
                str(v * factor),
                str(Decimal(1).scaleb(v.as_tuple().exponent) * factor / 2),
            ]
    return dict(
        card,
        content="|".join(head) + "\n" + "|".join(cells),
        unit=table["unit"],
        scope="合并",
        parent_ref=dict(
            table=table["evidence_id"],
            line=i,
            precision=precision,
            version=meta["version"],
            scope="合并",
        ),
        balanced_columns=balanced,
    )


def reconcile_project(head, cells):
    """Require exact roll-forward without blanks or unmodelled movements."""
    signs = {
        "期初余额": 1,
        "本期增加金额": 1,
        "本期转入固定资产金额": -1,
        "本期其他减少金额": -1,
        "期末余额": -1,
    }
    if len(head) != len(cells) or any(head.count(k) != 1 for k in signs):
        return []
    if head[head.index("期初余额") : head.index("期末余额") + 1] != list(signs):
        return []
    values = [cells[head.index(k)] for k in signs]
    if any(
        not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", x) for x in values
    ):
        return []
    numbers = [Decimal(x.replace(",", "")) for x in values]
    if not any(numbers) or sum(v * s for v, s in zip(numbers, signs.values())):
        return []
    return list(signs)


def continuity(a, b):
    if not a or not (a.get("parents") or b.get("parents")):
        return None
    if not (a.get("在建余额") and b.get("在建余额")):
        return None
    if b["year"] != a["year"] + 1:
        return "非相邻期间"

    def unique(state, field):
        pairs = {
            tuple(p["precision"][field])
            for p in state["parents"]
            if field in p.get("precision", {})
        }
        return tuple(map(Decimal, pairs.pop())) if len(pairs) == 1 else None

    left = unique(a, "期末余额")
    right = unique(b, "期初余额")
    if not left or not right:
        return "缺少唯一期初期末"
    gap = abs(left[0] - right[0])
    if gap > left[1] + right[1]:
        return "余额不衔接"
    return "舍入范围内" if gap else "一致"
