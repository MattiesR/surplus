"""SQLAlchemy tables. Every schema change gets an Alembic migration; applied migrations are never edited."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Dialect,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class UTCDateTime(TypeDecorator[datetime]):
    """Stores naive UTC (SQLite has no tz support) and always returns aware UTC datetimes."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime passed to the database")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    pass


class UsageEventRow(Base):
    __tablename__ = "usage_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message_id: Mapped[str] = mapped_column(String, unique=True)  # ADR 0001: global dedup key
    ts: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    source: Mapped[str] = mapped_column(String)
    session_id: Mapped[str] = mapped_column(String, index=True)
    project_id: Mapped[str | None] = mapped_column(String, nullable=True)
    run_id: Mapped[str | None] = mapped_column(String, nullable=True)
    model: Mapped[str] = mapped_column(String)
    input_tok: Mapped[int] = mapped_column(Integer, default=0)
    output_tok: Mapped[int] = mapped_column(Integer, default=0)
    cache_create_tok: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tok: Mapped[int] = mapped_column(Integer, default=0)
    is_agent: Mapped[bool] = mapped_column(Boolean, default=False)
    is_sidechain: Mapped[bool] = mapped_column(Boolean, default=False)
    entrypoint: Mapped[str | None] = mapped_column(String, nullable=True)


