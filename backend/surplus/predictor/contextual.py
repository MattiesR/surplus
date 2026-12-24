"""v2 contextual predictor (plan §6.2, ADR 0028): gradient-boosted quantile regression. Pure, no I/O.

It forecasts the user's usage of one bucket per 15-min slot over the next few hours, from a forecast origin
(the moment the forecast is made). Features, all known at the origin:

- the target slot's time of day and weekday (local time), how many slots ahead of the origin it is, and the
  origin's time of day;
- the user's usage in the last 1 h, 4 h and 24 h before the origin;
- this week's usage so far (since Monday 00:00 local) minus the average of past weeks at the same point;
- whether the target's local date is a day off the user entered (`context.py`, ADR 0049);
- only when the series has the user's hourly calendar (opt-in, ADR 0048): how much of the target slot is busy.
  The model learns what that means, up or down; the backtest decides whether this variant is used.

**On-demand calendar** (opt-in, ADR 0049). With busy times from this one, a second P90 booster also sees
whether the target slot is busy. The P90 is the higher of the two boosters, so this calendar only ever raises
it (owner decision T-033 Q3): neither a busy nor a free slot can fall below the forecast the same model makes
without it. The P50 ignores it.

The booster is a small numpy implementation (no new dependency): depth-limited regression trees on binned
features, fitted to the pinball-loss gradient, with each leaf set to the q-quantile of its residuals. It is
scored against v1 by `backtest.py`; `forecast_slots` gives the live near-term forecast that the plan uses
only after the user promoted v2 and while v2 wins the backtest (ADR 0029, ADR 0031).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo

import numpy as np
import numpy.typing as npt

from surplus.clock import ensure_utc
from surplus.predictor.baseline import (
    P50,
    P90,
    SLOT,
    SLOTS_PER_DAY,
    SlotBasis,
    SlotForecast,
    SlotObservation,
    slot_floor,
)
from surplus.predictor.busy import BusyTimes
from surplus.predictor.context import NO_CONTEXT, ForecastContext

FloatArray = npt.NDArray[np.float64]
IntArray = npt.NDArray[np.int64]

HORIZON_SLOTS = 20  # 5 hours: the window whose forecast sets agents' hard stops
FEATURES = (
    "time_of_day",
    "weekday",
    "lead",
    "origin_time_of_day",
    "last_1h",
    "last_4h",
    "last_24h",
    "week_vs_normal",
    "day_off",
    "calendar_busy",  # on demand; always the last column: only the on-demand calendar's booster sees it
)
# One more column, just before the last one, only for a series with the hourly calendar (ADR 0048).
HOURLY_CALENDAR_FEATURE = "hourly_calendar_busy"
SLOTS_PER_WEEK = 7 * SLOTS_PER_DAY
PAST_WEEKS = 4  # weeks averaged for "normal" week-so-far usage


@dataclass(frozen=True)
class BoostConfig:
    n_trees: int = 60
    depth: int = 3
    learning_rate: float = 0.1
    bins: int = 16
    min_leaf: int = 20
    origin_every: timedelta = timedelta(hours=2)  # training origins (subsampled to keep fitting fast)


DEFAULT_BOOST = BoostConfig()


# ------------------------------------------------------------------------------------------ usage series


@dataclass(frozen=True)
class UsageSeries:
    """Per-slot user usage on a regular slot grid, with a mask of the slots that were observed.

    Unobserved slots count as 0 in the lag features (the same as "no usage") but are never targets.
    """

    start: datetime  # first slot
    values: FloatArray
    observed: npt.NDArray[np.bool_]
    tz: tzinfo
    busy: BusyTimes | None = None  # the calendar that is read every hour, if any (ADR 0048)
    context: ForecastContext = NO_CONTEXT  # days off and on-demand calendar, for past and coming slots

    @classmethod
    def build(
        cls,
        observations: Iterable[SlotObservation],
        end: datetime,
        tz: tzinfo = UTC,
        context: ForecastContext = NO_CONTEXT,
    ) -> UsageSeries:
        """Completed slots before `end` only; several observations of one slot are summed."""
        stop = slot_floor(end)
        by_slot: dict[datetime, float] = {}
        for o in observations:
            s = slot_floor(o.slot_start)
            if s < stop:
                by_slot[s] = by_slot.get(s, 0.0) + o.manual_pct
        first = min(by_slot, default=stop)
        n = int((stop - first) / SLOT)
        values = np.zeros(n, dtype=np.float64)
        observed = np.zeros(n, dtype=np.bool_)
        for s, pct in by_slot.items():
            i = int((s - first) / SLOT)
            values[i] = pct
            observed[i] = True
        return cls(first, values, observed, tz, context=context)

    def __len__(self) -> int:
        return len(self.values)

    def index(self, ts: datetime) -> int:
        return int((slot_floor(ts) - self.start) / SLOT)

    def at(self, i: int) -> datetime:
        return self.start + i * SLOT

    def cumulative(self) -> FloatArray:
        """cum[i] = usage of slots [0, i)."""
        return np.concatenate(([0.0], np.cumsum(self.values)))


def _week_offset(ts: datetime, tz: tzinfo) -> int:
    """Slots since Monday 00:00 local."""
    local = ensure_utc(ts).astimezone(tz)
    return local.weekday() * SLOTS_PER_DAY + local.hour * 4 + local.minute // 15


def origin_features(series: UsageSeries, cum: FloatArray, origin: int) -> tuple[float, float, float, float]:
    """Lag features at origin index `origin` (usage of slots before it): last 1 h, 4 h, 24 h, and this
    week's usage so far minus the average of up to PAST_WEEKS past weeks at the same point."""

    def window(slots: int) -> float:
        return float(cum[origin] - cum[max(0, origin - slots)])

    offset = _week_offset(series.at(origin), series.tz)
    so_far = float(cum[origin] - cum[max(0, origin - offset)])
    past: list[float] = []
    for k in range(1, PAST_WEEKS + 1):
        o = origin - k * SLOTS_PER_WEEK
        if o - offset < 0:
            break
        past.append(float(cum[o] - cum[o - offset]))
    diff = so_far - (sum(past) / len(past)) if past else 0.0
    return window(4), window(16), window(SLOTS_PER_DAY), diff


