from datetime import date
from dataclasses import replace

import numpy as np
import pytest

from app.agent.temporal import (
    EntityObservation,
    FinancialEntity,
    FinancialPeriod,
    TemporalMemory,
    observation,
)
from app.agent.research_context import ContextEngine


def obs(y, name="产品", event="", **kw):
    e = FinancialEntity("甲", "product", name, "合并", **kw)
    return EntityObservation(
        e,
        FinancialPeriod(y, date(y + 1, 3, 1)),
        str(y) + name,
        "原始披露",
        "年报",
        1,
        event,
    )


def memory(*items):
    return TemporalMemory(
        items, date(2026, 1, 1), vectors=lambda names: np.ones((len(names), 1))
    )


def test_recovery_and_end():
    m = memory(
        obs(2020), obs(2021, "其他"), obs(2022), obs(2023, event="end"), obs(2024)
    )
    t = next(iter(m.tracks.values()))
    assert [r["state"] for r in m.get_entity_history(t.id)] == [
        "new",
        "recovered",
        "ended",
    ]
    assert len(m.tracks) == 3
    assert not m.search_temporal_evidence("乙", 2019, 2024)
    assert len(m.search_temporal_evidence("甲", 2021, 2021)) == 1


def test_lost():
    m = memory(obs(2020), obs(2021, "其他"))
    assert next(iter(m.tracks.values())).state == "lost"


@pytest.mark.parametrize(
    "change",
    [
        dict(company="乙"),
        dict(scope="母公司"),
        dict(perimeter="新范围"),
        dict(kind="segment"),
        dict(stable_id="other"),
        dict(definition="另一口径"),
    ],
)
def test_incompatible(change):
    first = obs(2020, stable_id="x", definition="a")
    second = replace(obs(2021), entity=replace(first.entity, **change))
    m = memory(first, second)
    assert len(m.tracks) == 2 and not m.candidates


def test_rename():
    m = memory(obs(2020, stable_id="x"), obs(2021, "新名", stable_id="x"))
    assert len(m.tracks) == 1
    m = memory(obs(2020), obs(2021, "新名"))
    assert len(m.tracks) == 2 and len(m.candidates) == 1
    assert m.compare_entity_states(m.candidates[0].track, 2020, 2021, None) is None


def test_split_and_dates():
    m = memory(
        obs(2020),
        obs(2021, event="split"),
        obs(2025),
        replace(obs(2022), period=FinancialPeriod(2022, None)),
    )
    assert len(m.pending) == 1 and len(m.get_entity_history(next(iter(m.tracks)))) == 1


def test_metric():
    cards = {}
    for y, v in [(2020, "1"), (2021, "5")]:
        cards[str(y)] = dict(
            company="甲",
            source="报表",
            evidence_id=str(y),
            scope="合并",
            period=str(y) + "年",
            metric="收入",
            unit="元",
            value=v,
            verification_status="exact",
            disclosure_version="原始披露",
            disclosed_at=f"{y + 1}-03-01",
        )
    cards["adjusted"] = dict(
        cards["2020"],
        value="3",
        evidence_id="adjusted",
        disclosed_at="2022-04-01",
        disclosure_version="调整后",
    )
    items = [observation(c, "run", {}) for c in cards.values()]
    read = lambda run, key: cards[key]
    m = TemporalMemory(items, date(2022, 3, 1))
    uid = next(iter(m.tracks))
    assert len(m.trace_disclosure_versions(uid, 2020)) == 1
    delta = m.compare_entity_states(uid, 2020, 2021, read)
    assert delta["delta"] == "4"
    context = ContextEngine(None, len).temporal(
        m.get_entity_history(uid), {uid: delta}, 120
    )
    assert not context["parts"]["changes"]
    m = memory(*items)
    assert len(m.trace_disclosure_versions(uid, 2020)) == 2
    assert m.compare_entity_states(uid, 2020, 2021, read) is None


def test_two_pass_global_assignment():
    from app.agent.track_assignment import linear_assignment

    pairs, _, _ = linear_assignment(np.array([[0.1, 0.2], [0.11, 0.95]]), 0.8)
    assert set(map(tuple, pairs)) == {(0, 1), (1, 0)}


def test_typographic_recovery_retains_raw_sources():
    m = memory(
        obs(2020, "甲 PC 项目[注2]"), obs(2020, "甲PC项目"), obs(2022, "甲PC项目")
    )
    rows = m.search_temporal_evidence("甲", 2020, 2022)
    assert len(m.tracks) == 1
    assert {r["name"] for r in rows} == {"甲 PC 项目[注2]", "甲PC项目"}
    assert rows[-1]["missing_observation_years"] == [2021]
    assert rows[-1]["state"] == "recovered"


@pytest.mark.parametrize(
    "other", ["甲PMMA一期", "甲PC二期", "甲PC一期及配套", "甲pc一期"]
)
def test_distinct_asset_names(other):
    assert len(memory(obs(2020, "甲 PC 一期"), obs(2021, other)).tracks) == 2


def test_discovery_from_mineru(tmp_path):
    from scripts.ingestion.temporal_tables import temporal_tables
    from app.agent.entity_discovery import discover

    f = tmp_path / "fixture.md"
    f.write_text(
        "# 分产品\n<table><tr><td>树脂</td><td>12</td></tr><tr><td>分产品合计</td><td>12</td></tr></table>",
        "utf8",
    )
    (card,) = temporal_tables(f, "甲", 2020)
    assert list(discover(card)) == [("product", "树脂", "table")]
    assert card["disclosed_at"] is None
