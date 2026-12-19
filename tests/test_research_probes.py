from app.agent.research_probes import in_scope, probe, reflect, revise
from app.agent.research_tables import reconcile
from app.agent.research import enqueue
from app.agent.research_scan import CASH, REV, COST


def fact(metric=REV, role="current", value="100"):
    return dict(
        evidence_type="fact",
        metric=metric,
        company="甲",
        scope="合并",
        unit="元",
        role=role,
        value=value,
        period="2025年" if role == "current" else "2024年",
        report_year=2025,
        study_year=2025,
        evidence_id=metric + role,
        disclosure_version="原始披露",
    )


def state():
    return dict(
        companies=["甲"],
        years=[2025],
        needs=["现金流"],
        index={},
        tasks=[],
        calls=[],
        goal="现金流",
        budget=dict(calls=2),
        basis="comparable",
    )


def test_reconcile_and_conflict():
    bank = {
        i: fact(m, r)
        for i, (m, r) in enumerate(
            ((m, r) for m in (REV, COST) for r in ("current", "prior"))
        )
    }
    note = dict(
        fact(),
        evidence_id="x:note",
        content="单位：元\n本期发生额 | 上期发生额\n项目 | 收入 | 成本\n"
        "主营业务 | 60 | 70 | 60 | 50\n"
        "其他业务 | 40 | 30 | 40 | 50\n"
        "合计 | 100 | 100 | 100 | 100",
    )
    assert reconcile(note, bank)["status"] == "reconciled"
    bank[0]["value"] = "99"
    assert reconcile(note, bank) is None
    cash = dict(
        fact(), content="单位：元\n项目 | 2025 年 | 2024 年\n" + CASH + " | 102 | 101"
    )
    assert reconcile(cash, {"x": fact(CASH)})["status"] == "conflict"


def test_scope():
    assert in_scope(state(), fact())
    for change in [
        dict(company="乙"),
        dict(period="2024年"),
        dict(scope="母公司"),
        dict(unit=""),
        dict(disclosure_version=""),
    ]:
        assert not in_scope(state(), dict(fact(), **change))


def test_bounded_reflection():
    s = state()
    assert reflect(s, dict(stop=True), enqueue)
    assert not reflect(s, dict(stop=True), enqueue)
    assert len(s["tasks"]) == 1


def test_probe_closed_on_missing_verdict():
    row = dict(section="收入", kind="事实", refs=["F1"], text="营业收入为正")
    result = probe([row], {}, {"F1": fact()})
    assert result["bad"] == [0] and result["missing"]


def test_preserve_good_claim_and_remove_bad():
    row = dict(section="收入", kind="事实", refs=["F1"], text="营业收入为正")
    bad = dict(row, text="销售困难")

    def ask(system, ctx, phase):
        if phase == "verify":
            return dict(
                checks=[
                    dict(
                        i=i,
                        faithful=r == row,
                        complete=True,
                        sufficient=True,
                        useful=["F1"],
                    )
                    for i, r in enumerate(ctx["claims"])
                ],
                missing=[],
            )
        return dict(claims=[row])

    result = revise(
        state(), dict(claims=[row, bad], sources={"F1": fact()}), lambda k: fact(), ask
    )
    assert result["final"]["claims"] == [row]
    assert result["strategies"]["original"]["bad"] == [1]


def test_detail_retrieval_and_window():
    from app.agent.research_focus import detail_hits, excerpt

    s = state()
    m = dict(company="甲", study_year=2025, matches=["现金流"])
    s["index"]["x"] = m
    assert reflect(s, dict(stop=True), enqueue)
    task = s["tasks"][0]
    assert task["tool"] == "note" and "调节" in task["topic"]
    text = "采购" + "甲" * 800 + "经营性应收项目"
    m["details"] = detail_hits(s["needs"], text)
    assert "经营性应收项目" in excerpt(text, m, 420)
    del s["reflection"]
    assert not reflect(s, dict(stop=True), enqueue)


def test_note_pool_excludes_parent_and_unrelated():
    from app.agent.research_tools import passage_pool

    pool = [
        (i, dict(metadata=dict(section=x)))
        for i, x in enumerate(["母公司附注", "经营情况", "合并附注", None])
    ]
    assert [i for i, _ in passage_pool(pool, True)] == [2, 3]


