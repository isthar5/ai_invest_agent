from scripts.credit_inquiry import render, investigate


def test_reject_unseen_evidence_and_amounts():
    bank = {"P2.0": "当期成本有所增加"}
    row = dict(
        topic="盈利驱动",
        view="成本承压",
        limit="回查销量",
        refs=["P2.0"],
        quote="成本有所增加",
    )
    assert render([row], bank)
    for bad in [dict(quote="成本下降"), dict(refs=["P3"]), dict(view="增长80%")]:
        assert not render([{**row, **bad}], bank)


def test_filing_loop(tmp_path):
    class Stub:
        path = tmp_path / "usage.jsonl"

        def ask(self, system, context, planning, count):
            if planning:
                return dict(support="成本", counter="销量", credit="短债")
            assert "P1.0" in context["evidence"]
            return dict(
                items=[
                    dict(
                        topic="盈利驱动",
                        view="成本承压",
                        limit="回查销量",
                        refs=["P1.0"],
                        quote="成本有所增加",
                    )
                ]
            )

    rows = investigate(Stub(), "企业", 2025, ["当期成本有所增加" * 10], ["| 表 |"])
    assert "成本有所增加" in rows[-1]
