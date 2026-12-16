"""User preferences in the `setting` table (plan §16), edited from the dashboard, the API or the CLI."""

from __future__ import annotations

import json

from sqlalchemy.orm import Session

from surplus.db.models import SettingRow
from surplus.optimizer.budget import DEFAULT_WEEKLY_TARGET, MIN_WEEKLY_TARGET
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


FORECAST_MODEL_KEY = "forecast_model"


def forecast_model(session: Session) -> ForecastModel:
    """The near-term forecast model the user chose (ADR 0024): v1 unless v2 was promoted by hand."""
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