def test_final_coverage_is_per_company_and_keeps_review():
    from app.agent.research_probes import coverage

    s = state()
    s["companies"].extend(["乙", "丙"])
    for co in ("甲", "乙"):
        s["index"][co] = dict(company=co, study_year=2025, matches=["现金流"])
    out = coverage(
        s,
        dict(claims=[dict(refs=["P1"])]),
        {"P1": dict(evidence_id="甲")},
        dict(missing=["缺调节表"]),
    )
    assert out["missing"][0] == "缺调节表"
    assert [(g["company"], g["stage"]) for g in out["coverage_gaps"]] == [
        ("乙", "uncited"),
        ("丙", "retrieval"),
    ]


def test_numbered_note_path():
    from app.agent.research_tools import note_section

    assert note_section("财务报告 > 43、现金流量表补充资料")
    assert not note_section("母公司财务报告 > 43、现金流量表补充资料")
    assert not note_section("管理层讨论与分析 > 43、现金流量表补充资料")
    assert not note_section("财务报告 > 3、合并现金流量表")


def test_parenthesized_notes_and_product_totals():
    from app.agent.research_tools import note_section

    assert note_section("财务报告 > （一） 分类明细")
    assert note_section("财务报告 > (12) 其他应付款")
    assert not note_section("母公司财务报告 > (12) 其他应付款")
    bank = {r: fact(REV, r) for r in ("current", "prior")}
    card = dict(
        fact(),
        evidence_type="passage",
        content=(
            "单位：元\n2025年 | 2024年\n金额 | 占营业收入比重\n营业收入合计 | 100\n"
            "分产品 | 分产品\nA | 20 | 20% | 50 | 50%\nB | 80 | 80% | 50 | 50%"
        ),
    )
    assert reconcile(card, bank)["status"] == "reconciled"
    assert (
        reconcile(dict(card, content=card["content"].replace("80 |", "81 |")), bank)
        is None
    )
    assert reconcile(card, {"current": fact()}) is None


def test_comparison_needs_both_anchors_and_original():
    from types import SimpleNamespace
    from app.agent.research_tools import comparison_bridge
    from app.agent.research_scan import OWNER

    groups = {2022: [], 2021: []}

    def point(year, metric, section, *cells):
        groups[year].append(
            SimpleNamespace(
                id=str(len(groups[year])),
                payload=dict(
                    section=section,
                    company="甲",
                    source=str(year),
                    year=year,
                    metric=metric,
                    facts=[
                        dict(
                            value=str(value),
                            unit="元",
                            yuan=str(value),
                            period="2021年",
                            variant=v,
                        )
                        for value, v in cells
                    ],
                ),
            )
        )

    for metric in (REV, OWNER):
        point(2021, metric, "主要会计数据", (12, None))
        point(2022, metric, "主要会计数据", (12, "调整前"), (13, "调整后"))
        point(2022, metric, "合并利润表", (13, None))
    assert comparison_bridge(groups, "甲", 2022)
    groups[2021][0].payload["facts"][0].update(value="14", yuan="14")
    assert not comparison_bridge(groups, "甲", 2022)
    assert not comparison_bridge(groups, "乙", 2022)


def test_reflection_does_not_repeat_completed_detail():
    s = state()
    s["index"]["p"] = dict(company="甲", study_year=2025, matches=["现金流"])
    assert reflect(s, dict(stop=False), enqueue)
    s["tasks"][0]["status"] = "done"
    del s["reflection"]
    assert not reflect(s, dict(stop=True), enqueue)
    assert len(s["tasks"]) == 1


def test_consolidate_reconciled_and_repeated_claims():
    from app.agent.research_probes import consolidate

    bank = {
        "P": dict(table_status="reconciled", content="分地区收入（元）"),
        "A": fact(),
        "B": fact(COST),
    }
    stale = dict(text="分地区明细未取得", kind="待验证", refs=["P"])
    other = dict(stale, text="分地区销量明细未取得")
    a = dict(text="成本上升，收入下降，毛利率承压", kind="事实", refs=["A", "B"])
    repeat = dict(a, text="成本同比上升，收入下降，毛利率承压")
    different = dict(a, text="成本下降，收入上升，毛利率承压")
    items, removed = consolidate(
        [
            stale,
            other,
            a,
            dict(a, text="成本上升且收入下降，毛利率承压"),
            different,
            repeat,
        ],
        bank,
    )
    assert items == [other, a, different, repeat]
    assert len(removed) == 2
