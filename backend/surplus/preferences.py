"""User preferences in the `setting` table (plan §16), edited from the dashboard, the API or the CLI."""

from __future__ import annotations

import json
from collections.abc import Collection
from datetime import date, datetime, timedelta
from typing import Literal, get_args

from sqlalchemy.orm import Session

from surplus.clock import ensure_utc
from surplus.db.models import SettingRow
from surplus.optimizer.budget import DEFAULT_WEEKLY_TARGET, MIN_WEEKLY_TARGET
from surplus.optimizer.quiet import Holiday
from surplus.phone import valid_host
from surplus.predictor.context import (
    MAX_DAYS_OFF,
    BusySpan,
    Calendar,
    day_ranges,
    merge_spans,
)
from surplus.predictor.promotion import ForecastModel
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
    """How full the week may end, in % (ADR 0021): 90 by default; above 90 only in the end-of-week sweep
    (the last 48 hours, or earlier when most of those are closed: ADR 0047)."""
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


RUN_WHILE_ACTIVE_KEY = "run_while_active"


def run_while_active(session: Session) -> bool:
    """Automatic runs go on while the user works (ADR 0024): off unless the user turned it on."""
    row = session.get(SettingRow, RUN_WHILE_ACTIVE_KEY)
    return bool(row is not None and json.loads(row.value_json) is True)


def set_run_while_active(session: Session, enabled: bool) -> bool:
    row = session.get(SettingRow, RUN_WHILE_ACTIVE_KEY)
    if row is None:
        session.add(SettingRow(key=RUN_WHILE_ACTIVE_KEY, value_json=json.dumps(enabled)))
    else:
        row.value_json = json.dumps(enabled)
    return enabled


RESET_MESSAGE_KEY = "reset_message"


def reset_message_enabled(session: Session) -> bool:
    """May Surplus send one short message when Claude reports no reset time after a reset (ADR 0040)? On
    unless the user turned it off; it only ever happens for automatic runs, which are opt-in themselves."""
    row = session.get(SettingRow, RESET_MESSAGE_KEY)
    return row is None or json.loads(row.value_json) is True


def set_reset_message(session: Session, enabled: bool) -> bool:
    session.merge(SettingRow(key=RESET_MESSAGE_KEY, value_json=json.dumps(enabled)))
    return enabled


RESET_MESSAGE_LAST_KEY = "reset_message_last"


def last_reset_message(session: Session) -> tuple[datetime | None, str | None]:
    """When the last such message was sent, and what went wrong with it (None: it worked)."""
    row = session.get(SettingRow, RESET_MESSAGE_LAST_KEY)
    if row is None:
        return None, None
    data = json.loads(row.value_json)
    return ensure_utc(datetime.fromisoformat(data["at"])), data.get("error")


def set_last_reset_message(session: Session, at: datetime, error: str | None = None) -> None:
    value = json.dumps({"at": at.isoformat(), "error": error})
    session.merge(SettingRow(key=RESET_MESSAGE_LAST_KEY, value_json=value))


PARALLEL_RUNS_KEY = "parallel_runs"
MAX_PARALLEL_RUNS = 4  # each run is a container with 2 CPUs and 4 GB; parallel runs share one budget


def parallel_runs(session: Session, default: int = 1) -> int:
    """How many runs (manual and automatic) may work at once (ADR 0024)."""
    row = session.get(SettingRow, PARALLEL_RUNS_KEY)
    if row is None:
        return default
    try:
        value = int(json.loads(row.value_json))
    except (TypeError, ValueError):
        return default
    return value if 1 <= value <= MAX_PARALLEL_RUNS else default


def set_parallel_runs(session: Session, n: int) -> int:
    if not (1 <= n <= MAX_PARALLEL_RUNS):
        raise ValueError(f"parallel runs must be within 1..{MAX_PARALLEL_RUNS}")
    row = session.get(SettingRow, PARALLEL_RUNS_KEY)
    if row is None:
        session.add(SettingRow(key=PARALLEL_RUNS_KEY, value_json=json.dumps(n)))
    else:
        row.value_json = json.dumps(n)
    return n


FORECAST_RISK_KEY = "forecast_risk"
ForecastRisk = Literal["cautious", "balanced", "aggressive"]
# The quantile of past same stretches that stands for the user's need (ADR 0025); None = span_need's default
# (the busiest past week until 10 weeks, then P90).
RISK_QUANTILE: dict[str, float | None] = {"cautious": None, "balanced": 0.75, "aggressive": 0.5}


def forecast_risk(session: Session) -> ForecastRisk:
    """How the user's own need is forecast (ADR 0025): cautious unless the user chose otherwise."""
    row = session.get(SettingRow, FORECAST_RISK_KEY)
    if row is None:
        return "cautious"
    try:
        value = json.loads(row.value_json)
    except ValueError:
        return "cautious"
    for risk in get_args(ForecastRisk):
        if value == risk:
            return risk  # type: ignore[no-any-return]
    return "cautious"


def set_forecast_risk(session: Session, risk: str) -> ForecastRisk:
    for choice in get_args(ForecastRisk):
        if risk == choice:
            row = session.get(SettingRow, FORECAST_RISK_KEY)
            if row is None:
                session.add(SettingRow(key=FORECAST_RISK_KEY, value_json=json.dumps(choice)))
            else:
                row.value_json = json.dumps(choice)
            return choice  # type: ignore[no-any-return]
    raise ValueError(f"forecast risk must be one of {', '.join(get_args(ForecastRisk))}")


