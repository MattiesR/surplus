"""Dispatcher guard rails (plan §7.3) — pure. The hard rules, enforced in code and not in the plan.

Every tick (right after log ingestion, so within a minute of the user's activity):
- **global pause** → every active run wraps up, nothing starts;
- **kill switch**: the user is active → no automatic run starts. Runs already going keep working: their
  hard stops (current usage + `allowed_now` when they started, ADR 0017) leave the user's P90 forecast and
  the reserve free, so a question in a chat is paid from the user's own room and does not cost the agent its
  work (ADR 0038). Only when the readings are not fresh, so those hard stops cannot see the user's spend, do
  runs that *Surplus* started (`trigger == "auto"`) wrap up. Runs the user started by hand always keep going
  (the user chose them; ADR 0014) but the start panel warns. The user can also let automatic runs *start*
  while they work (ADR 0024): then the kill switch is off, and the plan keeps the normal window reserve next
  to the user's P90 instead of all of the window;
- **quiet hours / holiday mode** (ADR 0030): while they block, automatic runs wrap up (paused, continuable)
  and none start, whether the user is active or not; manual runs keep going;
- **plan room**: while automatic runs are active the plan is recomputed every tick; when it has no room left
  for agents (`allowed_now` ~ 0) they wrap up. A run's hard stop was set by the plan at its start, and it can
  outlive a 5-hour reset or a newer, smaller plan (ADR 0024). For runs that go on next to an active user the
  caller plans with the normal window reserve, so the user's activity alone never empties the plan (ADR 0038);
- **new code** (ADR 0061): once Surplus's own committed code differs from what this server runs, nothing
  starts until it has restarted; runs already going finish normally;
- automatic starts additionally need the user's opt-in (ADR 0017), fresh reset times, a free run slot (at
  most `max_concurrent` runs at once, manual ones included) and `allowed_now` that leaves every run, the new
  one included, `min_run_pct` of room. Parallel runs share one budget: each gets the same absolute hard stop
  (current 5-hour usage + `allowed_now`), so together they never spend more than the plan allows.
Hard stops at the 5-hour and weekly caps are enforced live by the runner on every reading.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from surplus.predictor.activity import Activity
from surplus.runner.state import ExitReason

MIN_RUN_PCT = 5.0  # pp5: an automatic run needs room for a task (ADR 0013)
PLAN_EMPTY_PCT = 0.01  # pp5: below this the plan has no room left for agents in this window
PLAN_EMPTY = "the plan has no room left for agents in this 5-hour window"


@dataclass(frozen=True)
class ActiveRun:
    id: int
    trigger: str  # "manual" | "auto"
    working_since: datetime | None = None  # when its agent started; None: it does not work now


@dataclass(frozen=True)
class Stop:
    run_id: int
    reason: ExitReason
    detail: str


@dataclass(frozen=True)
class GuardDecision:
    stops: tuple[Stop, ...]
    auto_start: bool
    reason: str  # why automatic starts are (not) allowed right now
    room: float | None = None  # pp5 a new run may plan its task for (its share of allowed_now)


def guard(
    activity: Activity,
    pause_text: str | None,  # PauseState.describe() when a pause is in force
    active: Sequence[ActiveRun],
    allowed_now: float | None,  # None: no plan (missing or stale readings, or not computed)
    resets_fresh: bool,
    max_concurrent: int,
    min_run_pct: float = MIN_RUN_PCT,
    auto_enabled: bool = True,
    while_active: bool = False,  # the user lets automatic runs go on while they work (ADR 0024)
    modes_block: str | None = None,  # quiet.ModeState.blocked: quiet hours or holiday mode block auto runs
    new_code: str | None = None,  # Surplus's own code is newer than this server: no new runs, no stops
) -> GuardDecision:
    if pause_text is not None:
        stops = tuple(Stop(r.id, ExitReason.PAUSED, pause_text) for r in active)
        return GuardDecision(stops, False, pause_text)
    auto = [r for r in active if r.trigger == "auto"]
    if activity.active and not while_active:
        detail = activity.reason or "you are active"
        if not resets_fresh:
            detail = f"{detail}, and no fresh readings to hold the hard stops"
            stops = tuple(Stop(r.id, ExitReason.USER_ACTIVE, detail) for r in auto)
            return GuardDecision(stops, False, f"kill switch: {detail}")
        held = f"kill switch: {detail}: no new automatic runs"
        # Running agents go on (ADR 0038), but quiet hours and an empty plan still end them.
        if auto and modes_block is not None:
            stops = tuple(Stop(r.id, ExitReason.PAUSED, modes_block) for r in auto)
            return GuardDecision(stops, False, f"{held}; {modes_block}")
        if auto and allowed_now is not None and allowed_now < PLAN_EMPTY_PCT:
            stops = tuple(Stop(r.id, ExitReason.BUDGET, PLAN_EMPTY) for r in auto)
            return GuardDecision(stops, False, f"{held}; {PLAN_EMPTY}")
        keep = "; running agents keep to their hard stops" if active else ""
        return GuardDecision((), False, held + keep)
    note = "you are active, and agents may run while you work; " if activity.active else ""
    if modes_block is not None:
        stops = tuple(Stop(r.id, ExitReason.PAUSED, modes_block) for r in auto)
        if not auto_enabled:
            return GuardDecision(
                stops, False, note + "automatic runs are off: runs start only when you press Run"
            )
        return GuardDecision(stops, False, note + modes_block)
    if auto and allowed_now is not None and allowed_now < PLAN_EMPTY_PCT:
        stops = tuple(Stop(r.id, ExitReason.BUDGET, PLAN_EMPTY) for r in auto)
        return GuardDecision(stops, False, note + PLAN_EMPTY)
    if not auto_enabled:
        return GuardDecision((), False, note + "automatic runs are off: runs start only when you press Run")
    if new_code is not None:
        return GuardDecision((), False, note + new_code)
    if not resets_fresh:
        return GuardDecision((), False, note + "no fresh reset times from Claude: waiting for a probe")
    if len(active) >= max_concurrent:
        running = "a run is in progress" if len(active) == 1 else f"{len(active)} runs are in progress"
        limit = "" if max_concurrent == 1 else f" (at most {max_concurrent} at once)"
        return GuardDecision((), False, note + running + limit)
    if allowed_now is None:
        return GuardDecision((), False, note + "no plan yet: waiting for readings with reset times")
    room = allowed_now / (len(active) + 1)
    if room < min_run_pct:
        share = "" if not active else f", shared by {len(active) + 1} runs"
        return GuardDecision(
            (), False, note + f"{allowed_now:.1f} pp allowed now{share}; a run needs {min_run_pct:.0f}"
        )
    share = "" if not active else f", {room:.1f} for a run next to {len(active)} running"
    return GuardDecision(
        (), True, note + f"{allowed_now:.1f} pp of the 5-hour window allowed now{share}", room
    )


def kept_going(activity: Activity, active: Sequence[ActiveRun], stops: Sequence[Stop]) -> tuple[int, ...]:
    """The runs, started by hand or automatically, whose agent works on while the user works too (T-023).

    Use from before a run started does not count: the user stays "active" for a while after it."""
    seen = activity.last_seen
    if not activity.active or seen is None:
        return ()
    stopped = {s.run_id for s in stops}
    return tuple(
        r.id
        for r in active
        if r.working_since is not None and seen >= r.working_since and r.id not in stopped
    )


BREAKER_FAILURES = 3  # plan §7.3: after 3 failed runs on a project, pause the project


@dataclass(frozen=True)
class FinishedRun:
    id: int
    failed: bool


def breaker_trips(
    recent: Sequence[FinishedRun], last_tripped_run: int | None, failures: int = BREAKER_FAILURES
) -> bool:
    """True when the project's `failures` most recent finished runs all failed and the newest of them is
    newer than the run that tripped the breaker last time (so resuming the project does not re-trip it
    until another run fails)."""
    newest = sorted(recent, key=lambda r: r.id, reverse=True)[:failures]
    if len(newest) < failures or not all(r.failed for r in newest):
        return False
    return last_tripped_run is None or newest[0].id > last_tripped_run
