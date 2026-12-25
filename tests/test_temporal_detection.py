from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.agent.financial_series import FinancialObservation, FinancialSeries
from app.agent.temporal_detection import (
    Detector,
    DetectionConfig,
    run_detection,
    list_detectors,
)


def data(values):
    return [
        FinancialObservation(
            "企业",
            "对象",
            "营业收入",
            1800 + i,
            date(2000, 1, 1) + timedelta(days=i),
            Decimal(x) if x is not None else None,
            "元",
            "合并",
            "原始披露",
            (str(i),),
            True,
        )
        for i, x in enumerate(values)
    ]


END = date(2026, 1, 1)


def run(values, algo="baseline", **settings):
    return run_detection(data(values), END, DetectionConfig(algorithm=algo, **settings))


@pytest.mark.parametrize("algo", ["pelt", "binseg"])
@pytest.mark.parametrize("cost", ["l2", "rbf"])
def test_multiple_segments(algo, cost):
    pytest.importorskip("ruptures")
    result = run([1] * 30 + [15] * 30 + [1] * 30, algo, n_bkps=2, cost_model=cost)
    assert [(p.after.year, p.direction) for p in result.changes] == [
        (1830, "up"),
        (1860, "down"),
    ]
    assert len(result.changes[0].evidence_ids) == 60
    assert run([5] * 30, algo).changes == []
    assert run([5] * 4, algo).status == "insufficient"
    assert run([1] * 8, algo, jump=20).status == "insufficient"


def test_baseline_missing_trend_and_reversal():
    assert run([4, 3, 2, 1]).statistics["trend"] == "down"
    assert [p.direction for p in run([5, 3, 7]).changes if p.kind == "period"] == [
        "down",
        "up",
    ]
    assert run([0, 5]).changes[-1].statistic["growth_ratio"] is None
    assert run([1, None, 4]).status == "incomparable"
    a, b, c = data([1, 2, 3])
    for r in [
        [a, c],
        [a, replace(b, perimeter="新增")],
        [a, replace(b, frequency="half")],
        [a, replace(b, trusted=False)],
        [a, replace(b, scope="母公司")],
        [a, replace(a, raw=5)],
    ]:
        assert run_detection(r, END, DetectionConfig()).status == "incomparable"
    assert (
        run_detection([b, a, b], a.disclosed, DetectionConfig()).status
        == "insufficient"
    )


def test_quarter_ytd_and_units():
    a, b, c = data([1, 15000, 200000000])
    points = [
        replace(
            x,
            year=2024,
            frequency="quarter",
            slot=i,
            cumulative=True,
            unit=unit,
            disclosed=date(2024, i * 3, 28),
        )
        for i, (x, unit) in enumerate(zip([a, b, c], ["亿元", "万元", "元"]), 1)
    ]
    rows, limits = FinancialSeries(points[::-1], END).prepare()
    assert not limits and [x.normalized for x in rows] == [
        100000000,
        50000000,
        50000000,
    ]
    assert rows[1].evidence_ids == ("0", "1")
    assert rows[1].cumulative_inputs[0] == (Decimal("1"), "亿元", ("0",))
    assert FinancialSeries(points[1:], END).prepare()[1]
    assert FinancialSeries(
        [points[0], replace(points[1], version="另一版本")], END
    ).prepare()[1]
    halves = [
        replace(a, frequency="half"),
        replace(b, frequency="half", year=a.year, slot=2),
    ]
    assert len(run_detection(halves, END, DetectionConfig()).changes) == 1


@pytest.mark.parametrize("algo", ["page_hinkley", "adwin"])
def test_online_alarm_clock_and_idempotence(algo):
    pytest.importorskip("river")
    rows = data([0] * 100 + [1] * 100)
    det = Detector(DetectionConfig(algorithm=algo, threshold=5, clock=1))
    result = det.replay(FinancialSeries(rows[::-1], END))
    assert result.changes and all(
        p.detected_at == p.after.disclosed >= rows[100].disclosed
        for p in result.changes
    )
    assert result.statistics["n"] == 200 and result.statistics["mean"] == pytest.approx(
        0.5
    )
    assert det.update(rows[-1], END).statistics["n"] == 200
    with pytest.raises(ValueError):
        det.update(replace(rows[-1], company="乙"), END)
    det.reset()
    assert det.update(rows[1], rows[0].disclosed).status == "not_visible"
    assert det.update(rows[0], rows[0].disclosed).statistics["n"] == 1


def test_restatement_rebuild_and_scope():
    pytest.importorskip("river")
    a, b = data([1, 3])
    new = replace(
        a,
        raw=5,
        version="调整后",
        restatement=True,
        disclosed=date(2010, 1, 1),
        evidence_ids=("revision",),
    )
    det = Detector(DetectionConfig(algorithm="stats"))
    old = det.replay(FinancialSeries([new, b, a], b.disclosed))
    assert old.statistics["mean"] == 2
    fresh = det.update(new, new.disclosed)
    assert fresh.statistics["rebuilt"] and fresh.statistics["mean"] == 4
    assert fresh.statistics["variance"] == 2
    assert old.observations[0].raw == 1
    assert (
        det.replay(FinancialSeries([a, b, new], END, "原始披露")).statistics["mean"]
        == 2
    )
    assert list_detectors()["stats"]["available"]


def test_workflow_config():
    from app.api.workflow import TemporalRequest

    req = TemporalRequest(
        runs=["r"],
        company="甲",
        kind="metric",
        start=2020,
        end=2024,
        as_of=END,
        operation="detect_changes",
        metric="营业收入",
        entity_id="id",
        detection={"algorithm": "pelt", "cost_model": "rbf"},
    )
    assert req.detection.algorithm == "pelt"
