"""Read verified local quarterly statements, without replacing annual facts."""

from app.agent.research_scan import CASH, OWNER, CORE, CAPEX

import asyncio
import json
import os
from decimal import Decimal as D, ROUND_HALF_UP
from pathlib import Path

from app.retrieval.compute import change
from .research_binding import targets

STOCK = (
    "货币资金",
    "应收账款",
    "存货",
    "流动资产合计",
    "固定资产",
    "在建工程",
    "资产总计",
    "短期借款",
    "长期借款",
    "应付债券",
    "一年内到期的非流动负债",
    "流动负债合计",
    "负债合计",
    "所有者权益合计",
)
FLOWS = (
    "营业收入",
    "营业成本",
    "营业利润",
    "利润总额",
    "净利润",
    "销售费用",
    "管理费用",
    "研发费用",
    "财务费用",
    "投资收益",
    "资产减值损失",
    "信用减值损失",
    CASH,
    "投资活动产生的现金流量净额",
    "筹资活动产生的现金流量净额",
    CAPEX,
    "取得借款收到的现金",
    "偿还债务支付的现金",
    OWNER,
    CORE,
)

REV = "营业收入"
NET = "净利润"
ALIASES = {
    "总资产": "资产总计",
    "总负债": "负债合计",
    "流动资产": "流动资产合计",
    "流动负债": "流动负债合计",
    "所有者权益": "所有者权益合计",
    "投资现金流": FLOWS[13],
    "筹资现金流": FLOWS[14],
    "资本支出": CAPEX,
    "营收": REV,
    "信用减值": "信用减值损失",
    "资产减值": "资产减值损失",
}
# Numerator terms, denominator, unit. A leading @ denotes a two-point mean.
RATIOS = {
    "毛利率": ((REV, "-营业成本"), REV, "%"),
    "净利率": ((NET,), REV, "%"),
    "费用率": (("销售费用", "管理费用", "研发费用", "财务费用"), REV, "%"),
    "资产负债率": (("负债合计",), "资产总计", "%"),
    "流动比率": (("流动资产合计",), "流动负债合计", "倍"),
    "速动比率": (("流动资产合计", "-存货"), "流动负债合计", "倍"),
    "现金短债覆盖率": (("货币资金",), "短债代理", "倍"),
    "有息债务": (("短期借款", "长期借款", "应付债券"), None, "元"),
    "营运资本": (("流动资产合计", "-流动负债合计"), None, "元"),
    "自由现金流": ((CASH, "-" + CAPEX), None, "元"),
    "存货周转率": (("营业成本",), "@存货", "次"),
    "应收账款周转率": ((REV,), "@应收账款", "次"),
    "ROE": ((NET,), "@所有者权益合计", "%"),
    "ROA": ((NET,), "@资产总计", "%"),
}
for fee in RATIOS["费用率"][0]:
    RATIOS[fee + "率"] = ((fee,), REV, "%")


def metrics(goal):
    import re

    goal = goal.replace("合并净利率", "净利率")
    names = targets(goal)
    mapping = {k: k for k in (*STOCK, *FLOWS, *RATIOS)}
    mapping.update(ALIASES)
    from .research_binding import MATCH

    goal = MATCH.sub("", goal)
    for label in re.findall(
        "|".join(map(re.escape, sorted(mapping, key=len, reverse=True))), goal
    ):
        names.append(mapping[label])
    return list(dict.fromkeys(names))


def period(i):
    return f"{i // 4}Q{i % 4 + 1}"


def database(path, company):
    db = {}
    for file, r in json.loads(Path(path).read_text("utf8")).items():
        if r["company"] != company:
            continue
        i = r["year"] * 4 + r["quarter"] - 1
        if i in db:
            raise ValueError("同一期间存在多个披露版本")
        db[i] = dict(r, source=file)
    return db


def comparable(db, a, b):
    return all(
        i in db and db[i]["ticker"] == db[a]["ticker"] for i in range(a, b + 1)
    ) and not any(i % 4 == 0 and db[i]["boundary"] for i in range(a + 1, b + 1))


