from scripts.report_blueprint import (
    analysis,
    commitments,
    supported,
    track,
    REV,
    OWNER,
    NET,
)


def test_scope_and_boundary():
    def value(i, k, mode="annual"):
        v = {REV: [100, 200], OWNER: [60, 40], NET: [70, 80]}.get(k)
        if v:
            return {"value": str(v[i == 7] * 10**8)}

    title, lead, _, _, topics = analysis(value, 7, False)
    assert "归母净利润下降" in title and "合并净利润80.00" in lead
    assert len(topics) == 2
    assert "同比+" not in analysis(value, 7, True)[1]


def test_not_production():
    r = dict(
        title="测试项目",
        year=2024,
        ref="r",
        content="项目名称|工程累计投入占预算比例|工程进度\n测试项目|60%|100",
    )
    s = track([r], "测试项目", 2024)[0]["summary"]
    assert "投产" not in s and "100%" not in s and "60%" in s


def test_commitment_identity():
    name = "甲公司新材料工程项目"
    rows = [dict(title=name, year=2023)]

    def prior(y):
        return [
            (1, "新材料工程项目投资协议由乙公司实施，计划投资一亿元。"),
            (2, "新材料工程项目投资协议由甲公司实施，计划投资两亿元。"),
        ]

    assert [x["page"] for x in commitments(name, rows, 2024, prior)] == [2]


def test_unrelated_quote():
    text = "本公司本年度固定资产的折旧年限没有发生变化。"
    assert not supported({"quotes": [dict(ref="P1.0", text=text)]}, {"P1.0": text}, "")
