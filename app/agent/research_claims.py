"""Evidence-linked decisions. Only fixed Python operators, never model code."""

import re
from decimal import Decimal

CAUSAL = r"导致|归因|造成|主因|源于|所致|主要系|主要是|带动|推动|拖累|由于"
STRONG = r"唯一|必然|证明|完全由|全部由|确定导致|必定|排除其他"
NEG = r"并非|未导致|不是由于|无关|不构成|并未|不能归因"


def typed(rows, bank, repair=True):
    """Only earlier nodes can be parents. Unknown, rejected and cyclic edges fail closed."""
    graph = {}
    out = []

    def links(values):
        return (
            [v for v in values if isinstance(v, str)]
            if isinstance(values, list)
            else []
        )

    for i, r in enumerate(rows, 1):
        key = str(r.get("id") or f"H{i}")
        duplicate = key in graph
        while key in graph:
            key += "_duplicate"
        text = r["text"]
        refs = r["refs"]
        parents = links(r.get("depends", []))
        counter = links(r.get("counter", []))
        calcs = [
            k
            for k in refs
            if bank[k].get("formula")
            and bank[k].get("value") is not None
            and bank[k].get("verification_status") == "exact"
            and bank[k].get("inputs")
        ]
        typ = r.get("type")
        if typ not in (
            "fact",
            "calculation",
            "accounting",
            "operating",
            "judgment",
            "risk",
        ):
            typ = {"管理层解释": "operating", "推断": "judgment", "待验证": "risk"}.get(
                r["kind"], "calculation" if calcs else "fact"
            )
        if re.search(CAUSAL, text) or r["kind"] == "管理层解释":
            typ = "operating" if typ != "accounting" else typ
        reasons = []
        if (
            duplicate
            or parents != r.get("depends", [])
            or counter != r.get("counter", [])
        ):
            reasons.append("结论依赖格式异常")
        if not refs:
            reasons.append("缺少引用")
        if any(not graph.get(p, {}).get("valid") for p in parents):
            reasons.append("前置结论未通过")
        if counter:
            reasons.append("反证待核对")
        if r["kind"] == "待验证" or typ == "risk":
            reasons.append("待验证假设")
        if re.search(STRONG, text):
            reasons.append("排他性结论缺乏依据")
        if typ in ("accounting", "calculation") and not calcs:
            reasons.append("缺少程序计算")
        if typ == "accounting" and not any(
            re.search(
                "桥|调节|贡献|分解", str(bank[k].get("metric")) + bank[k]["formula"]
            )
            for k in calcs
        ):
            reasons.append("缺少会计桥接")
        if typ == "operating":
            changes = [
                bank[k]
                for k in calcs
                if bank[k].get("formula") == "current - base"
                and Decimal(str(bank[k]["value"])) != 0
                and bank[k].get("metric")
                and bank[k]["metric"] in text
            ]
            if len(changes) != 1:
                reasons.append("缺少唯一对应财务变动")
            else:
                change = changes[0]
                metric = change["metric"]
                direction = (
                    "下降|减少|下滑|降低"
                    if Decimal(str(change["value"])) < 0
                    else "增加|增长|上升|提高"
                )
                terms = set(re.findall(r"(?=([一-鿿]{2}))", text.replace(metric, "")))
                support = []
                for k, c in bank.items():
                    if (
                        not c.get("content")
                        or not change.get("company")
                        or not change.get("report_year")
                        or any(
                            c.get(f) != change[f] for f in ("company", "report_year")
                        )
                        or c.get("scope") not in (None, "", change.get("scope"))
                    ):
                        continue
                    for line in re.split("[。；\n]", c["content"]):
                        if metric not in line or sum(t in line for t in terms) < 2:
                            continue
                        if re.search(NEG, line):
                            if k not in counter:
                                counter.append(k)
                                reasons.append("存在相反说明")
                        elif (
                            k in refs
                            and re.search(CAUSAL, line)
                            and re.search(direction, line)
                            and re.search(direction, text)
                        ):
                            support.append(k)
                if not support:
                    reasons.append("经营解释与变动未能对齐")
        graph[key] = dict(
            type=typ,
            valid=not reasons,
            depends=parents,
            support=refs,
            calculations=calcs,
            counter=counter,
            limits=reasons,
            alternatives=links(r.get("alternatives", [])),
        )
        if reasons and repair and not text.startswith("待核实（"):
            r = dict(
                r,
                kind="待验证",
                text="待核实（" + "、".join(reasons) + "）：是否存在以下情形？" + text,
            )
        out.append(r)
    return out, graph


