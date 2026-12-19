from scripts.grounded_replay import compute, bind


def test_locked_difference():
    x = dict(
        company="甲",
        metric="收入",
        scope="合并",
        unit="元",
        verification_status="exact",
        evidence_type="fact",
        period="2025年",
        report_year=2025,
        disclosure_version="原始披露",
        value="10.01",
    )
    y = x | dict(period="2024年", disclosure_version="调整后", value="11.02")

    def calc(**kwargs):
        return compute(dict(left="E1", right="E2"), dict(E1=x, E2=y | kwargs))

    assert calc()["delta"] == "-1.01"
    for change in [
        dict(scope="母公司"),
        dict(unit="万元"),
        dict(company="乙"),
        dict(disclosure_version="调整前"),
        dict(verification_status="unknown"),
        dict(report_year=2024),
    ]:
        assert calc(**change)["delta"] is None


def test_bound():
    c = dict(id="E1", quote="报告期销量下降", kind="披露", text="虚构原因")
    r = bind(
        dict(
            claims=[
                c,
                c | dict(id="E2"),
                c | dict(quote="不存在的引文"),
                c | dict(kind="推断", text="增长10%"),
            ]
        ),
        dict(E1=c["quote"]),
    )
    assert r["removed"] == 3 and r["refs"] == ["E1"]
    assert "虚构" not in r["analysis"]


def test_only_unique_verbatim_disclosure_can_move():
    q = "公司原材料采购成本上升，导致产品毛利同比下降。"
    raw = dict(claims=[dict(id="E2", quote=q, kind="披露")])
    assert bind(raw, dict(E1=q))["refs"] == ["E1"]
    assert not bind(raw, dict(E1=q, E3=q))["refs"]
