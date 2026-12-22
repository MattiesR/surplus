"""T-028 / ADR 0033: how much the invisible-usage filter (ADR 0027) improves the weekly cost coefficient.

The cost-fit simulator feeds synthetic logs, whole-percent readings and chat usage the logs cannot see into the
production cost fit, with and without the filter, and scores both against the known truth.
"""

from __future__ import annotations

import pytest

from surplus.simulator.cost_fit import CostFitScenario, format_table, simulate_cost_fit, summarise
from surplus.simulator.profiles import PROFILES, STRESS_PROFILES

ALL = {**PROFILES, **STRESS_PROFILES}
SEEDS = (1, 2, 3)
# Profiles with enough usage for the weekly fit to see something (light is ~5% of the week: a few ticks).
BUSY = ("heavy-weekday", "irregular", "deadline-weeks")


def test_is_deterministic_for_a_seed() -> None:
    sc = CostFitScenario(ALL["irregular"], chat_share=0.3, seed=4)
    assert simulate_cost_fit(sc) == simulate_cost_fit(sc)
    assert simulate_cost_fit(sc) != simulate_cost_fit(
        CostFitScenario(ALL["irregular"], chat_share=0.3, seed=5)
    )


@pytest.mark.parametrize("share", [0.15, 0.3, 0.5])
def test_chat_takes_its_share_of_the_profiles_usage(share: float) -> None:
    res = simulate_cost_fit(CostFitScenario(ALL["heavy-weekday"], chat_share=share, whole_percent=False))
    assert res.invisible_pct / (res.visible_pct + res.invisible_pct) == pytest.approx(share, rel=0.02)
    assert res.dirty_windows > 0


def test_rejects_an_impossible_chat_share() -> None:
    with pytest.raises(ValueError, match="chat_share"):
        simulate_cost_fit(CostFitScenario(ALL["light"], chat_share=1.0))


def test_exact_readings_with_the_breakdown_recover_the_truth() -> None:
    """The control: with unrounded readings the measured test removes every dirty window, and the fit is exact."""
    res = simulate_cost_fit(CostFitScenario(ALL["heavy-weekday"], chat_share=0.3, whole_percent=False))
    assert res.dropped_dirty == res.dirty_windows and res.dropped_clean == 0
    assert res.filtered.cost_ratio == pytest.approx(1.0, abs=1e-6)
    assert res.plain.cost_ratio is not None and res.plain.cost_ratio > 1.15


@pytest.mark.parametrize("name", BUSY)
def test_without_chat_the_filter_changes_nothing(name: str) -> None:
    cell = summarise(ALL[name], 0.0, True, SEEDS)
    assert cell.plain.mean_abs_error is not None and cell.plain.mean_abs_error < 0.05
    assert cell.filtered.mean_ratio == pytest.approx(cell.plain.mean_ratio, abs=0.01)


@pytest.mark.parametrize("name", BUSY)
def test_filter_removes_a_good_part_of_the_bias_with_the_breakdown(name: str) -> None:
    """Chat is 30% of usage: the plain fit over-estimates by about a quarter, the filter halves that."""
    cell = summarise(ALL[name], 0.3, True, SEEDS)
    assert cell.plain.mean_ratio is not None and cell.plain.mean_ratio > 1.15
    assert cell.improvement is not None and cell.improvement > 0.3, format_table([cell])


@pytest.mark.parametrize("name", BUSY)
def test_residual_test_alone_helps_a_little_and_never_hurts(name: str) -> None:
    """Model-scoped weekly buckets have no surface breakdown: only the one-sided residual test runs."""
    cell = summarise(ALL[name], 0.3, False, SEEDS)
    assert cell.improvement is not None and cell.improvement > 0.0, format_table([cell])


@pytest.mark.parametrize("name", sorted(ALL))
@pytest.mark.parametrize("surfaces", [True, False])
def test_filter_stays_on_the_safe_side(name: str, surfaces: bool) -> None:
    """One-sided trimming may lower the coefficient (ADR 0027). On average it never goes below the truth, and
    it never drops a window without invisible usage."""
    cell = summarise(ALL[name], 0.3, surfaces, SEEDS)
    assert cell.filtered.mean_ratio is not None and cell.filtered.mean_ratio >= 1.0, format_table([cell])
    assert cell.filtered.worst_under is not None and cell.filtered.worst_under >= 0.95
    assert sum(r.dropped_clean for r in cell.results) == 0


def test_whole_percent_15_min_windows_are_too_noisy_to_trust() -> None:
    """The finding behind ADR 0033: consecutive 15-min readings rise by 0-1 whole percent of the week, so the
    rounding swamps the signal and every weekly fit is low_confidence, filter or not."""
    for name in sorted(ALL):
        cell = summarise(ALL[name], 0.3, True, (1,))
        assert cell.plain.low_confidence == 1 and cell.filtered.low_confidence == 1
        assert cell.filtered.mean_r2 is not None and cell.filtered.mean_r2 < 0.3


@pytest.mark.parametrize("name", ["heavy-weekday", "deadline-weeks"])
def test_with_3_hour_windows_the_filter_decides_the_fit(name: str) -> None:
    """With readings 3 h apart the clean fit is trustworthy. Chat then wrecks R² and the coefficient; the
    filter takes most of that back."""
    clean = summarise(ALL[name], 0.0, True, SEEDS, reading_every=12)
    assert clean.plain.low_confidence == 0
    dirty = summarise(ALL[name], 0.5, True, SEEDS, reading_every=12)
    assert dirty.plain.mean_ratio is not None and dirty.plain.mean_ratio > 1.5
    assert dirty.filtered.mean_abs_error is not None and dirty.filtered.mean_abs_error < 0.1
    assert dirty.filtered.mean_r2 is not None and dirty.plain.mean_r2 is not None
    assert dirty.filtered.mean_r2 > dirty.plain.mean_r2 + 0.15


def test_table_lists_every_cell() -> None:
    cells = [summarise(ALL["irregular"], s, True, (1,)) for s in (0.0, 0.3)]
    table = format_table(cells).splitlines()
    assert len(table) == 4
    assert "error removed" in table[0]
    assert table[2].startswith("irregular") and table[3].split()[1] == "30%"


def test_cli_simulate_cost_fit() -> None:
    from typer.testing import CliRunner

    from surplus.cli import app

    out = CliRunner().invoke(
        app, ["simulate-cost-fit", "--profile", "irregular", "--chat-share", "0.3", "--seeds", "1"]
    )
    assert out.exit_code == 0, out.output
    assert "irregular" in out.output and "error removed" in out.output
    assert CliRunner().invoke(app, ["simulate-cost-fit", "--profile", "nope"]).exit_code != 0
    assert CliRunner().invoke(app, ["simulate-cost-fit", "--chat-share", "x"]).exit_code != 0
    assert CliRunner().invoke(app, ["simulate-cost-fit", "--chat-share", "0.95"]).exit_code != 0
