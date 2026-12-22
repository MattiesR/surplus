# 0027 — Leave windows with invisible usage out of the weekly cost fit

- Status: accepted · Date: 2026-12-01 · Closes backlog T-012

## Context
The cost model (ADR 0009) fits tokens → % on windows between two readings. The percent also moves for
usage Claude Code cannot see (claude.ai chat, desktop, mobile; plan §5.2). That usage only ever *adds* to a
window's rise, so it biases the fitted coefficients upwards and lowers R². ADR 0009 left the filter as a
follow-up. The weekly fit matters more since ADR 0022, which uses it to estimate log-only slots once the
fit is trustworthy.

## Decision
`fit_cost_model(..., drop_invisible=True)` first removes windows whose bucket rose more than the logged
tokens explain (`predictor/cost_model.drop_invisible_windows`, pure):
1. **Measured.** For `seven_day`, each window gets the rise of the probe's invisible surface share (all
   surfaces except `claude_code`, spike 2) between its two readings (`with_surface_invisible`). Any rise
   above 1e-6 pp drops the window. If either side has no surface point, or the share dropped, the window
   counts as unmeasured.
2. **Unexplained.** On the remaining windows (only with at least `MIN_WINDOWS` of them), windows whose rise
   exceeds the NNLS prediction by more than `max(1.0 pp, 0.5 × prediction)` are dropped. The test is
   one-sided because invisible usage cannot lower a rise. It repeats (at most 5 rounds) until the kept set
   is stable. The 1 pp floor covers whole-percent rounding of two readings.
3. **Guard.** If more than half the windows look unexplained, the model rather than the windows is off:
   all of them are kept (over-estimates spend, the safe direction) and a reason says so.

What was dropped is listed in the fit's `reasons` (stored with the fit). `n_windows` counts the windows
actually fitted. The collector enables the filter for every weekly bucket (everything except
`five_hour`). Surface data only exists for `seven_day`; model-scoped weekly buckets get the residual test.

## Consequences
- The 5-hour fit is unchanged. It sets agents' hard stops, and one-sided trimming can lower a
  coefficient, so extending it there should be a separate, deliberate decision.
- Trimming only above the prediction slightly lowers the coefficient if the noise is symmetric. The 1 pp
  floor keeps that small. The over-half guard stops it when the model itself fits badly.
- Dropping windows can push a fit under `MIN_WINDOWS`. It is then flagged `low_confidence` (wider margins),
  which is honest.
- Measured in ADR 0033 (`surplus simulate-cost-fit`): the filter removes a third to four fifths of the
  chat-induced over-estimate with the surface breakdown, never fell below the truth on average, and dropped
  no clean window.
