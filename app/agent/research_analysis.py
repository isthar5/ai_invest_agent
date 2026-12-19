"""Annual consolidated bridges. Inputs are verified, normalized yuan cards."""

from decimal import Decimal as D
from .research_scan import REV, COST, PROFIT, CASH, CAPEX, OWNER, CORE

OP, TOTAL, TAX = "营业利润", "利润总额", "所得税费用"
ASSETS, EQUITY = "资产总计", "所有者权益合计"
DEBT, FREE = "短期有息债务合计", "可支配资金"


def analyze(cards):
    data = {}
    for c in cards:
        k = c["metric"], c["role"]
        data[k] = (
            None
            if k in data
            or (
                c.get("study_year")
                and c.get("period")
                and str(c["period"])[:4]
                != str(int(c["study_year"]) - (c["role"] == "prior"))
            )
            or c.get("incomparable")
            or c.get("conflict")
            or c.get("verification_status", "exact") != "exact"
            or c.get("disclosure_version") == "调整前"
            else c
        )
    results = []
    gaps = []

    def add(name, formula, unit, keys, fn):
        refs = [
            data.get((k, "current") if isinstance(k, str) else (k[0], "prior"))
            for k in keys
        ]
        if (
            not all(refs)
            or any(
                len({c.get(field) for c in refs}) > 1
                for field in ("company", "study_year", "scope")
            )
            or any(
                len(
                    {
                        c.get("period")
                        for c in refs
                        if c["role"] == role
                        and c.get("metric")
                        in (REV, COST, PROFIT, CASH, OWNER, CORE, OP, TOTAL, TAX)
                    }
                )
                > 1
                for role in ("prior", "current")
            )
        ):
            gaps.append(name + "缺少同口径输入")
            return
        try:
            value = fn(*(D(c["yuan"]) for c in refs))
        except ArithmeticError:
            gaps.append(name + "分母非正或不可比")
            return
        results.append(
            dict(
                metric=name,
                formula=formula,
                unit=unit,
                value=str(round(value, 2 if unit == "元" else 6)),
                inputs=[c["evidence_id"] for c in refs],
                periods=[c.get("period") for c in refs],
                versions=[c.get("disclosure_version") for c in refs],
            )
        )

    def div(x, y):
        if y <= 0:
            raise ArithmeticError
        return x / y

    def pair(k):
        return [k, (k,)]

    def delta(x, y):
        return x - y

    for k, sign in [(REV, 1), (COST, -1), (OP, 1), (TAX, -1), (PROFIT, 1)]:
        add(
            k + "变动贡献",
            f"{sign} × (本年{k} - 上年{k})",
            "元",
            pair(k),
            lambda x, y: sign * delta(x, y),
        )
    add(
        "毛利变动",
        "Δ营业收入 - Δ营业成本",
        "元",
        pair(REV) + pair(COST),
        lambda a, b, c, d: a - b - c + d,
    )
    add(
        "营业利润其他变动残差",
        "Δ营业利润 - Δ收入 + Δ成本",
        "元",
        pair(OP) + pair(REV) + pair(COST),
        lambda a, b, c, d, e, f: a - b - c + d + e - f,
    )
    add(
        "营业外净额变动",
        "Δ利润总额 - Δ营业利润",
        "元",
        pair(TOTAL) + pair(OP),
        lambda a, b, c, d: a - b - c + d,
    )
    add(
        "净利润未解释差额",
        "Δ净利润 - Δ利润总额 + Δ所得税",
        "元",
        pair(PROFIT) + pair(TOTAL) + pair(TAX),
        lambda a, b, c, d, e, f: a - b - c + d + e - f,
    )
    for a, b, name in [
        (PROFIT, REV, "净利率"),
        (COST, REV, "营业成本占比"),
        ("负债合计", ASSETS, "资产负债率"),
        ("存货", ASSETS, "存货占总资产"),
        ("应收账款", ASSETS, "应收占总资产"),
    ]:
        add(name, f"{a}/{b} × 100", "%", [a, b], lambda x, y: 100 * div(x, y))
    for a, b, name in [
        (REV, ASSETS, "总资产周转率"),
        (REV, "应收账款", "应收周转率（收入代理）"),
        (COST, "存货", "存货周转率"),
    ]:
        add(
            name,
            f"{a}/期初期末平均{b}",
            "次",
            [a] + pair(b),
            lambda x, y, z: div(x * 2, y + z),
        )
    add(
        "权益乘数",
        "平均总资产/平均权益",
        "倍",
        pair(ASSETS) + pair(EQUITY),
        lambda a, b, c, d: div(a + b, c + d),
    )
    add(
        "杜邦ROE（合并含少数股东）",
        "净利率 × 总资产周转率 × 权益乘数",
        "%",
        [PROFIT, REV] + pair(ASSETS) + pair(EQUITY),
        lambda p, r, a, b, c, d: 100
        * div(p, r)
        * div(2 * r, a + b)
        * div(a + b, c + d),
    )
    for name, a, b in [
        ("经营净现金流与利润差额", CASH, PROFIT),
        ("归母减扣非差额", OWNER, CORE),
        ("毛利额", REV, COST),
    ]:
        if a == OWNER and not any(k[0] in (OWNER, CORE) for k in data):
            continue
        if a == CASH and (CASH, "prior") not in data:
            continue
        if a != CASH:
            add(name, f"{a} - {b}", "元", [a, b], delta)
        add("上期" + name, f"上期{a} - 上期{b}", "元", [(a,), (b,)], delta)
        if a != REV:
            add(
                name + "变动",
                f"Δ{a} - Δ{b}",
                "元",
                pair(a) + pair(b),
                lambda x, y, u, v: x - y - u + v,
            )

    def margin(x, y):
        return 100 * div(x - y, x)

    add("毛利率", "毛利/营业收入 × 100", "%", [REV, COST], margin)
    add("上期毛利率", "上期毛利/上期营业收入 × 100", "%", [(REV,), (COST,)], margin)
    add(
        "毛利率变动",
        "本期毛利率 - 上期毛利率",
        "个百分点",
        pair(REV) + pair(COST),
        lambda x, y, u, v: margin(x, u) - margin(y, v),
    )
    add(
        "净利润变动桥",
        "Δ营业利润 + Δ营业外净额 - Δ所得税",
        "元",
        pair(OP) + pair(TOTAL) + pair(TAX),
        lambda a, b, c, d, e, f: (a - b) + (c - d - a + b) - (e - f),
    )
    add("净现比", "经营净现金流/净利润", "倍", [CASH, PROFIT], div)
    add("经营净现金流与利润差额", "经营净现金流 - 净利润", "元", [CASH, PROFIT], delta)
    add("自由现金流代理", "经营净现金流 - 购建长期资产付现", "元", [CASH, CAPEX], delta)
    add("短债资金覆盖", "可支配资金/短期有息债务合计", "倍", [FREE, DEBT], div)
    return results, gaps


def note_analysis(kind, rows):
    """Accounting explanations only. No inference of operating causes."""
    from .research_notes import INVENTORY, ADJUST, DUE

    if kind == INVENTORY:
        ratios = []
        for k in ("期末余额合计", "期初余额合计"):
            gross, loss, _ = rows[k]
            ratios.append(
                str(round(100 * loss / gross, 3)) + "%" if gross else "不可比"
            )
        return "跌价准备/账面余额（期末、期初）=" + "/".join(ratios)
    if kind == ADJUST:
        a, b = [x - y for x, y in zip(rows[CASH], rows[PROFIT], strict=True)]
        return f"经营现金流-净利润（本期、上期）={a}/{b}，变动={a - b}元，绝对差距" + (
            "扩大" if abs(a) > abs(b) else "缩小" if abs(a) < abs(b) else "持平"
        )
    a, b = rows["合计"]
    return (
        "到期负债期末-期初（不等于全部短债）="
        if kind == DUE
        else "归母减扣非差额同比变动="
    ) + str(a - b)
