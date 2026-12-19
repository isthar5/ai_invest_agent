from types import SimpleNamespace as Obj

import pytest
from app.agent.research_notes import collect, DUE, parse_number, join_chunks
from app.agent.research_selection import select, chapter_hits
from app.agent.research_analysis import analyze
from app.agent.research_scan import REV, COST


def fixture():
    row = Obj(
        id=1,
        payload=dict(
            company="甲",
            year=2020,
            source="a",
            section=DUE,
            chunk_idx=1,
            text="单位：元\n项目 | 期末余额 | 期初余额\n"
            "长期借款 | 7 | 11\n租赁 | 2 | 3\n合计 | 9 | 14",
        ),
    )
    facts = [
        dict(
            company="甲",
            source="a",
            metric=DUE,
            role=role,
            report_year=2020,
            scope="合并",
            period=f"{2020 - i}年末",
            verification_status="exact",
            yuan=value,
            unit="元",
            value=value,
            disclosure_version="比较栏" if i else "原始披露",
            evidence_id=role,
        )
        for i, (role, value) in enumerate([("current", "9"), ("prior", "14")])
    ]
    return row, facts


def test_verified_debt():
    row, facts = fixture()
    cards, audit = collect([row], "甲", 2020, facts, [DUE])
    assert audit[DUE] == "verified" and cards[0]["formula"].endswith("=-5")
    assert cards[0]["rows"]["长期借款"] == ["7", "11"]
    row.payload["text"] = row.payload["text"].replace("租赁 | 2", "租赁 | 8")
    assert collect([row], "甲", 2020, facts, [DUE]) == ([], {DUE: "parse_failed"})


@pytest.mark.parametrize(
    "bad",
    [
        dict(scope="母公司"),
        dict(company="乙"),
        dict(yuan="8"),
        dict(period="2019年末"),
        dict(incomparable=True),
        dict(source="b"),
    ],
)
def test_bad_anchor(bad):
    row, facts = fixture()
    facts[0].update(bad)
    assert collect([row], "甲", 2020, facts, [DUE]) == ([], {DUE: "validation_failed"})


@pytest.mark.parametrize("value", ["NaN", "1,2", "--", "2%", "1e8", "1.001"])
def test_invalid_number(value):
    with pytest.raises(ValueError):
        parse_number(value)


def test_overlap():
    r, _ = fixture()
    more = Obj(payload=dict(text=r.payload["text"][-20:] + "end"))
    assert join_chunks([r, more]) == r.payload["text"] + "end"
    with pytest.raises(ValueError):
        join_chunks([more, r])


def test_chapter():
    a, _ = fixture()
    b = Obj(id=2, payload=dict(section="管理层讨论", text="借款减少主要系归还贷款"))
    assert chapter_hits([a, b], "借款变动原因")[0] == b


def test_selection():
    a = dict(company="甲", study_year=2020, section="报告", matches=["经营"])
    items = [("a", a), ("b", a), ("c", dict(a, section="附注", matches=["盈利"]))]
    assert [k for k, m in select(items, ["经营", "盈利"], 2)] == ["a", "c"]
    assert (
        select([("x", dict(a, incomparable=True)), ("a", a)], ["经营"], 1)[0][0] == "a"
    )


def test_profit():
    cards = [
        dict(metric=m, role=r, yuan=str(x), evidence_id=m + r)
        for m, ab in ((REV, [20, 11]), (COST, [15, 6]))
        for r, x in zip(("current", "prior"), ab)
    ]
    assert any(
        c["metric"] == "毛利变动" and float(c["value"]) == 0 for c in analyze(cards)[0]
    )


def test_legacy_path_no_mutation():
    row, facts = fixture()
    row.payload.update(
        section="Markdown 字符 300",
        text="## 9、1年内到期的非流动负债\n" + row.payload["text"],
    )
    cards, _ = collect([row], "甲", 2020, facts, [DUE])
    assert len(cards) == 1 and row.payload["section"] == "Markdown 字符 300"


def test_context_vs_use():
    from scripts.table_delivery import diagnose

    state = dict(table_audit={"facts/甲/2020/": {DUE: "verified"}}, contexts=[])
    cards = [
        dict(
            card_type="verified_table",
            company="甲",
            metric=DUE,
            study_year=2020,
            evidence_id="x",
        )
    ]
    report = {"final": {"claims": []}, "sources": {"P1": cards[0]}}

    def stage():
        return diagnose(state, cards, report)[0]["stage"]

    assert stage() == "context_omission"
    state["contexts"].append(dict(task={"tool": "conclude"}, included_ids=["x"]))
    assert stage() == "unused"
    report["final"]["claims"].append(dict(refs=["P1"]))
    assert stage() == "cited"


def test_masked_dimension_and_unit_conflict():
    from app.agent.research_probes import consolidate

    row, facts = fixture()
    facts[0]["unit"] = "万元"
    assert collect([row], "甲", 2020, facts, [DUE])[0] == []
    bank = {"P1": {"table_status": "reconciled", "content": "分产品营业收入（元）"}}
    stale = dict(kind="待验证", text="分产品明细金额遮蔽，无法分析", refs=["P1"])
    valid = dict(stale, text="分产品毛利率遮蔽，无法分析")
    assert consolidate([stale, valid], bank)[0] == [valid]


def test_period_direction_and_missing_disclosure():
    from app.agent.research_review import review

    sources = {
        k: dict(
            company="甲",
            scope="合并",
            metric="长期借款",
            role=k,
            period=str(y) + "年末",
            value=str(v),
            unit="元",
        )
        for k, y, v in (("current", 2025, 10), ("prior", 2024, 12))
    }
    claim = dict(kind="反证", text="长期借款期末较期初大幅增加", refs=list(sources))
    assert review(claim, sources)
    assert not review(dict(claim, text="长期借款期末较期初减少"), sources)
    assert review(dict(claim, kind="待验证", text="年报未单列借款明细"), sources)
