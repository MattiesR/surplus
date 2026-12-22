"""How much the invisible-usage filter (ADR 0027) improves the weekly cost coefficient (T-028, ADR 0031).

The weekly cost fit (plan §5.3) learns tokens → % of the weekly limit from pairs of readings. Usage Claude
Code cannot see (claude.ai chat, desktop, mobile) also raises the weekly percent. Windows where it does
inflate the coefficient. `fit_cost_model(..., drop_invisible=True)` leaves such windows out. This module
measures by how much, against a known truth. Pure and deterministic for a seed: no I/O, no clock reads.

What is simulated, per 15-min slot over `weeks` weeks (the collector fits on the last 28 days):
1. **Claude Code use** follows a simulator profile (`profiles.py`). Its demand becomes 1-3 log events with a
   random model family and token mix. Their true cost (`TRUE_WEEKLY_COEF` x weighted tokens) is the visible
   share of the weekly limit.
2. **Invisible use** (chat) comes in sessions of 15-60 min. Most start while the user also works in Claude
   Code (both run side by side), the rest at random daytime hours (the phone). Session sizes are scaled so
   chat is exactly `chat_share` of all usage.
3. **Readings** like the probe's: every 15 min, a whole-percent `seven_day` utilisation with the reported
   weekly reset. A reading is missing with `missing_reading` probability (longer windows).
4. **Surface breakdown** (optional): the probe's `seven_day_breakdown` chat row, also whole percent, at
   each reading. Only `seven_day` has it. Model-scoped weekly buckets have no breakdown and rely on the
   residual test alone (`surfaces=False`).

Then the production code runs unchanged: `build_windows`, `with_surface_invisible`, and `fit_cost_model` with
and without `drop_invisible`. The score is the **cost ratio**: what the fit says all the logged events cost,
divided by what they really cost. 1.0 is exact. Above 1 over-estimates spend (the safe direction). Below
1 under-estimates it: log-only slots then look lighter (ADR 0022 backfill), and agents get more room.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from surplus.clock import FakeClock
from surplus.collector.split import SurfacePoint
from surplus.domain.models import SEVEN_DAY, LimitReading, ReadingSource, TokenCounts
from surplus.predictor.cost_model import (
    PRICE_RATIO_WEIGHTS,
    CostModelFit,
    TokenEvent,
    build_windows,
    drop_invisible_windows,
    estimate_pct,
    fit_cost_model,
    model_family,
    with_surface_invisible,
)
from surplus.simulator.profiles import SLOT, Profile

# A Wednesday 20:00 UTC: the weekly reset of plan §2.3 (the same grid as the planning simulator).
START = datetime(2026, 1, 7, 20, 0, tzinfo=UTC)
# Percent of the weekly limit per weighted token. Ratios follow the price-ratio prior (5:3:1); the absolute
# size only sets how many tokens a percent takes, the cost ratio does not depend on it.
TRUE_WEEKLY_COEF: dict[str, float] = {"opus": 1e-6, "sonnet": 6e-7, "haiku": 2e-7}
MODEL_IDS: dict[str, str] = {
    "opus": "claude-opus-5-5",
    "sonnet": "claude-sonnet-5-5",
    "haiku": "claude-haiku-5-5",
}
FAMILY_MIX: tuple[tuple[str, float], ...] = (("opus", 0.7), ("sonnet", 0.25), ("haiku", 0.05))
# One response's weighted tokens by kind (input, output, cache_create, cache_read), varied per event.
TOKEN_KIND_MIX = (0.03, 0.35, 0.22, 0.40)
CHAT_WITH_CODE = 0.8  # share of chat sessions that start while the user works in Claude Code


@dataclass(frozen=True)
class CostFitScenario:
    profile: Profile
    chat_share: float = 0.3  # share of all usage the logs cannot see (0 ≤ x < 1)
    surfaces: bool = True  # the probe's surface breakdown is available (seven_day only)
    seed: int = 1
    weeks: int = 4
    weekly_per_five: float = 0.1  # profile demand is pp of the 5-hour window (as in the planning simulator)
    missing_reading: float = 0.1  # probability that a probe reading is missing
    reading_every: int = 1  # slots between probe readings (1 = every 15 min, the collector's default)
    whole_percent: bool = True  # readings and the breakdown round to whole percent, like the probe's


@dataclass(frozen=True)
class FitScore:
    cost_ratio: float | None  # estimated / true cost of every logged event; None without coefficients
    opus_ratio: float | None  # fitted / true opus coefficient
    r2: float | None
    n_windows: int
    low_confidence: bool
    reasons: tuple[str, ...]

    @classmethod
    def of(cls, fit: CostModelFit, events: Sequence[TokenEvent]) -> FitScore:
        true = sum(_true_cost(e) for e in events)
        est = estimate_pct(fit, [(e.model, e.tokens) for e in events])
        opus = fit.coefficients.get("opus")
        return cls(
            cost_ratio=None if est is None or true <= 0 else est / true,
            opus_ratio=None if opus is None else opus.pct_per_weighted_token / TRUE_WEEKLY_COEF["opus"],
            r2=fit.r2,
            n_windows=fit.n_windows,
            low_confidence=fit.low_confidence,
            reasons=fit.reasons,
        )


@dataclass(frozen=True)
class CostFitResult:
    scenario: CostFitScenario
    plain: FitScore  # drop_invisible=False (what the 5-hour fit and the weekly fit before ADR 0027 do)
    filtered: FitScore  # drop_invisible=True (the weekly fits since ADR 0027)
    windows: int  # windows built from the readings (before the filter)
    dirty_windows: int  # windows that really contained invisible usage
    dropped_dirty: int  # of those, dropped by the filter (caught)
    dropped_clean: int  # windows without invisible usage that the filter dropped anyway
    visible_pct: float  # true weekly percent of the logged usage, summed over the weeks
    invisible_pct: float  # true weekly percent of the chat usage, summed over the weeks


def _true_cost(e: TokenEvent) -> float:
    return TRUE_WEEKLY_COEF[model_family(e.model)] * PRICE_RATIO_WEIGHTS.apply(e.tokens)


def _tokens_for(pct: float, family: str, rng: random.Random) -> TokenCounts:
    """Token counts whose true weekly cost is about `pct` (a whole number of tokens per kind)."""
    weighted = pct / TRUE_WEEKLY_COEF[family]
    shares = [s * rng.uniform(0.5, 1.5) for s in TOKEN_KIND_MIX]
    total = sum(shares)
    w = PRICE_RATIO_WEIGHTS
    kinds = (w.input, w.output, w.cache_create, w.cache_read)
    n = [max(0, round(weighted * s / total / k)) for s, k in zip(shares, kinds, strict=True)]
    return TokenCounts(input=n[0], output=max(1, n[1]), cache_create=n[2], cache_read=n[3])


def _family(rng: random.Random) -> str:
    x = rng.random()
    for fam, p in FAMILY_MIX:
        if x < p:
            return fam
        x -= p
    return FAMILY_MIX[0][0]


def _chat(code: Sequence[float], share: float, rng: random.Random) -> list[float]:
    """Invisible usage per slot (ppw): sessions of 1-4 slots, scaled to `share` of all usage."""
    n = len(code)
    if share <= 0 or n == 0:
        return [0.0] * n
    shape = [0.0] * n
    active = [i for i, c in enumerate(code) if c > 0]
    sessions = max(1, len(active) // 8)
    for _ in range(sessions):
        if active and rng.random() < CHAT_WITH_CODE:
            first = rng.choice(active)
        else:
            day = rng.randrange(max(1, n // 96))
            first = day * 96 + rng.randrange(8 * 4, 22 * 4)  # 08:00-22:00
        size = rng.uniform(0.5, 1.5)
        for k in range(first, min(n, first + rng.randint(1, 4))):
            shape[k] += size
    total_shape = sum(shape)
    if total_shape <= 0:
        return [0.0] * n
    target = sum(code) * share / (1.0 - share)
    return [s * target / total_shape for s in shape]


def simulate_cost_fit(sc: CostFitScenario) -> CostFitResult:
    """One scenario: logs, readings and the breakdown; fit with and without the filter; score both."""
    if not 0.0 <= sc.chat_share < 1.0:
        raise ValueError("chat_share must be in [0, 1)")
    rng = random.Random(sc.seed)  # noqa: S311 - synthetic data, not crypto
    n = int(timedelta(weeks=sc.weeks) / SLOT)
    demand5 = sc.profile.generate(START, n, random.Random(sc.seed))  # noqa: S311
    # The profile's demand is all of the user's usage: chat takes its share, Claude Code the rest.
    code = [d * sc.weekly_per_five * (1.0 - sc.chat_share) for d in demand5]
    chat = _chat(code, sc.chat_share, rng)

    def shown(x: float) -> float:
        return float(math.floor(x + 0.5)) if sc.whole_percent else x

    events: list[TokenEvent] = []
    readings: list[LimitReading] = []
    surfaces: list[SurfacePoint] = []
    used = invisible = visible_total = invisible_total = 0.0
    next_reset = START + timedelta(weeks=1)
    dirty_slots: set[datetime] = set()
    for i in range(n):
        t = START + i * SLOT
        if t >= next_reset:
            used = invisible = 0.0
            next_reset += timedelta(weeks=1)
        if i == 0 or (i % sc.reading_every == 0 and rng.random() >= sc.missing_reading):
            readings.append(_reading(t, shown(used), next_reset))
            if sc.surfaces:
                surfaces.append(SurfacePoint(t, shown(invisible)))
        if code[i] > 0:
            k = rng.randint(1, 3)
            for j in range(k):
                fam = _family(rng)
                tokens = _tokens_for(code[i] / k, fam, rng)
                ev = TokenEvent(t + SLOT * (j + 1) / (k + 1), MODEL_IDS[fam], tokens)
                events.append(ev)
                cost = _true_cost(ev)
                used += cost
                visible_total += cost
        if chat[i] > 0:
            used += chat[i]
            invisible += chat[i]
            invisible_total += chat[i]
            dirty_slots.add(t)
    end = START + n * SLOT
    readings.append(_reading(end, shown(used), next_reset))
    if sc.surfaces:
        surfaces.append(SurfacePoint(end, shown(invisible)))

    windows = build_windows(SEVEN_DAY, readings, events)
    if sc.surfaces:
        windows = with_surface_invisible(windows, surfaces)
    dirty = {w.start for w in windows if _slots(w.start, w.end) & dirty_slots}
    kept, _ = drop_invisible_windows(windows)
    dropped = {w.start for w in windows} - {w.start for w in kept}
    clock = FakeClock(end)
    plain = fit_cost_model(SEVEN_DAY, windows, clock)
    filtered = fit_cost_model(SEVEN_DAY, windows, clock, drop_invisible=True)
    return CostFitResult(
        scenario=sc,
        plain=FitScore.of(plain, events),
        filtered=FitScore.of(filtered, events),
        windows=len(windows),
        dirty_windows=len(dirty),
        dropped_dirty=len(dropped & dirty),
        dropped_clean=len(dropped - dirty),
        visible_pct=visible_total,
        invisible_pct=invisible_total,
    )


def _reading(ts: datetime, pct: float, resets_at: datetime) -> LimitReading:
    return LimitReading(
        ts=ts, bucket=SEVEN_DAY, used_pct=min(100.0, pct), resets_at=resets_at, source=ReadingSource.PROBE
    )


def _slots(start: datetime, end: datetime) -> set[datetime]:
    out, t = set(), start
    while t < end:
        out.add(t)
        t += SLOT
    return out


# --------------------------------------------------------------------------------------------- summary


@dataclass(frozen=True)
class Arm:
    """One fit variant aggregated over seeds."""

    mean_ratio: float | None  # mean cost ratio over the seeds that produced coefficients
    mean_abs_error: float | None  # mean |cost ratio - 1|
    worst_under: float | None  # the lowest cost ratio (below 1 = under-estimated spend)
    low_confidence: int  # seeds whose fit was flagged low_confidence
    mean_windows: float
    mean_r2: float | None

    @classmethod
    def of(cls, scores: Sequence[FitScore]) -> Arm:
        ratios = [s.cost_ratio for s in scores if s.cost_ratio is not None]
        return cls(
            mean_ratio=sum(ratios) / len(ratios) if ratios else None,
            mean_abs_error=sum(abs(r - 1) for r in ratios) / len(ratios) if ratios else None,
            worst_under=min(ratios) if ratios else None,
            low_confidence=sum(s.low_confidence for s in scores),
            mean_windows=sum(s.n_windows for s in scores) / len(scores) if scores else 0.0,
            mean_r2=sum(r2s) / len(r2s) if (r2s := [s.r2 for s in scores if s.r2 is not None]) else None,
        )


@dataclass(frozen=True)
class CellSummary:
    profile: str
    chat_share: float
    surfaces: bool
    seeds: int
    plain: Arm
    filtered: Arm
    results: list[CostFitResult] = field(default_factory=list, repr=False)

    @property
    def improvement(self) -> float | None:
        """Share of the plain fit's error the filter removes (1 = all of it, < 0 = it made it worse)."""
        p, f = self.plain.mean_abs_error, self.filtered.mean_abs_error
        if p is None or f is None or p <= 1e-9:
            return None
        return 1.0 - f / p