def measure(db, i, key, mode):
    refs = []

    def raw(j, k):
        row = db[j]
        val, page = row["values"][k]
        refs.append(
            dict(
                period=period(j),
                metric=k,
                source=row["source"],
                page_num=page,
                value=val,
                unit="元",
                basis="期末" if k in STOCK else "年初累计",
            )
        )
        return D(val)

    def single(j, k):
        if j % 4 == 0:
            return raw(j, k)
        if not comparable(db, j - 1, j):
            raise ValueError("缺少相邻可比累计值")
        return raw(j, k) - raw(j - 1, k)

    def operand(k):
        if k == "短债代理":
            return raw(i, "短期借款") + raw(i, "一年内到期的非流动负债")
        if k.startswith("@"):
            start = {"ttm": i - 4, "single": i - 1}.get(mode, i - i % 4 - 1)
            if not comparable(db, start, i):
                raise ValueError("期初期末不可比")
            return (raw(start, k[1:]) + raw(i, k[1:])) / 2
        if k in STOCK or mode in ("annual", "ytd"):
            return raw(i, k)
        if mode == "ttm":
            if not comparable(db, i - 3, i):
                raise ValueError("TTM缺四个连续可比季度")
            return sum(single(j, k) for j in range(i - 3, i + 1))
        return single(i, k)

    if mode == "annual" and i % 4 != 3:
        raise ValueError("全年需要年报")
    formula = {
        "single": "本期累计减上期累计，首季直接取值",
        "ttm": "连续四个单季之和",
        "ytd": "年初累计",
        "annual": "全年",
    }[mode]
    unit = "元"
    if key in RATIOS:
        terms, den, unit = RATIOS[key]
        value = sum(
            (-1 if t.startswith("-") else 1) * operand(t.lstrip("-")) for t in terms
        )
        formula = "+".join(terms).replace("+-", "-")
        if den:
            base = operand(den)
            if base <= 0:
                raise ValueError("分母非正")
            value = value / base * (100 if unit == "%" else 1)
            formula = f"({formula})/" + den.replace("@", "期初期末平均").replace(
                "短债代理", "(短期借款+一年内到期的非流动负债)"
            )
            if unit == "%":
                formula += "×100"
        value = value.quantize(D(".01"), rounding=ROUND_HALF_UP)
    else:
        value = operand(key)
    point = (
        all(r["basis"] == "期末" for r in refs)
        and len({r["period"] for r in refs}) == 1
    )
    if point and key in STOCK:
        formula = "期末余额"
    if key == "有息债务":
        formula += "（仅已识别借款和债券，不含其他融资）"
    if key == "现金短债覆盖率":
        formula += "（货币资金未扣受限部分，分母含非付息到期负债）"
    if key == "ROE":
        formula += "（合并权益口径，非加权归母ROE）"
    return dict(
        metric=key,
        period=period(i),
        unit=unit,
        value=str(value),
        formula=formula,
        basis="期末" if point else mode,
        operands=refs,
        source=refs[0]["source"],
        page_num=refs[0]["page_num"],
    )


def series(db, end, keys, count, mode, company):
    cards = {}
    gaps = []
    step = 4 if mode == "annual" else 1

    def add(j, key):
        uid = f"{company}/{period(j)}/{mode}/{key}"
        if uid not in cards:
            cell = measure(db, j, key, mode)
            cards[uid] = dict(
                cell,
                evidence_id=uid,
                company=company,
                study_year=end // 4,
                report_year=j // 4,
                scope="合并",
                disclosure_version="本期原表",
                verification_status="exact",
                role="current" if j == end else "prior",
                evidence_type="fact",
            )
        return cards[uid]

    for i in range(end, end - count * step, -step):
        for key in keys:
            try:
                current = add(i, key)
            except (KeyError, ValueError) as exc:
                gaps.append(f"{period(i)} {key} 缺失或不可比 {exc}")
                continue
            for lead, base in [("同比", i - 4), ("环比", i - 1)]:
                if (
                    lead == "环比"
                    and mode in ("ytd", "annual")
                    and current["basis"] != "期末"
                ):
                    continue
                try:
                    if not comparable(db, base, i):
                        raise ValueError("缺报或跨口径")
                    prior = add(base, key)
                except (KeyError, ValueError) as exc:
                    gaps.append(f"{period(i)}{key}{lead}不可比 {exc}")
                    continue
                if current["unit"] == "元":
                    results = change(current, prior, ["amount", "rate"], lead)
                else:
                    results = [
                        dict(
                            value=str(D(current["value"]) - D(prior["value"])),
                            kind="amount",
                            unit="个百分点"
                            if current["unit"] == "%"
                            else current["unit"],
                            formula="current - base",
                        )
                    ]
                for v in results:
                    if v["value"] is None:
                        gaps.append(period(i) + key + v["missing"])
                        continue
                    uid = current["evidence_id"] + "/" + lead + v["kind"]
                    cards[uid] = dict(
                        evidence_id=uid,
                        metric=key
                        + lead
                        + ("增长率" if v["kind"] == "rate" else "变动"),
                        company=company,
                        study_year=end // 4,
                        report_year=i // 4,
                        period=period(i),
                        periods=[period(i), period(base)],
                        scope="合并",
                        disclosure_version="本期原表",
                        verification_status="exact",
                        role="derived",
                        evidence_type="calculation",
                        basis=current["basis"],
                        source=current["source"],
                        formula=v["formula"],
                        value=v["value"],
                        unit=v["unit"],
                        inputs=[current["evidence_id"], prior["evidence_id"]],
                    )
    return list(cards.values()), gaps