class LimitReadingRow(Base):
    __tablename__ = "limit_reading"
    __table_args__ = (
        UniqueConstraint("bucket", "ts", "source", name="uq_limit_reading"),
        Index("ix_limit_reading_bucket_ts", "bucket", "ts"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime)
    bucket: Mapped[str] = mapped_column(String)
    used_pct: Mapped[float] = mapped_column(Float)
    resets_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    source: Mapped[str] = mapped_column(String)
    status: Mapped[str | None] = mapped_column(String, nullable=True)


class SurfaceReadingRow(Base):
    """Weekly usage split by surface (claude_code / chat / …), from the probe. See ADR 0002."""

    __tablename__ = "surface_reading"
    __table_args__ = (UniqueConstraint("ts", "key", name="uq_surface_reading"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    key: Mapped[str] = mapped_column(String)
    display_name: Mapped[str] = mapped_column(String)
    pct_of_limit: Mapped[float] = mapped_column(Float)
    window_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class IngestCursorRow(Base):
    __tablename__ = "ingest_cursor"

    path: Mapped[str] = mapped_column(String, primary_key=True)
    inode: Mapped[int] = mapped_column(Integer)
    offset: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)


class SourceStatusRow(Base):
    """Health of each source, for the dashboard and `surplus doctor`."""

    __tablename__ = "source_status"

    name: Mapped[str] = mapped_column(String, primary_key=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ProjectRow(Base):
    """Index of a project folder. The .surplus/*.md files stay the authority for intent (plan §4.1)."""

    __tablename__ = "project"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    path: Mapped[str] = mapped_column(String, unique=True)
    name: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    priority: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String)
    errors_json: Mapped[str] = mapped_column(Text, default="[]")
    indexed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    missing: Mapped[bool] = mapped_column(Boolean, default=False)
    registered: Mapped[bool] = mapped_column(
        Boolean, default=False
    )  # added explicitly, outside the projects root


class TaskRow(Base):
    """Mirror of backlog.md items, plus state that only the scheduler knows (later phases)."""

    __tablename__ = "task"
    __table_args__ = (UniqueConstraint("project_id", "backlog_id", name="uq_task_backlog"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, ForeignKey("project.id", ondelete="CASCADE"), index=True)
    backlog_id: Mapped[str] = mapped_column(String)
    title: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String)  # open | done | proposed | blocked
    priority: Mapped[int] = mapped_column(Integer)
    est_size: Mapped[str | None] = mapped_column(String, nullable=True)
    position: Mapped[int] = mapped_column(Integer)


class SettingRow(Base):
    __tablename__ = "setting"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value_json: Mapped[str] = mapped_column(Text)


class RunRow(Base):
    """One agent run (plan §4.2, state machine in `runner/state.py`). Not a FK to `project`: history stays."""

    __tablename__ = "run"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[str] = mapped_column(String, index=True)
    task_id: Mapped[str | None] = mapped_column(String, nullable=True)
    task_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(String, index=True)
    exit_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    model: Mapped[str] = mapped_column(String)
    max_turns: Mapped[int] = mapped_column(Integer)
    budget_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    spent_pct_est: Mapped[float | None] = mapped_column(Float, nullable=True)
    branch: Mapped[str | None] = mapped_column(String, nullable=True)
    base_branch: Mapped[str | None] = mapped_column(String, nullable=True)
    base_sha: Mapped[str | None] = mapped_column(String, nullable=True)
    head_sha: Mapped[str | None] = mapped_column(String, nullable=True)
    container: Mapped[str | None] = mapped_column(String, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    num_turns: Mapped[int | None] = mapped_column(Integer, nullable=True)
    commits: Mapped[int] = mapped_column(Integer, default=0)
    verified_tests: Mapped[str | None] = mapped_column(String, nullable=True)  # pass|fail|none|error
    report_source: Mapped[str | None] = mapped_column(String, nullable=True)  # agent|repaired|fallback
    report_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_path: Mapped[str | None] = mapped_column(String, nullable=True)
    resolution: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # merged|discarded|continued|undone; "merging" while the user's Merge waits for an agent (ADR 0037)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    base_dirty: Mapped[bool] = mapped_column(Boolean, default=False)
    # Limits this run was started with (project overrides or global defaults; ADR 0008).
    effort: Mapped[str | None] = mapped_column(String, nullable=True)
    cap_five_hour_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    cap_weekly_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    timeout_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A continuation resumes the parent's session on the parent's branch after the user allowed it.
    parent_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # Who started it: "manual" (the user pressed Run) or "auto" (the dispatcher, Phase 5). ADR 0014.
    trigger: Mapped[str] = mapped_column(String, default="manual")
    # "work", or "split": the task is too large for the slot and the agent proposes smaller tasks (ADR 0016).
    # "merge": the agent combines its parent run with newer commits (ADR 0037).
    mode: Mapped[str] = mapped_column(String, default="work")
    # What the user thought of it, "good" or "bad" (plan §10.2); separate from merging or discarding it.
    rating: Mapped[str | None] = mapped_column(String, nullable=True)
    # The first sign that the user was working while this run went on (T-023); None: never seen.
    kept_going_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    # What a second agent found when it tried the work (`report.Check`, ADR 0064); None: not asked to.
    check_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The merge commit, so that it can be undone; and whether Surplus merged by itself (ADR 0067).
    merge_sha: Mapped[str | None] = mapped_column(String, nullable=True)
    auto_merged: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)


class CostModelRow(Base):
    """One fitted coefficient of the cost model (plan §5.3): % of `bucket` per weighted token of `model`.

    All rows of one fit share `bucket`, `ts_fitted`, `weights_json`, `r2` and `low_confidence`.
    """

    __tablename__ = "cost_model"
    __table_args__ = (
        UniqueConstraint("bucket", "model", "ts_fitted", name="uq_cost_model"),
        Index("ix_cost_model_bucket_ts", "bucket", "ts_fitted"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bucket: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)  # model family: haiku | sonnet | opus | other
    ts_fitted: Mapped[datetime] = mapped_column(UTCDateTime)
    pct_per_weighted_token: Mapped[float] = mapped_column(Float)
    weights_json: Mapped[str] = mapped_column(Text)
    r2: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String)  # fit | prior
    n_windows: Mapped[int] = mapped_column(Integer)  # windows of the whole fit
    model_windows: Mapped[int] = mapped_column(Integer)  # windows in which this family spent tokens
    low_confidence: Mapped[bool] = mapped_column(Boolean)
    reasons_json: Mapped[str] = mapped_column(Text, default="[]")


class ForecastFitRow(Base):
    """One stored fit of a forecast model (plan §6.2, ADR 0028); its slots are `ForecastRow`s."""

    __tablename__ = "forecast_fit"
    __table_args__ = (
        UniqueConstraint("bucket", "model", "ts_fitted", name="uq_forecast_fit"),
        Index("ix_forecast_fit_bucket_ts", "bucket", "ts_fitted"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bucket: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)  # v1 (seasonal baseline) | v2 (contextual, only while live)
    ts_fitted: Mapped[datetime] = mapped_column(UTCDateTime)  # v2: when the forecast was made
    history_days: Mapped[float] = mapped_column(Float)
    cold_start: Mapped[bool] = mapped_column(Boolean)


class ForecastRow(Base):
    """The user usage one fit forecast for one 15-min slot, in % of the bucket."""

    __tablename__ = "forecast"
    __table_args__ = (Index("ix_forecast_slot", "slot_start"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fit_id: Mapped[int] = mapped_column(ForeignKey("forecast_fit.id", ondelete="CASCADE"), index=True)
    slot_start: Mapped[datetime] = mapped_column(UTCDateTime)
    p50_pct: Mapped[float] = mapped_column(Float)
    p90_pct: Mapped[float] = mapped_column(Float)
    basis: Mapped[str] = mapped_column(String)


class ForecastBacktestRow(Base):
    """One model's score in one backtest run (plan §6.2, ADR 0028). Rows of a run share `ts_computed`."""

    __tablename__ = "forecast_backtest"
    __table_args__ = (Index("ix_forecast_backtest_bucket_ts", "bucket", "ts_computed"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bucket: Mapped[str] = mapped_column(String)
    ts_computed: Mapped[datetime] = mapped_column(UTCDateTime)
    period_start: Mapped[datetime] = mapped_column(UTCDateTime)
    weeks: Mapped[int] = mapped_column(Integer)
    model: Mapped[str] = mapped_column(String)  # v1 | v2 | v1_stored | v2_stored
    p50_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    p90_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    points: Mapped[int] = mapped_column(Integer)
    fits: Mapped[int] = mapped_column(Integer)
    # The slots the run scored: start of the first, end of the last (ADR 0031); NULL before migration 0009.
    scored_start: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    scored_end: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class ChatRow(Base):
    """One conversation with the help chat, the same on every device (ADR 0049)."""

    __tablename__ = "chat"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # made by the device that started it
    title: Mapped[str] = mapped_column(String)
    project_id: Mapped[str | None] = mapped_column(String, nullable=True)  # not a FK: the chat outlives it
    model: Mapped[str] = mapped_column(String)
    session_id: Mapped[str | None] = mapped_column(String, nullable=True)  # the CLI session to resume
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)


class ChatMessageRow(Base):
    """A question or an answer; `id` gives the order."""

    __tablename__ = "chat_message"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[str] = mapped_column(ForeignKey("chat.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String)  # user | assistant
    text: Mapped[str] = mapped_column(Text)
    tools_json: Mapped[str] = mapped_column(Text, default="[]")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    notice: Mapped[str | None] = mapped_column(Text, nullable=True)  # such as: it goes on in a new session
