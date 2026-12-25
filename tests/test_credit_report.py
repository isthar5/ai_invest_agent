from decimal import Decimal

from app.agent.research_report import products


def test_product_offsets():
    page = "\n分产品\n甲类\n100.00\n90.00\n10.00\n抵销\n-10.00\n"
    rows, _ = products([page], Decimal(90))
    assert "抵销" in rows[-1]
    assert not products([page], Decimal(89))[0]


def test_bad_margin_column():
    page = "\n分产品\n甲类\n100.00\n90.00\n1,000.00\n"
    assert not products([page], Decimal(100))[0]
