"""Quiet hours and holiday mode (plan §7.3; ADR 0030) — pure.

- **Quiet hours:** a weekly schedule in local time (same format as working hours, e.g. ``"mon-sun 22:00-24:00;
  mon-sun 00:00-07:00"``). Inside it no automatic run starts and automatic runs that are going wrap up.
- **Holiday mode:** a date range with a choice. ``allow_runs=False`` (the default) blocks automatic starts for
  the whole range, like quiet hours around the clock. ``allow_runs=True`` lets automatic runs start at any
  time of day while you are away, quiet hours included; every other rule (opt-in, kill switch, plan, hard
  stops) still applies.

Runs the user starts by hand are never affected: these modes are about what Surplus does on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from surplus.clock import ensure_utc
from surplus.predictor.baseline import SLOTS_PER_WEEK, hour_of_week, slot_floor
from surplus.predictor.template import WorkingHours

SLOT = timedelta(minutes=15)


@dataclass(frozen=True)
class Holiday:
    start: datetime  # UTC, inclusive
    end: datetime  # UTC, exclusive
    allow_runs: bool  # False: no automatic runs; True: automatic runs at any hour (quiet hours do not apply)

    def active(self, now: datetime) -> bool:
        return ensure_utc(self.start) <= ensure_utc(now) < ensure_utc(self.end)

    def over(self, now: datetime) -> bool:
        return ensure_utc(now) >= ensure_utc(self.end)


@dataclass(frozen=True)
class ModeState:
    blocked: str | None  # why automatic starts are blocked now; None = these modes allow them
    quiet_now: bool  # the current slot is inside quiet hours (even when holiday mode overrides it)
    quiet_until: datetime | None  # UTC end of the current quiet stretch; None when not quiet or always quiet
    holiday_now: bool


def _local(ts: datetime, tz: tzinfo) -> str:
    return f"{ensure_utc(ts).astimezone(tz):%a %H:%M}"


def quiet_until(now: datetime, tz: tzinfo, quiet: WorkingHours) -> datetime | None:
    """The first slot boundary after `now` that is outside quiet hours; None if `now` is not quiet or every
    slot of the week is quiet."""
    t = slot_floor(now)
    if hour_of_week(t, tz) not in quiet.busy:
        return None
    for _ in range(SLOTS_PER_WEEK + 8):  # +8: a DST change can shift the walk by an hour or two
        t += SLOT
        if hour_of_week(t, tz) not in quiet.busy:
            return t
    return None


def check_modes(now: datetime, tz: tzinfo, quiet: WorkingHours | None, holiday: Holiday | None) -> ModeState:
    on_holiday = holiday is not None and holiday.active(now)
    is_quiet = quiet is not None and hour_of_week(slot_floor(now), tz) in quiet.busy
    until = quiet_until(now, tz, quiet) if quiet is not None and is_quiet else None
    blocked: str | None = None
    if holiday is not None and on_holiday:
        if not holiday.allow_runs:
            blocked = f"holiday mode until {_local(holiday.end, tz)}: no automatic runs"
    elif is_quiet:
        when = f"until {_local(until, tz)}" if until else "all week"
        blocked = f"quiet hours {when}: no automatic runs"
    return ModeState(blocked, is_quiet, until, on_holiday)


QUIET_LABEL = "quiet hours"
HOLIDAY_LABEL = "holiday mode"


@dataclass(frozen=True)
class BlockedSpan:
    """A stretch in which no automatic run may work."""

    start: datetime  # UTC, inclusive
    end: datetime  # UTC, exclusive
    why: str  # QUIET_LABEL or HOLIDAY_LABEL


def _blocked_by(at: datetime, tz: tzinfo, quiet: WorkingHours | None, holiday: Holiday | None) -> str | None:
    """The rule of `check_modes`, without its texts."""
    if holiday is not None and holiday.active(at):
        return None if holiday.allow_runs else HOLIDAY_LABEL
    if quiet is not None and hour_of_week(slot_floor(at), tz) in quiet.busy:
        return QUIET_LABEL
    return None


def blocked_spans(
    now: datetime, until: datetime, tz: tzinfo, quiet: WorkingHours | None, holiday: Holiday | None
) -> tuple[BlockedSpan, ...]:
    """When automatic runs are blocked in [now, until), in order, for the planner (ADR 0041). Slot by slot in
    local time, so DST changes are followed; holidays start and end at local midnight, a slot boundary."""
    if quiet is None and holiday is None:
        return ()
    out: list[BlockedSpan] = []
    t, until = ensure_utc(now), ensure_utc(until)
    while t < until:
        end = min(slot_floor(t) + SLOT, until)
        why = _blocked_by(t, tz, quiet, holiday)
        if why is not None:
            if out and out[-1].end == t and out[-1].why == why:
                out[-1] = BlockedSpan(out[-1].start, end, why)
            else:
                out.append(BlockedSpan(t, end, why))
        t = end
    return tuple(out)


MAX_HOLIDAY_DAYS = 92


def holiday_from_dates(first: date, last: date, allow_runs: bool, tz: tzinfo, now: datetime) -> Holiday:
    """A holiday from local midnight of `first` to the end of `last` (both days included)."""
    if last < first:
        raise ValueError("the holiday must end on or after its first day")
    if (last - first).days + 1 > MAX_HOLIDAY_DAYS:
        raise ValueError(f"a holiday lasts at most {MAX_HOLIDAY_DAYS} days")
    start = datetime.combine(first, time(0), tzinfo=tz).astimezone(UTC)
    end = datetime.combine(last + timedelta(days=1), time(0), tzinfo=tz).astimezone(UTC)
    if end <= ensure_utc(now):
        raise ValueError("that holiday is already over")
    return Holiday(start, end, allow_runs)
