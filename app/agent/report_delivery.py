"""Read-only review of the delivered Markdown against the run's evidence."""

import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from difflib import SequenceMatcher

from .research_report import SECTIONS, build, render_report, diagnose


def changes(old, new):
    # Keep punctuation and financial expressions intact. IDs are compared separately.
    def tokens(text):
        return re.findall(r"[A-Za-z0-9.,%+-]+|.", text, re.S)

    a, b = tokens(old), tokens(new)
    return [
        (op, "".join(a[i:j]), "".join(b[k:end]))
        for op, i, j, k, end in SequenceMatcher(
            None, a, b, autojunk=False
        ).get_opcodes()
    ]


def workspace(state, reader):
    report = state["annual_report"]
    cards = report["evidence"]
    md = report["markdown"]
    read = lru_cache(None)(reader)
    errors, warnings = [], []
    inputs = {}
    try:
        fresh = build(state, read)
    except (KeyError, ValueError):
        errors.append("无法从本次研究记录重建财务证据")
        fresh = {}

    def signature(key, card):
        return (key.split(".")[0], card["kind"], card.get("metric"))

    expected = {
        signature(k, c): c for k, c in fresh.items() if c["kind"] in ("计算", "报表")
    }
    seen = set()
    checked = 0
    for key, card in cards.items():
        if (card.get("company"), card.get("report_year"), card.get("scope")) != (
            state["companies"][0],
            state["years"][0],
            "合并",
        ):
            errors.append(f"{key} 企业、年度或口径冲突")
        if not card.get("page_num"):
            warnings.append(f"{key} 页码缺失")
        if card["kind"] not in ("计算", "报表"):
            continue
        sig = signature(key, card)
        ref = expected.get(sig)
        if (
            not ref
            or sig in seen
            or any(
                card.get(f) != ref.get(f)
                for f in ("content", "formula", "inputs", "versions", "delta")
            )
        ):
            errors.append(f"{key} 金额、公式或输入与底稿不一致")
            continue
        seen.add(sig)
        for eid in ref["inputs"]:
            fact = read(eid)
            raw = fact.get("raw_fact") or {}
            scale = {"元": 1, "万元": 10000, "亿元": 100000000}.get(raw.get("unit"))
            if scale and raw.get("raw") is not None:
                try:
                    amount = Decimal(
                        str(raw["raw"]).replace(",", "").replace("，", "").strip()
                    )
                    if not amount.is_finite() or amount * scale != Decimal(
                        str(fact["yuan"])
                    ):
                        errors.append(f"{key} 原始单元格与标准化金额不符")
                except InvalidOperation:
                    warnings.append(f"{key} 原始单元格格式需核对")
            else:
                warnings.append(f"{key} 无法独立换算原始金额")
            if raw.get("period") and raw["period"] != fact["period"]:
                errors.append(f"{key} 原始期间不一致")
            inputs[eid] = {
                f: fact.get(f)
                for f in (
                    "metric",
                    "period",
                    "yuan",
                    "scope",
                    "disclosure_version",
                    "section",
                    "page_num",
                    "source",
                )
            }
        checked += 1
    if expected.keys() - seen:
        errors.append("缺少可核验的财务行")
    # Parse final table rows without dropping empty fields or collapsing duplicates.
    rows = set()
    for line in md.splitlines():
        if not line.startswith("|") or line.startswith(("| 索引 |", "|---")):
            continue
        cells = [v.strip() for v in line.strip()[1:-1].split("|")]
        key = cells[0]
        item = cards.get(key, {})
        if (
            key in rows
            or item.get("kind") not in ("计算", "报表")
            or cells[1:3] != [item.get("kind"), item.get("content")]
            or len(cells) != 4
        ):
            errors.append(f"{key} 最终表格异常")
        rows.add(key)
    if rows != {k for k, c in cards.items() if c["kind"] in ("计算", "报表")}:
        errors.append("表格索引不完整")
    sections = report["model_sections"]
    remaining = set(map(int, report["quality"]["remaining"]))
    effective = [{} if i in remaining else r for i, r in enumerate(sections, 1)]
    if render_report(state, cards, effective) != md:
        errors.append("交付文本、引文或页码与定稿不符")
    if remaining or diagnose(sections, cards) or md.count("\n## ") != len(SECTIONS):
        warnings.append("章节存在未通过检查的分析或已使用回退内容")
    if state.get("conflicts"):
        warnings.append("存在不可比的历史披露，相关趋势需复核")
    versions = [report["initial_sections"]] + [h["sections"] for h in report["history"]]
    parts = re.split(r"(?m)^## \d+　[^\n]*\n", md)
    chapters = []
    for i, title in enumerate(SECTIONS, 1):
        body = parts[i].strip() if i < len(parts) else ""
        analysis = body.split("\n\n")[0]
        refs = re.findall(
            r"S\d+\.\d+",
            "\n".join(line for line in body.splitlines() if line.startswith("*依据")),
        )
        if any(k not in cards for k in refs):
            errors.append(f"第{i}节引用不存在")
        if not refs:
            warnings.append(f"第{i}节缺少分析引用")
        versions_diff = []
        for version in versions:
            old = (
                version[i - 1]
                if i <= len(version) and isinstance(version[i - 1], dict)
                else {}
            )
            old_refs = old.get("refs")
            old_text = str(old.get("text") or "")
            final_text = analysis.split("**　", 1)[-1]
            versions_diff.append(
                dict(
                    spans=changes(old_text, final_text),
                    refs=[k for k in old_refs if isinstance(k, str)]
                    if isinstance(old_refs, list)
                    else [],
                    kind=old.get("kind"),
                )
            )
        chapters.append(dict(title=title, body=body, diffs=versions_diff, refs=refs))
    quality = dict(
        status="blocked" if errors else "review" if warnings else "pass",
        errors=errors,
        warnings=warnings,
        checked=checked,
    )
    return dict(
        header=parts[0], chapters=chapters, cards=cards, inputs=inputs, quality=quality
    )