def feature_row(
    series: UsageSeries, lags: tuple[float, float, float, float], target: datetime, lead: int
) -> list[float]:
    local = ensure_utc(target).astimezone(series.tz)
    tod = local.hour * 4 + local.minute // 15
    # The origin's time of day lets one split read the lags in context ("nothing by 12:00" means a day off).
    origin_tod = (tod - lead) % SLOTS_PER_DAY
    day_off = float(local.date() in series.context.days_off)
    hourly = [] if series.busy is None else [series.busy.share(target)]
    on_demand = float(slot_floor(target) in series.context.busy)
    row = [float(tod), float(local.weekday()), float(lead), float(origin_tod), *lags, day_off]
    return [*row, *hourly, on_demand]


def training_set(
    series: UsageSeries, until: int, config: BoostConfig = DEFAULT_BOOST, horizon: int = HORIZON_SLOTS
) -> tuple[FloatArray, FloatArray]:
    """(X, y) from origins on a regular grid whose targets are observed slots before index `until`."""
    cum = series.cumulative()
    step = max(1, int(config.origin_every / SLOT))
    rows: list[list[float]] = []
    ys: list[float] = []
    for origin in range(SLOTS_PER_DAY, until, step):  # start after a full day of lags
        lags = origin_features(series, cum, origin)
        for lead in range(horizon):
            t = origin + lead
            if t >= until:
                break
            if series.observed[t]:
                rows.append(feature_row(series, lags, series.at(t), lead))
                ys.append(float(series.values[t]))
    if not rows:
        return np.zeros((0, len(FEATURES) + (series.busy is not None))), np.zeros(0)
    return np.asarray(rows, dtype=np.float64), np.asarray(ys, dtype=np.float64)


# --------------------------------------------------------------------------------------------- booster


