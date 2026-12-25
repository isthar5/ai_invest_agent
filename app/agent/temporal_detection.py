"""Thin optional adapters. No vendored code.
ruptures 1.1.10 BSD-2: base.py, detection/{pelt,binseg,kernelcpd}.py,
costs/{costl2,costrbf}.py. River 0.27.0 BSD-3: base/drift_detector.py,
drift/{page_hinkley,adwin,kswin}.py, stats/{mean,var}.py.
"""

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from itertools import groupby
from typing import Protocol, Literal
from importlib.util import find_spec

from .financial_series import FinancialObservation, FinancialSeries, PER_YEAR


@dataclass(frozen=True)
class DetectionConfig:
    algorithm: Literal[
        "baseline", "pelt", "binseg", "page_hinkley", "adwin", "stats"
    ] = "baseline"
    cost_model: Literal["l2", "rbf"] = "l2"
    penalty: float = 5.0
    min_size: int = 3
    jump: int = 1
    n_bkps: int = 1
    min_instances: int = 30
    threshold: float = 50.0
    ph_delta: float = 0.005
    adwin_delta: float = 0.002
    clock: int = 32

    def __post_init__(self):
        if (
            self.algorithm not in REGISTRY
            or self.cost_model not in ("l2", "rbf")
            or min(self.jump, self.n_bkps, self.clock) < 1
            or min(self.min_size, self.min_instances) < 2
            or not (
                0 < self.penalty < float("inf")
                and 0 < self.threshold < float("inf")
                and 0 <= self.ph_delta < float("inf")
                and 0 < self.adwin_delta < 1
            )
        ):
            raise ValueError("invalid detector settings")


@dataclass
class ChangePoint:
    before: FinancialObservation
    after: FinancialObservation
    detected_at: date
    direction: str
    magnitude: Decimal
    unit: str
    statistic: dict
    evidence_ids: tuple[str, ...]
    kind: str


@dataclass
class DetectionResult:
    algorithm: str
    status: str
    observations: list
    limitations: list = field(default_factory=list)
    changes: list = field(default_factory=list)
    statistics: dict = field(default_factory=dict)


class TemporalDetector(Protocol):
    def detect(self, series: FinancialSeries) -> DetectionResult: ...
    def update(self, obs: FinancialObservation, as_of: date) -> DetectionResult: ...
    def replay(self, series: FinancialSeries) -> DetectionResult: ...
    def reset(self) -> None: ...


REGISTRY = {
    "baseline": None,
    "pelt": "ruptures",
    "binseg": "ruptures",
    "page_hinkley": "river",
    "adwin": "river",
    "stats": "river",
}


def list_detectors():
    return {
        k: dict(
            mode="online" if dep == "river" else "offline",
            available=not dep or find_spec(dep) is not None,
        )
        for k, dep in REGISTRY.items()
    }


def change(a, b, day, kind, stat, delta=None, inputs=None):
    if delta is None:
        delta = b.normalized - a.normalized
    return ChangePoint(
        a,
        b,
        day,
        "up" if delta > 0 else "down" if delta < 0 else "flat",
        delta,
        "百分点" if a.unit == "%" else "元",
        stat,
        tuple(dict.fromkeys(key for o in (inputs or [a, b]) for key in o.evidence_ids)),
        kind,
    )


