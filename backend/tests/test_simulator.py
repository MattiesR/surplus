"""The simulator (plan §13, Phase 4 DoD): 0 user-blocked incidents across 3 profiles x 4 weeks, and at least
75% utilisation for the light user. "CI fails if a known profile produces any incident."
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from surplus.optimizer.budget import BudgetConfig, usage_trend
from surplus.simulator.engine import WEEKLY_RESET, SimConfig, simulate
from surplus.simulator.profiles import PROFILES, SLOT, Profile


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_profile_has_no_user_blocked_incidents(name: str) -> None:
    res = simulate(PROFILES[name], SimConfig(weeks=4))
    assert len(res.weeks) == 4
    assert res.incidents == [], res.summary()
    assert res.runs > 0  # agents did work: an idle optimizer would pass trivially
    if name == "light":
        assert res.utilisation >= 0.75, res.summary()


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_weekly_target_100_fills_the_week_without_incidents(name: str) -> None:
    """ADR 0021: with target 100 the week ends fuller than with 90, and the user is still never blocked."""
    full = simulate(PROFILES[name], SimConfig(weeks=4, budget=BudgetConfig.for_target(100)))
    base = simulate(PROFILES[name], SimConfig(weeks=4))
    assert full.incidents == [], full.summary()
    assert full.utilisation >= base.utilisation
    assert all(w.total_pct <= 100 for w in full.weeks)
    if name == "light":
        assert full.utilisation >= 0.97, full.summary()


def test_more_seeds_stay_clean() -> None:
    for name, profile in PROFILES.items():
        for seed in (2, 3):
            res = simulate(profile, SimConfig(weeks=2, seed=seed))
            assert res.incidents == [], f"{name} seed {seed}: {res.summary()}"
            full = simulate(profile, SimConfig(weeks=2, seed=seed, budget=BudgetConfig.for_target(100)))
            assert full.incidents == [], f"{name} seed {seed}, target 100: {full.summary()}"


def test_sudden_change_of_habits_is_caught_by_the_weekly_trend() -> None:
    """Three light weeks, then a heavy one the forecast has never seen (ADR 0012, trend correction)."""
    light, heavy = PROFILES["light"], PROFILES["heavy-weekday"]

    def switch(start: datetime, n: int, rng: random.Random) -> list[float]:
        cut = int((WEEKLY_RESET - start) / SLOT)
        a = light.generate(start, n, random.Random(1))
        b = heavy.generate(start, n, random.Random(2))
        return a[:cut] + b[cut:]

    res = simulate(Profile("light-then-heavy", "", switch), SimConfig(weeks=2))
    assert res.incidents == [], res.summary()


def test_running_agents_keep_working_when_the_user_comes_back() -> None:
    """ADR 0038: the user's activity only blocks new starts; a running agent keeps to its absolute hard
    stop, and the user is still never blocked."""
    res = simulate(PROFILES["heavy-weekday"], SimConfig(weeks=1))
    assert res.runs_through_activity > 0  # the user came back during runs, and the runs went on
    assert res.incidents == [], res.summary()


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_parallel_runs_while_active_at_target_100_stay_clean(name: str) -> None:
    """ADR 0024: up to 4 runs at once that keep going while the user works, with the week's target at 100."""
    cfg = SimConfig(weeks=4, budget=BudgetConfig.for_target(100), parallel=4, while_active=True)
    res = simulate(PROFILES[name], cfg)
    assert res.incidents == [], res.summary()
    assert res.runs_through_activity > 0 and res.runs > 0
    base = simulate(PROFILES[name], SimConfig(weeks=4, budget=BudgetConfig.for_target(100)))
    assert res.utilisation >= base.utilisation - 0.005, (res.summary(), base.summary())


def test_parallel_runs_regression_seed() -> None:
    """With the old 0.15 sweep floor, two runs at once blocked the irregular user 30 minutes before the reset
    of seed 3 (they used the plan's room sooner, the user worked unpredicted). 0.20 keeps it clean."""
    for parallel, while_active in ((2, False), (2, True)):
        cfg = SimConfig(
            weeks=2, seed=3, budget=BudgetConfig.for_target(100), parallel=parallel, while_active=while_active
        )
        res = simulate(PROFILES["irregular"], cfg)
        assert res.incidents == [], res.summary()


@pytest.mark.parametrize("seed", [19, 20, 21])
def test_an_unexpected_session_before_the_reset_is_not_blocked(seed: int) -> None:
    """ADR 0046: the irregular user starts 2-3 h before the weekly reset, at an hour the forecast has hardly
    seen. Four runs that share the window took the room the forecast released slot by slot, and the user was
    blocked in the last 15 minutes. Their pace is now kept free; without it the gap is still there."""
    cfg = SimConfig(weeks=2, seed=seed, budget=BudgetConfig.for_target(100), parallel=4, while_active=True)
    res, blind = (simulate(PROFILES["irregular"], replace(cfg, session_pace=on)) for on in (True, False))
    assert res.incidents == [], res.summary()
    assert len(blind.incidents) == 1, blind.summary()  # the seed still tests something
    assert res.utilisation > blind.utilisation - 0.01


