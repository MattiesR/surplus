# 0025 — Readings are the truth, a measured conversion, and a forecast risk the user chooses

- Status: accepted · Date: 2026-12-16

## Context
With target 100, the week of Dec 9–16 left agents nothing:
- The plan's `weekly_surplus` was 0 from the reset on Wednesday until Tuesday.
- At the start of the week the forecast said the user would need **115–120%** of the week. The user actually
  used about 50%.
- On Wednesday morning, 49% of the week was still free with only three 5-hour windows before the 20:00 reset.

The user's complaint: room that waits until the end of the week cannot be caught up, because each 5-hour
window can only move the week so far.

There were two bugs and one policy behind this.

1. **The user's share was over-counted.**
   - Between two readings, every manual event added the cost model's estimate, with no ceiling.
   - An unexplained rise during an agent run counted entirely as the user's.
   - The weekly cost model is low-confidence (R² 0.60) and over-estimates, so the Dec 2–9 week came out at
     **122%** of the week for the user alone. The bucket itself only reached 99%.
2. **The 5-hour → weekly conversion was the prior.**
   - The plan assumed 1 pp of the 5-hour window costs 0.2 pp of the week.
   - On this machine, 645 pairs of readings show 1386 pp of 5-hour rises with 191 pp of weekly rises: **0.138**.
   - The prior overstated how far each window can move the week by 45%. It also turned a weekly surplus into
     too few 5-hour points, so about a third of any surplus went unspent.
3. **Policy: the remaining week needs as much as the busiest past week** (ADR 0022, the maximum until 10
   weeks of history). One deadline week (Dec 2–9, 99%) left the whole next week to the user. By the time the
   week turned out light, the 5-hour windows left could no longer take the room.

## Options
For the bugs there is only one sensible fix: the readings are Claude's own numbers, so estimates may divide
a rise but never exceed it.

For the policy:
1. Keep the busiest past week. This is safe in a deadline week but wastes the week after one.
2. A fixed, lower quantile for everyone. That changes the risk for every user without asking.
3. **A setting, `forecast risk`**, with the default unchanged and the trade-off shown with simulator numbers.

## Decision
1. **The rise caps the user's share** (`predictor/observations.py`).
   - When the estimates in an interval add up to more than the rise, they are scaled down to it.
   - When agents ran in the interval, the unexplained rest is split between user and agents in proportion
     to their estimates. An under-estimated agent is far likelier than the user on claude.ai at that moment,
     and the live jump detector still catches the latter.
   - Without an agent in the interval, the whole rest stays the user's, as before.
   - The weekly history after the fix: 29.1, 36.1, 18.9, 26.4, 49.6, 48.5, 99.3, 50.1%. The 99.3% week was
     really the user: agents spent one 14 pp5 run that week.
2. **Measured conversion** (`budget.weekly_per_five_measured`, `observations.paired_rises`).
   - The ratio is the weekly bucket's total rise over the 5-hour bucket's, in intervals where both were read
     at the same moment, within one window and one week.
   - It uses the last 4 weeks and needs at least 150 pp of 5-hour rises, because integer readings must
     average out.
   - It is preferred over the cost-model ratio and the prior.
   - The log backfill (ADR 0022) uses it instead of the prior too.
   - It is cached for an hour.
3. **The plan says when time runs out.** When the 5-hour windows left cannot take the weekly surplus, the
   plan's reasons say how much of the week will go unused.
4. **Forecast risk**, chosen by the user (`surplus forecast cautious|balanced|aggressive`). It sets the
   quantile of past weeks used for the remaining week's need, and the same quantile for the trend check, so a
   week heavier than the chosen reference is noticed and scaled up.
   - `cautious` (the default): the busiest past week, P90 from 10 weeks on (unchanged).
   - `balanced`: the 75th-percentile week.
   - `aggressive`: the median week.

   The user chose **balanced**.
5. **A stress profile, `deadline-weeks`** (`simulator/profiles.STRESS_PROFILES`). It has busy weekdays
   (about 40% of the week), and in about one week in three a deadline fills the last two days before the
   reset (about 90% of that week). It shows the trade-off and is **not** held to 0 incidents, because no
   forecast from past weeks can see an unannounced deadline coming. `PROFILES` keeps its 0-incident contract.

## Evidence (simulator, target 100)
`deadline-weeks`, 2 runs at once, while-active, 3 seeds × 6 weeks after 4 weeks of warm-up. Incidents are
user-blocked 15-minute slots, summed over all runs:

| need rule                     | slow runs: week used | incidents | fast runs: week used | incidents |
|-------------------------------|---------------------:|----------:|---------------------:|----------:|
| busiest past week (cautious)  |                  80% |        45 |                  93% |        51 |
| 75th percentile (balanced)    |                  96% |       233 |                  98% |       242 |
| median (aggressive)           |                  97% |       242 |                  98% |       254 |

Slow runs spend 1 pp5 per 15 min for at most 45 min; fast runs spend 4 pp5 per 15 min for up to 2 h.

Split by setting (slow runs), **every incident is on the weekly limit**. In a deadline week the user needs
almost the whole week, so any agent spend earlier that week leaves them short at the end. Even the most
cautious setup (busiest week, 1 run, target 90) has 28 incidents on this profile. Run-while-active adds at
most one 5-hour incident.

A second sweep checked every profile: 5 seeds × 6 weeks, target 100, while-active, 1 or 2 runs, fast and slow
runs. The trend check used the same percentile as the need.
- **Contract profiles (light, heavy-weekday, irregular).** The 75th percentile keeps all three at 0
  incidents in every mode, but adds only 0–0.6 pp of the week. The median already breaks the contract:
  irregular with fast runs had 1 weekly incident.
- **Deadline-weeks.** Balanced adds 4 pp with fast runs and 10–13 pp with slow runs. Weekly-limit blocks rise
  from 33–49 to 237–303 slots.
- **Parallel runs matter more than the forecast setting.** With slow runs, two at once lift light from 73% to
  97% and irregular from 83% to 96%, whichever setting is used.

So balanced pays off mainly in weeks after a heavy one, which is exactly the situation this ADR started
from. Its cost is concentrated in deadline weeks.

## Consequences
- With `balanced`, a deadline week like Dec 2–9 can run short near the end, because agents will already
  have used part of that week. When a deadline is coming, `surplus pause` keeps the rest of the week for the
  user. It cannot give back what agents already spent.
- Filling the week also needs work to do. On Dec 16 the plan allowed runs, but there was "nothing to run":
  most backlog items were `proposed` (they wait for the user's OK), and T-010 waited for review.
- The live plan now plans with the measured 0.138 instead of 0.2. A surplus therefore becomes about 45% more
  5-hour points, and the windows' real limit shows sooner.
