"""Backtest of the forecast models (plan §6.2, ADR 0028): pinball loss over the last 4 weeks. Pure, no I/O.

Protocol, the same for both models:
- **Origins** every hour over the last `weeks` weeks; each forecasts the next 5 hours (20 slots), the window
  whose forecast sets agents' hard stops. Every observed target slot before `now` counts once per origin.
- **No look-ahead**: v1 (seasonal baseline) is refitted at the start of every day on the observations before
  it; v2 (contextual booster) at the start of every week, because fitting it costs more. v2's lag features
  are taken at the origin, which is known when the forecast is made. Exception: days off and calendars are
  used as they are known today, also for past origins (ADR 0049).
- **Score**: the mean pinball loss at q = 0.5 and q = 0.9 (in percentage points of the bucket), and their
  sum. Lower is better. v2 "beats" v1 only with a lower sum over at least MIN_POINTS points.

With the user's hourly calendar (opt-in, ADR 0048) v2 is scored twice: `v2` without it, as always, and
`v2_calendar` with it, on the same slots. The better of the two is the v2 that may be live
(`BacktestReport.v2_variant`). A calendar only shows what it says today, so for past slots `v2_calendar`
also knows appointments that were added late: a small look-ahead.

`stored_loss` scores the forecasts Surplus actually made and stored (the latest stored forecast per slot),
so the live models can be checked without refitting: `v1_stored`, and `v2_stored` for the time v2 was live.
They cover different slots, so their losses do not compare v1 with v2, and `v2_better` ignores them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo

import numpy as np

from surplus.clock import FakeClock, ensure_utc
from surplus.predictor.baseline import (
    P50,
    P90,
    SLOT,
    SeasonalBaseline,
    SlotObservation,
    fit_baseline,
    slot_floor,
)
from surplus.predictor.busy import BusyTimes
from surplus.predictor.context import NO_CONTEXT, ForecastContext
from surplus.predictor.contextual import (
    DEFAULT_BOOST,
    HORIZON_SLOTS,
    BoostConfig,
    ContextualModel,
    UsageSeries,
    feature_row,
    fit_contextual,
    origin_features,
)

BACKTEST_WEEKS = 4
ORIGIN_EVERY = timedelta(hours=1)
V1_REFIT = timedelta(days=1)
V2_REFIT = timedelta(weeks=1)
MIN_POINTS = 500  # below this the comparison says nothing

V1, V2 = "v1", "v2"
V2_CALENDAR = "v2_calendar"  # v2 with the calendar's busy times
V1_STORED, V2_STORED = "v1_stored", "v2_stored"


def pinball(actual: float, predicted: float, q: float) -> float:
    """Pinball (quantile) loss of one forecast: under-forecasts cost q per point, over-forecasts 1 - q."""
    diff = actual - predicted
    return q * diff if diff >= 0 else (q - 1.0) * diff


@dataclass(frozen=True)
class ModelScore:
    model: str
    p50_loss: float | None  # mean pinball loss at q=0.5, pp of the bucket; None without points
    p90_loss: float | None
    points: int  # (origin, target slot) pairs, or slots for the stored forecasts
    fits: int  # refits (0 for the stored forecasts)

    @property
    def score(self) -> float | None:
        if self.p50_loss is None or self.p90_loss is None:
            return None
        return self.p50_loss + self.p90_loss


@dataclass(frozen=True)
class BacktestReport:
    bucket: str
    computed_at: datetime
    start: datetime  # first origin
    weeks: int
    scores: tuple[ModelScore, ...]
    # The slots both models were scored on: start of the first, end of the last. None when nothing was
    # scored, or for reports stored before these were recorded (ADR 0031).
    scored_start: datetime | None = None
    scored_end: datetime | None = None

    def score(self, model: str) -> ModelScore | None:
        return next((s for s in self.scores if s.model == model), None)

    def v2_variant(self, calendar: bool = True) -> str:
        """Which v2 may be live: V2_CALENDAR if it was scored and beat plain v2 (and `calendar` is there to
        use), else V2."""
        plain, busy = self.score(V2), self.score(V2_CALENDAR)
        if not calendar or plain is None or busy is None or plain.score is None or busy.score is None:
            return V2
        return V2_CALENDAR if busy.score < plain.score else V2

    @property
    def v2_better(self) -> bool:
        """v2 has a lower summed loss than v1, over enough points (plan §6.2's promotion rule)."""
        a, b = self.score(V1), self.score(self.v2_variant())
        if a is None or b is None or a.score is None or b.score is None:
            return False
        return b.points >= MIN_POINTS and b.score < a.score


class _Losses:
    def __init__(self) -> None:
        self.p50: list[float] = []
        self.p90: list[float] = []

    def add(self, actual: float, p50: float, p90: float) -> None:
        self.p50.append(pinball(actual, p50, P50))
        self.p90.append(pinball(actual, p90, P90))

    def score(self, model: str, fits: int) -> ModelScore:
        if not self.p50:
            return ModelScore(model, None, None, 0, fits)
        return ModelScore(model, float(np.mean(self.p50)), float(np.mean(self.p90)), len(self.p50), fits)


def backtest(
    bucket: str,
    observations: Sequence[SlotObservation],
    now: datetime,
    tz: tzinfo = UTC,
    template: Sequence[float] | None = None,
    weeks: int = BACKTEST_WEEKS,
    boost: BoostConfig = DEFAULT_BOOST,
    busy: BusyTimes | None = None,
    context: ForecastContext = NO_CONTEXT,
) -> BacktestReport:
    """v1 against v2 on the observations, with origins over the `weeks` weeks before `now`. v2 also sees the
    user's days off and on-demand calendar (`context`), as the live model does. With `busy`, the calendar that
    is read every hour, v2 is also scored with that input."""
    now = ensure_utc(now)
    end = slot_floor(now)
    start = end - timedelta(weeks=weeks)
    series = UsageSeries.build(observations, end, tz, context)
    cum = series.cumulative()

    v1_models: dict[datetime, SeasonalBaseline] = {}
    v2_series = {V2: series} if busy is None else {V2: series, V2_CALENDAR: replace(series, busy=busy)}
    v2_models: dict[tuple[str, datetime], ContextualModel] = {}

    def v1_at(origin: datetime) -> SeasonalBaseline:
        fold = start + ((origin - start) // V1_REFIT) * V1_REFIT
        if fold not in v1_models:
            before = [o for o in observations if o.slot_start < fold]
            v1_models[fold] = fit_baseline(bucket, before, FakeClock(fold), tz, template)
        return v1_models[fold]

    def v2_at(variant: str, origin: datetime) -> ContextualModel:
        fold = start + ((origin - start) // V2_REFIT) * V2_REFIT
        if (variant, fold) not in v2_models:
            v2_models[variant, fold] = fit_contextual(bucket, v2_series[variant], fold, boost)
        return v2_models[variant, fold]

    l1, l2 = _Losses(), {variant: _Losses() for variant in v2_series}
    first: int | None = None
    last: int | None = None
    origin = start
    while origin < end:
        oi = series.index(origin)
        targets = [
            oi + lead
            for lead in range(HORIZON_SLOTS)
            if 0 <= oi + lead < len(series) and series.observed[oi + lead]
        ]
        if targets:
            first = targets[0] if first is None else min(first, targets[0])
            last = targets[-1] if last is None else max(last, targets[-1])
            m1 = v1_at(origin)
            lags = origin_features(series, cum, oi) if oi >= 0 else (0.0, 0.0, 0.0, 0.0)
            for t in targets:
                f = m1.slot(series.at(t))
                l1.add(float(series.values[t]), f.p50_pct, f.p90_pct)
            for variant, inputs in v2_series.items():
                x = np.asarray([feature_row(inputs, lags, series.at(t), t - oi) for t in targets])
                lo, hi = v2_at(variant, origin).predict(x)
                for k, t in enumerate(targets):
                    l2[variant].add(float(series.values[t]), float(lo[k]), float(hi[k]))
        origin += ORIGIN_EVERY

    return BacktestReport(
        bucket=bucket,
        computed_at=now,
        start=start,
        weeks=weeks,
        scores=(
            l1.score(V1, len(v1_models)),
            *(losses.score(v, sum(m == v for m, _ in v2_models)) for v, losses in l2.items()),
        ),
        scored_start=None if first is None else series.at(first),
        scored_end=None if last is None else series.at(last) + SLOT,
    )


def stored_loss(
    forecasts: Mapping[datetime, tuple[float, float]],
    observations: Iterable[SlotObservation],
    now: datetime,
    weeks: int = BACKTEST_WEEKS,
    model: str = V1_STORED,
) -> ModelScore:
    """Pinball loss of stored forecasts `{slot_start: (p50, p90)}` against the observed slots of the last
    `weeks` weeks before `now` (completed slots only). `model` names the score."""
    end = slot_floor(now)
    start = end - timedelta(weeks=weeks)
    actual: dict[datetime, float] = {}
    for o in observations:
        s = slot_floor(o.slot_start)
        if start <= s and s + SLOT <= end:
            actual[s] = actual.get(s, 0.0) + o.manual_pct
    losses = _Losses()
    for s, value in sorted(actual.items()):
        f = forecasts.get(s)
        if f is not None:
            losses.add(value, f[0], f[1])
    return losses.score(model, 0)


def with_stored(report: BacktestReport, stored: ModelScore) -> BacktestReport:
    return replace(report, scores=(*report.scores, stored))