@dataclass(frozen=True)
class _Tree:
    feature: IntArray  # per internal node, -1 for a leaf
    threshold: FloatArray  # go left when x <= threshold
    value: FloatArray  # leaf values; nodes are a complete binary tree in array order

    def predict(self, x: FloatArray) -> FloatArray:
        node = np.zeros(len(x), dtype=np.int64)
        while True:
            feats = self.feature[node]
            inner = feats >= 0
            if not inner.any():
                return self.value[node]
            rows = np.nonzero(inner)[0]
            go_left = x[rows, feats[rows]] <= self.threshold[node[rows]]
            node[rows] = np.where(go_left, 2 * node[rows] + 1, 2 * node[rows] + 2)


def _bin_edges(x: FloatArray, bins: int) -> list[FloatArray]:
    qs = np.linspace(0, 1, bins + 1)[1:-1]
    return [np.unique(np.quantile(x[:, j], qs)) for j in range(x.shape[1])]


def _fit_tree(
    binned: IntArray,
    edges: Sequence[FloatArray],
    grad: FloatArray,
    resid: FloatArray,
    q: float,
    config: BoostConfig,
) -> _Tree:
    """One regression tree on the gradient (squared-error splits on binned features), with each leaf set to
    the q-quantile of its residuals. `binned[i, j]` = number of edges of feature j below x[i, j]."""
    n_nodes = 2 ** (config.depth + 1) - 1
    feature = np.full(n_nodes, -1, dtype=np.int64)
    threshold = np.zeros(n_nodes, dtype=np.float64)
    value = np.zeros(n_nodes, dtype=np.float64)
    members: dict[int, IntArray] = {0: np.arange(len(grad))}
    for node in range(n_nodes):
        idx = members.get(node)
        if idx is None or len(idx) == 0:
            continue
        depth = int(math.log2(node + 1))
        best: tuple[float, int, int] | None = None
        if depth < config.depth and len(idx) >= 2 * config.min_leaf:
            g = grad[idx]
            total, count = float(g.sum()), len(idx)
            base = total * total / count
            for j, cuts in enumerate(edges):
                if len(cuts) == 0:
                    continue
                b = binned[idx, j]
                gsum = np.cumsum(np.bincount(b, weights=g, minlength=len(cuts) + 1))[:-1]
                nsum = np.cumsum(np.bincount(b, minlength=len(cuts) + 1))[:-1]
                ok = (nsum >= config.min_leaf) & (count - nsum >= config.min_leaf)
                if not ok.any():
                    continue
                nl = np.where(ok, nsum, 1)
                nr = np.where(ok, count - nsum, 1)
                gain = np.where(ok, gsum**2 / nl + (total - gsum) ** 2 / nr - base, -np.inf)
                k = int(np.argmax(gain))
                if gain[k] > 1e-12 and (best is None or gain[k] > best[0]):
                    best = (float(gain[k]), j, k)
        if best is None:
            value[node] = float(np.quantile(resid[idx], q, method="inverted_cdf"))
            continue
        _, j, k = best
        feature[node], threshold[node] = j, float(edges[j][k])
        left = binned[idx, j] <= k
        members[2 * node + 1], members[2 * node + 2] = idx[left], idx[~left]
    return _Tree(feature, threshold, value)


@dataclass(frozen=True)
class QuantileBooster:
    q: float
    init: float
    learning_rate: float
    trees: tuple[_Tree, ...]

    def predict(self, x: FloatArray) -> FloatArray:
        out = np.full(len(x), self.init, dtype=np.float64)
        for t in self.trees:
            out += self.learning_rate * t.predict(x)
        return np.maximum(out, 0.0)


