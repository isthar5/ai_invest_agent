"""Offline T8.3: investigate agreed breaks against original filings."""

import argparse
import csv
import re
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path
from xml.etree.ElementTree import ParseError

import pymupdf

from app.agent.change_research import challenge, leads, plan
from scripts.ingestion.mineru_tables import TABLE, grid
from scripts.quarterly_snapshot import NUMBER, amount, compact, reports, scan


def changes(records):
    grouped = {}
    for run in scan(records):
        for period, direction in run["candidates"]:
            key = (run["company"], run["metric"], period, direction)
            grouped.setdefault(key, set()).add(run["method"])
    return [k for k, v in grouped.items() if {"pelt", "binseg"} <= v]


def read_rows(path):
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            for key in ("year", "quarter"):
                r[key] = int(r[key])
            for key in ("verified", "basis_boundary"):
                r[key] = r[key] == "True"
            for key in ("annual_value", "cumulative"):
                r[key] = Decimal(r[key])
            yield r


def pct(after, before):
    if before <= 0:
        return None
    return ((after - before) * 100 / before).quantize(
        Decimal(".01"), rounding=ROUND_HALF_UP
    )


@lru_cache(maxsize=24)
def pages(file):
    with pymupdf.open(file) as doc:
        return [p.get_text() for p in doc]


def statement(file, year, q):
    """Read both columns within the consolidated statement, including page breaks."""
    pp = pages(file)
    for i, page in enumerate(pp):
        if "合并利润表" not in page:
            continue
        text = page.split("合并利润表", 1)[1] + "\n" + "\n".join(pp[i + 1 : i + 2])
        text = text.split("母公司利润表")[0]
        head = compact(text.split("营业总收入")[0])
        if (
            not re.search(r"单位[：:]元", head)
            or f"{year}年" not in head
            or f"{year - 1}年" not in head
        ):
            continue
        if not re.search(rf"1[—－\-至~]{3 * q}月", head) or "调整" in head:
            continue
        values = {}
        refs = []
        for key in ("营业收入", "营业成本"):
            match = re.search(
                r"其中[：:]"
                + key
                + r"\s*(?:[一二三四五六七八九十]+[.、]?\d+\s+)?("
                + NUMBER.pattern
                + r")\s+("
                + NUMBER.pattern
                + r")",
                text,
            )
            if not match:
                break
            values[key] = tuple(map(amount, match.groups()))
            refs.append(
                i + 1 + int(match.start() >= len(page.split("合并利润表", 1)[1]))
            )
        if len(values) == 2:
            return values, file.name + " p." + "/".join(map(str, sorted(set(refs))))
    return None


def bridge(files, year, q, index):
    """Use the same reporting year's comparative columns for the prior-year bridge."""
    current = statement(files[q], year, q)
    prior = statement(files[q - 1], year, q - 1) if q > 1 else None
    if not current or (q > 1 and not prior):
        return None
    out = []
    for j in range(2):
        if j and index[year, q, "营业收入"]["basis_boundary"]:
            break
        rev, cost = [
            current[0][key][j] - (prior[0][key][j] if prior else 0)
            for key in ("营业收入", "营业成本")
        ]
        row = index.get((year - j, q, "营业收入"))
        if (
            not row
            or not row["verified"]
            or row["annual_value"] != rev
            or cost < 0
            or rev <= 0
        ):
            if j == 0:
                return None
            break
        out.append((rev, cost, rev - cost))
    return out, [x[1] for x in (current, prior) if x]


def direct_reason(file, folder, metric, expected):
    """Match current-quarter explanations to recomputed YoY."""
    if expected is None:
        return []
    paths = list(folder.glob("MinerU_markdown_" + file.stem + "_*.md"))
    if len(paths) != 1:
        return []
    result = []
    for m in TABLE.finditer(paths[0].read_text("utf8")):
        if "主要原因" not in m.group():
            continue
        try:
            g = grid(m.group())
        except (ValueError, ParseError):
            continue
        if (
            not g
            or len(g[0]) != 3
            or "变动比例" not in g[0][1]
            or "主要原因" not in g[0][2]
        ):
            continue
        for cells in g[1:]:
            if len(cells) != 3:
                continue
            name, rate, why = map(compact, cells)
            if name.replace("_", "") != metric + "本报告期" or not why:
                continue
            if (
                not re.fullmatch(r"-?\d+(\.\d+)?%?", rate)
                or Decimal(rate.rstrip("%")) != expected
            ):
                continue
            for i, p in enumerate(pages(file), 1):
                text = compact(p).replace("，", ",")
                if (name + rate) in text and why.replace("，", ",") in text:
                    result.append((why, i))
    return list(dict.fromkeys(result))


def context(file, metric):
    for i, p in enumerate(pages(file)[:45], 1):
        text = compact(p)
        match = re.search(
            re.escape(metric)
            + r"变动原因说明[：:]([^。]{1,85}?(?:。|(?=营业成本变动原因说明)))",
            text,
        )
        if match:
            return match[1], i
    return None


def yi(x):
    return f"{x / Decimal(100000000):,.2f}"


