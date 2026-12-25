"""Global pause, kill-switch state and the dispatcher's current decision (plan §7.3)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from surplus import preferences
from surplus.dispatcher import Dispatcher, Waiting
from surplus.domain.events import Event
from surplus.optimizer import control
from surplus.optimizer.budget import MIN_WEEKLY_TARGET
from surplus.optimizer.quiet import holiday_from_dates
from surplus.runner.service import run_name

router = APIRouter(prefix="/api", tags=["control"])
log = structlog.get_logger(__name__)


class WaitingOut(BaseModel):
    """Automatic runs are idle because they wait on the user (T-043): counts of open tasks held back."""

    review: int = Field(description="open tasks held back because a run of them waits for your review")
    answer: int = Field(description="open tasks held back by a question in the Inbox")
    proposed: int = Field(description="tasks an agent proposed that you have not accepted yet")
    review_runs: list[int] = Field(description="runs awaiting review that hold a task back, oldest first")
    proposed_projects: list[str] = Field(description="projects with proposed tasks")


KEPT_GOING_FOR = timedelta(hours=24)  # how long after its end the dashboard still shows such a run


class KeptGoingOut(BaseModel):
    """A run that kept going while the user worked (T-023)."""

    id: int
    name: str
    task_id: str | None
    task_title: str | None
    state: str
    resolution: str | None
    kept_going_at: datetime = Field(description="when you were first seen working during this run")


class ControlOut(BaseModel):
    paused: bool
    paused_until: datetime | None
    paused_indefinitely: bool
    pause_reason: str
    user_active: bool
    activity_reason: str | None
    last_seen: datetime | None  # the user's last manual activity
    auto_start: bool  # whether an automatic run could start now (none are started before Phase 5)
    reason: str  # why or why not
    checked_at: datetime | None
    breaker_paused: list[str]  # projects the circuit breaker paused since the server started
    auto_enabled: bool  # the user's opt-in to automatic runs (ADR 0017)
    run_while_active: bool  # automatic runs go on while the user works (ADR 0024)
    parallel_runs: int  # runs that may work at once (ADR 0024)
    max_parallel_runs: int
    reset_message: bool = Field(
        description="sends Claude one short message when it reports no reset time after a reset (ADR 0040)"
    )
    reset_message_at: datetime | None = Field(description="when the last such message was sent")
    reset_message_error: str | None = Field(description="why the last one did not help; null = it did")
    # Quiet hours and holiday mode (ADR 0030): they only affect automatic runs.
    quiet_hours: str | None = Field(description="e.g. 'mon-sun 22:00-24:00; mon-sun 00:00-07:00'")
    quiet_hours_text: str | None
    quiet_now: bool
    quiet_until: datetime | None = Field(description="end of the current quiet stretch")
    holiday_first_day: date | None = Field(description="local date; the holiday is current or upcoming")
    holiday_last_day: date | None
    holiday_until: datetime | None
    holiday_allow_runs: bool = Field(description="true: automatic runs at any hour while away; false: none")
    holiday_now: bool
    modes_block: str | None = Field(description="why quiet hours or holiday mode block automatic runs now")
    timezone: str
    kept_going: list[KeptGoingOut] = Field(
        description="runs that kept going while you worked, active or ended in the last 24 h; newest first"
    )
    waiting: WaitingOut | None = Field(
        default=None,
        description="set only when automatic runs could start but are idle because they wait on you",
    )


class PauseIn(BaseModel):
    duration: str | None = Field(
        default=None, description="e.g. 30m, 4h or 2d; omit to pause until you resume", max_length=16
    )
    reason: str = Field(default="", max_length=200)


def _dispatcher(request: Request) -> Dispatcher:
    d: Dispatcher = request.app.state.dispatcher
    return d


def _out(d: Dispatcher) -> ControlOut:
    st = d.status
    pause, activity, decision = st.pause, st.activity, st.decision
    tz = d.collector.settings.tz()
    quiet, holiday, modes = st.quiet_hours, st.holiday, st.modes
    with d.sm() as session:
        reset_message = preferences.reset_message_enabled(session)
        message_at, message_error = preferences.last_reset_message(session)
    return ControlOut(
        paused=pause is not None,
        paused_until=pause.until if pause else None,
        paused_indefinitely=bool(pause and pause.indefinite),
        pause_reason=pause.reason if pause else "",
        user_active=bool(activity and activity.active),
        activity_reason=activity.reason if activity else None,
        last_seen=activity.last_seen if activity else None,
        auto_start=bool(decision and decision.auto_start),
        reason=decision.reason if decision else "not checked yet",
        checked_at=st.at,
        breaker_paused=list(st.tripped),
        auto_enabled=st.auto_enabled,
        run_while_active=st.run_while_active,
        parallel_runs=st.parallel_runs,
        max_parallel_runs=preferences.MAX_PARALLEL_RUNS,
        reset_message=reset_message,
        reset_message_at=message_at,
        reset_message_error=message_error,
        quiet_hours=quiet.spec if quiet else None,
        quiet_hours_text=quiet.describe() if quiet else None,
        quiet_now=bool(modes and modes.quiet_now),
        quiet_until=modes.quiet_until if modes else None,
        holiday_first_day=holiday.start.astimezone(tz).date() if holiday else None,
        holiday_last_day=(holiday.end - timedelta(microseconds=1)).astimezone(tz).date() if holiday else None,
        holiday_until=holiday.end if holiday else None,
        holiday_allow_runs=bool(holiday and holiday.allow_runs),
        holiday_now=bool(modes and modes.holiday_now),
        modes_block=modes.blocked if modes else None,
        timezone=str(getattr(tz, "key", tz)),
        kept_going=_kept_going(d),
        waiting=_waiting(st.waiting),
    )


def _kept_going(d: Dispatcher) -> list[KeptGoingOut]:
    return [
        KeptGoingOut(
            id=r.id,
            name=run_name(r.id),
            task_id=r.task_id,
            task_title=r.task_title,
            state=r.state,
            resolution=r.resolution,
            kept_going_at=r.kept_going_at,
        )
        for r in d.runs.kept_going(d.clock.now() - KEPT_GOING_FOR)
        if r.kept_going_at is not None
    ]


def _waiting(w: Waiting | None) -> WaitingOut | None:
    if w is None:
        return None
    return WaitingOut(
        review=w.review,
        answer=w.answer,
        proposed=w.proposed,
        review_runs=list(w.review_runs),
        proposed_projects=list(w.proposed_projects),
    )


@router.get("/control")
async def get_control(request: Request) -> ControlOut:
    d = _dispatcher(request)
    await d.tick()
    return _out(d)


@router.post("/control/pause")
async def pause(request: Request, body: PauseIn) -> ControlOut:
    d = _dispatcher(request)
    try:
        duration = control.parse_duration(body.duration) if body.duration else None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await d.pause(duration, body.reason)
    return _out(d)


class AutoIn(BaseModel):
    enabled: bool


@router.post("/control/auto")
async def set_auto(request: Request, body: AutoIn) -> ControlOut:
    d = _dispatcher(request)
    await d.set_auto(body.enabled)
    return _out(d)


class WhileActiveIn(BaseModel):
    enabled: bool


@router.post("/control/while-active")
async def set_while_active(request: Request, body: WhileActiveIn) -> ControlOut:
    """Let automatic runs go on while you work (ADR 0024). Off by default: no new ones start then."""
    d = _dispatcher(request)
    await d.set_run_while_active(body.enabled)
    request.app.state.collector.bus.publish(Event("limits.updated", {"source": "preferences"}))
    return _out(d)


class ResetMessageIn(BaseModel):
    enabled: bool


@router.post("/control/reset-message")
async def set_reset_message(request: Request, body: ResetMessageIn) -> ControlOut:
    """May Surplus send Claude one short message to learn the reset time after a reset (ADR 0040)?"""
    d = _dispatcher(request)
    await d.set_reset_message(body.enabled)
    return _out(d)


class ParallelIn(BaseModel):
    runs: int = Field(ge=1, le=preferences.MAX_PARALLEL_RUNS)


@router.post("/control/parallel")
async def set_parallel(request: Request, body: ParallelIn) -> ControlOut:
    """How many runs may work at once (ADR 0024). They share one budget: the plan's room is not multiplied."""
    d = _dispatcher(request)
    await d.set_parallel_runs(body.runs)
    return _out(d)