def review(db, initial, end, mode):
    h = dict(initial, support=[], counter=[], last_review=period(end), status="待验证")
    start = initial["year"] * 4 + initial["quarter"] - 1
    if start >= end:
        return h
    observed = []
    for i in range(start + 1, end + 1):
        if not comparable(db, start, i):
            continue
        try:
            a, b = [measure(db, j, h["metric"], mode) for j in (i - 1, i)]
        except (ValueError, KeyError):
            continue
        delta = D(b["value"]) - D(a["value"])
        observed.append(i)
        if delta:
            side = "support" if (delta > 0) == (h["expected"] == "上升") else "counter"
            h[side].append([a, b])
    if h["counter"]:
        h["status"] = "受到反证"
    elif h["support"]:
        h["status"] = "获得支持" if len(h["support"]) == end - start else "部分支持"
    elif observed or start < end:
        h["status"] = "证据不足"
    return h


async def search(company, i, goal, collection, study):
    from app.retrieval.hybrid import hybrid_search
    from app.retrieval.reranker import Reranker
    from qdrant_client import models

    if not collection.startswith("cheminvest_quarter_"):
        raise ValueError("需要隔离的季度集合")
    condition = models.Filter(
        must=[
            models.FieldCondition(key=k, match=models.MatchValue(value=v))
            for k, v in dict(
                company=company, year=i // 4, quarter=i % 4 + 1, type="quarter_passage"
            ).items()
        ]
    )
    hits, dense, sparse = await hybrid_search(
        goal, limit=10, query_filter=condition, collection=collection
    )
    ranked = await asyncio.to_thread(lambda: Reranker().rerank(goal, hits))
    output = []
    for uid, info in ranked[:3]:
        p = info["metadata"]
        if (company, i // 4, i % 4 + 1) != (p["company"], p["year"], p["quarter"]):
            continue
        output.append(
            dict(
                evidence_id=str(uid),
                evidence_type="passage",
                study_year=study,
                company=company,
                source=p["source"],
                page_num=p["page_num"],
                period=period(i),
                report_year=i // 4,
                metric="经营背景",
                scope="未知",
                section=p["section"],
                content=p["text"],
                comparison="背景",
                disclosure_version=p["disclosure_version"],
                actual_period=p["actual_period"],
                published_at=p.get("publish_date"),
                reranker=info.get("reranker"),
                recall=[len(dense), len(sparse)],
            )
        )
    return output


async def investigate(s, t):
    co = t["company"]
    end = t["year"] * 4 + s["quarter"] - 1
    db = await asyncio.to_thread(database, os.environ["QUARTERLY_STATE"], co)
    cards, gaps = series(db, end, s["targets"], s["history"], s["mode"], co)
    collection = os.getenv("QUARTERLY_COLLECTION")
    if collection:
        for i in range(end, end - s["history"], -1):
            if i % 4 == 3 or s["mode"] == "annual":
                continue
            try:
                cards.extend(await search(co, i, s["goal"], collection, end // 4))
            except Exception as e:
                gaps.append(f"{period(i)}语义检索失败 {type(e).__name__}")
    if not any(c["evidence_type"] == "passage" for c in cards):
        gaps.append("缺季度经营解释")
    hypothesis = (
        review(db, s["hypothesis"], end, s["mode"]) if s.get("hypothesis") else None
    )
    return dict(cards=cards, gaps=gaps, hypothesis=hypothesis)
