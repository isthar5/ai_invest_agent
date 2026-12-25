from app.agent.research_binding import (
    PROFIT,
    OWNER,
    CORE,
    CASH,
    targets,
    bind,
    localize,
    relation,
    investigation,
)


def test_distinct_targets():
    assert targets("合并净利润和归母净利润、扣非归母净利润、经营现金流") == [
        PROFIT,
        OWNER,
        CORE,
        CASH,
    ]
    assert targets("营业利润和利润总额、净利润率") == ["营业利润", "利润总额"]


def test_never_substitute_or_mix():
    fact = dict(
        company="企业",
        metric=PROFIT,
        period="2024年",
        scope="合并",
        role="current",
        value="10",
        unit="元",
        evidence_id="id",
        disclosure_version="原始披露",
    )

    def select(*facts):
        return bind({"facts": facts}, [PROFIT], "企业", 2024)[PROFIT]

    assert select(fact) == "id"
    for change in [
        dict(metric=OWNER),
        dict(scope="母公司"),
        dict(period="2024年第一季度"),
        dict(verification_status="unverified"),
        dict(disclosure_version=None),
    ]:
        assert select(dict(fact, **change)) == "缺失"
    assert select(fact, dict(fact, evidence_id="old")) == "冲突"


def test_prompt_links():
    ctx = {
        "operands": [["企业", 2024, {PROFIT: "id", OWNER: "absent"}, ""]],
        "calculations": {"C1": {}},
    }
    refs = {"F1": {"evidence_id": "id"}, "C1": {"inputs": ["id"]}}
    assert localize(ctx, refs) == {"F1"}
    assert ctx["operands"][0][2] == {PROFIT: "F1", OWNER: "缺失"}
    assert ctx["calculations"]["C1"]["inputs"] == ["F1"]


def test_period_and_inquiry():
    assert relation("前三季度累计", 3) == "间接支持"
    assert relation("第二季度", 3) == "不兼容"
    assert relation("Q3", 3) == "完全匹配"
    assert relation("累计差分", 3, True) == "可计算转换"
    plan = {"support": "原料", "counter": "销量"}
    assert investigation(plan, [PROFIT], 0, []) == ["合并利润表 净利润", "销量"]
    assert investigation(plan, [], 3, ["半年报"])[0].startswith("本报告期")
    assert investigation(dict(plan, counter="原料"), [], 0, []) == ["原料"]
