from decimal import Decimal

import pytest

pytest.importorskip("pymupdf")
from scripts.quarterly_snapshot import LABELS, compact, convert, rows  # noqa: E402


def test_decimal_boundaries_and_cross_page():
    line = compact("营业收入 12,345,678.90 123.45 23,456,789.10 净利润")
    assert dict(rows(line))[LABELS[0]] == [
        Decimal("12345678.90"),
        Decimal("23456789.10"),
    ]
    line = compact(
        "经营活动产生的现金 不适用 不适用 -4,820,782.33 59.65 "
        "2021年第三季度报告 2/16 流量净额"
    )
    assert dict(rows(line))[LABELS[-1]] == [Decimal("-4820782.33")]


def test_cumulative_conversion():
    assert convert([1, 4, 3, 8]) == [1, 3, -1, 5]


def test_scan_breaks_on_restatement_and_gap():
    pytest.importorskip("ruptures")
    from scripts.quarterly_snapshot import scan

    records = [
        dict(
            ticker="000001",
            company="甲",
            metric="收入",
            year=y,
            quarter=q,
            verified=(y, q) != (2022, 2),
            basis_boundary=y == 2023,
            annual_value=Decimal(q),
            report="r",
            pdf_page=1,
            annual_report="a",
            annual_page=2,
            prior_page="",
        )
        for y in [2022, 2023]
        for q in range(1, 5)
    ]
    assert [r["n"] for r in scan(records) if r["method"] == "pelt"] == [1, 2, 4]
