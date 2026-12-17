"""Annual report inputs. Keep searchable text even when a fact cannot be verified."""

import re
import math
from dataclasses import dataclass, field
from xml.etree.ElementTree import ParseError
from collections import Counter, defaultdict
from pathlib import Path

import pymupdf
from scripts.ingestion.mineru_tables import TABLE, grid, number

# Bump when extraction rules change. One collection never mixes parser versions.
PARSER_VERSION = "m5-r1"


def page_matcher(pages):
    """Map Markdown passages to a unique PDF page by weighted character n-grams."""
    normalized = {
        page: "".join(c.lower() for c in text if c.isalnum())
        for page, text in pages.items()
    }
    width = 4
    page_grams = {
        page: {text[i : i + width] for i in range(max(0, len(text) - width + 1))}
        for page, text in normalized.items()
    }
    frequency = Counter(gram for grams in page_grams.values() for gram in grams)
    weights = {
        gram: math.log((len(page_grams) + 1) / (count + 1)) + 1
        for gram, count in frequency.items()
    }
    inverted = defaultdict(list)
    for page, grams in page_grams.items():
        for gram in grams:
            inverted[gram].append(page)

    def locate(text):
        query = "".join(c.lower() for c in text if c.isalnum())
        grams = {query[i : i + width] for i in range(max(0, len(query) - width + 1))}
        if len(query) < 40 or not grams:
            return None
        scores = Counter()
        total = sum(weights.get(gram, 1) for gram in grams)
        for gram in grams:
            weight = weights.get(gram, 1)
            for page in inverted.get(gram, ()):
                scores[page] += weight
        ranked = sorted(
            ((score / total, page) for page, score in scores.items()), reverse=True
        )
        if not ranked:
            return None
        best = ranked[0]
        second = ranked[1][0] if len(ranked) > 1 else 0
        return best[1] if best[0] >= 0.55 and best[0] - second >= 0.06 else None

    return locate


def section_at(text, offset, headings):
    """The current Markdown heading path at a character offset."""
    path = {}
    for position, level, title in headings:
        if position > offset:
            break
        path[level] = title
        for deeper in tuple(path):
            if deeper > level:
                del path[deeper]
    return " > ".join(path[level] for level in sorted(path)) or "年报正文"


def table_headers(rows):
    """Flatten a two-row annual-report header without merging adjusted values."""
    headers = [compact(value) for value in rows[0]]
    if len(rows) < 2 or len(rows[1]) != len(headers):
        return headers, 1
    second = [compact(value) for value in rows[1]]
    qualifiers = ("调整后", "调整前", "金额", "比重", "占", "同比", "增减", "变动")
    second_text = "".join(second[1:])
    has_numeric_value = any(
        number(value) is not None or re.fullmatch(r"-?[\d,.]+[％%]", value)
        for value in second[1:]
    )
    if (
        second[0] in ("", headers[0])
        and not has_numeric_value
        and any(word in second_text for word in qualifiers)
    ):
        merged = []
        for base, sub in zip(headers, second):
            if not sub or sub == base:
                merged.append(base)
            elif sub in ("调整后", "调整前", "金额", "本期金额", "上期金额"):
                merged.append(base + sub)
            else:
                merged.append(base + sub)
        return merged, 2
    return headers, 1


def number_key(raw):
    """Canonical numeric text for matching MinerU values to PDF text extraction."""
    amount = number(raw)
    return format(amount.normalize(), "f") if amount is not None else None


@dataclass(frozen=True)
class Issue:
    """A step that could not be verified. The original text stays searchable.

    table, row and column locate it inside a report. Issues without a location
    carry a subject instead, so that each missing section stays a separate record.
    """

    reason: str
    stage: str
    table: int | None = None
    row: int | None = None
    column: int | None = None
    subject: str | None = None
    detail: str = ""

    def as_dict(self):
        return dict(
            reason=self.reason,
            stage=self.stage,
            table_index=self.table,
            row_index=self.row,
            column_index=self.column,
            subject=self.subject,
            detail=self.detail,
        )