def summarise(
    profile: Profile,
    chat_share: float,
    surfaces: bool,
    seeds: Sequence[int],
    weeks: int = 4,
    reading_every: int = 1,
) -> CellSummary:
    results = [
        simulate_cost_fit(
            CostFitScenario(profile, chat_share, surfaces, seed=s, weeks=weeks, reading_every=reading_every)
        )
        for s in seeds
    ]
    return CellSummary(
        profile=profile.name,
        chat_share=chat_share,
        surfaces=surfaces,
        seeds=len(results),
        plain=Arm.of([r.plain for r in results]),
        filtered=Arm.of([r.filtered for r in results]),
        results=results,
    )


def _num(x: float | None, width: int = 6, digits: int = 2) -> str:
    return f"{'-':>{width}}" if x is None else f"{x:>{width}.{digits}f}"


def _pct(x: float | None, width: int = 7) -> str:
    return f"{'-':>{width}}" if x is None else f"{x:>{width}.0%}"


def format_table(cells: Sequence[CellSummary]) -> str:
    """Plain text: per cell the cost ratio, its mean |error|, R² and low-confidence count for both fits,
    what the filter dropped (caught = dirty windows dropped, false = clean windows dropped) and the share of
    the plain fit's error it removed."""
    head = (
        f"{'profile':<14} {'chat':>4} {'surf':>4} | {'plain':>6} {'|err|':>6} {'R²':>5} {'lowc':>5} | "
        f"{'filter':>6} {'|err|':>6} {'worst':>6} {'R²':>5} {'lowc':>5} {'caught':>7} {'false':>5} | "
        f"{'error removed':>13}"
    )
    lines = [head, "-" * len(head)]
    for c in cells:
        dirty = sum(r.dirty_windows for r in c.results)
        caught = sum(r.dropped_dirty for r in c.results) / dirty if dirty else None
        false = sum(r.dropped_clean for r in c.results) / max(1, c.seeds)
        lines.append(
            f"{c.profile:<14} {c.chat_share:>4.0%} {'yes' if c.surfaces else 'no':>4} | "
            f"{_num(c.plain.mean_ratio)} {_pct(c.plain.mean_abs_error, 6)} {_num(c.plain.mean_r2, 5)} "
            f"{c.plain.low_confidence:>3}/{c.seeds:<1} | "
            f"{_num(c.filtered.mean_ratio)} {_pct(c.filtered.mean_abs_error, 6)} "
            f"{_num(c.filtered.worst_under)} {_num(c.filtered.mean_r2, 5)} "
            f"{c.filtered.low_confidence:>3}/{c.seeds:<1} {_pct(caught)} {false:>5.1f} | "
            f"{_pct(c.improvement, 13)}"
        )
    return "\n".join(lines)
