# 0033 — What the invisible-usage filter does to the weekly cost coefficient (measured)

- Status: accepted · Date: 2026-12-22 · Closes backlog T-028 · Follows ADR 0027

## Context
ADR 0027 leaves windows with invisible usage (claude.ai chat, desktop, mobile) out of the weekly cost fit.
It argued that such usage inflates the coefficient and that one-sided trimming might pull it slightly low. That
was never measured, so T-028 asked by how much the filter really improves the weekly coefficient.

## Decision
A cost-fit simulator, `surplus.simulator.cost_fit` (pure, deterministic per seed), plus
`surplus simulate-cost-fit` and `tests/test_cost_fit_sim.py` (in `make check`). Nothing in the live fit changes.

- **What is generated.** Per 15-min slot over 4 weeks (the collector's 28-day history):
  - Claude Code use from the simulator profiles. It becomes 1-3 log events with a random family
    (opus 70 / sonnet 25 / haiku 5) and token mix. Their true weekly cost uses known coefficients in the
    price-ratio proportions.
  - Chat sessions of 15-60 min taking `chat_share` of the profile's usage, 80% of them alongside Claude Code.
  - A whole-percent `seven_day` reading every 15 min (10% missing) with the weekly reset.
  - The probe's chat surface row, also whole percent, when `surfaces` is on.
- **What runs.** The production `build_windows`, `with_surface_invisible` and `fit_cost_model`, with and
  without `drop_invisible`.
- **Score.** The cost ratio is what the fit says all logged events cost, divided by what they really cost.
  Above 1 over-estimates spend (the safe side). Below 1 under-estimates it: log-only slots look lighter (ADR
  0022) and agents get more room. The table also gives R², low-confidence fits, dirty windows caught,
  clean windows dropped, and the share of the plain fit's error the filter removes.

## Results (2026-12-22, seeds 1-5, mean cost ratio plain → filtered)

Collector today (15-min readings):

| chat share | breakdown | heavy-weekday | irregular | deadline-weeks | light |
|---|---|---|---|---|---|
| 0% | either | 1.00 → 1.00 | 1.02 → 1.02 | 1.00 → 1.00 | 1.09 → 1.09 |
| 15% | yes | 1.15 → 1.11 | 1.09 → 1.08 | 1.13 → 1.09 | 1.11 → 1.11 |
| 30% | yes | 1.33 → 1.16 (53% of error removed) | 1.24 → 1.15 (35%) | 1.28 → 1.13 (54%) | 1.22 → 1.23 |
| 30% | no | 1.33 → 1.29 (12%) | 1.24 → 1.21 (10%) | 1.28 → 1.24 (15%) | 1.22 → 1.22 |
| 50% | yes | 1.72 → 1.20 (72%) | 1.64 → 1.35 (46%) | 1.62 → 1.11 (83%) | 1.73 → 1.51 |

1. **The filter helps, and stays on the safe side.** With the surface breakdown (`seven_day`) it removes a
   third to four fifths of the over-estimate once chat is ≥ 30% of usage. The residual test alone (the
   model-scoped weekly buckets) removes 10-30%. No clean window was ever dropped. The filtered mean never
   fell below the truth: the lowest single fit at 30% chat was 0.96, and the plain fit's rounding noise
   reaches that too. ADR 0027's worry about a low bias does not show up.
2. **The filter cannot catch most chat on 15-min windows.** Readings and the breakdown are whole percent.
   A 15-min window's chat rarely moves the chat row by a whole point, so with the breakdown only 6-67% of
   dirty windows are caught (light user 6-18%).
3. **Every weekly fit is `low_confidence` today, filter or not.** A 15-min window rises 0-1 whole percent of
   the week, so the rounding swamps the signal (R² 0.01-0.13 in all 160 runs). So the weekly coefficient is
   not trusted anywhere: backfill uses the 5-hour fit × the conversion (ADR 0022/0025), and
   `weekly_per_five_from_fits` falls back. The filter's live effect is only the coefficient shown on the
   cost-model card.
4. **On 3-hour windows (`--reading-every 12`) the filter decides the fit.** Without chat, the heavy,
   irregular and deadline fits are trustworthy (R² 0.85-0.95, ratio 1.00). With 30% chat, the plain fit
   over-estimates by 31-39% and is mostly low-confidence. With the breakdown, the filter brings that to 5-8%
   (74-85% of the error removed) and R² back to 0.58-0.87. The light user (~5% of the week) stays
   low-confidence at any spacing.

## Consequences
- ADR 0027 stays as built. Measured, the filter only reduces the over-estimate and does not under-estimate.
- The weekly coefficient will not be trusted until the weekly fit pairs readings further apart than 15 min.
  That is a separate change to `build_windows`, suggested as a follow-up. This simulator measures it, and
  is the place to check it.
- Assumptions to revisit: whole-percent rounding to nearest, one chat row, and only user usage
  (agent runs would add visible windows), all at the planning simulator's 0.1 conversion.
