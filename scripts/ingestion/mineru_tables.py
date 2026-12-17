"""MinerU HTML grid and limited Wanhua sample adapter."""

import re
from decimal import Decimal, ROUND_HALF_UP
from html import unescape
from xml.etree import ElementTree as ET


TABLE = re.compile(r"<table>.*?(?:</table>|$)", re.S)


def grid(html):
    root = ET.fromstring(html.replace("&", "&amp;"))
    if root.find(".//table") is not None:
        raise ValueError("Nested table")
    cells = {}
    rows = root.findall(".//tr")
    width = 0
    for i, row in enumerate(rows):
        j = 0
        for cell in row:
            while (i, j) in cells:
                j += 1
            h, w = (int(cell.get(k, "1")) for k in ("rowspan", "colspan"))
            if not (1 <= h <= len(rows) - i and 1 <= w <= 256):
                raise ValueError("Invalid span")
            value = unescape("".join(cell.itertext())).strip()
            for r in range(i, i + h):
                for c in range(j, j + w):
                    if (r, c) in cells:
                        raise ValueError("Overlapping spans")
                    cells[r, c] = value
            j += w
            width = max(width, j)
    return [[cells.get((i, j), "") for j in range(width)] for i in range(len(rows))]


def number(raw):
    s = raw.strip().replace("（", "(").replace("）", ")")
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    if re.fullmatch(r"-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", s):
        return Decimal(s.replace(",", ""))
    return None


def growth(current, previous):
    if current is None or previous is None or previous <= 0:
        return None
    return ((current - previous) * 100 / previous).quantize(
        Decimal(".01"), rounding=ROUND_HALF_UP
    )


def period(header, year):
    if header in ("期初余额", "期末余额"):
        return f"{year - int(header == '期初余额')}年末"
    quarter = re.match(r"第[一二三四]季度", header)
    if quarter:
        return str(year) + "年" + quarter[0]
    return header if re.fullmatch(r"20\d{2}年末?", header) else None


def row_chunks(rows, year, section):
    headers = rows[0]
    for index, row in enumerate(rows[1:], 1):
        metric = row[0]
        if not metric and row[1].endswith("年末"):
            headers = row
            continue
        unit = "元/股" if "元/股" in metric else "%" if "%" in metric else "元"
        parts = [f"万华化学 {year}年年报 {section} {metric}"]
        facts = []
        for col, (head, raw) in enumerate(zip(headers[1:], row[1:]), 1):
            when = period(head, year)
            value = number(raw)
            if when and value is not None:
                parts.append(f"{when} {head if '余额' in head else ''} {raw}{unit}")
                facts.append(
                    dict(
                        period=when,
                        header=head,
                        value=str(value),
                        unit=unit,
                        raw=raw,
                        column=col,
                    )
                )
            elif raw:
                parts.append(f"{head} {raw}")
        yield dict(text=" | ".join(parts), metric=metric, facts=facts, row_index=index)


def locate_row(pages, start, facts):
    if not facts:
        return start
    candidates = [
        n
        for n in (start, start + 1)
        if n in pages
        and all(
            re.search(r"(?<![\d.,])" + re.escape(v["raw"]) + r"(?![\d.,])", pages[n])
            for v in facts
        )
    ]
    if len(candidates) != 1:
        raise ValueError(("Unverified row", start, facts))
    return candidates[0]


def sample_tables(text, year, pages, mode):
    if "600309" not in text[:150] or f"{year}年年度报告" not in text[:150].replace(
        " ", ""
    ):
        raise ValueError("Wrong Markdown cover")
    chunks = []
    seen = set()
    tables = list(re.finditer(r"<table>.*?</table>", text, re.S))
    for idx, match in enumerate(tables):
        rows = grid(match[0])
        head = rows[0]
        if head[0] in ("主要会计数据", "主要财务指标"):
            section = head[0]
        elif (
            len(rows) > 1
            and len(head) > 1
            and "第一季度" in head[1]
            and rows[1][0] == "营业收入"
        ):
            section = "分季度主要财务数据"
        elif head == ["项目", "期末余额", "期初余额"] and "银行存款" in [
            r[0] for r in rows
        ]:
            section = "财务报表附注 货币资金"
        else:
            continue
        if section != "主要财务指标":
            prefix = text[max(0, match.start() - 80) : match.start()]
            if not re.search(r"单位[:：]\s*元\s*币种[:：]\s*人民币\s*$", prefix):
                raise ValueError(("Unverified currency or scale", section))
        elif any("%" not in r[0] and "元/股" not in r[0] for r in rows[1:]):
            raise ValueError("Unknown financial indicator unit")
        anchors = {v for row in rows[1:] for v in row[1:] if number(v) is not None}
        matches = [
            p
            for p, body in pages.items()
            if sum(v in re.sub(r"\s", "", body) for v in anchors)
            >= max(3, len(anchors) * 0.75)
        ]
        if len(matches) != 1 or section in seen:
            raise ValueError((section, matches))
        seen.add(section)
        for part in row_chunks(rows, year, section):
            page = locate_row(pages, matches[0], part["facts"])
            if mode == "flat":
                part = dict(text=" ".join(rows[part["row_index"]]))
            chunks.append(dict(part, section=section, page_num=page, table_index=idx))
    print(year, len(tables), "tables scanned", sorted(seen))
    if len(seen) != 4:
        raise ValueError(seen)
    return chunks


def reconcile(samples):
    """Compare disclosures by section, metric, accounting period and unit."""
    grouped = {}
    for year, chunks in samples.items():
        for chunk in chunks:
            for fact in chunk.get("facts", []):
                key = (chunk["section"], chunk["metric"], fact["period"], fact["unit"])
                reports = grouped.setdefault(key, {})
                if year in reports:
                    raise ValueError(("Duplicate fact", year, key))
                reports[year] = Decimal(fact["value"])
    conflicts = {
        key: values for key, values in grouped.items() if len(set(values.values())) > 1
    }
    return grouped, conflicts


def check_sample(samples):
    grouped, conflicts = reconcile(samples)
    print(
        "Facts",
        sum(map(len, grouped.values())),
        "overlap",
        sum(len(v) > 1 for v in grouped.values()),
    )
    if conflicts:
        raise ValueError(("Conflicting reports", conflicts))

    def get(section, metric, period, year):
        return grouped[section, metric, period, "元"][year]

    for year in samples:

        def cash(metric):
            return get("财务报表附注 货币资金", metric, f"{year}年末", year)

        if sum(cash(m) for m in ("库存现金", "银行存款", "其他货币资金")) != cash(
            "合计"
        ):
            raise ValueError(("Cash mismatch", year))
        for metric in (
            "营业收入",
            "归属于上市公司股东的净利润",
            "经营活动产生的现金流量净额",
        ):
            annual = get("主要会计数据", metric, f"{year}年", year)
            total = sum(
                get("分季度主要财务数据", metric, f"{year}年第{q}季度", year)
                for q in "一二三四"
            )
            if total != annual:
                raise ValueError(("Quarter mismatch", year, metric, total, annual))
    a, b = sorted(samples)
    rate = growth(*(get("主要会计数据", "营业收入", f"{y}年", y) for y in (b, a)))
    print("Revenue growth (%)", rate)
    return rate
