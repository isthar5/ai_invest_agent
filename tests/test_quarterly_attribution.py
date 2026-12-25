import pytest

pytest.importorskip("pymupdf")
from scripts import quarterly_attribution as qa  # noqa: E402


def test_quarter_reason_excludes_cumulative_and_requires_pdf(tmp_path, monkeypatch):
    report = tmp_path / "报告.pdf"
    file = tmp_path / "MinerU_markdown_报告_1.md"
    file.write_text(
        "<table><tr><td>指标</td><td>变动比例</td><td>主要原因</td></tr>"
        '<tr><td>甲_本报告期</td><td>-12</td><td rowspan="2">原料涨价</td></tr>'
        "<tr><td>乙_本报告期</td><td>-10</td></tr>"
        "<tr><td>丙_年初至报告期末</td><td>-10</td><td>原料涨价</td></tr></table>",
        "utf8",
    )
    monkeypatch.setattr(
        qa, "pages", lambda _: ["乙_本报告期-10 原料涨价 丙_年初至报告期末-10"]
    )
    assert qa.direct_reason(report, tmp_path, "乙", -10) == [("原料涨价", 1)]
    assert not qa.direct_reason(report, tmp_path, "丙", -10)
    assert not qa.direct_reason(report, tmp_path, "乙", -9)
    assert not qa.direct_reason(report, tmp_path, "甲", -12)


def test_bridge_checks_period_and_scope(monkeypatch):
    monkeypatch.setattr(
        qa,
        "statement",
        lambda f, y, q: (
            {"营业收入": (100 * q, 80 * q), "营业成本": (75 * q, 60 * q)},
            str(f),
        ),
    )
    files = {1: "q", 2: "h"}
    row = dict(verified=True, annual_value=100, basis_boundary=True)
    index = {
        (2024, 2, "营业收入"): row,
        (2023, 2, "营业收入"): dict(row, annual_value=80),
    }
    assert qa.bridge(files, 2024, 2, index)[0] == [(100, 75, 25)]
    row["basis_boundary"] = False
    assert qa.bridge(files, 2024, 2, index)[0][1] == (80, 60, 20)
    row["annual_value"] = 105
    assert qa.bridge(files, 2024, 2, index) is None


def test_require_same_break_direction(monkeypatch):
    runs = [
        dict(company="甲", metric="利润", method=method, candidates=[("2022Q2", d)])
        for method, d in [("pelt", "up"), ("binseg", "down")]
    ]
    monkeypatch.setattr(qa, "scan", lambda _: runs)
    assert not qa.changes([])
    runs[1]["candidates"] = runs[0]["candidates"]
    assert len(qa.changes([])) == 1
