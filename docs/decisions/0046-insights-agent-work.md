# 0046 — Insights: agent work per project and week

- Status: accepted · Date: 2026-12-23

## Context
Plan §11 and Phase 7 ask for an Insights page with the spend per project. The user wants to see what the spare usage turned
into: how many runs, what they cost, and how much of it was merged.

## Decision
1. **Computed on request, nothing stored.** `surplus/insights.py` groups the `run` table (pure); `GET /api/insights?weeks=8`
   (1-52) returns every week, also empty ones, per project and in total. No migration.
2. **Calendar weeks, Monday to Sunday in the user's timezone.** Weekly limit windows follow the resets Claude reported, which
   can move or be missing for old weeks. A run belongs to the week it started in; runs that never started working are left out.
3. **Spend stays in pp of the 5-hour window** (`run.spent_pct_est`), as everywhere else runs are shown. It is not converted to
   the weekly limit, because that conversion is itself an estimate (ADR 0025).
4. **Shares are of the runs the user decided on:** merged / (merged + discarded). Open and failed runs are shown beside them.
5. **Spend per merged run is all spend divided by merged runs,** so discarded and failed runs make a result dearer.
6. **One piece of work is one merged run.** A run that was continued, and a run that combines another with newer commits
   (ADR 0037), count as "part of another run": their spend counts, their outcome does not. Otherwise every conflict would
   add a second merged run and make results look cheaper.
7. **One small chart per project with a shared axis,** instead of a stack with a colour per project, so any number of
   projects stays readable. The table view has every figure.

## Consequences
- The spend includes the user's own use while a run worked, and parallel runs each count the same rise. A 5-hour reset during
  a run hides what was used before it. The page calls it an estimate and says how many runs have no known spend.
- A continuation in a later week moves the merged run to that week, away from the first part of its spend.
- The backtest, cost-model fit and utilisation history that plan §11 also lists for this page stay on the dashboard for now.
