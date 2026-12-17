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
