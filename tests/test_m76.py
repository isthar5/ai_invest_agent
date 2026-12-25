import pytest
from app.agent.research_predicates import checks, assess
from app.agent.research_hypotheses import review


def fixture(statement, prior=100):
    bank = {}
    data = {}
    for m, now, old in [("短期借款", 90, prior), ("存货", 120, 200)]:
        keys = []
        for role, v in [("current", now), ("prior", old)]:
            k = m + role
            keys.append(k)
            bank[k] = dict(
                metric=m,
                company="甲",
                scope="合并",
                role=role,
                yuan=str(v),
                report_year=2025,
                period="2025年末" if role == "current" else "2024年末",
                verification_status="exact",
            )
        data[m] = dict(kind="报表", metric=m, delta=str(now - old), inputs=keys)
    h = dict(statement=statement, expect=[dict(metric="短期借款", direction="上升")])
    return h, data, bank


@pytest.mark.parametrize(
    "text,expected",
    [
        ("短期借款将继续高于存货", "低于"),
        ("短期借款增速将继续高于存货增速", "高于"),
        ("短期借款高于未知指标", None),
    ],
)
def test_predicate(text, expected):
    h, data, bank = fixture(text)
    rows = checks(h, data, bank.get, "甲", 2025)
    assert len(rows) == 1 and rows[0]["observed"] == expected


@pytest.mark.parametrize("prior", [0, -1])
def test_base(prior):
    h, data, bank = fixture("短期借款增速高于存货", prior)
    assert checks(h, data, bank.get, "甲", 2025)[0]["observed"] is None


def test_wrong_scope():
    h, data, bank = fixture("短期借款高于存货")
    bank["存货current"]["scope"] = "母公司"
    assert checks(h, data, bank.get, "甲", 2025)[0]["observed"] is None


def test_condition():
    h, data, bank = fixture("若短期借款和存货均上升，偿债压力可能加大")
    rows = checks(h, data, bank.get, "甲", 2025)
    assert len(rows) == 2
    assert assess(h, rows, [], ["x"])[0] == "出现反证"


def test_quotes():
    h, data, bank = fixture("短期借款上升")
    h.update(
        id="H1",
        period=2024,
        search="资金需求",
        against="融资",
        question="原因",
        evidence=[],
        support_if="",
        refute_if="",
    )
    text = "资金需求增加导致短期融资增加"
    bank["a"] = dict(
        company="甲",
        study_year=2025,
        report_year=2025,
        evidence_id="a",
        evidence_type="passage",
        scope="合并",
        content=text,
        page_num=2,
    )
    s = dict(
        companies=["甲"],
        years=[2025],
        index={"a": bank["a"]},
        run_id="x",
        memory=dict(hypotheses=[h]),
    )
    for quote, n in [("并不存在的引文内容", 0), (text, 1)]:

        def ask(*args):
            return dict(reviews=[dict(id="H1", support=["P1"], quotes={"P1": quote})])

        r = review(s, data, bank.get, ask)[0]
        assert len(r["support"]) == n
