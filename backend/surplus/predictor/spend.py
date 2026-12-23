"""Who spent what (ADR 0045): token weights for the manual/agent split, and one run's spend. Pure, no I/O.

Both use the fitted cost model only when it is trustworthy, and the API price-ratio prior otherwise. The prior
has no absolute scale (it says how tokens compare, not how many percent they cost), so it can only divide a
percentage that Claude reported.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from surplus.collector.split import weighted_tokens
from surplus.domain.models import TokenCounts
from surplus.predictor.cost_model import OTHER_FAMILY, CostModelFit, estimate_pct

Usage = tuple[str, TokenCounts]  # (model, tokens)
Weigh = Callable[[str, TokenCounts], float]


class SpendSource(StrEnum):
    FIT = "fit"  # the fitted cost model on the tokens
    PRIOR = "prior"  # price ratios, dividing what Claude reported
    READING = "reading"  # the whole rise of the reading: no token data to divide it by


def trustworthy(fit: CostModelFit | None) -> bool:
    """Has coefficients for every model (`other` covers unknown ones) and is not flagged low_confidence."""
    return fit is not None and not fit.low_confidence and OTHER_FAMILY in fit.coefficients


def split_weights(five: CostModelFit | None, weekly: CostModelFit | None) -> tuple[Weigh, SpendSource]:
    """How to weigh tokens in the manual/agent split of the weekly limit.

    The weekly fit, or the price-ratio prior for every event if either the 5-hour or the weekly fit is not
    trustworthy (owner decision T-010 r6 Q1: one scale for the whole week, never per family).
    """
    if weekly is None or not trustworthy(weekly) or not trustworthy(five):
        return weighted_tokens, SpendSource.PRIOR
    fit = weekly

    def fitted(model: str, tokens: TokenCounts) -> float:
        return estimate_pct(fit, [(model, tokens)]) or 0.0

    return fitted, SpendSource.FIT


@dataclass(frozen=True)
class RunSpend:
    pct: float
    source: SpendSource


def run_spend(
    fit: CostModelFit | None, own: Sequence[Usage], others: Iterable[Usage], rise: float | None
) -> RunSpend | None:
    """Percentage points of `fit.bucket` that one run used; None if nothing is known.

    `own` are the run's tokens, `others` everybody else's logged tokens while the reading rose by `rise`.
    Without a trustworthy fit the run gets its price-weighted share of the rise. Usage outside the logs
    (claude.ai chat) then still counts towards the run: too high rather than too low.
    """
    own_wt = sum(weighted_tokens(m, t) for m, t in own)
    if fit is not None and trustworthy(fit) and own_wt > 0:
        pct = estimate_pct(fit, own)
        if pct is not None:
            return RunSpend(pct, SpendSource.FIT)
    if rise is None:
        return None
    if own_wt <= 0:
        return RunSpend(rise, SpendSource.READING)
    total = own_wt + sum(weighted_tokens(m, t) for m, t in others)
    return RunSpend(rise * own_wt / total, SpendSource.PRIOR)