def investigate(root, folder, records):
    files = reports(root)
    for company, metric, label, direction in changes(records):
        year, q = map(int, label.split("Q"))
        idx = {
            (r["year"], r["quarter"], r["metric"]): r
            for r in records
            if r["company"] == company
        }
        row = idx[year, q, metric]
        group = files[company, row["ticker"], year]
        if group[q].name != row["report"]:
            raise ValueError("snapshot source mismatch")
        value = row["annual_value"]
        prev = idx.get((year - int(q == 1), q - 1 or 4, metric))
        last = idx.get((year - 1, q, metric))
        if row["basis_boundary"]:
            last = None
        yoy = pct(value, last["annual_value"]) if last and last["verified"] else None
        result = [
            f"## {company} {label} · {metric}",
            f"两种算法均标出分段均值{'上升' if direction == 'up' else '下降'}。"
            f"本季为 {yi(value)} 亿元。",
        ]
        rate = None
        if prev and prev["verified"] and not (q == 1 and row["basis_boundary"]):
            rate = pct(value, prev["annual_value"])
            if rate is not None:
                result.append(
                    f"环比 {rate:+}%，上季为 {yi(prev['annual_value'])} 亿元。"
                )
        if yoy is not None:
            result.append(
                f"同比 {yoy:+}%，上年同期为 {yi(last['annual_value'])} 亿元。"
            )
        result.append(
            f"分季值取自《{row['annual_report']}》第 {row['annual_page']} 页。"
        )
        if yoy is None:
            result.append("上年同期未通过可比性或数值核验，未计算同比。")
        elif rate is not None and rate * yoy < 0:
            result.append(
                "**方向差异** 环比与同比方向相反，不能据此判断持续增长或下降。"
            )
        evidence = direct_reason(group[q], folder, metric, yoy) if q in (1, 3) else []
        if len(evidence) == 1:
            why, page = evidence[0]
            result.append(
                f"**管理层单季同比解释** 《{group[q].name}》第 {page} 页披露“{why}”"
            )
        else:
            result.append(
                "**归因待核** 未定位到同时匹配指标、单季期间及同比幅度的管理层解释。"
            )
        if q in (2, 4):
            for key in ("营业收入", "营业成本"):
                excerpt = context(group[q], key)
                if excerpt:
                    why, page = excerpt
                    result.append(
                        f"**{'半年' if q == 2 else '全年'}背景** "
                        f"《{group[q].name}》第 {page} 页，"
                        f"{key}变动说明“{why}”"
                    )
        current = bridge(group, year, q, idx)
        prev_bridge = bridge(group, year, q - 1, idx) if q > 1 else None
        if current:
            rev, cost, gross = current[0][0]
            result.append(
                f"**合并利润表复算** 本季营业收入 {yi(rev)} 亿元，"
                f"营业成本 {yi(cost)} 亿元，毛利 {yi(gross)} 亿元。"
            )
            for basis, base in [
                ("同比", current[0][1] if len(current[0]) > 1 else None),
                ("环比", prev_bridge[0][0] if prev_bridge else None),
            ]:
                if not base:
                    continue
                if rev > base[0] and gross < base[2]:
                    result.append(
                        f"**{basis}核验** 收入上升但毛利下降，成本增量超过收入增量。"
                    )
                if rev < base[0] and cost < base[1] and gross < base[2]:
                    result.append(
                        f"**{basis}核验** 收入与成本均下降，收入降幅按金额计更大。"
                    )

                result.append(
                    f"{basis}收入变动 {yi(rev - base[0])} 亿元，"
                    f"成本变动 {yi(cost - base[1])} 亿元，"
                    f"毛利变动 {yi(gross - base[2])} 亿元。"
                )
            result.append(
                "计算来源为当期累计减前期累计，毛利为营业收入减营业成本。"
                + "、".join(
                    dict.fromkeys(current[1] + (prev_bridge[1] if prev_bridge else []))
                )
            )
        else:
            result.append("合并利润表无法完整定位，未计算毛利。")
        if current:
            for basis, base in [
                ("同比", current[0][1] if len(current[0]) > 1 else None),
                ("环比", prev_bridge[0][0] if prev_bridge else None),
            ]:
                if base:
                    result.extend(
                        f"**{basis}反查** " + x for x in challenge(base, current[0][0])
                    )
        hits = leads(pages(group[q])[:45], metric)
        result.append("### 补充证据与替代解释")
        result.append(
            "以下为报告原文检索线索，可能包含累计期间、行业情况或历史数据。不能直接归为当季原因。"
        )
        seen = set()
        for topic in plan(metric):
            if topic not in hits:
                continue
            _, number, sentence = hits[topic]
            if sentence in seen:
                continue
            seen.add(sentence)
            if "前三季度" in sentence or "年初至" in sentence:
                topic += "（累计期间）"
            elif q in (2, 4):
                topic += "（非单季证据）"
            result.append(f"- {topic} · 《{group[q].name}》第 {number} 页 · {sentence}")
        missing = [t for t in plan(metric) if t not in hits]
        if missing:
            result.append("当期报告检索尚缺 " + "、".join(missing) + " 的变化证据。")
        if q > 1:
            prior = leads(pages(group[q - 1])[:45], metric)
            for t in missing:
                if t in prior:
                    _, number, sentence = prior[t]
                    result.append(
                        f"前期背景（不可外推）《{group[q - 1].name}》"
                        f"第 {number} 页 · {sentence}"
                    )
                    break
        result.append(
            "待验证：用同产品售价、销量和投入单价拆分量价贡献，核对费用及税负。"
        )
        yield "\n\n".join(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("root", "markdown", "snapshot", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    body = list(investigate(args.root, args.markdown, list(read_rows(args.snapshot))))
    intro = (
        "# 季度变化点证据回查\n\n仅分析 PELT 与 Binseg 同季度同方向的候选点。"
        "按离线年报快照回看，非实时预警。同比解释不外推至环比或持续变化。"
        "毛利变动不能直接等同于归母利润变动。"
    )
    args.output.write_text("\n\n".join([intro] + body) + "\n", encoding="utf8")
    print(len(body))