FORECAST_MODEL_KEY = "forecast_model"


def forecast_model(session: Session) -> ForecastModel:
    """The near-term forecast model the user chose (ADR 0029): v1 unless v2 was promoted by hand."""
    row = session.get(SettingRow, FORECAST_MODEL_KEY)
    if row is None:
        return ForecastModel.V1
    try:
        return ForecastModel(json.loads(row.value_json))
    except (TypeError, ValueError):
        return ForecastModel.V1  # an unknown or hand-edited value: the live baseline (the safe side)


def set_forecast_model(session: Session, model: ForecastModel) -> ForecastModel:
    """Store the choice. Callers check the promotion gate before storing v2; the plan checks it again."""
    value = json.dumps(model.value)
    row = session.get(SettingRow, FORECAST_MODEL_KEY)
    if row is None:
        session.add(SettingRow(key=FORECAST_MODEL_KEY, value_json=value))
    else:
        row.value_json = value
    return model


QUIET_HOURS_KEY = "quiet_hours"


def get_quiet_hours(session: Session) -> WorkingHours | None:
    """When automatic runs must not run (ADR 0030); same format as working hours."""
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
    """The current or upcoming holiday (ADR 0030); one that is over counts as none."""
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


CALENDAR_SCORED_KEY = "calendar_scored"


def calendar_scored(session: Session) -> str | None:
    """The fingerprint of the calendar the latest backtest scored v2 with (ADR 0048); None = without one."""
    row = session.get(SettingRow, CALENDAR_SCORED_KEY)
    value = json.loads(row.value_json) if row is not None else None
    return value if isinstance(value, str) else None


def set_calendar_scored(session: Session, fingerprint: str | None) -> None:
    session.merge(SettingRow(key=CALENDAR_SCORED_KEY, value_json=json.dumps(fingerprint)))


PHONE_HOST_KEY = "phone_host"


def get_phone_host(session: Session) -> str | None:
    """The one `*.ts.net` name the dashboard also answers to (ADR 0034); None = this PC only."""
    row = session.get(SettingRow, PHONE_HOST_KEY)
    host = json.loads(row.value_json) if row is not None else None
    return host if isinstance(host, str) and valid_host(host) else None


def set_phone_host(session: Session, host: str) -> None:
    if not valid_host(host):
        raise ValueError(f"not a Tailscale name: {host}")
    session.merge(SettingRow(key=PHONE_HOST_KEY, value_json=json.dumps(host)))


def clear_phone_host(session: Session) -> bool:
    row = session.get(SettingRow, PHONE_HOST_KEY)
    if row is None:
        return False
    session.delete(row)
    return True


DAYS_OFF_KEY = "days_off"


def get_days_off(session: Session) -> frozenset[date]:
    """The local dates the user marked as days off for the v2 forecast (ADR 0049), past ones included."""
    row = session.get(SettingRow, DAYS_OFF_KEY)
    if row is None:
        return frozenset()
    try:
        ranges = [(date.fromisoformat(a), date.fromisoformat(b)) for a, b in json.loads(row.value_json)]
        # Neighbouring days are stored as one range, which may be longer than one the user may enter.
        return frozenset(a + timedelta(days=i) for a, b in ranges for i in range((b - a).days + 1))
    except (TypeError, ValueError, OverflowError):
        return frozenset()  # hand-edited and unreadable: no days off, the forecast without them


def set_days_off(session: Session, days: Collection[date]) -> frozenset[date]:
    """Replace the whole list."""
    if len(days) > MAX_DAYS_OFF:
        raise ValueError(f"at most {MAX_DAYS_OFF} days off")
    value = json.dumps([[r.first.isoformat(), r.last.isoformat()] for r in day_ranges(days)])
    session.merge(SettingRow(key=DAYS_OFF_KEY, value_json=value))
    return frozenset(days)


CALENDAR_KEY = "calendar_busy"


def get_calendar(session: Session) -> Calendar | None:
    """The busy times of the last calendar fetch (ADR 0049); None before the first one."""
    row = session.get(SettingRow, CALENDAR_KEY)
    if row is None:
        return None
    try:
        data = json.loads(row.value_json)
        fetched_at, start, end = (_utc(data[k]) for k in ("fetched_at", "start", "end"))
        spans = tuple(BusySpan(_utc(a), _utc(b)) for a, b in data["spans"])
    except (KeyError, TypeError, ValueError):
        return None
    return Calendar(fetched_at, start, end, merge_spans(spans, start, end))


def _utc(iso: str) -> datetime:
    return ensure_utc(datetime.fromisoformat(iso))


def set_calendar(session: Session, calendar: Calendar) -> Calendar:
    """Only times are stored: nothing else from the calendar reaches the database."""
    value = json.dumps(
        {
            "fetched_at": calendar.fetched_at.isoformat(),
            "start": calendar.start.isoformat(),
            "end": calendar.end.isoformat(),
            "spans": [[s.start.isoformat(), s.end.isoformat()] for s in calendar.spans],
        }
    )
    session.merge(SettingRow(key=CALENDAR_KEY, value_json=value))
    return calendar


def clear_calendar(session: Session) -> bool:
    row = session.get(SettingRow, CALENDAR_KEY)
    if row is None:
        return False
    session.delete(row)
    session.flush()
    return True
