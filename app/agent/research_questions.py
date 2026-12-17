"""Directional disclosures are clues, never proof of causality."""

import re

# Search directions and candidate explanations
TOPICS = {
    "盈利": (
        "营收|毛利|净利|非经常",
        "盈利|利润|收入|经营|同行",
        "分产品营业收入成本毛利率及产销量变化",
        "销量增长 产品价格上涨 原材料采购成本下降",
        "营业收入和营业成本",
        [
            ("销售量|销量", "下降|减少", "增长|增加"),
            ("业务规模|经营规模", "收缩|缩减|减少", "扩大|增加"),
            ("产品价格|售价", "下降|下跌", "上涨|提高"),
            ("原材料价格|采购成本", "上涨|增加", "下降|降低"),
        ],
    ),
    "库存": (
        "存货|期末营运",
        "库存|存货",
        "存货构成 产能利用率及原材料备货",
        "销售量增长 去库存及合并范围变化",
        "存货及跌价准备",
        [
            ("销售量|销量", "减少|下降", "增长|增加"),
            ("原材料储备|备货", "增加|增长", "减少|下降"),
            ("产能", "增加|扩张", "下降|减少"),
            ("合并范围", "增加|扩大", "不变|减少"),
            ("季节性", "影响较大|明显", "不明显|较小"),
        ],
    ),
    "回款": (
        "应收",
        "应收|回款",
        "应收账款账龄及减值",
        "销售回款增加 信用政策收紧",
        "应收账款及坏账准备",
        [("回款", "下降|减少", "增长|增加"), ("信用期", "延长", "缩短")],
    ),
    "现金": (
        "利润增速|资本开支",
        "现金|质量|投资",
        "经营现金流变动及重大投资项目",
        "销售收现增加 投资支出减少",
        "现金流量表补充资料",
        [
            ("销售商品收到的现金|销售回款", "减少|下降", "增长|增加"),
            ("资本支出|投资支出", "增加", "减少"),
        ],
    ),
    "偿债": (
        "短期",
        "偿债|负债",
        "债务到期结构及借款变动原因",
        "归还借款及可用授信增加",
        "短期借款和受限货币资金",
        [("短期借款", "增加|增长", "下降|减少"), ("受限资金", "增加", "减少")],
    ),
    "减值": (
        "商誉|资产减值",
        "商誉|减值",
        "资产减值和商誉风险",
        "减值准备转回及业绩达标",
        "商誉减值测试",
        [("减值准备", "增加|计提", "减少|转回"), ("业绩", "未达标", "已达标")],
    ),
}


def plan(s, c, y, signals, topics, enqueue):
    issues = s.setdefault("issues", [])
    if any(
        v["company"] == c and v["year"] == y
        for v in s["conflicts"] + s.get("resolutions", [])
    ):
        enqueue(s, "search", c, y, "追溯调整原因及合并口径变化", priority=90)
    ranked = []
    for name, (prefix, goal, query, against, note, patterns) in TOPICS.items():
        group = [a for a in signals if re.match(prefix, a["metric"])]
        focus = bool(re.search(goal, s["goal"]))
        if not group and not focus:
            continue
        strength = max(
            [
                (float(a["value"]) - float(a["threshold"]))
                / max(abs(float(a["threshold"])), 0.01)
                for a in group
            ],
            default=0,
        )
        priority = (
            10
            + 35 * focus
            + min(20, strength * 5)
            + len(group)
            + 3 * any(a["topic"] in topics for a in group)
        )
        issue = dict(
            company=c,
            year=y,
            name=name,
            priority=priority,
            threshold_excess=strength,
            signals=[a["metric"] for a in group],
            inputs=list(dict.fromkeys(k for a in group for k in a["inputs"])),
            candidates=[
                dict(
                    hypothesis=x.split("|")[0] + pos.split("|")[0],
                    support=[],
                    counter=[],
                    missing=["支持", "反证"],
                )
                for x, pos, neg in patterns
            ],
            attempts=0,
            seen=[],
        )
        issues.append(issue)
        if focus and re.search("原因|为何|为什么", s["goal"]):
            matches = re.findall(
                r"(?:营业收入|净利润|营业利润|经营现金流|营业成本)(?:下降|增加|减少|变动|增长|变化)?",
                s["goal"],
            )
            if matches and name in ("盈利", "现金"):
                query = "和".join(matches) + "原因"
        ranked.append((priority, name, query))
    for score, name, q in sorted(ranked, reverse=True)[:2]:
        enqueue(s, "search", c, y, q, priority=score, issue=name)
    if not ranked:
        enqueue(s, "search", c, y, "主要经营风险", priority=1)


def update(s, t, cards, enqueue):
    c, y = t["company"], t["year"]
    if "追溯调整" in t["topic"]:
        for v in s["conflicts"] + s.get("resolutions", []):
            if (v["company"], v["year"]) == (c, y):
                v["explanation_ids"] = [
                    a["evidence_id"] for a in cards if a.get("adjustment_reason")
                ]
    for issue in s.get("issues", []):
        if (issue["company"], issue["year"]) != (c, y):
            continue
        name = issue["name"]
        _, _, _, against, note, patterns = TOPICS[name]
        novel = False
        for a in cards:
            key = a["evidence_id"]
            if key in issue["seen"]:
                continue
            issue["seen"].append(key)
            for h, (subject, pos, neg) in zip(issue["candidates"], patterns):
                for side, direction in [("support", pos), ("counter", neg)]:
                    text = a.get("content") or ""
                    if re.search(
                        r"(?:"
                        + subject
                        + r")(?:同比|较上年|有所|明显|呈现|出现|的|了|\s){0,4}(?:"
                        + direction
                        + r")",
                        text,
                    ) or re.search(
                        r"(?<!未)(?<!不)(?:"
                        + direction
                        + r")(?:了)?[一-鿿]{0,5}(?:"
                        + subject
                        + r")",
                        text,
                    ):
                        h[side].append(key)
                        novel = True
                h["missing"] = [
                    label
                    for field, label in [("support", "支持"), ("counter", "反证")]
                    if not h[field]
                ]
        if t.get("issue") != name:
            continue
        issue["attempts"] += 1
        gaps = any(h["missing"] for h in issue["candidates"])
        if not gaps:
            issue["stop"] = "已取双向线索"
            continue
        if issue["attempts"] == 1:
            enqueue(
                s, "search", c, y, against, priority=issue["priority"] + 2, issue=name
            )
        elif issue["attempts"] == 2 and (
            novel
            or not any(h["support"] or h["counter"] for h in issue["candidates"])
            or name == "盈利"
        ):
            enqueue(s, "note", c, y, note, priority=issue["priority"] - 1, issue=name)
        else:
            issue["stop"] = "补查已达上限" if novel else "未新增方向性证据"
