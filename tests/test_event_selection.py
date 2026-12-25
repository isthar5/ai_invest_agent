from copy import deepcopy
import pytest
from app.agent.event_selection import features, ratios, select, similarity
from app.agent.research_context import encode


def event():
    return dict(
        event_id="e1",
        entity_id="p",
        company="甲",
        name="一期",
        event_type="在建余额变化",
        previous_state=dict(version="年报", 在建余额=["100", "元"]),
        current_state=dict(version="年报", 在建余额=["125", "元"]),
        numeric_changes={"在建余额": ["25", "元"]},
        period_start=2020,
        period_end=2021,
        evidence_ids=["a", "b"],
        confidence="表格观测",
    )


def test_financial_denominator_and_versions():
    e = event()
    assert ratios(e) == {"在建余额": 0.25}
    for key, value in [
        ("version", "未知"),
        ("在建余额", ["0", "元"]),
        ("在建余额", ["100", "万元"]),
    ]:
        item = deepcopy(e)
        item["previous_state"][key] = value
        assert not ratios(item)
    assert not ratios(dict(e, balance_check="余额不衔接"))
    assert not ratios(dict(e, numeric_changes={}))


@pytest.mark.parametrize("mode", ["relevance", "importance", "mmr", "coverage"])
def test_whole_budget_and_version_identity(mode):
    e = event()
    alt = deepcopy(e)
    alt["current_state"]["version"] = "调整"
    assert not similarity(e, alt)
    pool = [e, e, alt]
    f = features(pool, "一期", lambda _: None)
    part, ranking = select(pool, f, mode, len, 4000, 5)
    assert len(part["events"]) == len(ranking) == 2
    assert ranking[0]["version"] != ranking[1]["version"]
    smaller, _ = select(pool, f, mode, len, len(encode(part)) - 1, 5)
    assert len(smaller["events"]) == 1
    assert smaller["events"][0]["previous_state"] == e["previous_state"]


def test_explicit_old_period_and_qualitative_only():
    e = event()
    later = dict(e, period_start=2023, period_end=2024, numeric_changes={})
    f = features([e, later], "2021年一期", lambda _: None)
    assert f[0]["values"][3] > f[1]["values"][3]
    assert f[1]["ratios"] == {}
    assert f[1]["backend"] == "lexical"