def fit_quantile_booster(
    x: FloatArray, y: FloatArray, q: float, config: BoostConfig = DEFAULT_BOOST
) -> QuantileBooster:
    if not 0 < q < 1:
        raise ValueError(f"q must be in (0, 1), got {q}")
    if len(y) == 0:
        return QuantileBooster(q, 0.0, config.learning_rate, ())
    init = float(np.quantile(y, q, method="inverted_cdf"))
    pred = np.full(len(y), init)
    edges = _bin_edges(x, config.bins)
    # bin k of feature j holds edges[j][k-1] < x <= edges[j][k]; "x <= edges[j][k]" is "bin <= k"
    binned = np.column_stack([np.searchsorted(e, x[:, j], side="left") for j, e in enumerate(edges)])
    trees: list[_Tree] = []
    for _ in range(config.n_trees):
        resid = y - pred
        # negative gradient of the pinball loss; 0 on a tie, so exact fits pull apart from the misses
        grad = np.where(resid > 0, q, np.where(resid < 0, q - 1.0, 0.0))
        tree = _fit_tree(binned.astype(np.int64), edges, grad, resid, q, config)
        trees.append(tree)
        pred = pred + config.learning_rate * tree.predict(x)
    return QuantileBooster(q, init, config.learning_rate, tuple(trees))


# ------------------------------------------------------------------------------------------------ model


@dataclass(frozen=True)
class ContextualModel:
    """Fitted v2 model for one bucket: P50 and P90 boosters over the same features, and with an on-demand
    calendar a P90 booster that also sees its busy times."""

    bucket: str
    fitted_at: datetime
    n_samples: int
    p50: QuantileBooster
    p90: QuantileBooster
    calendar: bool = False  # fitted with the hourly calendar, so it needs a series that has it
    p90_calendar: QuantileBooster | None = None  # also sees the on-demand calendar

    def predict(self, x: FloatArray) -> tuple[FloatArray, FloatArray]:
        base = x[:, :-1]
        lo, hi = self.p50.predict(base), self.p90.predict(base)
        lo = np.minimum(lo, hi)
        if self.p90_calendar is not None:
            hi = np.maximum(hi, self.p90_calendar.predict(x))  # it only raises the P90
        return lo, hi


def fit_contextual(
    bucket: str, series: UsageSeries, until: datetime, config: BoostConfig = DEFAULT_BOOST
) -> ContextualModel:
    """Fit on the targets before `until` (the fit time); the series may extend past it."""
    end = min(series.index(until), len(series))
    x, y = training_set(series, end, config)
    base = x[:, :-1]
    # Without a busy slot among the samples there is nothing to learn from the on-demand calendar.
    learn_calendar = len(y) > 0 and bool(x[:, -1].any())
    return ContextualModel(
        bucket,
        ensure_utc(until),
        len(y),
        fit_quantile_booster(base, y, P50, config),
        fit_quantile_booster(base, y, P90, config),
        calendar=series.busy is not None,
        p90_calendar=fit_quantile_booster(x, y, P90, config) if learn_calendar else None,
    )


def forecast_slots(
    model: ContextualModel, series: UsageSeries, origin: datetime, end: datetime
) -> list[SlotForecast]:
    """The model's forecast for every slot from the one containing `origin` up to `end`, as made at
    `origin`: the lag features see only the completed slots of `series` before that slot, exactly as in
    the backtest. Empty for an unfitted model (no training samples)."""
    if model.calendar != (series.busy is not None):
        raise ValueError("the model and the series must both have the calendar, or neither")
    if model.n_samples == 0:
        return []
    first = slot_floor(origin)
    oi = series.index(first)
    if oi > len(series):  # the series stops early: missing slots count as no usage, as in the backtest
        series = replace(
            series,
            values=np.concatenate((series.values, np.zeros(oi - len(series)))),
            observed=np.concatenate((series.observed, np.zeros(oi - len(series), dtype=np.bool_))),
        )
    cum = series.cumulative()
    lags = origin_features(series, cum, oi) if oi >= 0 else (0.0, 0.0, 0.0, 0.0)
    starts: list[datetime] = []
    t = first
    while t < ensure_utc(end):
        starts.append(t)
        t += SLOT
    if not starts:
        return []
    x = np.asarray([feature_row(series, lags, s, lead) for lead, s in enumerate(starts)], dtype=np.float64)
    lo, hi = model.predict(x)
    return [
        SlotForecast(s, model.bucket, min(float(p50), 100.0), min(float(p90), 100.0), SlotBasis.CONTEXTUAL)
        for s, p50, p90 in zip(starts, lo, hi, strict=True)
    ]
