"""FastAPI application: REST + SSE for the dashboard, static SPA hosting."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import structlog
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from surplus import __version__
from surplus.api import chat as chat_api
from surplus.api import control as control_api
from surplus.api import cost_model as cost_model_api
from surplus.api import export as export_api
from surplus.api import forecast as forecast_api
from surplus.api import inbox as inbox_api
from surplus.api import insights as insights_api
from surplus.api import plan as plan_api
from surplus.api import projects as projects_api
from surplus.api import push as push_api
from surplus.api import references as references_api
from surplus.api import review as review_api
from surplus.api import runs as runs_api
from surplus.api import telegram as telegram_api
from surplus.api.auth import (
    PHONE_CODE_TTL,
    HostCheck,
    LoginCodes,
    _eq,
    load_or_create_token,
    make_middleware,
    set_auth_cookies,
)
from surplus.chat.service import ChatService, ChatTurn, default_repo
from surplus.chat.store import ChatStore
from surplus.cleanup import MediaCleanup
from surplus.clock import Clock, SystemClock
from surplus.collector.calendar_feed import CalendarFeed
from surplus.collector.contextual import CollectorContextual
from surplus.collector.reset_watcher import project_reset
from surplus.collector.service import Collector, ProbeFn
from surplus.config import Paths, Settings
from surplus.db.session import make_engine, make_sessionmaker, migrate
from surplus.dispatcher import Dispatcher
from surplus.domain.events import STOPPING, Event, EventBus
from surplus.inbox import Inbox
from surplus.notify.email import EmailDigest
from surplus.notify.ntfy import NtfyNotifier, clip_bytes
from surplus.notify.telegram import TelegramBot
from surplus.notify.webpush import WebPushNotifier
from surplus.planning import PlanService
from surplus.predictor.promotion import ContextualForecaster
from surplus.preferences import get_phone_host
from surplus.projects.registry import ProjectRegistry
from surplus.projects.service import ProjectService
from surplus.projects.watcher import ProjectWatcher
from surplus.restart import SelfRestart
from surplus.runner.container import ContainerRuntime, PodmanRuntime
from surplus.runner.media import DASHBOARD_CSP
from surplus.runner.service import RunService
from surplus.secrets import (
    CALENDAR_URL,
    CLAUDE_TOKEN,
    NTFY_URL,
    SMTP_KEYS,
    TELEGRAM_TOKEN,
    read_secret,
    read_secrets,
)
from surplus.source import NPM_LOCKFILE, BuiltPages, RunningSource

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
ICON = Path(__file__).resolve().parent.parent / "icon.svg"
log = structlog.get_logger(__name__)


def resolve_claude_bin(name: str) -> Path | None:
    """The real CLI binary (symlinks followed), for the read-only mount into run containers."""
    found = shutil.which(name)
    return Path(found).resolve() if found else None


class LoginCodeOut(BaseModel):
    code: str
    expires_in_s: int


class BucketOut(BaseModel):
    bucket: str
    used_pct: float
    resets_at: datetime | None
    next_reset_at: datetime | None = Field(description="resets_at rolled forward if it already passed")
    source: str
    read_at: datetime
    age_seconds: float


class SplitOut(BaseModel):
    manual: float
    agent: float
    invisible: float


class SourceOut(BaseModel):
    name: str
    ok: bool
    last_ok_at: datetime | None
    last_error_at: datetime | None
    last_error: str | None


class RestartOut(BaseModel):
    service: bool = Field(description="True → runs as the systemd user service, so systemctl can restart it")
    active_runs: int = Field(description="agent runs a restart would end early")
    blocks_runs: bool = Field(description="committed code changed: no agent run starts before the restart")
    automatic: bool = Field(description="Surplus restarts by itself once `waiting_for` is empty (ADR 0061)")
    waiting_for: list[str] = Field(description='what is still working, for example "an agent run"')
    problem: str | None = Field(description="why Surplus does not restart by itself, though it would")


class RebuildOut(BaseModel):
    install: bool = Field(description="True → the npm packages changed too, so `make install` comes first")


class StatusOut(BaseModel):
    version: str
    now: datetime
    buckets: list[BucketOut]
    week_split: SplitOut | None
    resets_fresh: bool = Field(description="False → agent runs would pause (no reset time read for > 1 h)")
    sources: list[SourceOut]
    restart: RestartOut | None = Field(
        description="set when Surplus's own code changed since this server started (ADR 0053)"
    )
    rebuild: RebuildOut | None = Field(
        description="set when `frontend/` changed after the pages were built: run `make build` (ADR 0056)"
    )


class SeriesPointOut(BaseModel):
    start: datetime
    manual: float
    agent: float
    invisible: float


class ManualReadingIn(BaseModel):
    bucket: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_:\-]+$")
    used_pct: float = Field(ge=0, le=100)


def create_app(
    paths: Paths | None = None,
    settings: Settings | None = None,
    clock: Clock | None = None,
    probe: ProbeFn | None = None,
    background: bool = True,
    runtime: ContainerRuntime | None = None,
    contextual: ContextualForecaster | None = None,
    source: RunningSource | None = None,
    pages: BuiltPages | None = None,
) -> FastAPI:
    source = source or RunningSource()
    pages = pages or BuiltPages()
    paths = paths or Paths.from_env()
    settings = settings or Settings()
    clock = clock or SystemClock()
    paths.ensure()
    migrate(paths.db_url)
    engine = make_engine(paths.db_url)
    sm = make_sessionmaker(engine)
    bus = EventBus()
    calendar = CalendarFeed(clock, lambda: read_secret(paths.secrets_file, CALENDAR_URL), settings.tz())
    collector = Collector(sm, paths, settings, clock, bus, probe, calendar=calendar)
    token = load_or_create_token(paths.api_token_file)
    registry = ProjectRegistry(sm, paths.projects_root, clock, bus)
    watcher = ProjectWatcher(registry)
    project_service = ProjectService(
        registry,
        home=Path.home(),
        protected=(paths.data_dir, paths.config_dir, paths.claude_dir),
        on_new_watch_dir=watcher.restart,
    )
    runs = RunService(
        sm,
        paths,
        settings,
        clock,
        bus,
        registry,
        project_service,
        runtime or PodmanRuntime(),
        token=lambda: read_secret(paths.secrets_file, CLAUDE_TOKEN),
        claude_bin=lambda: resolve_claude_bin(settings.claude_bin),
        new_code=lambda: restart.block_reason(),
    )
    # r14's v2 model behind the promotion path (ADR 0031); v1 stays live until the user promotes v2.
    planner = PlanService(sm, clock, collector, contextual or CollectorContextual(collector))
    inbox = Inbox(sm, clock, bus, project_service)
    dispatcher = Dispatcher(
        sm, clock, bus, collector, runs, project_service, settings.max_concurrent_runs, planner, inbox
    )
    collector.after_ingest.append(dispatcher.loop_tick)
    collector.after_ingest.append(MediaCleanup(clock, runs, inbox, registry).tick)
    telegram = TelegramBot(
        sm,
        clock,
        bus,
        lambda: read_secret(paths.secrets_file, TELEGRAM_TOKEN),
        runs,
        inbox,
        project_service,
        dispatcher,
        collector,
        planner=planner,
        tz=settings.tz(),
    )
    ntfy = NtfyNotifier(
        clock,
        bus,
        lambda: read_secret(paths.secrets_file, NTFY_URL),
        runs,
        inbox,
        project_service,
        collector,
    )
    push = WebPushNotifier(sm, paths.secrets_file, clock, bus, runs, inbox, project_service, collector)
    email = EmailDigest(
        sm,
        clock,
        lambda: read_secrets(paths.secrets_file, SMTP_KEYS),
        runs,
        inbox,
        project_service,
        collector,
        planner=planner,
        tz=settings.tz(),
    )

    def chat_unseen(turn: ChatTurn) -> None:
        text = clip_bytes(turn.text.strip(), 300) or "The answer could not be finished. Open the chat."
        bus.publish(Event("chat.unseen", {"turn_id": turn.id, "text": text}))

    chat = ChatService(
        settings.claude_bin,
        Path(settings.chat_repo).expanduser() if settings.chat_repo else default_repo(),
        settings.chat_timeout_seconds,
        settings.chat_max_turns,
        on_unseen=chat_unseen,
    )
    restart = SelfRestart(sm, clock, bus, source, runs, chat)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await asyncio.to_thread(registry.scan_all)
        try:
            await runs.recover()
        except Exception:
            log.exception("runs.recover_failed")
        tasks = (
            [
                asyncio.create_task(collector.run_forever()),
                asyncio.create_task(watcher.run_forever()),
                asyncio.create_task(telegram.run_forever()),
                asyncio.create_task(ntfy.run_forever()),
                asyncio.create_task(push.run_forever()),
                asyncio.create_task(email.run_forever()),
                asyncio.create_task(calendar.run_forever()),
                asyncio.create_task(restart.run_forever()),
            ]
            if background
            else []
        )
        try:
            yield
        finally:
            await chat.stop()
            await runs.shutdown()
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            engine.dispose()

    app = FastAPI(title="Surplus", version=__version__, lifespan=lifespan)
    app.state.collector = collector
    app.state.registry = registry
    app.state.projects = project_service
    app.state.settings = settings
    app.state.paths = paths
    app.state.runs = runs
    app.state.bus = bus
    app.state.dispatcher = dispatcher
    app.state.planner = planner
    app.state.inbox = inbox
    app.state.chat = chat
    app.state.restart = restart
    app.state.chats = ChatStore(sm, clock, bus)
    app.state.telegram = telegram
    app.state.ntfy = ntfy
    app.state.push = push
    app.state.email = email
    app.state.sm = sm
    app.include_router(projects_api.router)
    app.include_router(references_api.router)
    app.include_router(runs_api.router)
    app.include_router(control_api.router)
    app.include_router(plan_api.router)
    app.include_router(cost_model_api.router)
    app.include_router(forecast_api.router)
    app.include_router(export_api.router)
    app.include_router(inbox_api.router)
    app.include_router(insights_api.router)
    app.include_router(chat_api.router)
    app.include_router(push_api.router)
    app.include_router(review_api.router)
    app.include_router(telegram_api.router)
    allowed_hosts = frozenset(f"{h}:{settings.port}" for h in ("127.0.0.1", "localhost"))

    def phone_host() -> str | None:
        with sm() as session:
            return get_phone_host(session)

    hosts = HostCheck(allowed_hosts, phone_host)
    app.middleware("http")(make_middleware(token, hosts))

    codes = LoginCodes(clock)

    @app.get("/auth", include_in_schema=False)
    def auth(
        request: Request,
        token_param: str | None = Query(default=None, alias="token"),
        code: str | None = Query(default=None, max_length=128),
    ) -> Response:
        by_token = token_param is not None and _eq(token_param, token)
        ok = by_token or (code is not None and codes.redeem(code))
        if not ok:
            raise HTTPException(401, "bad or expired sign-in link")
        resp = RedirectResponse("/", status_code=303)
        set_auth_cookies(resp, token, secure=not hosts.is_local(request))
        return resp

    @app.post("/api/auth/code")
    def login_code(phone: bool = False) -> LoginCodeOut:
        """A one-time sign-in code for `/auth?code=` (60 s, or 5 min for `surplus phone`'s QR code)."""
        ttl = PHONE_CODE_TTL if phone else codes.ttl
        return LoginCodeOut(code=codes.issue(ttl), expires_in_s=int(ttl.total_seconds()))

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon() -> Response:
        return FileResponse(ICON, media_type="image/svg+xml")

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    def restart_out() -> RestartOut | None:
        note = restart.note()
        if note is None:
            return None
        return RestartOut(
            service=note.service,
            active_runs=runs.active_count(),
            blocks_runs=note.blocks_runs,
            automatic=note.automatic,
            waiting_for=note.waiting_for,
            problem=note.problem,
        )

    @app.get("/api/status")
    def status() -> StatusOut:
        now = clock.now()
        split = collector.week_split()
        stale = pages.changed()
        return StatusOut(
            version=__version__,
            now=now,
            buckets=[
                BucketOut(
                    bucket=r.bucket,
                    used_pct=r.used_pct,
                    resets_at=r.resets_at,
                    next_reset_at=None if r.resets_at is None else project_reset(r.resets_at, r.bucket, now),
                    source=r.source.value,
                    read_at=r.ts,
                    age_seconds=(now - r.ts).total_seconds(),
                )
                for r in sorted(collector.latest(), key=lambda r: (r.bucket != "five_hour", r.bucket))
            ],
            week_split=None
            if split is None
            else SplitOut(manual=split.manual, agent=split.agent, invisible=split.invisible),
            resets_fresh=collector.resets_fresh(),
            sources=[SourceOut.model_validate(s) for s in collector.source_health()],
            restart=restart_out(),
            rebuild=RebuildOut(install=NPM_LOCKFILE in stale) if stale else None,
        )

    @app.get("/api/usage/week")
    def usage_week() -> list[SeriesPointOut]:
        return [
            SeriesPointOut(start=p.start, manual=p.manual, agent=p.agent, invisible=p.invisible)
            for p in collector.week_series()
        ]

    @app.post("/api/limits/manual", status_code=201)
    def manual_reading(body: ManualReadingIn) -> BucketOut:
        r = collector.add_manual_reading(body.bucket, body.used_pct)
        return BucketOut(
            bucket=r.bucket,
            used_pct=r.used_pct,
            resets_at=None,
            next_reset_at=None,
            source=r.source.value,
            read_at=r.ts,
            age_seconds=0,
        )

    @app.post("/api/probe")
    async def probe_now() -> dict[str, object]:
        snap = await collector.probe_once()
        if snap is None:
            raise HTTPException(502, "probe failed; see sources")
        return {"readings": len(snap.readings), "subscription_type": snap.subscription_type}

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        async def stream() -> AsyncIterator[bytes]:
            async with bus.subscribe() as q:
                yield b": connected\n\n"
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15)
                    except TimeoutError:
                        ev = None
                    if not await hosts.allowed(request):  # `surplus phone off` also ends open streams
                        return
                    if ev is not None and ev.type == STOPPING:
                        return
                    if ev is None:
                        yield b": keepalive\n\n"
                        continue
                    yield f"event: {ev.type}\ndata: {json.dumps(ev.data)}\n\n".encode()

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> Response:
        if path.startswith("api/"):
            raise HTTPException(404)
        candidate = (STATIC_DIR / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(STATIC_DIR):
            headers = {"Content-Security-Policy": DASHBOARD_CSP} if candidate.suffix == ".html" else None
            return FileResponse(candidate, headers=headers)
        index = STATIC_DIR / "index.html"
        if index.is_file():
            # Files from agents are shown in frames; those must not go to other addresses (ADR 0056).
            return FileResponse(index, headers={"Content-Security-Policy": DASHBOARD_CSP})
        return Response("Frontend not built. Run `make build`.", media_type="text/plain", status_code=503)

    return app