@dataclass
class Report:
    code: str
    company: str
    year: int
    pdf: Path
    pages: dict
    markdown: str = ""

    issues: list = field(default_factory=list, init=False)

    def warn(
        self, reason, stage, table=None, row=None, column=None, subject=None, detail=""
    ):
        self.issues.append(Issue(reason, stage, table, row, column, subject, detail))

    def diagnostics(self):
        return dict(
            counts=dict(Counter(issue.reason for issue in self.issues)),
            examples=[issue.as_dict() for issue in self.issues[:5]],
        )

    @classmethod
    def read(cls, code, company, year, pdf, md=None):
        with pymupdf.open(pdf) as doc:
            pages = {p.number + 1: p.get_text() for p in doc}
        text = md.read_text(encoding="utf-8-sig") if md else ""
        for cover in ["".join(pages.values())[:16000]] + ([text[:16000]] if md else []):
            if (
                code not in cover
                or str(year) not in cover[:600]
                or compact(company) not in compact(cover)
            ):
                raise ValueError(f"Cover mismatch {pdf}")
        return cls(code, company, year, pdf, pages, text)

    def corpus(self):
        if self.markdown:

            def flatten(match):
                try:
                    return "\n".join(" | ".join(r) for r in grid(match[0]))
                except (ParseError, ValueError):
                    self.warn(
                        "invalid_html_offset", "text", subject=f"offset={match.start()}"
                    )
                    return re.sub(r"<[^>]+>", " ", match[0])

            body = TABLE.sub(flatten, self.markdown)
            inputs = [(None, body)]
        else:
            inputs = self.pages.items()
        for page, text in inputs:
            headings = [
                (
                    match.start(),
                    (
                        1
                        if len(match[1]) > 1
                        and re.match(r"^第[一二三四五六七八九十\d]+节", match[2].strip())
                        else len(match[1])
                    ),
                    match[2].strip(),
                )
                for match in re.finditer(r"(?m)^\s*(#{1,6})\s*(.+?)\s*$", text)
            ]
            locate_page = page_matcher(self.pages) if page is None and self.pages else None
            boundaries = sorted({0, len(text), *(position for position, _, _ in headings)})
            spans = list(zip(boundaries, boundaries[1:])) or [(0, len(text))]
            for span_start, span_end in spans:
                span = text[span_start:span_end]
                if headings and not re.sub(r"(?m)^\s*#{1,6}\s*.+?$", "", span).strip():
                    continue
                for offset in range(0, span_end - span_start, 380):
                    start = span_start + offset
                    chunk = text[start : min(start + 420, span_end)].strip()
                    if not chunk:
                        continue
                    mapped_page = page if page is not None else (
                        locate_page(chunk) if locate_page else None
                    )
                    if page is None and self.pages and mapped_page is None:
                        self.warn(
                            "page_unmapped",
                            "text",
                            subject=f"Markdown chars {start + 1}",
                            detail="no unique PDF page matched this passage",
                        )
                    yield dict(
                        text=chunk,
                        page_num=mapped_page,
                        pdf_file=self.pdf.name,
                        section=(
                            section_at(text, start, headings)
                            if page is None else "PDF"
                        ),
                        char_start=start + 1 if page is None else None,
                    )

    def chunks(self, mode):
        if mode == "text":
            return self.corpus()
        return self.tables() if self.markdown else self.pdf_summary()

    def evidence(self, section, metric, page, facts, table, row):
        parts = [f"{self.company} {self.year}年报 {section} {metric}"]
        for f in facts:
            parts.append(f"{f['period']} {f['header']} {f['raw']}{f['unit']}")
        return dict(
            text=" | ".join(parts),
            page_num=page,
            section=section,
            metric=metric,
            facts=facts,
            row_index=row,
            table_index=table,
            pdf_file=self.pdf.name,
        )

    def pdf_summary(self):
        # Fallback for reports without MinerU. Restrict to the standard summary layout.
        rows = list(self.summary_rows())
        if not rows:
            self.warn("missing_section", "facts", subject="主要会计数据", detail="PDF 摘要")
        return rows

    def summary_rows(self):
        for page, body in self.pages.items():
            text = re.sub(r"\s", "", body)
            if "主要会计数据" not in text or "营业收入" not in text:
                continue
            unit = currency(text)
            if not unit or f"{self.year}年{self.year - 1}年" not in text:
                continue
            seen = set()
            for n in (page, page + 1):
                lines = self.pages.get(n, "").splitlines()
                for i, line in enumerate(lines):
                    metric = compact(line)
                    if "(二)主要财务指标" in metric:
                        return
                    if metric not in SUMMARY or metric in seen:
                        continue
                    values = " ".join(lines[i + 1 : i + 5]).split()
                    if len(values) < 2 or any(number(v) is None for v in values[:2]):
                        continue
                    seen.add(metric)
                    when = f"{self.year}年" + (
                        "末"
                        if metric in ("总资产", "归属于上市公司股东的净资产")
                        else ""
                    )
                    yield self.evidence(
                        "主要会计数据",
                        metric,
                        n,
                        [fact(when, when, values[0], unit, 1)],
                        0,
                        i,
                    )
            return

    def tables(self):
        from collections import defaultdict

        index = defaultdict(set)
        for n, text in self.pages.items():
            for token in re.findall(
                r"(?<![\d,])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\d,])",
                text,
            ):
                key = number_key(token)
                if key is not None:
                    index[key].add(n)
        scopes = statement_text(self.pages)
        extracted = set()
        prior = None
        notes = NoteSections(self.markdown)
        mentions = len(re.findall(PARENT_NOTES, self.markdown))
        if notes.parent is None and (notes.consolidated is not None or mentions):
            # Parent-company notes are absent, truncated or not recognised as a heading.
            # Questions on that scope get no verified fact; consolidated ones never stand in.
            self.warn(
                "parent_notes_unverified", "facts", detail=f"heading not found; mentions={mentions}"
            )
        evidence = []
        producers = defaultdict(set)
        for idx, m in enumerate(TABLE.finditer(self.markdown)):
            prefix = self.markdown[max(0, m.start() - 200) : m.start()].split(
                "</table>"
            )[-1]
            try:
                rows = grid(m[0])
            except (ValueError, ParseError) as exc:
                self.warn(
                    "invalid_grid", "facts", idx, detail=f"{type(exc).__name__}: {exc}"
                )
                prior = None
                continue
            previous, prior = prior, None
            if not rows or len(rows[0]) < 2:
                continue
            section = classify(rows, prefix) if len(rows) > 1 else None
            heads, start = table_headers(rows)
            unit = currency(prefix)
            if previous:
                same_section = section == previous[0]
                continued_section = section or continuation(previous[0], prefix)
                if (
                    continued_section == previous[0]
                    and (same_section and data_first(rows[0]) or section is None)
                ):
                    section = continued_section
                    if len(heads) == len(previous[1]) and "附注" not in heads:
                        if unit and unit != previous[2]:
                            self.warn(
                                "unit_conflict",
                                "facts",
                                idx,
                                detail=f"{unit}≠{previous[2]}",
                            )
                            continue
                        heads, unit = previous[1:]
                        start = 0
                    elif data_first(rows[0]):
                        # Keep a table that cannot inherit the statement header traceable.
                        self.warn(
                            "continuation_unrecognized",
                            "facts",
                            idx,
                            detail=f"title={title_above(prefix)[-40:]}",
                        )
                        continue
                elif section is None and data_first(rows[0]):
                    self.warn(
                        "continuation_unrecognized",
                        "facts",
                        idx,
                        detail=f"title={title_above(prefix)[-40:]}",
                    )
                    continue
            if not section:
                continue
            if section in NOTES:
                scope = notes.scope(m.start())
                if scope is None:
                    # Not inside a recognised notes section: its scope cannot be confirmed.
                    self.warn("scope_unverified", "facts", idx, subject=section)
                    continue
                section = scope + section
            if section.endswith(("资产负债表", "现金流量表")) and unit:
                prior = (section, heads, unit)
            split = section.endswith("营业收入和营业成本附注")
            if split:
                start = max(start, 2)
            anchors = defaultdict(int)
            for row in rows[start:]:
                for v in row[1:]:
                    key = number_key(v)
                    if key is not None:
                        for p in index.get(key, ()):
                            anchors[p] += 1
            if not anchors:
                self.warn("no_pdf_anchor", "facts", idx)
                continue
            best = max(anchors, key=anchors.get)
            if not unit and split:
                unit = currency(
                    compact(self.pages[best]).split("营业收入和营业成本情况")[-1][:50]
                )
            skip_header_rows = set()
            for ri, row in enumerate(rows[start:], start):
                if ri in skip_header_rows:
                    continue
                label = compact(row[0])
                if not label:
                    if "年末" in row[1]:
                        heads = [compact(v) for v in row]
                        if ri + 1 < len(rows):
                            combined, header_count = table_headers(
                                [row, rows[ri + 1]]
                            )
                            if header_count == 2:
                                heads = combined
                                skip_header_rows.add(ri + 1)
                    continue
                metrics = defaultdict(list)
                for j, raw in enumerate(row[1:], 1):
                    if number(raw) is None:
                        continue
                    header = heads[j]
                    if any(
                        marker in header
                        for marker in ("占营业收入", "占收入", "同比增减", "变动比例")
                    ):
                        continue
                    when = accounting_period(header, self.year)
                    if not when:
                        if not any(k in header for k in ("增减", "附注", "变动")):
                            self.warn(
                                "unknown_period", "facts", idx, ri, j, f"header={header}"
                            )
                        continue
                    sub = rows[1][j] if split else ""
                    label_unit = re.search(r"[（(](亿元|万元|元/股|元|[%％])[）)]$", label)
                    measure = label_unit[1].replace("％", "%") if label_unit else (
                        "元/股" if "元/股" in label
                        else "%" if "%" in label or "％" in label
                        else unit
                    )
                    if not measure:
                        self.warn("unknown_unit", "facts", idx, ri, j, f"header={header}")
                        continue
                    metric = normalize_label(label) + sub
                    variant = next(
                        (name for name in ("调整后", "调整前") if name in header), None
                    )
                    metrics[metric].append(
                        fact(when, header + sub, raw, measure, j, variant=variant)
                    )
                for metric, facts in metrics.items():
                    candidates = set.intersection(
                        *(index.get(number_key(f["raw"]), set()) for f in facts)
                    )
                    candidates = {p for p in candidates if abs(p - best) <= 3}
                    if section in scopes:
                        candidates = {
                            n
                            for n in candidates
                            if n in scopes[section]
                            and all(f["raw"] in scopes[section][n] for f in facts)
                        }
                    if len(candidates) > 1:
                        exact_pages = {
                            n
                            for n in candidates
                            if re.search(
                                re.escape(label.replace(",", ""))
                                + r".{0,20}?"
                                + re.escape(number_key(facts[0]["raw"])),
                                compact(scopes.get(section, {}).get(n, self.pages[n]))
                                .replace(",", "")
                                .replace("．", "."),
                            )
                        }
                        if len(exact_pages) == 1:
                            candidates = exact_pages
                    if len(candidates) > 1:
                        pattern = re.escape(label.replace(",", "")) + r".{0,20}?" + re.escape(
                            number_key(facts[0]["raw"])
                        )
                        candidates = {
                            n
                            for n in candidates
                            if re.search(
                                pattern,
                                compact(scopes.get(section, {}).get(n, self.pages[n]))
                                .replace(",", "")
                                .replace("．", "."),
                            )
                        }
                    if len(candidates) != 1:
                        self.warn(
                            "unverified_page",
                            "facts",
                            idx,
                            ri,
                            detail=f"pages={sorted(candidates)}",
                        )
                    elif len({(f["period"], f.get("variant")) for f in facts}) != len(facts):
                        self.warn(
                            "duplicate_period",
                            "facts",
                            idx,
                            ri,
                            detail="periods=" + ",".join(f["period"] for f in facts),
                        )
                    else:
                        extracted.add(section)
                        evidence.append(
                            self.evidence(section, metric, candidates.pop(), facts, idx, ri)
                        )
                        if section.endswith(NOTES):
                            producers[section].add(idx)
        for section, tables in producers.items():
            if len(tables) > 1:
                # One note twice between the same headings: neither copy can be attributed.
                for idx in sorted(tables):
                    self.warn(
                        "scope_conflict",
                        "facts",
                        idx,
                        detail=f"{section} appears {len(tables)} times in one scope",
                    )
                evidence = [row for row in evidence if row["section"] != section]
        for expected in (
            "主要会计数据",
            "合并资产负债表",
            "合并利润表",
            "合并现金流量表",
        ):
            if expected not in extracted:
                self.warn("missing_section", "facts", subject=expected)
        return evidence


