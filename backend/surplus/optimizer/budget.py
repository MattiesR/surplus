"""Budget computation (plan §7.1) — pure. Units: percent of a bucket's own limit (0-100).

Two buckets, two units: the 5-hour window (`pp5`) and the weekly limit (`ppw`). `weekly_per_five` converts:
spending 1 pp of the 5-hour window costs `weekly_per_five` pp of the weekly limit. It comes from the cost
models of both buckets when they are trustworthy, else from a conservative prior (ADR 0012).

    weekly_free    = 100 - weekly_used
    manual_future  = sum of P90 user usage (weekly) until the weekly reset
    reserve_weekly = base_reserve * (2 - confidence) * sweep(hours to the weekly reset)
    weekly_surplus = max(0, min(weekly_free - manual_future - reserve_weekly,
                                weekly_cap - weekly_used - manual_future))
    weekly_cap     = max_weekly_pct, or final_weekly_pct during the sweep (the user's weekly target, ADR 0021)

    window_capacity = max(0, min(100 - used - manual_p90 - reserve_window,
                                 five_hour_cap - used - manual_p90))
    reserve_window  = 100 if the user is active (current window only) else base_window_reserve
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta

BASE_WEEKLY_RESERVE = 10.0  # ppw
BASE_WINDOW_RESERVE = 25.0  # pp5
WEEKLY_PER_FIVE_PRIOR = 0.2  # a full 5-h window = 20% of the week: assumes a small plan (conservative)
SWEEP = timedelta(hours=48)  # the end-of-week sweep (plan §7.2.3)
SWEEP_FLOOR = 0.25  # the weekly reserve never shrinks below a quarter of itself
BACKLOAD = 1.0  # the window just before the weekly reset weighs (1 + BACKLOAD) x the current one
DEFAULT_WEEKLY_TARGET = 90.0  # the weekly hard stop unless the user raises it (ADR 0021)
MIN_WEEKLY_TARGET = 50.0
# With a target above 90: the smallest floor that kept the simulator at 0 user-blocked incidents over 216
# simulated weeks (0.10 still blocked a user in the last hour before the reset; ADR 0021).
TARGET_SWEEP_FLOOR = 0.15


@dataclass(frozen=True)
class BudgetConfig:
    base_weekly_reserve: float = BASE_WEEKLY_RESERVE
    base_window_reserve: float = BASE_WINDOW_RESERVE
    max_five_hour_pct: float = 85.0
    max_weekly_pct: float = DEFAULT_WEEKLY_TARGET
    # The weekly hard stop during the end-of-week sweep; None = max_weekly_pct. Above 90 only here, so a wrong
    # forecast early in the week cannot lock the user out for days (ADR 0021).
    final_weekly_pct: float | None = None
    sweep: timedelta = SWEEP
    sweep_floor: float = SWEEP_FLOOR
    backload: float = BACKLOAD

    def __post_init__(self) -> None:
        for name in ("base_weekly_reserve", "base_window_reserve", "max_five_hour_pct", "max_weekly_pct"):
            v = getattr(self, name)
            if not (0 <= v <= 100):
                raise ValueError(f"{name} must be within 0..100, got {v}")
        if self.final_weekly_pct is not None and not (self.max_weekly_pct <= self.final_weekly_pct <= 100):
            raise ValueError("final_weekly_pct must be within max_weekly_pct..100")
        if not (0 <= self.sweep_floor <= 1):
            raise ValueError("sweep_floor must be within 0..1")

    @classmethod
    def for_target(cls, target: float) -> BudgetConfig:
        """The user's weekly target (ADR 0021). Up to 90 it is the hard stop all week. Above 90 the hard stop
        stays at 90 until the sweep, then rises to the target, and the reserve shrinks to `TARGET_SWEEP_FLOOR`
        of itself (about 1.5-3 ppw) instead of a quarter, so the week ends close to the target."""
        if not (MIN_WEEKLY_TARGET <= target <= 100):
            raise ValueError(f"the weekly target must be within {MIN_WEEKLY_TARGET:.0f}..100, got {target}")
        if target <= DEFAULT_WEEKLY_TARGET:
            return cls(max_weekly_pct=target)
        return cls(final_weekly_pct=target, sweep_floor=TARGET_SWEEP_FLOOR)


@dataclass(frozen=True)
class WeeklyBudget:
    free: float
    manual_future: float
    reserve: float
    surplus: float
    reasons: tuple[str, ...] = field(default=())
    cap: float = DEFAULT_WEEKLY_TARGET  # the weekly hard stop that applied


def _finite(*values: float) -> None:
    for v in values:
        if not math.isfinite(v):
            raise ValueError(f"non-finite budget input: {v}")


def sweep_factor(to_reset: timedelta, cfg: BudgetConfig) -> float:
    """1 outside the sweep; then shrinks in hourly steps towards `sweep_floor` as the reset approaches."""
    if to_reset >= cfg.sweep:
        return 1.0
    hours_left = math.ceil(max(to_reset, timedelta(0)) / timedelta(hours=1))
    total = cfg.sweep / timedelta(hours=1)
    return max(cfg.sweep_floor, hours_left / total)


def weekly_cap(to_reset: timedelta, cfg: BudgetConfig) -> float:
    """The weekly hard stop at this moment: the target only applies during the end-of-week sweep."""
    if cfg.final_weekly_pct is not None and to_reset < cfg.sweep:
        return cfg.final_weekly_pct
    return cfg.max_weekly_pct


def weekly_reserve(confidence: float, to_reset: timedelta, cfg: BudgetConfig) -> float:
    c = min(1.0, max(0.0, confidence))
    return cfg.base_weekly_reserve * (2 - c) * sweep_factor(to_reset, cfg)


TREND_SMOOTHING = 2.0  # ppw added to both sides of the ratio, so the first hours of a week are not jumpy


def usage_trend(observed_so_far: float, predicted_so_far: float, smoothing: float = TREND_SMOOTHING) -> float:
    """How much busier the user is this week than even the P90 forecast said (>= 1; 1 = as forecast).

    Applied to the rest of the week's forecast, so a sudden change of habits (a deadline, a new job) stops
    agent work within hours instead of letting it eat the week the user now needs (ADR 0012).
    """
    _finite(observed_so_far, predicted_so_far)
    return max(1.0, (max(0.0, observed_so_far) + smoothing) / (max(0.0, predicted_so_far) + smoothing))


def weekly_budget(
    weekly_used: float,
    manual_future: float,
    confidence: float,
    to_reset: timedelta,
    cfg: BudgetConfig,
    trend: float = 1.0,
) -> WeeklyBudget:
    _finite(weekly_used, manual_future, confidence, trend)
    manual_future = max(0.0, manual_future) * max(1.0, trend)
    free = max(0.0, 100.0 - weekly_used)
    reserve = weekly_reserve(confidence, to_reset, cfg)
    by_reserve = free - max(0.0, manual_future) - reserve
    cap = weekly_cap(to_reset, cfg)
    by_cap = cap - weekly_used - max(0.0, manual_future)
    surplus = max(0.0, min(by_reserve, by_cap))
    reasons = [
        f"weekly: {free:.1f} free - {manual_future:.1f} predicted for you (P90) - {reserve:.1f} reserve"
        f" = {max(0.0, by_reserve):.1f}"
    ]
    if by_cap < by_reserve:
        reasons.append(f"weekly hard stop {cap:.0f}% leaves {max(0.0, by_cap):.1f}")
    if trend > 1:
        reasons.append(f"you are {trend:.1f}x busier than forecast this week: forecast scaled up")
    if sweep_factor(to_reset, cfg) < 1:
        reasons.append(f"end-of-week sweep: reserve x{sweep_factor(to_reset, cfg):.2f}")
    return WeeklyBudget(free, manual_future, reserve, surplus, tuple(reasons), cap)


def window_reserve(user_active: bool, cfg: BudgetConfig) -> float:
    return 100.0 if user_active else cfg.base_window_reserve


def window_capacity(used: float, manual_p90: float, user_active: bool, cfg: BudgetConfig) -> float:
    """Agent pp5 that fit in a window next to the user's P90 usage, its reserve and the hard stop."""
    _finite(used, manual_p90)
    manual = max(0.0, manual_p90)
    by_reserve = 100.0 - used - manual - window_reserve(user_active, cfg)
    by_cap = cfg.max_five_hour_pct - used - manual
    return max(0.0, min(by_reserve, by_cap))


