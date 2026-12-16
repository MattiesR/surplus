"""Synthetic user profiles for the simulator (plan §13): demand in pp of the 5-hour window per 15-min slot.

Deterministic for a seed. Each profile is a generator over the whole horizon, so stateful behaviour
(sessions that last a while) is easy to express.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

SLOT = timedelta(minutes=15)


@dataclass(frozen=True)
class Profile:
    name: str
    description: str
    generate: Callable[[datetime, int, random.Random], list[float]]  # (start, slots, rng) -> pp5 per slot


def _light(start: datetime, slots: int, rng: random.Random) -> list[float]:
    out = []
    for i in range(slots):
        ts = start + i * SLOT
        busy = ts.weekday() < 5 and 9 <= ts.hour < 17 and rng.random() < 0.35
        out.append(rng.uniform(0.5, 1.5) if busy else 0.0)
    return out


def _heavy_weekday(start: datetime, slots: int, rng: random.Random) -> list[float]:
    out = []
    for i in range(slots):
        ts = start + i * SLOT
        busy = ts.weekday() < 5 and 8 <= ts.hour < 20 and rng.random() < 0.8
        out.append(rng.uniform(2.0, 5.0) if busy else 0.0)
    return out


def _irregular(start: datetime, slots: int, rng: random.Random) -> list[float]:
    """Evenings and weekends: one or two sessions a day, 1-3 h long, starting between 18:00 and 23:00
    on weekdays and any time from 09:00 on weekends."""
    out = [0.0] * slots
    day = 0
    while day * 96 < slots:
        day_start = start + timedelta(days=day)
        weekend = day_start.weekday() >= 5
        for _ in range(rng.choice((1, 1, 2))):
            hour = rng.uniform(9, 22) if weekend else rng.uniform(18, 23)
            first = day * 96 + int(hour * 4)
            for k in range(first, min(slots, first + rng.randint(4, 12))):
                out[k] += rng.uniform(1.0, 4.0)
        day += 1
    return out


def _deadline_weeks(start: datetime, slots: int, rng: random.Random) -> list[float]:
    """Like this machine's user (ADR 0025): busy weekdays (~30-45% of the week), and in about one week in
    three a deadline that fills the last two days before the Wednesday 20:00 reset (~85-100% of that week).
    The hard case for a forecast that learns from past weeks: the heavy part comes at the end."""
    out = []
    deadline = False
    for i in range(slots):
        ts = start + i * SLOT
        if (ts.weekday() == 2 and ts.hour == 20 and ts.minute == 0) or i == 0:
            deadline = rng.random() < 0.34
        to_reset = (2 - ts.weekday()) % 7 * 24 + (20 - ts.hour) - ts.minute / 60
        if deadline and 0 < to_reset <= 48 and 8 <= ts.hour < 23:
            out.append(rng.uniform(4.0, 6.0) if rng.random() < 0.9 else 0.0)
            continue
        busy = ts.weekday() < 5 and 9 <= ts.hour < 18 and rng.random() < 0.5
        evening = 19 <= ts.hour < 23 and rng.random() < 0.15
        out.append(rng.uniform(2.0, 5.0) if busy else rng.uniform(1.0, 3.0) if evening else 0.0)
    return out


PROFILES: dict[str, Profile] = {
    p.name: p
    for p in (
        Profile("light", "weekdays 09-17, short bursts, ~6% of the week", _light),
        Profile("heavy-weekday", "weekdays 08-20, nearly continuous, ~65% of the week", _heavy_weekday),
        Profile("irregular", "evenings and weekends in 1-3 h sessions, ~20% of the week", _irregular),
    )
}

# Profiles that show a trade-off rather than a contract: no forecast from past weeks can see an unannounced
# deadline coming, so agent spend earlier in such a week can leave the user short (ADR 0025). Reported by
# `surplus simulate --profile deadline-weeks`, not held to 0 incidents.
STRESS_PROFILES: dict[str, Profile] = {
    p.name: p
    for p in (
        Profile(
            "deadline-weeks",
            "busy weekdays (~40%), and one week in three a 2-day deadline before the reset (~90%)",
            _deadline_weeks,
        ),
    )
}
