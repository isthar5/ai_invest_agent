from decimal import Decimal
import pytest
from app.agent.quarter_state import measure, series, review, metrics, OWNER, NET, REV
from scripts.index_quarters import cells, period


def sample():
    return {
        i: dict(
            ticker="A",
            source=str(i),
            boundary=False,
            values={
                REV: [str(100 * (i % 4 + 1)), 2],
                "营业成本": [str(60 * (i % 4 + 1)), 2],
                "资产总计": [str(200 + i), 3],
                "负债合计": ["100", 3],
                "净利润": [str(20 * (i % 4 + 1)), 2],
            },
        )
        for i in range(8)
    }


def test_flow_point_and_ttm():
    db = sample()
    assert measure(db, 6, REV, "single")["value"] == "100"
    assert measure(db, 6, REV, "ttm")["value"] == "400"
    assert measure(db, 6, REV, "ytd")["value"] == "300"
    assert measure(db, 6, "资产总计", "ttm")["value"] == "206"
    assert measure(db, 6, "毛利率", "single")["value"] == "40.00"
    assert measure(db, 6, "净利率", "single")["value"] == "20.00"
    assert measure(db, 7, "ROA", "annual")["value"] == "39.02"
    db[4]["boundary"] = True
    with pytest.raises(ValueError):
        measure(db, 6, REV, "ttm")
    db.pop(5)
    with pytest.raises(ValueError):
        measure(db, 6, REV, "single")


def test_gaps_basis_and_no_zero():
    db = sample()
    db[6]["values"][REV] = ["200", 2]
    with pytest.raises(ValueError):
        measure(db, 6, "毛利率", "single")
    cards, gaps = series(db, 6, ["有息债务"], 1, "single", "企业")
    assert not cards and gaps
    assert metrics("合并净利润和归母净利润") == [NET, OWNER]
    assert metrics("存货周转率及研发费用率") == ["存货周转率", "研发费用率"]
    cards, _ = series(db, 6, ["资产负债率"], 1, "single", "企业")
    assert all(
        a["unit"] == "个百分点" for a in cards if a["evidence_type"] == "calculation"
    )


def test_hypotheses():
    db = sample()
    h = dict(year=1, quarter=1, metric="资产总计", expected="上升")
    assert review(db, h, 4, "single")["status"] == "待验证"
    assert review(db, h, 6, "single")["status"] == "获得支持"
    assert review(db, dict(h, expected="下降"), 6, "single")["status"] == "受到反证"
    db.pop(6)
    assert review(db, h, 6, "single")["status"] == "部分支持"
    db.pop(5)
    assert review(db, h, 6, "single")["status"] == "证据不足"


def test_balance_labels_and_period():
    t = "合并资产负债表2024年9月30日单位：元流动负债合计12.0011.00负债合计18.0016.00"
    found = dict(cells([t], 2024, 3))["合并资产负债表"]
    assert Decimal(found["负债合计"][0]) == 18
    assert period("本报告期与年初至报告期末", 3) == "未知"
    assert period("本报告期产品价格下降", 3) == "单季候选"


def test_current_previous_requires_matching_quarter():
    text = (
        "2024年第三季度报告合并年初到报告期末利润表"
        "单位：元项目本期发生额上期发生额其中：营业收入12.0010.00"
    )
    assert dict(cells([text], 2024, 3))["合并利润表"]["营业收入"][0] == "12.00"
    assert not list(cells([text], 2023, 3))
    assert not list(cells([text], 2024, 1))