@router.post("/control/resume")
async def resume(request: Request) -> ControlOut:
    d = _dispatcher(request)
    await d.resume()
    return _out(d)


class QuietHoursIn(BaseModel):
    spec: str | None = Field(default=None, max_length=200, description="null or '' removes quiet hours")


@router.put("/control/quiet-hours")
async def put_quiet_hours(request: Request, body: QuietHoursIn) -> ControlOut:
    """When automatic runs must not run (ADR 0030). Takes effect at once: automatic runs wrap up."""
    d = _dispatcher(request)
    try:
        await d.set_quiet_hours(body.spec)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return _out(d)


class HolidayIn(BaseModel):
    first_day: date = Field(description="local date, included")
    last_day: date = Field(description="local date, included")
    allow_runs: bool = Field(
        default=False, description="false: no automatic runs; true: automatic runs at any hour (quiet too)"
    )


@router.put("/control/holiday")
async def put_holiday(request: Request, body: HolidayIn) -> ControlOut:
    d = _dispatcher(request)
    try:
        holiday = holiday_from_dates(
            body.first_day, body.last_day, body.allow_runs, d.collector.settings.tz(), d.clock.now()
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await d.set_holiday(holiday)
    return _out(d)


@router.delete("/control/holiday")
async def delete_holiday(request: Request) -> ControlOut:
    d = _dispatcher(request)
    await d.set_holiday(None)
    return _out(d)


class PreferencesOut(BaseModel):
    working_hours: str | None = Field(description="e.g. 'mon-fri 09:00-18:00'; null = no template")
    working_hours_text: str | None
    timezone: str
    weekly_target: float = Field(
        description="How full the week may end, in %; above 90 only in the last 48 h before the reset, or"
        " from up to 96 h before it when quiet hours or holiday mode close most of those 48 h (ADR 0047)"
    )
    forecast_risk: Literal["cautious", "balanced", "aggressive"] = Field(
        description="How the user's own need is forecast: cautious = the busiest past week, balanced = the"
        " 75th-percentile week, aggressive = the median week (ADR 0025)"
    )


class PreferencesIn(BaseModel):
    working_hours: str | None = Field(default=None, max_length=200)


class ForecastRiskIn(BaseModel):
    risk: Literal["cautious", "balanced", "aggressive"]


class WeeklyTargetIn(BaseModel):
    target: float = Field(ge=MIN_WEEKLY_TARGET, le=100)


def _prefs(request: Request) -> PreferencesOut:
    hours = request.app.state.collector.working_hours()
    tz = request.app.state.settings.tz()
    with request.app.state.collector.sm() as session:
        target = preferences.weekly_target(session)
        risk = preferences.forecast_risk(session)
    return PreferencesOut(
        working_hours=hours.spec if hours else None,
        working_hours_text=hours.describe() if hours else None,
        timezone=str(getattr(tz, "key", tz)),
        weekly_target=target,
        forecast_risk=risk,
    )


@router.get("/preferences")
def get_preferences(request: Request) -> PreferencesOut:
    return _prefs(request)


@router.put("/preferences")
def put_preferences(request: Request, body: PreferencesIn) -> PreferencesOut:
    sm = request.app.state.collector.sm
    try:
        with sm.begin() as session:
            hours = preferences.set_working_hours(session, body.working_hours)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    log.info("preferences.working_hours", spec=hours.spec if hours else None)
    request.app.state.collector.bus.publish(Event("limits.updated", {"source": "preferences"}))
    return _prefs(request)


@router.put("/preferences/weekly-target")
def put_weekly_target(request: Request, body: WeeklyTargetIn) -> PreferencesOut:
    """How full the week may end (ADR 0021). The plan picks it up on its next computation."""
    with request.app.state.collector.sm.begin() as session:
        target = preferences.set_weekly_target(session, body.target)
    log.info("preferences.weekly_target", target=target)
    request.app.state.collector.bus.publish(Event("limits.updated", {"source": "preferences"}))
    return _prefs(request)


@router.put("/preferences/forecast-risk")
def put_forecast_risk(request: Request, body: ForecastRiskIn) -> PreferencesOut:
    """How the user's own need is forecast (ADR 0025). The plan picks it up on its next computation."""
    with request.app.state.collector.sm.begin() as session:
        risk = preferences.set_forecast_risk(session, body.risk)
    log.info("preferences.forecast_risk", risk=risk)
    request.app.state.collector.bus.publish(Event("limits.updated", {"source": "preferences"}))
    return _prefs(request)
