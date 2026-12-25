from datetime import date
from types import SimpleNamespace
import sqlite3

from app.agent.project_events import query_events, timeline, report_event


def fixture():
    rows = []
    bank = {}
    for y, p, s, b in [
        (2020, "10%", "已开工", "10"),
        (2022, "40%", "在建", "20"),
        (2023, "90%", "已暂停", "20"),
    ]:
        key = str(y)
        rows.append(
            dict(
                run=key,
                evidence_id=key,
                object_id="x",
                company="甲",
                year=y,
                disclosed=f"{y + 1}-03-01",
                name="工程甲",
                scope="合并",
                perimeter="",
                version="原始",
            )
        )
        bank[key, key] = dict(
            content=f"项目名称|工程进度|建设状态|预算数|本期转入固定资产金额|备注\n工程甲|{p}|{s}|{b}|0|",
            unit="万元",
            scope="合并",
            verification_status="exact",
        )
    return rows, bank


def test_incremental_as_of(tmp_path):
    rows, bank = fixture()
    path = tmp_path / "db"
    req = SimpleNamespace(
        as_of=date(2023, 3, 1),
        start=2020,
        end=2024,
        entity_id="x",
        event_type="",
        operation="get_events_as_of",
    )
    old = query_events(path, "session", rows, bank, req)
    assert len(old) == 2 and old[-1]["change_to_next"] is None
    assert old[1]["numeric_changes"] == {
        "进度": ["30", "百分点"],
        "预算": ["100000", "元"],
    }
    assert old[1]["period_start"] == 2020 and old[1]["period_end"] == 2022
    req.as_of = date(2024, 3, 1)
    latest = query_events(path, "session", rows, bank, req)
    assert "暂停" in latest[-1]["event_type"]
    assert latest[-2]["change_to_next"] == latest[-1]["change_from_previous"]
    req.as_of = date(2023, 3, 1)
    assert query_events(path, "session", rows, bank, req) == old
    with sqlite3.connect(path) as db:
        assert db.execute("select count(*) from financial_events").fetchone()[0] == 2


def test_no_implied_commissioning_or_amounts():
    rows, bank = fixture()
    for card in bank.values():
        card.pop("verification_status")
        card["content"] = card["content"].replace("%", "").replace("|0|", "|100|")
    events = timeline(rows, bank)
    assert all(
        "转固" in e["event_type"]
        and "投产" not in e["event_type"]
        and not e["numeric_changes"]
        for e in events
    )
    assert "原列进度" not in str(report_event(events[1]))


def test_version_conflict():
    rows, bank = fixture()
    rows[1]["version"] = "调整"
    assert not any(e["numeric_changes"] for e in timeline(rows, bank))


def test_clipped_interest_columns_only_allow_anchored_progress():
    from app.agent.project_events import extract

    card = {
        "content": "项目名称|工程累计投入占预算比例|工程进度|利息|备注\n甲|70|90%|0"
    }
    assert list(extract({"name": "甲"}, card)) == [("进度", "90")]


def test_state_unit_conversion_gap_and_incremental(tmp_path):
    from app.agent.project_states import indexed, retrieve

    rows, bank = fixture()
    for card, unit, num in zip(
        bank.values(), ["亿元", "万元", "元"], ["1", "11000", "110000000"]
    ):
        card["unit"] = unit
        card["content"] = (
            "项目名称|预算数|累计投资|工程累计投入占预算比例(%)|工程进度|本期转入固定资产金额\n"
            f"工程甲|{num}|{num}|75|80%|0"
        )
    path = tmp_path / "state.db"
    indexed(path, "s", rows[:1], bank)
    incremental = indexed(path, "s", rows, bank)
    assert (
        incremental
        == indexed(path, "fresh", rows, bank)
        == indexed(path, "s", rows, bank)
    )
    (event,) = timeline(rows, bank)
    assert event["numeric_changes"] == {
        "预算": ["10000000", "元"],
        "累计投资": ["10000000", "元"],
    }
    assert event["current_state"]["进度"] == "80"
    assert event["current_state"]["投入比例"] == ("75", "%")
    req = SimpleNamespace(
        company="甲",
        as_of=date(2023, 4, 1),
        start=2022,
        end=2023,
        entity_id="",
        query="工程甲",
        top_k=5,
        match_mode="exact",
    )
    (hit,) = retrieve(incremental, req)
    assert [r["year"] for r in hit["history"]] == [2020, 2022]
    req.query = "工程"
    assert not retrieve(incremental, req)
    req.match_mode = "hybrid"
    assert retrieve(incremental, req, lambda _: None)[0]["match"] == "candidate"


def test_unverified_input_retains_raw_not_event(tmp_path):
    from app.agent.project_states import indexed

    rows, bank = fixture()
    for card in bank.values():
        card.pop("verification_status")
        card["content"] = "项目名称|本年投入金额(万元)|预算数\n工程甲|12.34|100"
        card.pop("unit")
    item = indexed(tmp_path / "state.db", "s", rows, bank)[0]
    cell, unknown = item["cells"]
    assert cell["normalized"] == "123400.00" and not cell["verified"]
    assert unknown["normalized"] is None and not timeline(rows, bank)
