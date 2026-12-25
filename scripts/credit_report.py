"""Annual operating and credit review using the existing quarterly evidence store."""

import argparse
import json
import re
from decimal import Decimal as D
from pathlib import Path

from app.agent.quarter_state import (
    database,
    measure,
    review,
    REV,
    NET,
    CASH,
    CAPEX,
    OWNER,
)
from app.agent.research_report import fmt, pdf_context

LABELS = {OWNER: "归母净利润", CASH: "经营现金流净额", CAPEX: "购建长期资产支付现金"}
DEBT = "一年内到期的非流动负债"


def report(db, company, year, pdf, api=None, *, commentary=None):
    end = year * 4 + 3
    annual = db[end]
    context, pages = pdf_context(
        pdf, company, year, {k: D(v[0]) for k, v in annual["values"].items()}
    )
    refs = {}

    def value(i, k, mode="annual"):
        try:
            return measure(db, i, k, mode)
        except (KeyError, ValueError):
            return None

    def show(i, k, mode="annual"):
        cell = value(i, k, mode)
        if not cell:
            return "—"
        sources = []
        for a in cell["operands"]:
            pair = a["source"], a["page_num"]
            key = refs.setdefault(pair, len(refs) + 1)
            sources.append(key)
        return (
            fmt(cell["value"], cell["unit"])
            + " ["
            + ",".join(map(str, dict.fromkeys(sources)))
            + "]"
        )

    def table(keys, indices, mode):
        names = [str(i // 4) if mode == "annual" else f"Q{i % 4 + 1}" for i in indices]
        lines = ["| 指标 | " + " | ".join(names) + " |", "|---|" + "---:|" * len(names)]
        for k in keys:
            lines.append(
                "| "
                + LABELS.get(k, k)
                + " | "
                + " | ".join(show(i, k, mode) for i in indices)
                + " |"
            )
        return "\n".join(lines)

    years = [end - 8, end - 4, end]
    quarters = list(range(end - 3, end + 1))
    out = [
        f"# {company} · {year} 年经营与信用研究",
        "年报披露后的回顾分析。"
        "金额单位为亿元，"
        "方括号对应文末 PDF 页码。"
        "横线表示缺少可比数据。",
        "## 核心发现",
    ]
    if annual["boundary"]:
        out.append(
            "**跨年口径提示**　本期存在追溯调整标记，"
            "下表列各年原始披露。"
            "暂停跨年增速及趋势归因。"
        )
    else:
        for k in (REV, NET, CASH):
            a, b = value(end - 4, k), value(end, k)
            if a and b and D(a["value"]) > 0:
                rate = (D(b["value"]) / D(a["value"]) - 1) * 100
                out.append(
                    f"{LABELS.get(k, k)}从 {show(end - 4, k)} 变为 {show(end, k)}，"
                    f"同比 {rate:+.2f}%。"
                )

    def read(k, i=end):
        item = value(i, k)
        return D(item["value"]) if item else None

    if all(read(k) is not None for k in (NET, CASH, CAPEX)) and read(CASH) > 0:
        gap = read(CASH) - read(NET)
        out.append(
            f"经营现金流与合并净利润的差额为 {fmt(gap)} 亿元。"
            f"购建长期资产耗用经营现金流的 {read(CAPEX) / read(CASH) * 100:.1f}%，"
            f"扣除后剩余 {fmt(read(CASH) - read(CAPEX))} 亿元。"
            f"详见盈利质量表。"
        )
    out += ["## 主营业务与产品结构"]
    for section, page, title, body in context:
        if section == 2:
            out.append(
                f"{title}（年报第 {page} 页）\n\n" + body.replace("；", "。\n\n")
            )
    if not any(item[0] == 2 for item in context):
        for n, page in enumerate(pages, 1):
            if "\n分产品\n" not in page or "\n抵销\n" not in page:
                continue
            block = page.split("\n分产品\n", 1)[1].split("分地区")[0]
            matches = re.findall(
                r"(?m)^([一-鿿]{1,14}(?:\n[一-鿿]{1,10})?)\n(-?[\d,]+\.\d{2})\n(-?[\d,]+\.\d{2})\n([\d.]+|不适用)",
                block,
            )
            amounts = []
            for label, x, cost, margin in matches:
                label = label.replace("\n", "")
                v = D(x.replace(",", ""))
                if label == "抵销" and v < 0:
                    amounts.append(v)
                    out.append(f"内部抵销 {fmt(-v)} 亿元。")
                elif (
                    v > 0
                    and margin != "不适用"
                    and abs((1 - D(cost.replace(",", "")) / v) * 100 - D(margin))
                    <= D(".01")
                ):
                    amounts.append(v)
                    out.append(f"{label}　抵销前收入 {fmt(v)} 亿元，毛利率 {margin}%。")
            if amounts:
                out.append(
                    f"年报第 {n} 页。"
                    f"合并收入减去上述项目净额为"
                    f" {fmt(D(annual['values'][REV][0]) - sum(amounts))} 亿元。"
                    f"差额来源待核，"
                    f"不分摊到产品。"
                )
                break
        else:
            out.append("缺少可核对的产品明细。")
    quotes = []
    for n, page in enumerate(pages[:32], 1):
        for sent in page.replace("\n", "").split("。"):
            if 16 < len(sent) < 135 and re.search(
                "价格下降|销量增加|投产|价格下跌|价格下行|成本下降|价格上涨|检修", sent
            ):
                quotes.append(f"年报第 {n} 页　“{sent}。”")
    out += quotes[:2]
    out += [
        "## 三年经营和盈利表现",
        table(
            [REV, "营业成本", "毛利率", "费用率", "营业利润", NET, OWNER, "净利率"],
            years,
            "annual",
        ),
        "## 单季度变化",
        table([REV, "营业成本", "毛利率", NET, CASH, CAPEX], quarters, "single"),
        "单季流量按同年累计额差分，第一季度取原值。费用率按销售、管理、研发和财务费用合计除以营业收入。",
    ]
    h = review(
        db, dict(year=year, quarter=1, metric="毛利率", expected="下降"), end, "single"
    )
    out += [
        "## 经营假设复核",
        f"回放假设为一季度后毛利率逐季下降。结论为**{h['status']}**。",
    ]
    for side, label in [("support", "支持"), ("counter", "反证")]:
        for a, b in h[side]:
            out.append(
                f"{label}　{a['period']} 的 {a['value']}% → "
                f"{b['period']} 的 {b['value']}%。"
            )
    out += [
        "这是一项事后方向检验，不能据此判断价格、成本或销量的因果贡献。",
        "## 盈利质量与资本开支",
        table(
            [NET, CASH, CAPEX, "自由现金流", "在建工程", "存货", "应收账款"],
            years,
            "annual",
        ),
    ]
    for section, page, title, body in context:
        if section == 4:
            out.append(f"{title}（年报第 {page} 页）\n\n{body}")
    out.append(
        "自由现金流采用经营现金流净额减购建长期资产支付的现金，未扣除偿债和分红。转固金额和产能利用率需分别核验。"
    )
    out += [
        "## 债务结构与短期偿债",
        table(
            [
                "货币资金",
                "短期借款",
                DEBT,
                "长期借款",
                "应付债券",
                "资产负债率",
                "流动比率",
                "速动比率",
                "现金短债覆盖率",
            ],
            years,
            "annual",
        ),
    ]
    try:
        cash, loan, due = [
            D(annual["values"][k][0]) for k in ("货币资金", "短期借款", DEBT)
        ]
        out.append(
            f"短债代理为短期借款加一年内到期的非流动负债，"
            f"合计 {fmt(loan + due)} 亿元。"
            f"货币资金减去该金额为 {fmt(cash - loan - due)} 亿元。"
        )
    except KeyError:
        out.append("短债构成数据不全，无法确定账面覆盖差额。")
    out += [
        "货币资金未扣受限部分，短债代理可能包含非付息负债。流动比率为流动资产除以流动负债，速动比率另扣存货。缺少债务到期日、受限资金及授信可用额度，无法据此认定违约风险或给出信用评级。"
    ]
    out.append("## 风险判断与后续核验")
    coverage = read("现金短债覆盖率")
    if coverage is not None:
        out.append(
            "账面货币资金不足以覆盖短债代理。优先核对未来十二个月到期分布、受限存款及已承诺未提款授信，再判断续贷依赖。"
            if coverage < 1
            else "账面覆盖超过一倍。"
            "若货币资金受限或主要债务集中到期，"
            "实际缓冲可能低于账面水平。"
            "应核对存款受限明细及逐月偿付安排。"
        )
    margins = [value(i, "毛利率", "single") for i in quarters]
    if all(margins):
        bottom = min(range(4), key=lambda i: D(margins[i]["value"]))
        delta = D(margins[-1]["value"]) - D(margins[-2]["value"])
        out.append(
            f"年内毛利率最低点在第 {bottom + 1} 季度。"
            f"第四季度较第三季度变化 {delta:+.2f} 个百分点。"
            f"下一期按产品核对平均售价、单位原料成本和开工率，"
            f"检验变化能否延续。"
        )
    if read(CASH) is not None and read(NET) is not None and read(CASH) > read(NET):
        out.append(
            "经营现金流高于净利润。"
            "应收回款加快、应付款延后和折旧加回都可能产生这一结果。"
            "需对照现金流调节表逐项拆解，"
            "若应付款增长占主导，"
            "后续集中付款可能削弱现金流。"
        )
    highlights = []
    if read(NET) is not None and read(CASH) is not None and read(NET) > 0:
        multiple = read(CASH) / read(NET)
        highlights.append(
            f"全年经营现金流相当于合并净利润的 {multiple:.2f} 倍。"
            "该倍数包含非现金项目和营运资金变动的影响。"
        )
    if all(margins):
        delta = D(margins[-1]["value"]) - D(margins[0]["value"])
        highlights.append(
            f"末季毛利率比首季变化 {delta:+.2f} 个百分点。"
            "需分开核对产品组合、单位成本和售价，防止把季节波动外推为全年趋势。"
        )
    if coverage is not None:
        highlights.append(
            f"年末货币资金对短债代理的覆盖为 {coverage:.2f} 倍。"
            + ("优先核对再融资安排。" if coverage < 1 else "优先核对可动用现金比例。")
        )
    out[3:3] = highlights
    if commentary:
        return commentary(out, pages, refs, value)
    if api:
        from scripts.credit_inquiry import investigate

        out[2:2] = investigate(api, company, year, pages, out)
    out += [
        "## 证据索引",
        "\n".join(
            f"- [{v}] {file} · PDF 第 {page} 页" for (file, page), v in refs.items()
        ),
    ]
    return "\n\n".join(out) + "\n"


def main():
    p = argparse.ArgumentParser()
    for k in ("state", "pdf_root", "out"):
        p.add_argument(k, type=Path)
    p.add_argument("year", type=int)
    p.add_argument("--budget", type=D)
    p.add_argument(
        "--config", type=Path, default=Path.home() / ".cheminvest/deepseek.json"
    )
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    api = None
    if a.budget:
        from scripts.research_live import Client

        a.window = 16000
        api = Client(a)
    for co in sorted(
        {r["company"] for r in json.loads(a.state.read_text("utf8")).values()}
    ):
        db = database(a.state, co)
        name = db[a.year * 4 + 3]["source"]
        (pdf,) = a.pdf_root.rglob(name)
        if api:
            api.run = f"{co}-{a.year}"
        text = report(db, co, a.year, pdf, api)
        (a.out / f"{co}.md").write_text(text, "utf8")
        print(co, len(text))


if __name__ == "__main__":
    main()
