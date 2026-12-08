"""User preferences in the `setting` table (plan §16), edited from the dashboard, the API or the CLI."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy.orm import Session

from surplus.clock import ensure_utc
from surplus.db.models import SettingRow
from surplus.optimizer.budget import DEFAULT_WEEKLY_TARGET, MIN_WEEKLY_TARGET
from surplus.optimizer.quiet import Holiday
from surplus.predictor.template import WorkingHours, parse_working_hours

WORKING_HOURS_KEY = "working_hours"


def get_working_hours(session: Session) -> WorkingHours | None:
    row = session.get(SettingRow, WORKING_HOURS_KEY)
    if row is None:
        return None
    spec = json.loads(row.value_json)
    try:
        return parse_working_hours(spec) if spec else None
    except ValueError:
        return None  # an old or hand-edited value that no longer parses: no template (the safe side)


def set_working_hours(session: Session, spec: str | None) -> WorkingHours | None:
    """Validate and store; None or "" removes the template."""
    hours = parse_working_hours(spec) if spec and spec.strip() else None
    row = session.get(SettingRow, WORKING_HOURS_KEY)
    if hours is None:
        if row is not None:
            session.delete(row)
            session.flush()
        return None
    value = json.dumps(hours.spec)
    if row is None:
        session.add(SettingRow(key=WORKING_HOURS_KEY, value_json=value))
    else:
        row.value_json = value
    return hours


AUTO_RUNS_KEY = "auto_runs"


def auto_runs_enabled(session: Session) -> bool:
    """Automatic runs are opt-in (ADR 0017): off unless the user turned them on."""
    row = session.get(SettingRow, AUTO_RUNS_KEY)
    return bool(row is not None and json.loads(row.value_json) is True)


def set_auto_runs(session: Session, enabled: bool) -> bool:
    row = session.get(SettingRow, AUTO_RUNS_KEY)
    if row is None:
        session.add(SettingRow(key=AUTO_RUNS_KEY, value_json=json.dumps(enabled)))
    else:
        row.value_json = json.dumps(enabled)
    return enabled


WEEKLY_TARGET_KEY = "weekly_target"


def weekly_target(session: Session) -> float:
    """How full the week may end, in % (ADR 0021): 90 by default; above 90 only in the last 48 hours."""
    row = session.get(SettingRow, WEEKLY_TARGET_KEY)
    if row is None:
        return DEFAULT_WEEKLY_TARGET
    try:
        value = float(json.loads(row.value_json))
    except (TypeError, ValueError):
        return DEFAULT_WEEKLY_TARGET
    return value if MIN_WEEKLY_TARGET <= value <= 100 else DEFAULT_WEEKLY_TARGET


def set_weekly_target(session: Session, target: float) -> float:
    if not (MIN_WEEKLY_TARGET <= target <= 100):
        raise ValueError(f"the weekly target must be within {MIN_WEEKLY_TARGET:.0f}..100")
    value = json.dumps(round(float(target), 1))
    row = session.get(SettingRow, WEEKLY_TARGET_KEY)
    if row is None:
        session.add(SettingRow(key=WEEKLY_TARGET_KEY, value_json=value))
    else:
        row.value_json = value
    return round(float(target), 1)


QUIET_HOURS_KEY = "quiet_hours"


def get_quiet_hours(session: Session) -> WorkingHours | None:
    """When automatic runs must not run (ADR 0023); same format as working hours."""
    row = session.get(SettingRow, QUIET_HOURS_KEY)
    if row is None:
        return None
    spec = json.loads(row.value_json)
    try:
        return parse_working_hours(spec) if spec else None
    except ValueError:
        # A value that no longer parses: treat the whole week as quiet (the safe side) rather than none.
        return parse_working_hours("mon-sun 00:00-24:00")


def set_quiet_hours(session: Session, spec: str | None) -> WorkingHours | None:
    """Validate and store; None or "" removes quiet hours."""
    hours = parse_working_hours(spec) if spec and spec.strip() else None
    row = session.get(SettingRow, QUIET_HOURS_KEY)
    if hours is None:
        if row is not None:
            session.delete(row)
            session.flush()
        return None
    value = json.dumps(hours.spec)
    if row is None:
        session.add(SettingRow(key=QUIET_HOURS_KEY, value_json=value))
    else:
        row.value_json = value
    return hours


HOLIDAY_KEY = "holiday"


def get_holiday(session: Session, now: datetime) -> Holiday | None:
    """The current or upcoming holiday (ADR 0023); one that is over counts as none."""
    row = session.get(SettingRow, HOLIDAY_KEY)
    if row is None:
        return None
    try:
        data = json.loads(row.value_json)
        holiday = Holiday(
            start=ensure_utc(datetime.fromisoformat(data["start"])),
            end=ensure_utc(datetime.fromisoformat(data["end"])),
            allow_runs=data.get("allow_runs") is True,
        )
    except (KeyError, TypeError, ValueError):
        return None
    return None if holiday.over(now) else holiday


def set_holiday(session: Session, holiday: Holiday) -> Holiday:
    value = json.dumps(
        {"start": holiday.start.isoformat(), "end": holiday.end.isoformat(), "allow_runs": holiday.allow_runs}
    )
    row = session.get(SettingRow, HOLIDAY_KEY)
    if row is None:
        session.add(SettingRow(key=HOLIDAY_KEY, value_json=value))
    else:
        row.value_json = value
    return holiday


def clear_holiday(session: Session) -> bool:
    row = session.get(SettingRow, HOLIDAY_KEY)
    if row is None:
        return False
    session.delete(row)
    session.flush()
    return True