NOTES = ("货币资金附注", "营业收入和营业成本附注", "现金流量表补充资料")
CONSOLIDATED_NOTES = r"合并\s*财务报表(?:主要)?项目注释"
PARENT_NOTES = r"母公司\s*财务报表(?:主要)?项目注释"


class NoteSections:
    """Where the notes to the consolidated and to the parent-company statements open.

    A note table carries no scope of its own; it takes the scope of the section it sits in.
    """

    def __init__(self, text):
        self.consolidated = heading(text, CONSOLIDATED_NOTES)
        self.parent = heading(text, PARENT_NOTES)

    def scope(self, offset):
        """"" between the two headings, "母公司" after the second one, None when unknown."""
        if self.parent is not None and offset > self.parent:
            return "母公司"
        if self.consolidated is not None and offset > self.consolidated:
            return ""
        return None


SUMMARY = {
    "营业收入",
    "归属于上市公司股东的净利润",
    "经营活动产生的现金流量净额",
    "总资产",
    "归属于上市公司股东的净资产",
}


def statement_text(pages):
    """A page may end one statement and start a different accounting scope."""
    title = re.compile(r"(?:合并|母公司)(?:资产负债表|利润表|现金流量表)(?=20\d{2}年)")
    result = {}
    current = None
    for page, body in pages.items():
        text = compact(body)
        start = 0
        for m in title.finditer(text):
            if current:
                result[current][page] = text[start : m.start()]
            current = m[0]
            result.setdefault(current, {})
            start = m.end()
        if current:
            result[current][page] = text[start:]
    return result