@dataclass(frozen=True)
class Conversion:
    weekly_per_five: float
    source: str  # "cost model" | "prior"
    reason: str


def weekly_per_five_from_fits(
    five: Mapping[str, float] | None,
    weekly: Mapping[str, float] | None,
    trustworthy: bool,
    prior: float = WEEKLY_PER_FIVE_PRIOR,
) -> Conversion:
    """ppw per pp5 from both buckets' fitted percent-per-token coefficients, by model family (ADR 0012).

    Only fitted (not prior) coefficients of families present in both fits count, and the *largest* ratio is
    used: the more a 5-hour point costs of the week, the less agent work fits, so the largest is the safe one.
    """
    if not trustworthy or not five or not weekly:
        return Conversion(prior, "prior", "no trustworthy cost model for both buckets yet")
    ratios = {f: weekly[f] / five[f] for f in five.keys() & weekly.keys() if five[f] > 0 and weekly[f] > 0}
    if not ratios:
        return Conversion(prior, "prior", "no model family fitted in both buckets")
    family, ratio = max(ratios.items(), key=lambda kv: kv[1])
    ratio = min(1.0, max(0.01, ratio))
    return Conversion(
        ratio, "cost model", f"{family}: 1 pp of the 5-hour window = {ratio:.3f} pp of the week"
    )
