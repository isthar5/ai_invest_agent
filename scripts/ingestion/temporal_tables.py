"""Read whole MinerU tables as traceable passages for temporal discovery."""

import re
from xml.etree.ElementTree import ParseError
from scripts.ingestion.mineru_tables import TABLE, grid


def temporal_tables(path, company, year, disclosed_at=None):
    text = path.read_text(encoding="utf-8")
    start = 0
    section = ""
    scope = None
    for i, match in enumerate(TABLE.finditer(text), 1):
        headings = re.findall(r"^#+\s*(.+)$", text[start : match.start()], re.M)
        preamble = text[start : match.start()].strip()
        unit = re.search(
            r"单位\s*[:：]\s*(亿元|万元|元)(?:\s*币种\s*[:：]\s*人民币)?\s*$", preamble
        )
        start = match.end()
        if headings:
            section = headings[-1].strip()
            for title in headings:
                title = "".join(title.split())
                if re.match(r"^[一二三四五六七八九十]+、", title):
                    scope = "合并" if title.endswith("、合并财务报表项目注释") else None
                if "母公司" in title:
                    scope = None
        try:
            rows = grid(match.group())
        except (ValueError, ParseError):
            continue
        yield dict(
            company=company,
            unit=unit[1] if unit else None,
            report_year=year,
            source=path.name,
            disclosed_at=disclosed_at,
            evidence_id=f"{path.name}:table:{i}",
            evidence_type="passage",
            section=section,
            scope=scope,
            content="\n".join(
                "|".join(c.replace("|", "｜").replace("\n", " ") for c in row)
                for row in rows
            ),
        )