class Detector:
    def __init__(self, config):
        self.config = config
        self.reset()

    def reset(self):
        self.log = []
        self.prefix = []
        self.day = None
        self.model = None
        self.signals = []
        self.version = None

    def _prepare(self, series):
        rows, limits = series.prepare()
        algo = self.config.algorithm
        if limits:
            status = "incomparable"
        elif not list_detectors()[algo]["available"]:
            status = "unavailable"
        else:
            status = "ok"
        return DetectionResult(algo, status, rows, limits)

    def detect(self, series):
        result = self._prepare(series)
        c = self.config
        if REGISTRY[c.algorithm] == "river":
            raise ValueError("use replay")
        if result.status != "ok":
            return result
        rows = result.observations
        n = len(rows)
        required = (
            2
            if c.algorithm == "baseline"
            else c.min_size * (1 + (c.n_bkps if c.algorithm == "binseg" else 1))
        )
        if n < required:
            result.status = "insufficient"
            result.limitations.append(f"minimum:{required}")
            return result
        if c.algorithm == "baseline":
            lag = PER_YEAR[rows[0].frequency]
            for i in range(1, n):
                a, b = rows[i - 1 : i + 1]
                result.changes.append(change(a, b, series.as_of, "period", {}))
                if i >= lag:
                    prior = rows[i - lag]
                    rate = (
                        (b.normalized - prior.normalized) / prior.normalized
                        if prior.normalized > 0 and b.unit != "%"
                        else None
                    )
                    result.changes.append(
                        change(prior, b, series.as_of, "yoy", {"growth_ratio": rate})
                    )
            result.statistics["trend"] = change(
                rows[0], rows[-1], series.as_of, "net", {}
            ).direction
            return result
        import numpy as np
        import ruptures as rpt

        from ruptures.utils import sanity_check

        breaks = c.n_bkps if c.algorithm == "binseg" else 1
        if not sanity_check(n, breaks, c.jump, c.min_size):
            result.status = "insufficient"
            result.limitations.append("infeasible_grid")
            return result
        values = np.array([float(o.normalized) for o in rows])
        sd = values.std()
        result.statistics.update(scale=float(sd), cost=c.cost_model)
        if not sd or np.ptp(values) == 0:
            return result
        cls = rpt.Pelt if c.algorithm == "pelt" else rpt.Binseg
        model = cls(model=c.cost_model, min_size=c.min_size, jump=c.jump).fit(
            (values - values.mean()) / sd
        )
        try:
            cuts = (
                model.predict(pen=c.penalty)
                if c.algorithm == "pelt"
                else model.predict(n_bkps=c.n_bkps)
            )
        except rpt.exceptions.BadSegmentationParameters:
            result.status = "insufficient"
            result.limitations.append("infeasible_grid")
            return result
        if c.algorithm == "binseg" and len(cuts) != c.n_bkps + 1:
            result.status = "insufficient"
            result.limitations.append("infeasible_grid")
            return result
        result.statistics["segment_cost"] = float(model.cost.sum_of_costs(cuts))

        def avg(group):
            return sum(o.normalized for o in group) / len(group)

        for left, m, r in zip([0] + cuts, cuts, cuts[1:]):
            gain = (
                model.cost.error(left, r)
                - model.cost.error(left, m)
                - model.cost.error(m, r)
            )
            result.changes.append(
                change(
                    rows[m - 1],
                    rows[m],
                    series.as_of,
                    "segment_mean",
                    {"cost_reduction": float(gain)},
                    avg(rows[m:r]) - avg(rows[left:m]),
                    rows[left:r],
                )
            )
        return result

    def _start(self):
        from river import drift, stats

        c = self.config
        self.mean = stats.Mean()
        self.var = stats.Var()
        self.model = {
            "stats": lambda: None,
            "page_hinkley": lambda: drift.PageHinkley(
                min_instances=c.min_instances, threshold=c.threshold, delta=c.ph_delta
            ),
            "adwin": lambda: drift.ADWIN(
                delta=c.adwin_delta, clock=c.clock, grace_period=c.min_instances
            ),
        }[c.algorithm]()
        self.prefix = []
        self.signals = []

    def _step(self, rows, day):
        for o in rows[len(self.prefix) :]:
            x = float(o.normalized)
            self.mean.update(x)
            self.var.update(x)
            self.prefix.append(o)
            if self.model is not None:
                self.model.update(x)
            if (
                self.model is not None
                and self.model.drift_detected
                and len(self.prefix) > 1
            ):
                # Adjacent signal observations, not an estimate of onset.
                self.signals.append(
                    change(self.prefix[-2], o, day, "alarm_observation", self._stats())
                )

    def _stats(self):
        s = dict(n=len(self.prefix), mean=self.mean.get(), variance=self.var.get())
        if self.config.algorithm == "adwin":
            s.update(width=self.model.width, estimate=self.model.estimation)
        if self.config.algorithm == "page_hinkley":
            ph = self.model
            s.update(
                increase=ph._sum_increase - ph._min_increase,
                decrease=ph._max_decrease - ph._sum_decrease,
            )
        return s

    def update(self, obs, as_of):
        return self._accept([obs], as_of)

    def _accept(self, items, day):
        if REGISTRY[self.config.algorithm] != "river":
            raise ValueError("offline detector")
        if self.day and day < self.day:
            raise ValueError("nonmonotonic clock")
        if self.log and any(o.identity != self.log[0].identity for o in items):
            raise ValueError("different series")
        for o in items:
            if not o.disclosed or o.disclosed > day:
                return DetectionResult(
                    self.config.algorithm, "not_visible", [], ["disclosure"]
                )
        self.day = day
        self.log = list(dict.fromkeys(self.log + items))
        result = self._prepare(FinancialSeries(self.log, day, self.version))
        if result.status != "ok":
            if result.status == "incomparable" and self.prefix:
                self._start()
            return result
        rows = result.observations
        rebuild = self.prefix != rows[: len(self.prefix)]
        if rebuild or not self.prefix:
            self._start()
        self._step(rows, day)
        if rebuild:
            # Recalculated historical alarms were not live signals.
            self.signals = [
                s
                for s in self.signals
                if s.after == rows[-1] and s.after.disclosed == day
            ]
        result.changes = list(self.signals)
        result.statistics = dict(self._stats(), rebuilt=rebuild)
        required = 2 if self.config.algorithm == "stats" else self.config.min_instances
        if len(rows) < required:
            result.status = "insufficient"
            result.limitations.append(f"minimum:{required}")
        return result

    def replay(self, series):
        self.reset()
        self.version = series.version
        visible = sorted(
            (
                o
                for o in series.observations
                if o.disclosed and o.disclosed <= series.as_of
            ),
            key=lambda o: o.disclosed,
        )
        if any(not o.disclosed for o in series.observations):
            return self._prepare(series)
        if len({o.identity for o in visible}) > 1:
            return self._prepare(series)
        if not visible:
            return self._accept([], series.as_of)
        for day, batch in groupby(visible, key=lambda o: o.disclosed):
            result = self._accept(list(batch), day)
        return result


def run_detection(rows, as_of, config, version=None):
    detector = Detector(config)
    series = FinancialSeries(rows, as_of, version)
    if REGISTRY[config.algorithm] == "river":
        return detector.replay(series)
    return detector.detect(series)


def from_track(path, session, rows, bank, req):
    from .financial_series import project_observations, fact_observation
    from .project_states import indexed

    if req.kind not in ("metric", "project") or not req.entity_id or not req.metric:
        raise ValueError("select one metric or project track and metric")
    track = [
        r
        for r in rows
        if r["object_id"] == req.entity_id and req.start <= r["year"] <= req.end
    ]
    if req.kind == "project":
        observations = list(
            project_observations(indexed(path, session, track, bank), req.metric)
        )
    else:
        observations = []
        for r in track:
            card = bank[r["run"], r["evidence_id"]]
            if card["metric"] != req.metric:
                continue
            o = fact_observation(card, date.fromisoformat(r["disclosed"]))
            if o:
                observations.append(replace(o, object_id=req.entity_id))
    return run_detection(observations, req.as_of, req.detection, req.data_version)
