"""Reset Watcher — pure scheduling logic (plan §2.3, §5.1).

Reset times are only ever *read* from Claude. This module decides when to read them again, rolls a reported
reset forward to project the next one, notices when Claude reports something different from what was
expected, and says when the schedule is running on guesses (no fresh reset time for > 1 h).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from surplus.domain.models import FIVE_HOUR, SEVEN_DAY, LimitReading, ReadingSource, bucket_period_hours

PROBE_INTERVAL = timedelta(minutes=15)
AFTER_RESET_DELAY = timedelta(minutes=3)
SHIFT_TOLERANCE = timedelta(minutes=5)
MAX_RESET_AGE = timedelta(hours=1)
# At most one message per hour, whatever happens to it (ADR 0040): it costs a little quota.
RESET_MESSAGE_EVERY = timedelta(hours=1)
PLAN_BUCKETS = (FIVE_HOUR, SEVEN_DAY)  # the plan needs both reset times


def project_reset(resets_at: datetime, bucket: str, now: datetime) -> datetime:
    """The next reset at or after `now`, projected as `last reported reset + k x period`."""
    period = timedelta(hours=bucket_period_hours(bucket))
    if resets_at > now:
        return resets_at
    k = (now - resets_at) // period + 1
    return resets_at + k * period


def weekly_windows(reports: Iterable[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """The weekly windows behind `(read at, reported reset)` pairs in reading order, oldest first, no overlap.

    Only weeks with a reported reset are returned; nothing is projected. A later report wins: when Claude
    moves the reset, the window before it ends where the new one starts. A reset that had already passed when
    it was read (an idle status line repeats old values) says nothing about the week it was read in.
    """
    windows: list[tuple[datetime, datetime]] = []
    for read_at, reset in reports:
        if reset <= read_at:
            continue
        start = reset - timedelta(days=7)
        while windows and windows[-1][0] >= start - SHIFT_TOLERANCE:
            windows.pop()  # the same window, read again, or one that this report replaces
        if windows and windows[-1][1] > start:
            windows[-1] = (windows[-1][0], start)
        windows.append((start, reset))
    return windows


def next_probe_at(
    now: datetime,
    last_probe_at: datetime | None,
    latest: Iterable[LimitReading],
    interval: timedelta = PROBE_INTERVAL,
) -> datetime:
    """Poll every `interval`, and additionally a few minutes after each expected reset."""
    if last_probe_at is None:
        return now
    candidates = [last_probe_at + interval]
    for r in latest:
        if r.resets_at is None:
            continue
        # A reset that has not been confirmed by a probe after it → probe a few minutes after it.
        confirm_at = r.resets_at + AFTER_RESET_DELAY
        if confirm_at > last_probe_at:
            candidates.append(confirm_at)
    return max(now, min(candidates))


@dataclass(frozen=True)
class ResetShift:
    bucket: str
    expected: datetime
    reported: datetime

    @property
    def delta(self) -> timedelta:
        return self.reported - self.expected


def detect_shifts(
    expected: Mapping[str, datetime],
    new_readings: Iterable[LimitReading],
    tolerance: timedelta = SHIFT_TOLERANCE,
) -> list[ResetShift]:
    """Readings whose reported reset differs from the projected one by more than `tolerance`."""
    shifts: list[ResetShift] = []
    for r in new_readings:
        if r.resets_at is None or r.bucket not in expected:
            continue
        exp = project_reset(expected[r.bucket], r.bucket, r.ts)
        if abs(r.resets_at - exp) > tolerance:
            shifts.append(ResetShift(r.bucket, exp, r.resets_at))
    return shifts


def expectations(latest: Iterable[LimitReading]) -> dict[str, datetime]:
    return {r.bucket: r.resets_at for r in latest if r.resets_at is not None}


def reset_times_fresh(last_reset_reading_at: datetime | None, now: datetime) -> bool:
    """False means agent runs must pause until a fresh reading arrives (plan §5.1)."""
    return last_reset_reading_at is not None and now - last_reset_reading_at <= MAX_RESET_AGE


def unreported_resets(latest: Iterable[LimitReading], probed_at: datetime | None) -> tuple[str, ...]:
    """The plan's buckets whose window ended without Claude reporting the next reset time (ADR 0040).

    After a reset (on schedule, or early because Claude reset the limits) no window is open until the next
    message, and the zero-quota probe can then report no reset time for the bucket, or leave the bucket out.
    `probed_at` is the last successful probe: an old reset time only counts as unreported when a probe a few
    minutes after it brought nothing newer. A manual reading never carries a reset time, so it proves nothing.
    """
    out = []
    for r in latest:
        if r.bucket not in PLAN_BUCKETS or r.source is ReadingSource.MANUAL:
            continue
        if r.resets_at is None or (probed_at is not None and r.resets_at + AFTER_RESET_DELAY <= probed_at):
            out.append(r.bucket)
    return tuple(sorted(out))


def reset_message_due(
    now: datetime,
    latest: Iterable[LimitReading],
    probed_at: datetime | None,
    last_message_at: datetime | None,
    weekly_target: float,
    every: timedelta = RESET_MESSAGE_EVERY,
) -> tuple[str, ...]:
    """The buckets one short message should make Claude report a reset time for; empty = send nothing.

    Nothing is sent within `every` of the previous message, or when the current week is already as full as
    the user wants it: no agent could use the new window, and the message could spend paid extra usage.
    """
    readings = list(latest)
    missing = unreported_resets(readings, probed_at)
    if not missing or (last_message_at is not None and now - last_message_at < every):
        return ()
    week = next((r for r in readings if r.bucket == SEVEN_DAY), None)
    if week is not None and week.used_pct >= weekly_target:
        week_is_over = week.resets_at is not None and week.resets_at <= now
        if not week_is_over:
            return ()
    return missing
