from decimal import Decimal
import numpy as np
import pytest

from app.agent.research_selection import compatibility, order_pool, pack
from app.agent.research_review import review
from app.agent.research_probes import remove_stale
from app.agent.research_focus import refresh_tables
from scripts.table_delivery import trace_requirement


def fact(name="收入", value=10, prior=False):
    return dict(
        company="甲",
        study_year=2024,
        report_year=2024,
        period="2023年" if prior else "2024年",
        scope="合并",
        unit="元",
        disclosure_version="比较栏" if prior else "原始披露",
        evidence_type="fact",
        role="prior" if prior else "current",
        metric=name,
        value=str(Decimal(value)),
        verification_status="exact",
        score=1,
        tokens=10,
    )


REQ = dict(companies=["甲"], reports=[2024], periods=["2024年", "2023年"], needs=[])


@pytest.mark.parametrize(
    "bad",
    [
        dict(company="乙"),
        dict(period="2022年"),
        dict(unit="万元"),
        dict(scope="母公司"),
        dict(disclosure_version="调整前"),
        dict(incomparable=True),
        dict(report_year=2023),
    ],
)
def test_constraint(bad):
    assert compatibility(dict(fact(), **bad), REQ) == "conflict"


def test_pool_budget_and_unknown():
    pool = [
        ("x", dict(fact(), scope="母公司")),
        ("y", fact()),
        ("z", dict(fact(), unit=None)),
    ]
    for mode in "ABCD":
        out = order_pool(pool, mode, REQ, np.eye(3))
        assert len(pack(out, 19)) == 1
        assert len(out) == (2 if mode == "D" else 3)
    assert dict(out)["z"]["compatibility"] == "unknown"
    assert "compatibility" not in pool[2][1]


def test_numeric_review():
    bank = dict(
        a=fact("收入", 12),
        b=fact("收入", 10, True),
        c=fact("成本", 10),
        d=fact("成本", 5, True),
    )

    def wrong(text):
        return review(dict(text=text, refs=list(bank), kind="事实"), bank)

    assert wrong("收入低于成本")
    assert not wrong("收入大于成本")
    assert wrong("收入同比增速高于成本同比增速")
    assert not wrong("收入同比增速低于成本同比增速")
    assert wrong("收入较上年同期持平")
    assert wrong("收入同比降低")
    assert wrong("收入下降全部归因于产品结构")
    bank["b"]["value"] = "0"
    assert wrong("收入增速低于成本增速")


def test_absence():
    r = dict(text="公司未披露该项数据", refs=["p"], kind="待验证")
    src = dict(evidence_type="passage", content="未找到相关证据", source="报告")
    assert review(r, {"p": src})
    assert not review(r, {"p": dict(src, content=r["text"])})


def test_refresh_and_stale():
    state = dict(table_audit={"facts/甲/2024/": {"存货分类": "parse_failed"}}, index={})
    card = dict(fact("存货分类"), card_type="verified_table")
    state["index"]["p"] = card
    refresh_tables(state)
    assert state["table_audit"]["facts/甲/2024/"]["存货分类"] == "verified"
    row = dict(text="未取得存货分类表", refs=[], kind="待验证")
    assert not remove_stale([row], {"p": card})[0]
    other = dict(row, text="未取得存货分类表变动原因")
    assert remove_stale([other], {"p": card})[0] == [other]
    assert remove_stale([row], {"p": card, "q": dict(card, company="乙")})[0] == [row]


def test_citation_only_is_not_support():
    assert trace_requirement(True, "verified", True, True)["outcome"] == "needs_review"
    assert (
        trace_requirement(True, "verified", True, True, False)["outcome"]
        == "generation_failure"
    )
    assert (
        trace_requirement(True, "verified", False, False)["outcome"]
        == "selection_failure"
    )
    assert (
        trace_requirement(True, "parse_failed", False, False)["outcome"]
        == "parse_failure"
    )


@pytest.mark.parametrize(
    "invalid",
    [
        dict(period="2023年末"),
        dict(value="NaN"),
        dict(disclosure_version="调整前"),
        dict(conflict=True),
    ],
)
def test_incompatible_direction(invalid):
    bank = {"a": fact(), "b": dict(fact(prior=True, value=8), **invalid)}
    assert review(dict(kind="事实", text="收入同比增长", refs=["a", "b"]), bank)


def test_reference_scope_exposure_and_miss_attribution():
    from scripts.selection_experiment import inspect_run, validate_matrix

    docs = {"a": fact(), "b": dict(fact(), scope="母公司"), "c": fact("其他")}
    row = dict(id=1, pool=["a", "b", "c"], gold=[["a"], ["c"], ["missing"]], runs=[])
    docs["missing"] = fact("其他指标")
    run = dict(ids=["a", "b"], budget=25, tokens=20, covered=1)
    assert inspect_run(row, run, docs) == (1, 1, 1)
    assert inspect_run(row, dict(run, ids=["a"]), docs) == (1, 1, 0)
    with pytest.raises(ValueError):
        inspect_run(row, dict(run, ids=["missing"]), docs)
    with pytest.raises(ValueError):
        validate_matrix([row], docs)