def test_while_active_helps_the_busy_user() -> None:
    """The heavy weekday user leaves most room during their own hours: sharing it fills the week fuller.
    The gain is under 1 pp of the week since runs already going no longer stop either way (ADR 0038)."""
    t100 = BudgetConfig.for_target(100)
    held = simulate(PROFILES["heavy-weekday"], SimConfig(weeks=2, budget=t100))
    shared = simulate(PROFILES["heavy-weekday"], SimConfig(weeks=2, budget=t100, while_active=True))
    assert shared.incidents == [] and shared.utilisation > held.utilisation + 0.005


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_balanced_forecast_stays_clean(name: str) -> None:
    """ADR 0025: the balanced forecast (P75 of past weeks, also for the trend) with 2 runs at once that keep
    going while the user works, at target 100."""
    cfg = SimConfig(
        weeks=4, budget=BudgetConfig.for_target(100), parallel=2, while_active=True, need_quantile=0.75
    )
    res = simulate(PROFILES[name], cfg)
    assert res.incidents == [], res.summary()
    assert res.runs > 0


CLOSED_EVENINGS = "mon-sun 18:00-24:00; mon-sun 00:00-08:00"


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_planning_around_quiet_hours_fills_the_week_without_incidents(name: str) -> None:
    """ADR 0043: 14 h a day closed. A planner that knows it uses the open hours; one that does not keeps
    planning work into the closed ones and loses it."""
    t100 = BudgetConfig.for_target(100)
    cfg = SimConfig(weeks=2, budget=t100, quiet_hours=CLOSED_EVENINGS)
    aware, unaware = simulate(PROFILES[name], cfg), simulate(PROFILES[name], replace(cfg, plan_quiet=False))
    assert aware.incidents == [], aware.summary()
    assert aware.utilisation > unaware.utilisation + 0.03, (aware.summary(), unaware.summary())
    busy = simulate(PROFILES[name], replace(cfg, parallel=4, while_active=True))
    assert busy.incidents == [], busy.summary()


@pytest.mark.parametrize("name", sorted(PROFILES))
def test_an_early_sweep_fills_a_week_that_ends_closed(name: str) -> None:
    """ADR 0047: agents may not work in the last 48 h before the Wednesday reset. A sweep that starts earlier
    still gets the week fuller than one that waits for those 48 h, and nobody is blocked. With 4 runs at once
    the irregular user is blocked for one slot on a Friday, five days before the reset, with either sweep (the
    known gap in ADR 0043): there the early sweep must not add anything."""
    t100 = BudgetConfig.for_target(100)
    waits = replace(t100, sweep_open=timedelta(0))
    cfg = SimConfig(weeks=2, budget=t100, quiet_hours="mon 20-24; tue 0-24; wed 0-24")
    early, late = simulate(PROFILES[name], cfg), simulate(PROFILES[name], replace(cfg, budget=waits))
    assert early.incidents == [], early.summary()
    assert early.utilisation > late.utilisation + 0.01, (early.summary(), late.summary())
    four = replace(cfg, parallel=4, while_active=True)
    busy, busy_late = simulate(PROFILES[name], four), simulate(PROFILES[name], replace(four, budget=waits))
    assert busy.incidents == busy_late.incidents, busy.summary()
    assert all(i.bucket == "five_hour" for i in busy.incidents)


def test_no_agent_work_when_every_hour_is_quiet() -> None:
    res = simulate(PROFILES["light"], SimConfig(weeks=1, quiet_hours="mon-sun 0-24"))
    assert res.runs == 0 and sum(w.agent_pct for w in res.weeks) == 0


def test_usage_trend() -> None:
    assert usage_trend(0, 0) == 1
    assert usage_trend(5, 10) == 1  # quieter than forecast: never lowers the forecast
    assert usage_trend(28, 2) == pytest.approx(30 / 4)
    assert usage_trend(1, 0) == pytest.approx(1.5)  # smoothing keeps the first hours calm


def test_cli_simulate_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from surplus.cli import app

    out = CliRunner().invoke(app, ["simulate", "--profile", "light", "--weeks", "1"])
    assert out.exit_code == 0, out.output
    assert "0 user-blocked incidents" in out.output and "week of" in out.output
    bad = CliRunner().invoke(app, ["simulate", "--profile", "nope"])
    assert bad.exit_code != 0
    assert CliRunner().invoke(app, ["simulate", "--quiet-hours", "nights"]).exit_code != 0


@pytest.mark.parametrize("name", ["light", "irregular"])
def test_cold_start_with_a_working_hours_template_stays_safe(name: str) -> None:
    """No history at all, only the template; for the irregular user it is wrong (they work evenings)."""
    res = simulate(PROFILES[name], SimConfig(weeks=2, warmup_weeks=0, working_hours="mon-fri 09-18"))
    assert res.incidents == [], res.summary()
    assert res.runs > 0