def graded(row, bank):
    """Annotate soft uncertainty, withhold only direct conflicts. No network calls."""
    refs = row.get("refs", [])
    text = row.get("text")
    if (
        not isinstance(text, str)
        or not isinstance(refs, list)
        or any(not isinstance(k, str) or k not in bank for k in refs)
    ):
        return row
    cards = [bank[k] for k in refs]
    passages = [c["content"] for c in cards if c.get("content")]

    def blocked(reason):
        return dict(
            row,
            type="risk",
            level="unverified",
            kind="待验证",
            text=reason + "，无法核实",
            limits=[reason],
        )

    for quote in re.finditer(r'[“「"]([^”」"]+)[”」"]', text):
        # A rejected hypothesis in quotation marks is not a verbatim attribution.
        if re.match(
            r"(?:尚)?(?:无证据支持|缺乏依据|有待验证|未经证实)", text[quote.end() :]
        ) and not re.search(r"(?:原文|称|披露|表示)[：:]?$", text[: quote.start()]):
            continue
        if not any(quote[1] in p for p in passages):
            return blocked("直接引文不匹配")
    if any(c.get("conflict") or c.get("incomparable") for c in cards):
        return blocked("证据口径冲突")
    scopes = {c.get("scope") for c in cards if c.get("scope")}
    if any(
        scope in text and scope not in scopes
        for scope in ("母公司", "合并口径")
        if not (scope == "合并口径" and "合并" in scopes)
    ):
        return blocked("会计口径不符")
    if len(scopes) > 1 and not all(s in text for s in scopes):
        return blocked("混合会计口径")
    if row.get("type") == "calculation":
        return dict(row, level="computed")
    for year in re.findall(r"(?:19|20)\d{2}(?=年)", text):
        if not any(
            year + "年" in str(c.get("period", ""))
            or year + "年" in c.get("content", "")
            for c in cards
        ):
            return blocked("期间不匹配")
    for n, u in re.findall(
        r"([+−-]?[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)(亿元|万元|元|%|个百分点|倍)", text
    ):
        if not any(
            c.get("value") is not None
            and c.get("unit") == u
            and c.get("metric") in text
            and Decimal(str(c["value"]))
            == Decimal(n.replace(",", "").replace("−", "-"))
            and (
                not c.get("period")
                or not re.search(r"\d{4}年", text)
                or c["period"] in text
            )
            for c in cards
            if c.get("metric")
        ):
            return blocked("金额或单位不匹配")
    # A single signed delta can be checked even if the model abbreviates its name.
    sign = re.search(r"(?:差额|方向|同比)(?:方向)?为(正|负|零)", text)
    if (
        sign
        and len(cards) == 1
        and cards[0].get("formula") == "current - base"
        and cards[0].get("value") is not None
    ):
        c = cards[0]
        amount = Decimal(str(c["value"]))
        expected = "正" if amount > 0 else "负" if amount < 0 else "零"
        if sign[1] != expected:
            return blocked("计算方向错误")
        if (
            row.get("kind") == "事实"
            and not re.search(CAUSAL, text)
            and c.get("verification_status") == "exact"
        ):
            return dict(
                row, level="computed", text=c["metric"] + "同比差额方向为" + expected
            )
    for c in cards:
        m = c.get("metric")
        if not m or m not in text or not c.get("formula") or c.get("value") is None:
            continue
        if c["formula"] != "current - base" and "变动" not in m:
            continue
        val = Decimal(str(c["value"]))
        if (
            re.search(re.escape(m) + r"(?:同比|为)?(?:增加|上升|增长)", text)
            and val <= 0
            or re.search(re.escape(m) + r"(?:同比|为)?(?:下降|减少|下滑)", text)
            and val >= 0
        ):
            return blocked("计算方向错误")
    kind = row.get("kind")
    causal = re.search(CAUSAL, text) and not re.search(
        r"不支持|未支持|不能归因|无法归因|并非|无证据", text
    )
    if kind == "事实" and re.search("说明|表明|可见|意味着|可能|或与", text):
        kind = "推断"
    evidence = any(
        sum(t in p for t in set(re.findall(r"(?=([一-鿿]{2}))", text))) >= 3
        and (not causal or re.search(CAUSAL, p))
        for p in passages
    )
    if (
        kind == "事实"
        and not evidence
        and not any(c.get("metric") and c["metric"] in text for c in cards)
    ):
        kind = "推断" if len(set(refs)) >= 2 else "待验证"
    if kind == "待验证" or not cards:
        return dict(row, kind="待验证", level="hypothesis")
    if (
        kind == "推断"
        or re.search(STRONG, text)
        or ((causal or kind == "管理层解释") and not evidence)
    ):
        if len(set(refs)) < 2 and not evidence and causal:
            return dict(
                row, kind="待验证", level="hypothesis", text="待核实假设：" + text
            )
        return dict(
            row,
            kind="推断",
            level="inference",
            text="研究推断：" + text + "（现有材料不足以排除其他解释）",
            limits=["其他解释未排除"],
        )
    return dict(row, kind="管理层解释" if causal else kind, level="disclosure")
