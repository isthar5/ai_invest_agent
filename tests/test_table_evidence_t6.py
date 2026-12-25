import json
from app.retrieval.table_evidence import continuation, restore, continuity
from app.agent.project_states import cells_for
from app.agent.project_events import boundary


def test_scoped_page_headers():
    p = dict(
        company="甲",
        report_year=2025,
        source="年度",
        table_id="n",
        part=0,
        scope="合并",
        disclosure_version="原始",
        unit="元",
        evidence_id="h",
        header_rows=[["类别", "本期", "本期"], ["类别", "收入", "成本"]],
    )
    c = dict(p, content="产品|100|20", part=1, evidence_id="r")
    assert continuation(p, c)["content"] == "类别|本期/收入|本期/成本\n产品|100|20"
    for changes in [
        dict(scope="母公司"),
        dict(unit="万元"),
        dict(part=2),
        dict(content="产品|100"),
        dict(disclosure_version="调整"),
        dict(table_id="m"),
        dict(conflict=True),
    ]:
        assert continuation(p, dict(c, **changes)) is None


def test_parent_recovery(tmp_path, monkeypatch):
    head = ("项目名称|预算数|期初余额|本期增加金额|"
            "本期转入固定资产金额|本期其他减少金额|期末余额")

    def table(line):
        return (
            "<table>"
            + "".join(
                "<tr><td>" + x.replace("|", "</td><td>") + "</td></tr>"
                for x in [head, line]
            )
            + "</table>"
        )

    line = "厂房|80|10|6|2|1|13"
    doc = tmp_path / "source.md"
    doc.write_text("## 七、合并财务报表项目注释\n单位：万元\n" + table(line), "utf8")
    file = tmp_path / "manifest.json"
    file.write_text(
        json.dumps({"a": dict(company="甲", year=2024, path=doc.name, version="原始")}),
        "utf8",
    )
    monkeypatch.setenv("FINANCIAL_TABLE_MANIFEST", str(file))
    row = dict(
        name="厂房",
        scope="未标明",
        version="未知",
        company="甲",
        year=2024,
        evidence_id="a",
        run="r",
    )
    c = dict(content="厂房 | 80 | 10 | 6", source="a")
    parent = restore(c, row)
    cells = {x["field"]: x for x in cells_for(row, parent)}
    assert cells["在建余额"]["normalized"] == "130000" and cells["在建余额"]["verified"]
    assert not cells["预算"]["verified"]
    assert restore(c, dict(row, scope="母公司")) == c
    assert restore(dict(c, content="厂房|80|11|6"), row).get("parent_ref") is None
    doc.write_text(doc.read_text("utf8") + "\n单位：万元\n" + table(line), "utf8")
    assert restore(c, row) == c


def test_rounding_and_conflict():
    def state(year, key, value):
        return dict(
            year=year,
            version="原始",
            parents=[dict(precision={key: [value, "0.5"]})],
            在建余额=(str(year), "元"),
        )

    a = state(2022, "期末余额", "10")
    b = state(2023, "期初余额", "10.2")
    assert continuity(a, b) == "舍入范围内"
    bad = state(2023, "期初余额", "15")
    assert boundary(a, bad, None) == (["余额不衔接"], {})
