"""Structural discovery from already parsed annual-report evidence."""

import re
import unicodedata
from rapidfuzz import fuzz


def normalize(name):
    # Keep capacity, phases, locations and identifiers. Punctuation is not identity.
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


def identity_name(entity):
    if entity.kind == "metric":
        return entity.name
    # Preserve grades, phases, case and spaces between numbers.
    text = re.sub(r"\[注\d+\]$", "", entity.name.strip()).strip()
    text = re.sub(r"(?<=[一-龥])\s+|\s+(?=[一-龥])", "", text)
    return re.sub(r"(?<=[一-龥])[—－](?=[一-龥])", "-", text) or entity.name


def aggregate_label(kind, name):
    return kind in ("product", "segment") and normalize(name) in {
        "分产品合计",
        "分行业合计",
        "产品间抵销",
        "分部间抵销",
        "国内",
        "国外",
        "境内",
        "境外",
        "运费",
    }


def compare(a, b, cosine, gap):
    left, right = normalize(a.name), normalize(b.name)
    if re.findall(r"\d+|[一二三四五六七八九十]+期", left) != re.findall(
        r"\d+|[一二三四五六七八九十]+期", right
    ):
        return None
    lexical = fuzz.ratio(left, right) / 100
    if lexical < 0.58 and cosine < 0.82:
        return None
    score = max(0.45 * lexical + 0.55 * cosine, 0.84 * lexical, 0.8 * cosine) - min(
        0.1, 0.02 * gap
    )
    return score, f"RapidFuzz={lexical:.3f}, BGE={cosine:.3f}, gap={gap}"


def heading(label):
    if "分产品" in label or label in ("产品名称", "主要产品", "产品类别"):
        return "product"
    if "分行业" in label or label in ("细分行业", "业务板块", "业务分部", "分部名称"):
        return "segment"
    if label in ("项目名称", "投资项目", "工程名称", "在建工程项目"):
        return "project"
    return ""


def discover(card):
    """Yield distinct raw labels within one evidence record, with extraction basis."""
    if card.get("evidence_type") == "fact":
        if card.get("metric"):
            yield "metric", card["metric"], "verified"
        return
    if card.get("evidence_type") != "passage":
        return
    for key, kind in (
        ("product_name", "product"),
        ("segment_name", "segment"),
        ("project_name", "project"),
    ):
        value = card.get(key)
        if isinstance(value, str) and value.strip():
            yield kind, value.strip(), key
    section = card.get("section") or ""
    group = heading(section.split(">")[-1].strip())
    project = any(
        x in section for x in ("在建工程", "重大投资", "项目投资", "非股权投资")
    )
    for idx, line in enumerate((card.get("content") or "").splitlines()):
        if "|" not in line:
            if line.strip():
                group = ""
                project = (
                    any(x in line for x in ("在建工程", "重大投资", "项目投资"))
                    or project
                )
            continue
        cells = [v.strip() for v in line.strip().strip("|").split("|")]
        label = cells[0]
        name = normalize(label)
        if not name or set(name) <= set("-:"):
            continue
        if (
            name.startswith("分地区")
            or "销售模式" in name
            or name in ("合计", "总计", "小计", "分渠道")
        ):
            group = ""
            continue
        header = heading(name)
        if header and (
            len(set(cells)) == 1
            or not any(re.search(r"\d", x) for x in cells[1:])
            or any("收入" in x or "金额" in x for x in cells[1:])
        ):
            group = header
            continue
        if not 2 <= len(name) <= 65 or name.startswith(
            ("其中", "其他", "零星", "本期", "上期", "单位")
        ):
            continue
        if not re.search("[一-龥a-z]", name) or not any(
            re.fullmatch(r"[-+（(]?\d[\d,.]*[%）)]?", normalize(x)) for x in cells[1:]
        ):
            continue
        if name in (
            "工程",
            "装置",
            "技改",
            "建设",
            "项目",
            "在建工程",
            "营业收入",
            "营业成本",
            "合计数",
            "账面价值",
            "账面余额",
        ):
            continue
        if aggregate_label(group, label):
            continue
        if group in ("product", "segment"):
            if group == "product" and name.endswith("行业"):
                yield "segment", label, "industry_total"
            else:
                yield group, label, "table"
        elif (group == "project" or project or name.endswith(("项目", "工程"))) and (
            name.endswith(("项目", "工程", "装置", "技改", "建设", "生产线", "工程款"))
            or (project and group == "project")
        ):
            if (
                idx == 0
                and not group
                and (len(name) < 6 or name.count("(") != name.count(")"))
            ):
                continue
            if not name.endswith(("损益项目", "调整项目", "会计项目", "工程款")):
                yield "project", label, "project_table"
