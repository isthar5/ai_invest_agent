"""Offline original-disclosure quarterly reconciliation, no online date inference."""

import re
from decimal import Decimal
from pathlib import Path

import pymupdf

LABELS = (
    "营业收入",
    "归属于上市公司股东的净利润",
    "归属于上市公司股东的扣除非经常性损益的净利润",
    "经营活动产生的现金流量净额",
)
PERIODS = ("第一季度", "半年度", "第三季度", "年度")
NUMBER = re.compile(r"-?\d{1,3}(?:,\d{3}){2,}\.\d{2}")


def compact(s):
    s = re.sub(r"(?<=\.\d\d)\s+(?=[-\d])", "|", s)
    return (
        re.sub(r"\s+", "", s)
        .replace("损益后的净利润", "损益的净利润")
        .replace("－", "-")
    )


def amount(s):
    return Decimal(s.replace(",", ""))


def rows(text):
    for key in LABELS:
        wrap = None
        match = re.search(re.escape(key) + r"(?:（元）|\(元\))?(?=-?\d|不适用|—)", text)
        if not match or key[:8] in text[: match.start()]:
            for pos in range(len(key) - 1, 6, -1):
                wrap = re.search(
                    re.escape(key[:pos])
                    + r"(?=-?\d|不适用)(.{1,180}?)年[^\d]{0,6}报告\d+/\d+"
                    + re.escape(key[pos:]),
                    text,
                )
                if wrap:
                    yield key, list(map(amount, NUMBER.findall(wrap[1])))
                    break
            if wrap or not match:
                continue
        section = text[match.end() :]
        end = re.search("[\u4e00-\u9fff]", section.replace("不适用", "   "))
        vals = NUMBER.findall(section[: end.start() if end else 220])
        yield key, list(map(amount, vals))


def read_pdf(path, q):
    with pymupdf.open(path) as doc:
        pages = [
            compact(doc[i].get_text())
            for i in range(min(17 if q == 4 else 12, len(doc)))
        ]
    text = "".join(pages)
    offset = text.find("第四季度")
    if q == 4 and offset < 0:
        raise ValueError(path.name)
    window = text[:offset] if q == 4 else text

    def page(first, part, key):
        pos = first + part.index(key)
        for i, p in enumerate(pages, 1):
            pos -= len(p)
            if pos < 0:
                return i

    values = {}
    for key, vals in rows(window):
        if vals:
            values[key] = (vals, page(0, window, f"{vals[0]:,.2f}"))
    direct = {}
    if q == 4:
        part = text[offset : offset + 1300]
        for key, vals in rows(part):
            if len(vals) == 4:
                direct[key] = (vals, page(offset, part, f"{vals[0]:,.2f}"))
    heading = window[: window.find("营业收入")][-110:]
    return values, direct, "调整前" in heading and "调整后" in heading


def reports(root):
    groups = {}
    for path in root.rglob("*.pdf"):
        m = re.fullmatch(
            r"(.+?)_(\d{6})_(\d{4})年(第一季度|半年度|第三季度|年度)报告", path.stem
        )
        if not m:
            continue
        company, ticker, year, part = m.groups()
        files = groups.setdefault((company, ticker, int(year)), {})
        slot = PERIODS.index(part) + 1
        if slot in files:
            raise ValueError("duplicate report")
        files[slot] = path
    return groups


def markdown_check(folder, path, key, value):
    if not folder:
        return ""
    files = list(folder.glob("MinerU_markdown_" + path.stem + "_*.md"))
    if len(files) != 1:
        return ""
    from scripts.ingestion.mineru_tables import TABLE, grid
    from xml.etree.ElementTree import ParseError

    for i, m in enumerate(TABLE.finditer(files[0].read_text("utf-8")), 1):
        if i > 28:
            break
        try:
            table = grid(m.group())
        except (ValueError, ParseError):
            continue
        for line in table:
            if (
                line
                and compact(line[0]).replace("（元）", "").replace("(元)", "") == key
                and any(compact(v) == f"{value:,.2f}" for v in line[1:])
            ):
                return f"{files[0].name}#{i}"
    return "未匹配"


def convert(values):
    return [x - (values[i - 1] if i else 0) for i, x in enumerate(values)]


