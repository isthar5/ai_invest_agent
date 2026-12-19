"""Rebuild contiguous note tables and release only anchored decimal cells."""

from decimal import Decimal as D, InvalidOperation
import re
from .research_scan import PROFIT, CASH, OWNER, CORE

DUE = "一年内到期的非流动负债"
INVENTORY = "存货分类"
ADJUST = "现金流量表补充资料"
EXTRA = "非经常性损益项目"
FAMILIES = {
    INVENTORY: ("存货",),
    ADJUST: (PROFIT, CASH),
    EXTRA: (OWNER, CORE),
    DUE: (DUE,),
}
STOCK = {"存货", DUE}


def join_chunks(group):
    text = ""
    for row in group:
        part = row.payload["text"]
        if not text:
            text = part
            continue
        overlap = next(
            (
                n
                for n in range(min(len(text), len(part)), 15, -1)
                if text.endswith(part[:n])
            ),
            None,
        )
        if overlap is None:
            raise ValueError("missing overlap")
        text += part[overlap:]
    return text


def parse_number(raw):
    if raw in ("", "—", "-"):
        return None
    if not re.fullmatch(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?", raw):
        raise ValueError("invalid amount")
    return D(raw.replace(",", ""))


def checked(condition):
    if not condition:
        raise ValueError("inconsistent or incomplete table")


def parse(text, kind, year):
    checked(
        re.findall(r"单位[：:]\s*([^\s|]+)", text) == ["元"] and "母公司" not in text
    )
    lines = [[v.strip() for v in x.split("|")] for x in text.splitlines() if "|" in x]
    fields = {}
    if kind == INVENTORY:
        for label in ("期末余额", "期初余额"):
            checked(lines.pop(0) == ["项目"] + [label] * 3)
            header = lines.pop(0)
            checked(
                len(header) == 4
                and header[1] == "账面余额"
                and "跌价准备" in header[2]
                and header[3] == "账面价值"
            )
            sums = [D(0)] * 3
            seen = set()
            while True:
                name, *cells = lines.pop(0)
                checked(len(cells) == 3 and name and name not in seen)
                vals = list(map(parse_number, cells))
                gross, reserve, net = vals
                checked(
                    gross is not None
                    and net is not None
                    and gross >= net >= 0
                    and gross - net == (reserve or 0)
                )
                if name == "合计":
                    checked(seen and sums == vals)
                    break
                seen.add(name)
                sums = [a + (b or 0) for a, b in zip(sums, vals)]
                fields[label + name] = vals
            fields[label + "合计"] = vals
        checked(not lines)
        return fields, ["账面余额", "跌价准备", "账面价值"]
    header = lines.pop(0)
    if kind == EXTRA:
        checked(header[1:3] == [f"{year}年金额", f"{year - 1}年金额"])
    elif kind == DUE:
        checked(header == ["项目", "期末余额", "期初余额"])
    else:
        checked(header == ["补充资料", "本期金额", "上期金额"])
        checked("净利润调节为经营活动现金流量" in lines.pop(0)[0])
    total = CASH if kind == ADJUST else "合计"
    sums = [D(0), D(0)]
    for name, *cells in lines:
        checked(name and name not in fields and len(cells) == len(header) - 1)
        vals = list(map(parse_number, cells[:2]))
        if name == total:
            checked(fields and sums == vals)
            fields[name] = vals
            return fields, header[1:3]
        fields[name] = vals
        sign = (
            -1
            if kind == EXTRA and name.startswith(("减:", "减：", "少数股东权益影响额"))
            else 1
        )
        sums = [a + sign * (b or 0) for a, b in zip(sums, vals)]
    raise ValueError("missing total")


def trust(group, kind, company, year, facts):
    first = group[0].payload
    source = first["source"]
    checked(
        source
        and all(
            r.payload.get("source") == source
            and r.payload["company"] == company
            and r.payload["year"] == year
            and r.payload["section"] == first["section"]
            and r.payload["chunk_idx"] == first["chunk_idx"] + i
            and "母公司" not in r.payload["section"]
            and (r.payload.get("metadata") or {}).get("scope") != "母公司"
            for i, r in enumerate(group)
        )
    )
    fields, cols = parse(join_chunks(group), kind, year)
    ids = []
    versions = []
    for i, role in enumerate(("current", "prior")):
        amounts = []
        for metric in FAMILIES[kind]:
            candidates = [
                c
                for c in facts
                if c["company"] == company
                and c["report_year"] == year
                and c["source"] == source
                and c["role"] == role
                and c["metric"] == metric
                and c["verification_status"] == "exact"
                and c["scope"] == "合并"
                and c["period"] == f"{year - i}年" + ("末" if metric in STOCK else "")
                and c.get("disclosure_version")
                and not c.get("incomparable")
            ]
            checked(len(candidates) == 1)
            c = candidates[0]
            from app.retrieval.compute import SCALE

            checked(
                c.get("unit") in SCALE
                and D(c["value"]) * SCALE[c["unit"]] == D(c["yuan"])
            )
            amounts.append(D(c["yuan"]))
            ids.append(c["evidence_id"])
            versions.append(c["disclosure_version"])
        if kind == INVENTORY:
            checked(fields[("期末", "期初")[i] + "余额合计"][2] == amounts[0])
        elif kind == ADJUST:
            checked([fields[PROFIT][i], fields[CASH][i]] == amounts)
        elif kind == EXTRA:
            checked(fields["合计"][i] == amounts[0] - amounts[1])
        else:
            checked(fields["合计"][i] == amounts[0])
    from .research_analysis import note_analysis

    calculation = note_analysis(kind, fields)

    def render(row):
        return " | ".join("空" if x is None else str(x) for x in row)

    preview = (
        kind + f" {year}年/上年 元 " + " | ".join(cols) + "\n" + calculation + "\n"
    )
    preview += "\n".join(k + " | " + render(v) for k, v in fields.items() if any(v))
    key = "table:" + str(group[0].id)
    return dict(
        evidence_id=key,
        table_id=key,
        evidence_type="passage",
        card_type="verified_table",
        point_id=str(group[0].id),
        source=source,
        company=company,
        study_year=year,
        report_year=year,
        section=first["section"],
        page_num=first.get("page_num"),
        scope="合并",
        period=f"{year}年/{year - 1}年",
        disclosure_version="/".join(dict.fromkeys(versions)),
        verification_status="exact",
        unit="元",
        columns=cols,
        rows={k: [None if x is None else str(x) for x in v] for k, v in fields.items()},
        locations=[(str(r.id), r.payload.get("page_num")) for r in group],
        inputs=ids,
        metric=kind,
        content=preview,
        formula=calculation,
    )


def legacy_groups(rows, kind):
    """Older indexes retain document offsets instead of section titles."""
    from types import SimpleNamespace

    indexed = []
    for row in rows:
        d = row.payload
        match = re.fullmatch(r"Markdown 字符 (\d+)", d.get("section") or "")
        if match:
            indexed.append((int(match[1]), row))
    indexed.sort(key=lambda item: item[0])
    for i, (offset, row) in enumerate(indexed):
        d = row.payload
        for head in re.finditer(r"(?m)^#+[^\n]+", d["text"]):
            title = head[0]
            if (
                kind not in re.sub(r"\s", "", title).replace("1年内", "一年内")
                or "母公司" in title
            ):
                continue
            group = []
            for j, (pos, r) in enumerate(indexed[i : i + 8]):
                if r.payload["source"] != d["source"] or (
                    j and pos <= indexed[i + j - 1][0]
                ):
                    break
                part = r.payload["text"][head.start() if j == 0 else 0 :]
                part, edge, _ = part.partition("\n##")
                group.append(
                    SimpleNamespace(
                        id=r.id,
                        payload=dict(r.payload, section=title, chunk_idx=j, text=part),
                    )
                )
                if edge or re.search(r"(?m)^合计\s*\|.*\n", part):
                    break
            yield (d["source"], offset + head.start()), group


def collect(rows, company, year, facts, kinds):
    results = []
    audit = {}
    for kind in kinds:
        groups = {}
        for r in rows:
            d = r.payload
            if kind in (d.get("section") or "") and "母公司" not in d["section"]:
                groups.setdefault((d.get("source"), d["section"]), []).append(r)
        if not groups:
            groups.update(legacy_groups(rows, kind))
        status = "not_retrieved"
        hits = []
        for group in groups.values():
            group.sort(key=lambda r: r.payload["chunk_idx"])
            try:
                status = "parse_failed"
                parse(join_chunks(group), kind, year)
                status = "validation_failed"
                hits.append(trust(group, kind, company, year, facts))
            except (KeyError, ValueError, IndexError, InvalidOperation, TypeError):
                continue
        if len(hits) == 1:
            results.extend(hits)
            status = "verified"
        elif hits:
            status = "ambiguous"
        audit[kind] = status
    return results, audit
