"""Bounded follow-up questions. Retrieval hits are leads, not causal claims."""

import re

TOPICS = {
    "报价": ("产品售价与市场价格变化", "产品价格|销售价格|产品售价|市场价格"),
    "销量": ("分产品产销量与销售结构", "销量|销售量|产销率"),
    "成本": (
        "原材料采购价格与能源成本",
        "原材料价格|原料价格|能源成本|原料成本|原料采购",
    ),
    "产能": ("产能利用率及装置检修", "产能利用率|装置检修|开工率"),
    "行业": ("行业供需与下游需求", "下游需求|行业需求|市场需求|供需格局"),
    "费用": ("期间费用和减值变动原因", "财务费用变动原因|减值损失变动原因"),
}


def plan(metric):
    if "利润" in metric:
        return ("成本", "报价", "销量", "产能", "行业", "费用")
    if "收入" in metric:
        return ("销量", "报价", "产能", "行业", "成本")
    return ()


def follow_up(state, task, detection, enqueue):
    if detection.get("status") != "ok":
        return
    for point in detection.get("changes", []):
        after = point["after"]
        if (
            point["kind"] not in ("segment_mean", "alarm_observation")
            or not after["trusted"]
            or not point["evidence_ids"]
            or after["company"] != task["company"]
            or after["year"] != task["year"]
            or after["metric"] != task["metric"]
        ):
            continue
        period = ""
        if after.get("frequency") == "quarter":
            period = "第" + "一二三四"[after["slot"] - 1] + "季度"
        for item in plan(after["metric"]):
            enqueue(
                state,
                "search",
                after["company"],
                after["year"],
                period + TOPICS[item][0],
            )


def leads(pages, metric):
    found = {}
    for page, text in enumerate(pages, 1):
        for sentence in re.split("[。！？]", re.sub(r"\s+", "", text)):
            if not 10 <= len(sentence) <= 200 or not re.search(
                "增长|上涨|下跌|下降|增加|减少|上升|降低|回落|疲软|萎缩|改善|持平",
                sentence,
            ):
                continue
            for k in plan(metric):
                if not re.search(TOPICS[k][1], sentence):
                    continue
                score = (
                    int("主要" in sentence)
                    + int("原因" in sentence)
                    + int("同比" in sentence)
                )
                if k not in found or score > found[k][0]:
                    found[k] = (score, page, sentence)
    return found


def challenge(before, after):
    rev, cost, gross = after
    r, c, g = before
    if rev <= 0 or r <= 0:
        return []
    comments = []
    if gross < g and cost < c:
        comments.append("收入和营业成本均减少，不能用营业成本上升解释毛利下降。")
    if rev > r and gross < g:
        comments.append("收入增长未带来毛利增长，需分别核对产品结构与单位成本。")
    if gross > g and cost > c:
        comments.append("毛利增加与成本增加同时发生，不能据此认定成本下降。")
    comments.append(f"毛利率由 {g / r:.2%} 变为 {gross / rev:.2%}。")
    return comments