def reconcile(files, folder=None):
    reports_by_slot = [read_pdf(files[i], i) for i in range(1, 5)]
    for key in LABELS:
        annual, page = reports_by_slot[3][1][key]
        cells = [item[0][key] for item in reports_by_slot]
        third = cells[2][0]
        # The two comparative blocks have equal width for these Q3 templates.
        cash = key == LABELS[-1]
        if len(third) not in ((1, 3) if cash else (2, 6)):
            raise ValueError(f"ambiguous Q3 layout: {files[3]} {key}")
        ytd = [v[0][0] for v in cells]
        if not cash:
            ytd[2] = third[len(third) // 2]
        derived = convert(ytd)
        consistent = sum(annual) == ytd[3]
        for i, val in enumerate(derived):
            previous_ok = not i or sum(annual[:i]) == ytd[i - 1]
            ok = consistent and previous_ok and val == annual[i]
            if i == 2 and not cash:
                ok = ok and third[0] == val
            yield dict(
                metric=key,
                basis_boundary=reports_by_slot[3][2],
                quarter=i + 1,
                annual_value=annual[i],
                cumulative=ytd[i],
                derived=val,
                difference=val - annual[i],
                verified=ok,
                report=files[i + 1].name,
                previous_report=files[i].name if i else "",
                annual_report=files[4].name,
                pdf_page=cells[i][1],
                prior_page=cells[i - 1][1] if i else "",
                annual_page=page,
                markdown=markdown_check(folder, files[i + 1], key, ytd[i]),
            )


def scan(records):
    from datetime import date
    from itertools import groupby
    from app.agent.financial_series import FinancialObservation
    from app.agent.temporal_detection import DetectionConfig, run_detection

    # All observations become available together at local verification.
    # Do not use this batch for historical online signals.
    snapshot = date.today()

    def group(r):
        return r["ticker"], r["metric"]

    for (ticker, metric), items in groupby(sorted(records, key=group), key=group):
        inputs = []
        epoch = 0
        for r in sorted(items, key=lambda x: (x["year"], x["quarter"])):
            if r["basis_boundary"] and r["quarter"] == 1:
                epoch += 1
            if r["verified"]:
                inputs.append(
                    FinancialObservation(
                        r["company"],
                        ticker,
                        metric,
                        r["year"],
                        snapshot,
                        r["annual_value"],
                        "元",
                        "合并",
                        "离线核对快照",
                        (
                            f"{r['report']}#p{r['pdf_page']}",
                            f"{r['annual_report']}#p{r['annual_page']}",
                            *(
                                [f"{r['previous_report']}#p{r['prior_page']}"]
                                if r["prior_page"]
                                else []
                            ),
                        ),
                        True,
                        "quarter",
                        r["quarter"],
                        perimeter=str(epoch),
                    )
                )
        for _, chunk in groupby(
            enumerate(inputs),
            key=lambda pair: (pair[1].perimeter, pair[1].index - pair[0]),
        ):
            seq = [v for _, v in chunk]
            for method in ("pelt", "binseg"):
                result = run_detection(seq, snapshot, DetectionConfig(algorithm=method))

                def label(o):
                    return f"{o.year}Q{o.slot}"

                yield dict(
                    company=seq[0].company,
                    metric=metric,
                    start=label(seq[0]),
                    end=label(seq[-1]),
                    n=len(seq),
                    method=method,
                    status=result.status,
                    candidates=[(label(p.after), p.direction) for p in result.changes],
                )


def main():
    import argparse
    import csv

    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--markdown", type=Path)
    args = parser.parse_args()
    records = []
    for (company, ticker, year), files in sorted(reports(args.root).items()):
        if len(files) != 4:
            raise ValueError(f"incomplete {company} {year}")
        records.extend(
            dict(company=company, ticker=ticker, year=year, **row)
            for row in reconcile(files, args.markdown)
        )
    if not records:
        raise ValueError("no reports")
    args.output.mkdir(parents=True, exist_ok=True)
    for name, data in [("quarterly", records), ("changes", list(scan(records)))]:
        if not data:
            continue
        with (args.output / (name + ".csv")).open(
            "w", encoding="utf-8-sig", newline=""
        ) as f:
            writer = csv.DictWriter(f, fieldnames=list(data[0]))
            writer.writeheader()
            writer.writerows(data)
    print(len(records), sum(r["verified"] for r in records))


if __name__ == "__main__":
    main()