def continuation(section, prefix):
    """The statement a headerless table continues, or None when other text stands above it.

    The title is read without the unit line. A continuation that states its unit is
    still a continuation; tables() compares that unit with the one of the statement,
    which is the only place a conflict between them can be told apart.
    """
    title = title_above(prefix)
    if section.endswith("资产负债表") and title in (
        "所有者权益(或股东权益)",
        "所有者权益",
        "股东权益",
    ):
        return section
    if section.endswith("现金流量表") and re.fullmatch(
        r"[二三]、(?:投资|筹资)活动产生的现金流量", title
    ):
        return section
    return None


def title_above(prefix):
    """The text above a table as one title: no whitespace, heading marks or unit line."""
    return UNIT.sub("", compact(prefix)).strip("#:：")


def heading(text, title):
    """Offset where the numbered section with this title opens, or None when there is none.

    Only a Markdown heading counts. The same words in a table of key audit matters or in a
    sentence that refers to the section say nothing about where the section starts.
    """
    for m in re.finditer(title, text):
        if opens_section(text, m.start(), m.end()):
            return m.start()
    return None


def opens_section(text, start, end):
    """Whether a title stands alone on a numbered heading line."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    after = text[end:line_end].strip()
    return (
        re.fullmatch(r"\s*#{1,6}\s*[一二三四五六七八九十]+、\s*", text[line_start:start])
        is not None
        and (after == "" or after.startswith("#"))
    )


def data_first(row):
    """Amounts already in the first row: a split statement table without its header."""
    return any(number(v) is not None for v in row[1:])


def compact(s):
    return re.sub(r"\s", "", s).replace("／", "/").replace("（", "(").replace("）", ")")


def normalize_label(s):
    label = re.sub(
        r"^(?:[一二三四五六七八九十]+、|\([一二三四五六七八九十]+\)|其中[:：]|减[:：]|加[:：])",
        "",
        s,
    )
    return re.sub(r"[（(](?:亿元|万元|元/股|元)[）)]$", "", label)


UNIT = re.compile(r"单位[:：](亿元|万元|元)(?:币种[:：]人民币)?")


def currency(s):
    match = UNIT.search(compact(s))
    return match[1] if match else None


def accounting_period(header, year):
    from scripts.ingestion.mineru_tables import period

    header = compact(header)
    if re.fullmatch(r"20\d\d年12月31日", header):
        return header[:4] + "年末"
    if header in ("本期发生额", "上期发生额", "本期金额", "上期金额"):
        return f"{year - int(header.startswith('上'))}年"
    adjusted_year = re.fullmatch(r"(20\d{2}年(?:末)?)(?:调整后|调整前|金额)", header)
    if adjusted_year:
        return adjusted_year[1]
    if header in ("本年累计发生额", "本年累计金额", "本年累计数"):
        return f"{year}年"
    if header in ("上年同期累计发生额", "上年同期累计金额", "上年累计数"):
        return f"{year - 1}年"
    if re.fullmatch(r"20\d{2}年度", header):
        return header[:4] + "年"
    quarter = re.search(r"(?:第)?([一二三四])季度", header)
    if quarter:
        year_match = re.search(r"20\d{2}年", header)
        target_year = year_match[0][:4] if year_match else str(year)
        return f"{target_year}年第{quarter[1]}季度"
    return period(header, year)


def fact(when, head, raw, unit, col, *, variant=None):
    amount = number(raw)
    scale = {"元": 1, "万元": 10000, "亿元": 100000000}.get(unit)
    result = dict(
        period=when,
        header=head,
        raw=raw,
        unit=unit,
        column=col,
        value=str(amount),
        yuan=str(amount * scale) if scale else None,
    )
    if variant:
        result["variant"] = variant
    return result


def classify(rows, prefix):
    h = rows[0]
    if h[0] in ("主要会计数据", "主要财务指标"):
        return h[0]
    from_heading = section_from_heading(prefix)
    if from_heading:
        return from_heading
    if "第一季度" in h[1] and rows[1][0] == "营业收入":
        return "分季度主要财务数据"
    if "附注" in h:
        m = re.search(r"(合并|母公司)(资产负债表|利润表|现金流量表)", compact(prefix))
        return m[0] if m else None
    if "银行存款" in [r[0] for r in rows] and "期末余额" in h:
        return "货币资金附注"
    if "营业收入和营业成本情况" in prefix and "收入" in rows[1] and "成本" in rows[1]:
        return "营业收入和营业成本附注"
    if "现金流量表补充资料" in prefix and h[0] == "补充资料":
        return "现金流量表补充资料"
    return None


def section_from_heading(prefix):
    """Recognize report sections when MinerU leaves a table's first header blank."""
    headings = re.findall(r"(?m)^\s*#{1,6}\s*(.+?)\s*$", prefix)
    if not headings:
        return None
    title = compact(headings[-1])
    if "主要会计数据" in title:
        return "主要会计数据"
    if "主要财务指标" in title:
        return "主要财务指标"
    if "分季度主要财务数据" in title:
        return "分季度主要财务数据"
    for section in (
        "母公司资产负债表",
        "合并资产负债表",
        "母公司利润表",
        "合并利润表",
        "母公司现金流量表",
        "合并现金流量表",
    ):
        if section in title:
            return section
    return None
