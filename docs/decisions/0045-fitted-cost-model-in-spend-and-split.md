# 0045 — The fitted cost model in the manual/agent split and in run spend

- Status: accepted · Date: 2026-12-23 · Closes backlog T-010 · Follows ADR 0009, 0024

## Context
The split of the weekly limit weighed tokens by API price ratios, and a run's `spent_pct_est` was the rise of the
5-hour reading during the run. That rise includes the user and other runs working at the same time (ADR 0024), and it is
0 when the window resets during a run. The cost model (ADR 0009) can price each response.

## Decision
A fit is trusted when it is not `low_confidence` and has coefficients. `predictor/spend.py` (pure) decides:

1. **Split.** The weekly fit weighs every event if both the 5-hour and the weekly fit are trusted. Otherwise the
   price ratios weigh every event of the week, never per family (owner decision, r6 Q1). Claude's own `claude_code`
   share still sets the total; the weights only divide it. The export's past weeks use the same, latest fits.
2. **Run spend, trusted 5-hour fit.** The run's own tokens priced by that fit. Spend is in points of the 5-hour window, so the
   weekly fit does not matter here.
3. **Run spend, otherwise.** Price ratios have no absolute scale, so they divide the reading's rise: the run gets its
   price-weighted share of all tokens logged between the two readings. Usage outside the logs (claude.ai chat)
   still counts towards the run, which is too high rather than too low.
4. **No tokens.** Without the run's tokens (none logged, or a log could not be read) the whole rise counts, as before.

The run's logs are ingested once more when the agent stops, before estimating. `run.spend_estimated` logs the
source, the rise and the result; `split.weights` logs when the split changes its source.

## Consequences
- The weekly fit is still always low-confidence (ADR 0033), so the split keeps using price ratios until that changes.
  Run spend depends only on the 5-hour fit.
- Exported past weeks can shift slightly after a refit.
- Stored runs keep their old estimate. The 7-day fair share mixes both kinds for a week.
- The report-repair message (one Haiku turn after the estimate) is not counted, as before.
- In case 3 a reset during the run still gives 0 or too little.
- Hard stops are unaffected: they act on Claude's readings, not on this estimate.
