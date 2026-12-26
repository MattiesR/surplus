"""`surplus` command line (Typer)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from surplus.config import Paths, Settings
from surplus.domain.events import STOPPING, Event
from surplus.domain.models import ExportFormat
from surplus.runner.image import CONTAINERFILE, build_command

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from surplus.runner.service import RunService

app = typer.Typer(help="Surplus: put unused AI subscription capacity to work.", no_args_is_help=True)
statusline_app = typer.Typer(help="Opt-in status-line spooler (passive percent source).")
app.add_typer(statusline_app, name="statusline")
runner_app = typer.Typer(help="Agent runner: container image and checks.")
app.add_typer(runner_app, name="runner")
runs_app = typer.Typer(
    help="Review agent runs from the terminal: list, show, merge, discard.", no_args_is_help=True
)
app.add_typer(runs_app, name="runs")
telegram_app = typer.Typer(help="Telegram bot for your phone (Phase 6, ADR 0026).", no_args_is_help=True)
app.add_typer(telegram_app, name="telegram")
ntfy_app = typer.Typer(help="ntfy pushes to your phone (Phase 6, ADR 0032).", no_args_is_help=True)
app.add_typer(ntfy_app, name="ntfy")
email_app = typer.Typer(help="The daily digest by e-mail (Phase 6, ADR 0044).", no_args_is_help=True)
app.add_typer(email_app, name="email")
calendar_app = typer.Typer(
    help="Your calendar's busy times for the forecast (ADR 0048, 0049).", no_args_is_help=True
)
app.add_typer(calendar_app, name="calendar")
phone_app = typer.Typer(help="The dashboard on your phone, over Tailscale (ADR 0034).", no_args_is_help=True)
app.add_typer(phone_app, name="phone")
REPO_ROOT = Path(__file__).resolve().parents[2]


def _setup_logging() -> None:
    import logging

    import structlog

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
    )


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind address. Keep it on loopback (plan §9.3).")] = "127.0.0.1",
    port: int = 8765,
    log_level: Annotated[str, typer.Option(help="uvicorn log level (info shows requests)")] = "warning",
) -> None:
    """Run surplusd: API, dashboard and the collector loop."""
    import uvicorn

    from surplus.api.app import create_app
    from surplus.api.auth import load_or_create_token

    if host not in ("127.0.0.1", "localhost", "::1"):
        typer.secho("Refusing to bind to a non-loopback address; use Tailscale for remote access.", fg="red")
        raise typer.Exit(2)
    _setup_logging()
    paths = Paths.from_env()
    paths.ensure()
    settings = Settings.from_env(host=host, port=port)
    token = load_or_create_token(paths.api_token_file)
    if os.environ.get("SURPLUS_SERVICE"):  # under systemd stderr goes to the journal: keep the token out
        typer.secho(f"Surplus on http://127.0.0.1:{port}/ (sign-in link: `surplus link`)", err=True)
    else:
        typer.secho(f"Open http://127.0.0.1:{port}/auth?token={token}", fg="green", err=True)
    app = create_app(paths, settings)

    class Server(uvicorn.Server):
        async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
            # Open pages hold a live stream that never ends by itself, and uvicorn waits for it.
            app.state.bus.publish(Event(STOPPING))
            await super().shutdown(sockets)

    server = Server(
        uvicorn.Config(app, host=host, port=port, log_level=log_level, timeout_graceful_shutdown=5)
    )
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    if not server.started:
        raise typer.Exit(3)  # as `uvicorn.run` does: systemd must see that it failed


@app.command()
def ingest() -> None:
    """Ingest Claude Code logs once and print statistics."""
    from surplus.clock import SystemClock
    from surplus.collector.store import ingest_logs
    from surplus.db.session import make_engine, make_sessionmaker, migrate

    paths = Paths.from_env()
    paths.ensure()
    migrate(paths.db_url)
    engine = make_engine(paths.db_url)
    stats = ingest_logs(make_sessionmaker(engine), paths.log_roots, SystemClock())
    engine.dispose()
    typer.echo(
        f"files={stats.files} changed={stats.files_changed} lines={stats.lines} bad={stats.bad_lines} "
        f"events={stats.events_seen} inserted={stats.events_inserted} in {stats.seconds:.2f}s"
    )
    for err in stats.errors:
        typer.secho(err, fg="yellow")


@app.command()
def probe() -> None:
    """Read limits and reset times now (zero-quota get_usage probe) and store them."""
    from surplus.clock import SystemClock
    from surplus.collector.service import Collector
    from surplus.db.session import make_engine, make_sessionmaker, migrate
    from surplus.domain.events import EventBus

    paths = Paths.from_env()
    paths.ensure()
    migrate(paths.db_url)
    engine = make_engine(paths.db_url)
    collector = Collector(make_sessionmaker(engine), paths, Settings.from_env(), SystemClock(), EventBus())
    snap = asyncio.run(collector.probe_once())
    engine.dispose()
    if snap is None:
        typer.secho("probe failed (see log above)", fg="red")
        raise typer.Exit(1)
    for r in snap.readings:
        local = r.resets_at.astimezone().strftime("%a %d %b %H:%M") if r.resets_at else "-"
        typer.echo(f"{r.bucket:<24} {r.used_pct:5.1f}%   resets {local}")
    for s in snap.weekly_breakdown:
        typer.echo(f"  weekly via {s.display_name:<12} {s.pct_of_limit:5.1f}% of limit")


@app.command()
def status() -> None:
    """Print the latest stored readings (no network, no probe)."""
    from surplus.clock import SystemClock
    from surplus.collector.reset_watcher import project_reset
    from surplus.collector.store import latest_readings
    from surplus.db.session import make_engine, make_sessionmaker, migrate

    paths = Paths.from_env()
    if not paths.db_path.exists():
        typer.echo("No data yet. Run `surplus probe` or `surplus serve`.")
        raise typer.Exit(1)
    migrate(paths.db_url)
    engine = make_engine(paths.db_url)
    with make_sessionmaker(engine)() as session:
        readings = latest_readings(session)
    engine.dispose()
    now = SystemClock().now()
    for r in readings:
        reset = (
            project_reset(r.resets_at, r.bucket, now).astimezone().strftime("%a %H:%M")
            if r.resets_at
            else "-"
        )
        age = int((now - r.ts).total_seconds() // 60)
        typer.echo(f"{r.bucket:<24} {r.used_pct:5.1f}%  resets {reset:<10} ({r.source.value}, {age} min ago)")


@app.command()
def doctor(
    no_probe: Annotated[bool, typer.Option("--no-probe", help="Skip the live limits probe")] = False,
) -> None:
    """Check the CLI, auth, Podman, logs, percent sources and channels."""
    from surplus.doctor import Level, run_all

    colors = {Level.OK: "green", Level.WARN: "yellow", Level.FAIL: "red"}
    checks = run_all(Paths.from_env(), Settings.from_env(), probe=not no_probe)
    for c in checks:
        typer.secho(f"[{c.level.value:>4}] {c.name:<24} {c.detail}", fg=colors[c.level])
    if any(c.level is Level.FAIL for c in checks):
        raise typer.Exit(1)


@app.command("export")
def export_data(
    folder: Annotated[
        Path | None, typer.Argument(help="Where to write; default: a new surplus-export-… folder here")
    ] = None,
    fmt: Annotated[ExportFormat, typer.Option("--format", help="File format")] = ExportFormat.CSV,
    force: Annotated[bool, typer.Option("--force", help="Replace files of an earlier export")] = False,
) -> None:
    """Export limit readings, the hourly usage split and runs (no tokens, prompts or secrets)."""
    from surplus.clock import SystemClock
    from surplus.collector.service import Collector
    from surplus.db.session import make_engine, make_sessionmaker, migrate
    from surplus.domain.events import EventBus
    from surplus.export import Exporter, export_name

    paths = Paths.from_env()
    if not paths.db_path.exists():
        typer.echo("No data yet. Run `surplus probe` or `surplus serve`.")
        raise typer.Exit(1)
    migrate(paths.db_url)
    clock = SystemClock()
    target = folder or Path(export_name(clock.now()))
    engine = make_engine(paths.db_url)
    try:
        sm = make_sessionmaker(engine)
        collector = Collector(sm, paths, Settings.from_env(), clock, EventBus())
        written = Exporter(sm, collector.split_history).write_folder(target, fmt, force)
    except OSError as exc:
        typer.secho(f"Not exported: {exc}", fg="red", err=True)
        if isinstance(exc, FileExistsError):
            typer.echo("Choose another folder, or use --force to replace the files.", err=True)
        raise typer.Exit(1) from None
    finally:
        engine.dispose()
    for path in written:
        typer.echo(str(path))


def _with_session[T](fn: Callable[[Session], T]) -> T:
    """Run `fn` in one transaction on the local database (works while the server is down)."""
    from surplus.db.session import make_engine, make_sessionmaker, migrate

    paths = Paths.from_env()
    paths.ensure()
    migrate(paths.db_url)
    engine = make_engine(paths.db_url)
    try:
        with make_sessionmaker(engine).begin() as session:
            return fn(session)
    finally:
        engine.dispose()


@app.command()
def pause(
    duration: Annotated[str, typer.Argument(help="How long: 30m, 4h, 2d, or 'until-resume'")],
    reason: Annotated[str, typer.Option(help="Shown in the dashboard")] = "",
) -> None:
    """Pause agent runs. Running agents wrap up within a minute (the server checks every tick)."""
    from surplus.clock import SystemClock
    from surplus.optimizer import control

    try:
        span = None if duration == "until-resume" else control.parse_duration(duration)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    state = _with_session(lambda s: control.set_pause(s, SystemClock().now(), span, reason))
    typer.echo(f"Surplus is {state.describe()}. `surplus resume` ends it early.")


@app.command()
def resume() -> None:
    """End a pause."""
    from surplus.optimizer import control

    had = _with_session(control.clear_pause)
    typer.echo("Resumed." if had else "Surplus was not paused.")


@app.command()
def link(port: int = 8765) -> None:
    """Print the dashboard's sign-in link (it contains the local API token: do not share it)."""
    from surplus.api.auth import load_or_create_token

    paths = Paths.from_env()
    paths.ensure()
    typer.echo(f"http://127.0.0.1:{port}/auth?token={load_or_create_token(paths.api_token_file)}")


def _app_fail(message: str) -> None:
    from surplus import desktop

    typer.secho(message, fg="red", err=True)
    if not sys.stdin.isatty():  # started from the app menu: nobody reads stderr
        desktop.notify(message)
    raise typer.Exit(1)


@app.command("app")
def open_app(
    port: int = 8765,
    add_launcher: Annotated[
        bool, typer.Option("--install", help="Add Surplus to your app menu, then exit")
    ] = False,
    remove_launcher: Annotated[
        bool, typer.Option("--uninstall", help="Remove Surplus from your app menu, then exit")
    ] = False,
    wait: Annotated[float, typer.Option(help="Seconds to wait for the service to come up")] = 20.0,
) -> None:
    """Open the dashboard in its own window (the background service keeps recording either way)."""
    import time

    from surplus import desktop
    from surplus import install as inst
    from surplus.api.auth import load_or_create_token

    if add_launcher:
        entry = desktop.install_launcher(inst.surplus_executable(), port)
        typer.echo(f"Added Surplus to your app menu ({entry}).")
        return
    if remove_launcher:
        removed = desktop.remove_launcher()
        typer.echo("Removed the app-menu entry." if removed else "There was no app-menu entry.")
        return

    base = f"http://127.0.0.1:{port}"
    if not desktop.server_up(base):
        if not inst.service_state().installed:
            _app_fail("Surplus is not running: `surplus install` runs it at login, or start `surplus serve`.")
        inst.systemctl("start", inst.UNIT_NAME)
        deadline = time.monotonic() + wait
        while not desktop.server_up(base):
            if time.monotonic() > deadline:
                _app_fail("The Surplus service did not start. See `journalctl --user -u surplus`.")
            time.sleep(0.5)

    paths = Paths.from_env()
    try:
        code = desktop.login_code(base, load_or_create_token(paths.api_token_file))
    except desktop.SignInError as exc:
        _app_fail(f"Cannot open Surplus: {exc}")
    url = f"{base}/auth?code={code}"
    browser = desktop.find_browser()
    if browser is None:
        typer.echo("No Chromium-family browser found: opening a tab in your default browser instead.")
        desktop.open_in_default_browser(url)
        return
    profile = desktop.profile_dir(browser)
    desktop.launch(desktop.browser_command(browser, url, profile, desktop.window_bounds(profile)))


def _phone_fail(message: str) -> typer.Exit:
    typer.secho(message, fg="red", err=True)
    return typer.Exit(1)


def _print_phone_link(host: str, port: int) -> None:
    import segno

    from surplus import desktop
    from surplus.api.auth import load_or_create_token

    token = load_or_create_token(Paths.from_env().api_token_file)
    try:
        code = desktop.login_code(f"http://127.0.0.1:{port}", token, phone=True)
    except desktop.SignInError as exc:
        raise _phone_fail(f"No sign-in code: {exc}") from None
    url = f"https://{host}/auth?code={code}"
    segno.make(url).terminal(compact=True)
    typer.echo(
        f"Scan this with your phone within 5 minutes (it works once), or open:\n{url}\n"
        "The phone needs the Tailscale app, logged in to the same account."
    )


@phone_app.command("on")
def phone_on(port: int = 8765) -> None:
    """Open the dashboard to your own Tailscale devices and print a sign-in QR code."""
    from surplus import desktop, phone
    from surplus.preferences import set_phone_host

    if not desktop.server_up(f"http://127.0.0.1:{port}"):
        raise _phone_fail("Surplus is not running. Start it first: `systemctl --user start surplus`.")
    try:
        host = phone.serve_on(phone.run_tailscale, port)
    except phone.PhoneError as exc:
        raise _phone_fail(str(exc)) from None
    _with_session(lambda s: set_phone_host(s, host))
    typer.echo(f"Phone access is on: https://{host}/ (only your own Tailscale devices can reach it)")
    _print_phone_link(host, port)


@phone_app.command("link")
def phone_link(port: int = 8765) -> None:
    """Print a new sign-in QR code (another phone, or an expired sign-in)."""
    from surplus.preferences import get_phone_host

    host = _with_session(get_phone_host)
    if host is None:
        raise _phone_fail("Phone access is off. Turn it on with `surplus phone on`.")
    _print_phone_link(host, port)


@phone_app.command("status")
def phone_status() -> None:
    """Show whether phone access is on, and the address."""
    from surplus import phone
    from surplus.preferences import get_phone_host

    host = _with_session(get_phone_host)
    if host is None:
        typer.echo("Phone access is off (surplus phone on).")
        return
    typer.echo(f"Phone access is on: https://{host}/")
    try:
        current = phone.tailnet_host(phone.run_tailscale)
    except phone.PhoneError as exc:
        raise _phone_fail(f"But it does not work now: {exc}") from None
    if current != host:
        raise _phone_fail(f"But this PC is now called {current}. Run `surplus phone on` again.")


@phone_app.command("off")
def phone_off(port: int = 8765) -> None:
    """Refuse phone traffic at once, stop app notifications, and remove Surplus from `tailscale serve`."""
    from surplus import phone
    from surplus.notify.webpush import clear_subscriptions
    from surplus.preferences import clear_phone_host, get_phone_host

    host = _with_session(get_phone_host)
    _with_session(clear_phone_host)
    _with_session(clear_subscriptions)
    if host is None:
        typer.echo("Phone access was already off.")
        return
    typer.echo("Phone access is off: Surplus refuses your phone from now on.")
    try:
        if not phone.serve_off(phone.run_tailscale, host, port):
            typer.echo("`tailscale serve` had no entry of Surplus; nothing changed there.")
    except phone.PhoneError as exc:
        raise _phone_fail(f"The `tailscale serve` entry could not be removed: {exc}") from None


@app.command()
def install(
    start: Annotated[bool, typer.Option(help="Enable and start the service now")] = True,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print the unit file and do nothing")] = False,
    port: int = 8765,
) -> None:
    """Run Surplus as a systemd user service: it starts at login and restarts after a crash."""
    from surplus import install as inst

    text = inst.render_unit(
        inst.surplus_executable(),
        REPO_ROOT,
        inst.service_path_env(),
        dict(os.environ),
        port,
        shutil.which("uv"),
    )
    target = inst.unit_dir() / inst.UNIT_NAME
    if dry_run:
        typer.echo(f"# {target}\n{text}")
        return
    if shutil.which("systemctl") is None:
        typer.secho("systemctl not found: this needs systemd.", fg="red")
        raise typer.Exit(1)
    already = inst.service_state()
    if start and inst.port_in_use(port) and not already.active:
        typer.secho(
            f"Something already listens on 127.0.0.1:{port} (a `surplus serve` you started?). Stop it first,"
            " or use --no-start and start the service later.",
            fg="red",
        )
        raise typer.Exit(1)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    inst.systemctl("daemon-reload")
    if start:
        res = inst.systemctl("enable", "--now", inst.UNIT_NAME)
        if res.returncode != 0:
            typer.secho(f"systemctl failed: {res.stderr.strip()}", fg="red")
            raise typer.Exit(1)
        if already.active:
            inst.systemctl("restart", inst.UNIT_NAME)
    typer.echo(f"Wrote {target}.")
    from surplus import desktop

    entry = desktop.install_launcher(inst.surplus_executable(), port)
    typer.echo(f"Added Surplus to your app menu ({entry.name}); `surplus app` opens the window.")
    typer.echo(f"Service: {inst.service_state().describe()}")
    typer.echo("Logs: journalctl --user -u surplus -f · sign-in link: surplus link")


@app.command()
def uninstall() -> None:
    """Stop and remove the systemd user service (your data and settings stay)."""
    from surplus import desktop
    from surplus import install as inst

    if desktop.remove_launcher():
        typer.echo("Removed the app-menu entry.")
    target = inst.unit_dir() / inst.UNIT_NAME
    if not target.exists():
        typer.echo("The service is not installed.")
        return
    inst.systemctl("disable", "--now", inst.UNIT_NAME)
    target.unlink()
    inst.systemctl("daemon-reload")
    typer.echo("Service removed. Your data in ~/.local/share/surplus and settings stay.")


@app.command()
def auto(
    state: Annotated[str | None, typer.Argument(help="on or off; omit to show the current state")] = None,
) -> None:
    """Turn automatic runs on or off (off by default). The server acts on it on its next tick."""
    from surplus import preferences

    if state is None:
        on = _with_session(preferences.auto_runs_enabled)
    elif state in ("on", "off"):
        on = _with_session(lambda s: preferences.set_auto_runs(s, state == "on"))
    else:
        raise typer.BadParameter("use on or off")
    typer.echo(
        "Automatic runs are ON: Surplus starts runs when the plan has room and you are idle."
        if on
        else "Automatic runs are off: runs start only when you press Run."
    )


@app.command("while-active")
def while_active(
    state: Annotated[str | None, typer.Argument(help="on or off; omit to show the current state")] = None,
) -> None:
    """Let automatic runs go on while you use Claude yourself (off by default; ADR 0024)."""
    from surplus import preferences

    if state is None:
        on = _with_session(preferences.run_while_active)
    elif state in ("on", "off"):
        on = _with_session(lambda s: preferences.set_run_while_active(s, state == "on"))
    else:
        raise typer.BadParameter("use on or off")
    typer.echo(
        "Agents keep running while you work. The plan still sets aside what you are expected to use plus a"
        " reserve, and your own use counts against every run's hard stop."
        if on
        else "Agents hold back while you work: no new automatic runs start when you are active."
        " Runs already going keep to their hard stops."
    )


@app.command("reset-message")
def reset_message(
    state: Annotated[str | None, typer.Argument(help="on or off; omit to show the current state")] = None,
) -> None:
    """Ask Claude for the reset time with one short message when a reset leaves it unknown (ADR 0040)."""
    from surplus import preferences

    if state is None:
        on = _with_session(preferences.reset_message_enabled)
    elif state in ("on", "off"):
        on = _with_session(lambda s: preferences.set_reset_message(s, state == "on"))
    else:
        raise typer.BadParameter("use on or off")
    typer.echo(
        "When Claude reports no reset time after a reset, Surplus sends one short Haiku message to get it,"
        " also when automatic runs are off: at most one an hour. It costs a little quota and starts the"
        " 5-hour window."
        if on
        else "Surplus never sends a message of its own. After a reset, the reset time may stay unknown and"
        " automatic runs may have to wait until you use Claude."
    )


@app.command()
def parallel(
    runs: Annotated[int | None, typer.Argument(help="1-4; omit to show the current number", min=1, max=4)] = (
        None
    ),
) -> None:
    """How many runs may work at once (default 1; ADR 0024). They share one budget."""
    from surplus import preferences

    if runs is None:
        value = _with_session(lambda s: preferences.parallel_runs(s, Settings().max_concurrent_runs))
    else:
        value = _with_session(lambda s: preferences.set_parallel_runs(s, runs))
    typer.echo(
        f"Up to {value} runs at once. They share the plan's room: more runs spend it sooner, not more of it."
        if value > 1
        else "One run at a time."
    )


def _run_service() -> RunService:
    """The same RunService the server uses, for review actions (no container is started)."""
    from surplus.api.app import resolve_claude_bin
    from surplus.clock import SystemClock
    from surplus.db.session import make_engine, make_sessionmaker, migrate
    from surplus.domain.events import EventBus
    from surplus.projects.registry import ProjectRegistry
    from surplus.projects.service import ProjectService
    from surplus.runner.container import PodmanRuntime
    from surplus.runner.service import RunService
    from surplus.secrets import CLAUDE_TOKEN, read_secret

    paths = Paths.from_env()
    paths.ensure()
    migrate(paths.db_url)
    sm = make_sessionmaker(make_engine(paths.db_url))
    settings = Settings.from_env()
    clock, bus = SystemClock(), EventBus()
    registry = ProjectRegistry(sm, paths.projects_root, clock, bus)
    projects = ProjectService(registry, home=Path.home(), protected=(paths.data_dir, paths.config_dir))
    return RunService(
        sm,
        paths,
        settings,
        clock,
        bus,
        registry,
        projects,
        PodmanRuntime(),
        token=lambda: read_secret(paths.secrets_file, CLAUDE_TOKEN),
        claude_bin=lambda: resolve_claude_bin(settings.claude_bin),
    )


@runs_app.command("list")
def runs_list(
    waiting: Annotated[bool, typer.Option("--waiting", help="only runs waiting for review")] = False,
    limit: int = 30,
) -> None:
    """Recent runs, newest first."""
    from surplus.runner.state import RunState

    svc = _run_service()
    rows = svc.list_runs(limit=200 if waiting else limit)
    if waiting:
        rows = [r for r in rows if r.state == RunState.AWAITING_FEEDBACK.value]
    for r in rows:
        spent = f"{r.spent_pct_est:.1f}pp" if r.spent_pct_est is not None else "-"
        typer.echo(
            f"r{r.id:<4} {r.project_id:<12} {r.task_id or '-':<6} {r.state:<18} {r.exit_reason or '-':<16}"
            f" tests={r.verified_tests or '-':<5} commits={r.commits:<2} {spent:>7} {r.rating or '-':<4}"
            f"  {(r.task_title or '')[:50]}"
        )
    if not rows:
        typer.echo("No runs." if not waiting else "No run waits for review.")


@runs_app.command("show")
def runs_show(
    run_id: Annotated[int, typer.Argument(help="the run number (17 for r17)")],
    diff: Annotated[bool, typer.Option("--diff", help="print the diff against its base")] = False,
) -> None:
    """A run's report, and optionally its diff."""
    from surplus.runner.report import RunReport

    svc = _run_service()
    try:
        r = svc.get(run_id)
    except KeyError as exc:
        raise typer.BadParameter(f"no run r{run_id}") from exc
    typer.echo(f"r{r.id} · {r.project_id} · {r.task_id or '-'} {r.task_title or ''}")
    rated = f", rated {r.rating}" if r.rating else ""
    typer.echo(
        f"{r.state} ({r.exit_reason or '-'}), tests {r.verified_tests or '-'}, {r.commits} commits{rated}"
    )
    typer.echo(f"branch {r.branch or '-'} from {r.base_branch or '-'} @ {(r.base_sha or '-')[:10]}")
    if r.report_json:
        rep = RunReport.model_validate_json(r.report_json)
        typer.echo(f"\n{rep.summary}")
        for d in rep.done:
            typer.echo(f"  + {d}")
        for d in rep.not_done:
            typer.echo(f"  - {d}")
    if diff and r.branch:
        text, truncated = svc.diff(run_id)
        typer.echo("\n" + text + ("\n[diff truncated]" if truncated else ""))


@runs_app.command("merge")
def runs_merge(run_id: Annotated[int, typer.Argument(help="the run number")]) -> None:
    """Merge a finished run's branch into its base branch (the same checks as the dashboard's Merge)."""
    from surplus.runner.service import ConflictingRunError, RunActionError

    try:
        row = asyncio.run(_run_service().merge(run_id))
    except ConflictingRunError as exc:
        hint = "Press Merge in the dashboard or the app: Claude then combines them."
        typer.secho(f"r{run_id} not merged: {exc}. {hint}", fg="red", err=True)
        raise typer.Exit(1) from exc
    except RunActionError as exc:
        typer.secho(f"r{run_id} not merged: {exc}", fg="red", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Merged r{row.id} ({row.branch}).")


@runs_app.command("discard")
def runs_discard(
    run_id: Annotated[int, typer.Argument(help="the run number")],
    yes: Annotated[bool, typer.Option("--yes", help="do not ask")] = False,
) -> None:
    """Discard a run waiting for review: its branch is deleted."""
    from surplus.runner.service import RunActionError

    if not yes:
        typer.confirm(f"Discard r{run_id} and delete its branch?", abort=True)
    try:
        row = asyncio.run(_run_service().discard(run_id))
    except RunActionError as exc:
        typer.secho(f"r{run_id} not discarded: {exc}", fg="red", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Discarded r{row.id}.")


TELEGRAM_TOKEN_PATTERN = r"^\d{5,15}:[A-Za-z0-9_-]{30,64}$"  # noqa: S105 - a pattern, not a secret


@telegram_app.command("token")
def telegram_token() -> None:
    """Store the bot token from @BotFather in secrets.env (typed hidden; never printed or logged)."""
    import getpass
    import re

    from surplus.secrets import TELEGRAM_TOKEN, write_secret

    paths = Paths.from_env()
    paths.ensure()
    value = getpass.getpass("Bot token from @BotFather (hidden): ").strip()
    if not re.fullmatch(TELEGRAM_TOKEN_PATTERN, value):
        raise typer.BadParameter("that does not look like a bot token (digits:letters, from @BotFather)")
    write_secret(paths.secrets_file, TELEGRAM_TOKEN, value)
    typer.echo(
        f"Saved {TELEGRAM_TOKEN} in {paths.secrets_file} (0600). The running server picks it up within a"
        " minute; then run `surplus telegram pair`."
    )


@telegram_app.command("pair")
def telegram_pair() -> None:
    """Print a one-time pairing code (10 minutes). Send `/pair CODE` to your bot from your phone."""
    from surplus.clock import SystemClock
    from surplus.notify import pairing

    code = _with_session(lambda s: pairing.issue_code(s, SystemClock().now()))
    typer.echo(f"Send this to your bot within 10 minutes:  /pair {code.code}")


@telegram_app.command("digest")
def telegram_digest(
    at: Annotated[str | None, typer.Argument(help="HH:MM local time, or off; omit to show it")] = None,
) -> None:
    """A daily digest on the phone: yesterday's agent work, the week, what waits for you (opt-in)."""
    from surplus.notify import pairing, schedule

    if at is None:
        value = _with_session(pairing.digest_at)
    else:
        try:
            value = None if at == "off" else schedule.parse_time(at).strftime("%H:%M")
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
        _with_session(lambda s: pairing.set_digest_at(s, value))
    typer.echo(f"Daily digest at {value} (local time)." if value else "Daily digest off.")


@telegram_app.command("unpair")
def telegram_unpair() -> None:
    """Forget the paired chat: the bot ignores everyone until you pair again."""
    from surplus.notify import pairing

    had = _with_session(pairing.unpair)
    typer.echo("Unpaired." if had else "No chat was paired.")


@telegram_app.command("status")
def telegram_status() -> None:
    """Is a token stored, and which chat is paired?"""
    from surplus.notify import pairing
    from surplus.secrets import TELEGRAM_TOKEN, has_secret

    paths = Paths.from_env()
    p = _with_session(pairing.paired)
    token = has_secret(paths.secrets_file, TELEGRAM_TOKEN)
    typer.echo(f"Token: {'stored' if token else 'not set (surplus telegram token)'}")
    typer.echo(
        f"Paired with {p.name or 'a chat'} since {p.paired_at:%Y-%m-%d %H:%M} UTC"
        if p
        else "Not paired (surplus telegram pair)"
    )


@telegram_app.command("test")
def telegram_test() -> None:
    """Send one test message to the paired chat, or say why not. Works while the server is down."""
    from surplus.notify import pairing, ping, telegram_api
    from surplus.secrets import TELEGRAM_TOKEN, read_secret

    owner = _with_session(pairing.paired)
    token = read_secret(Paths.from_env().secrets_file, TELEGRAM_TOKEN)
    try:
        sent_to = asyncio.run(ping.send_test(token, owner, telegram_api.HttpTelegramApi))
    except ping.NotSentError as exc:
        typer.secho(f"Not sent: {exc}", fg="red", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Sent a test message to {sent_to.name or 'the paired chat'}.")


@ntfy_app.command("url")
def ntfy_url() -> None:
    """Store your ntfy topic URL in secrets.env (typed hidden; never printed or logged). Turns pushes on."""
    import getpass

    from surplus.notify.ntfy import parse_url
    from surplus.secrets import NTFY_URL, write_secret

    paths = Paths.from_env()
    paths.ensure()
    value = getpass.getpass("ntfy topic URL, e.g. https://ntfy.sh/<long random topic> (hidden): ").strip()
    try:
        parse_url(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    write_secret(paths.secrets_file, NTFY_URL, value)
    typer.echo(
        f"Saved {NTFY_URL} in {paths.secrets_file} (0600). The running server pushes from now on;"
        " `surplus ntfy test` sends a test push."
    )


@ntfy_app.command("test")
def ntfy_test() -> None:
    """Send a test push to the stored topic."""
    from surplus.notify import messages as msg
    from surplus.notify.ntfy import HttpNtfyApi, NtfyError
    from surplus.secrets import NTFY_URL, read_secret

    url = read_secret(Paths.from_env().secrets_file, NTFY_URL)
    if not url:
        typer.echo("No ntfy URL stored (surplus ntfy url).", err=True)
        raise typer.Exit(1)

    async def send() -> None:
        api = HttpNtfyApi(url)
        try:
            await api.publish(msg.Push("Surplus", "Test push: ntfy works.", tags=("tada",)))
        finally:
            await api.aclose()

    try:
        asyncio.run(send())
    except (ValueError, NtfyError) as exc:
        typer.echo(f"The test push failed: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo("Sent. It should be on your phone now.")


@ntfy_app.command("off")
def ntfy_off() -> None:
    """Remove the ntfy URL from secrets.env: pushes stop at once."""
    from surplus.secrets import NTFY_URL, remove_secret

    had = remove_secret(Paths.from_env().secrets_file, NTFY_URL)
    typer.echo("ntfy pushes off." if had else "No ntfy URL was stored.")


@ntfy_app.command("status")
def ntfy_status() -> None:
    """Is an ntfy URL stored? (The URL itself is never shown.)"""
    from surplus.secrets import NTFY_URL, has_secret

    stored = has_secret(Paths.from_env().secrets_file, NTFY_URL)
    typer.echo("ntfy: on (URL stored)" if stored else "ntfy: off (surplus ntfy url)")


@calendar_app.command("url")
def calendar_url(
    on_demand: Annotated[
        bool,
        typer.Option("--on-demand", help="Fetch it only when you ask; only raises the P90 (ADR 0049)"),
    ] = False,
) -> None:
    """Store your calendar's private ICS link in secrets.env (typed hidden; never printed or logged).
    Surplus reads it every hour, or with --on-demand only when you ask."""
    import getpass

    from surplus import preferences
    from surplus.collector.sources.calendar import parse_url
    from surplus.collector.sources.ics import normalise_url
    from surplus.secrets import CALENDAR_URL, ICS_URL, write_secret

    paths = Paths.from_env()
    paths.ensure()
    value = getpass.getpass("Private ICS link of your calendar, https:// or webcal:// (hidden): ").strip()
    try:
        value = parse_url(value) if on_demand else normalise_url(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    if on_demand:
        write_secret(paths.secrets_file, ICS_URL, value)
        _with_session(preferences.clear_calendar)  # busy times of another calendar would mislead
        typer.echo(
            f"Saved {ICS_URL} in {paths.secrets_file} (0600). Fetch it with `surplus calendar refresh`."
        )
        return
    write_secret(paths.secrets_file, CALENDAR_URL, value)
    typer.echo(
        f"Saved {CALENDAR_URL} in {paths.secrets_file} (0600). Surplus only reads it, and keeps only the"
        " times you are busy.\n`surplus calendar test` checks the link. The running server scores the"
        " forecast with it within a few minutes; the Forecast backtest card shows whether it helps."
    )


@calendar_app.command("test")
def calendar_test() -> None:
    """Read the stored calendar once and say how much of the next 7 days is busy."""
    from surplus.clock import SystemClock
    from surplus.collector.sources.ics import CalendarError, fetch_ics, parse_busy
    from surplus.secrets import CALENDAR_URL, read_secret

    url = read_secret(Paths.from_env().secrets_file, CALENDAR_URL)
    if not url:
        typer.echo("No calendar link stored (surplus calendar url).", err=True)
        raise typer.Exit(1)
    now = SystemClock().now()
    try:
        busy = parse_busy(fetch_ics(url), now, now + timedelta(days=7), Settings.from_env().tz())
    except CalendarError as exc:
        typer.echo(f"Failed: {exc}", err=True)
        raise typer.Exit(1) from None
    hours_busy = sum((b - a).total_seconds() for a, b in busy.spans) / 3600
    typer.echo(f"The calendar works: {hours_busy:.1f} of the next 168 hours are busy.")


@calendar_app.command("refresh")
def calendar_refresh() -> None:
    """Fetch the on-demand calendar now and keep only its busy times. Surplus never does that by itself."""
    from surplus import preferences
    from surplus.clock import SystemClock
    from surplus.collector.sources.calendar import CalendarError, fetch
    from surplus.secrets import ICS_URL, read_secret

    url = read_secret(Paths.from_env().secrets_file, ICS_URL)
    if url is None:
        typer.echo("No on-demand calendar link stored (surplus calendar url --on-demand).", err=True)
        raise typer.Exit(1)
    try:
        cal = fetch(url, SystemClock().now(), Settings.from_env().tz())
    except CalendarError as exc:
        typer.echo(f"Not refreshed: {exc}.", err=True)
        raise typer.Exit(1) from None
    _with_session(lambda s: preferences.set_calendar(s, cal))
    typer.echo(f"Fetched: {len(cal.spans)} busy times. Only the times are kept, for the v2 forecast.")


@calendar_app.command("status")
def calendar_status() -> None:
    """Which calendar links are stored, and when was the on-demand one last fetched? (Never the links.)"""
    from surplus import preferences
    from surplus.secrets import CALENDAR_URL, ICS_URL, has_secret

    secrets_file = Paths.from_env().secrets_file
    stored = has_secret(secrets_file, CALENDAR_URL)
    typer.echo("calendar: on (link stored)" if stored else "calendar: off (surplus calendar url)")
    stored = has_secret(secrets_file, ICS_URL)
    cal = _with_session(preferences.get_calendar)
    fetched = f"last fetched {cal.fetched_at:%Y-%m-%d %H:%M} UTC" if cal else "never fetched"
    link = "link stored" if stored else "no link (surplus calendar url --on-demand)"
    typer.echo(f"on-demand calendar: {link}, {fetched}.")


@calendar_app.command("off")
def calendar_off() -> None:
    """Remove the calendar links and the stored busy times: the forecast does without them within a minute."""
    from surplus import preferences
    from surplus.secrets import CALENDAR_URL, ICS_URL, remove_secrets

    had_link = remove_secrets(Paths.from_env().secrets_file, (CALENDAR_URL, ICS_URL))
    had_times = _with_session(preferences.clear_calendar)
    typer.echo("Calendar off." if had_link or had_times else "No calendar link was stored.")


@email_app.command("setup")
def email_setup() -> None:
    """Store your mail server and login in secrets.env (the password is typed hidden, never printed)."""
    import getpass

    from surplus.notify import email
    from surplus.secrets import SMTP_KEYS, replace_secrets

    paths = Paths.from_env()
    paths.ensure()
    values = {"SMTP_HOST": typer.prompt("SMTP server, e.g. smtp.gmail.com").strip()}
    values["SMTP_PORT"] = typer.prompt(
        "Port (587 STARTTLS, 465 TLS)", default=str(email.DEFAULT_PORT)
    ).strip()
    if values["SMTP_HOST"].lower() in email.LOOPBACK:
        values["SMTP_SECURITY"] = typer.prompt("Security (starttls, tls or none)", default="none").strip()
    values["SMTP_USER"] = typer.prompt("User name (empty: no login)", default="", show_default=False).strip()
    if values["SMTP_USER"]:
        values["SMTP_PASSWORD"] = getpass.getpass("Password, or app password (hidden): ").strip()
    if "@" not in values["SMTP_USER"]:
        values["SMTP_FROM"] = typer.prompt("Send from (e-mail address)").strip()
    sender = values.get("SMTP_FROM") or values["SMTP_USER"]
    values["SMTP_TO"] = typer.prompt("Send the digest to", default=sender).strip()
    try:
        email.parse_settings(values)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    replace_secrets(paths.secrets_file, SMTP_KEYS, {k: v for k, v in values.items() if v})
    typer.echo(
        f"Saved in {paths.secrets_file} (0600). `surplus email test` sends a test e-mail;"
        " `surplus email digest 08:00` turns the daily digest on."
    )


@email_app.command("digest")
def email_digest(
    at: Annotated[str | None, typer.Argument(help="HH:MM local time, or off; omit to show it")] = None,
) -> None:
    """A daily digest by e-mail: yesterday's agent work, the week, what waits for you (opt-in)."""
    from surplus.notify import email, schedule
    from surplus.secrets import has_secret

    if at is None:
        value = _with_session(email.digest_at)
    else:
        try:
            value = None if at == "off" else schedule.parse_time(at).strftime("%H:%M")
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
        _with_session(lambda s: email.set_digest_at(s, value))
    typer.echo(f"Daily e-mail digest at {value} (local time)." if value else "Daily e-mail digest off.")
    if value and not has_secret(Paths.from_env().secrets_file, "SMTP_HOST"):
        typer.echo("No mail server is stored yet, so nothing is sent: run `surplus email setup`.")


@email_app.command("test")
def email_test() -> None:
    """Send one test e-mail, or say why not. Works while the server is down."""
    from surplus.clock import SystemClock
    from surplus.notify import email
    from surplus.secrets import SMTP_KEYS, read_secrets

    try:
        cfg = email.parse_settings(read_secrets(Paths.from_env().secrets_file, SMTP_KEYS))
        if cfg is None:
            raise ValueError("no mail server is stored (surplus email setup)")
        body = "This is a test e-mail from Surplus. The daily digest arrives at this address.\n"
        email.send(cfg, email.compose(cfg, "Surplus: test e-mail", body, SystemClock().now()))
    except (ValueError, email.EmailError) as exc:
        typer.secho(f"Not sent: {exc}", fg="red", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Sent a test e-mail to {cfg.to}.")


@email_app.command("status")
def email_status() -> None:
    """Which mail server is stored, and when does the digest go out? (The password is never shown.)"""
    from surplus.notify import email
    from surplus.secrets import SMTP_KEYS, read_secrets

    at, last = _with_session(lambda s: (email.digest_at(s), email.last_sent(s)))
    try:
        cfg = email.parse_settings(read_secrets(Paths.from_env().secrets_file, SMTP_KEYS))
        server = (
            f"{cfg.host}:{cfg.port} ({cfg.security}), to {cfg.to}" if cfg else "not set (surplus email setup)"
        )
    except ValueError as exc:
        server = f"not usable: {exc}"
    typer.echo(f"Mail server: {server}")
    typer.echo(f"Daily digest: {f'at {at} (local time)' if at else 'off (surplus email digest 08:00)'}")
    if last:
        typer.echo(f"Last sent: {last.isoformat()}")


@email_app.command("off")
def email_off() -> None:
    """Turn the digest off and remove the mail server, login included, from secrets.env."""
    from surplus.notify import email
    from surplus.secrets import SMTP_KEYS, remove_secrets

    _with_session(lambda s: email.set_digest_at(s, None))
    had = remove_secrets(Paths.from_env().secrets_file, SMTP_KEYS)
    typer.echo("E-mail digest off" + (", mail settings removed." if had else ". No mail server was stored."))


@app.command()
def forecast(
    risk: Annotated[
        str | None, typer.Argument(help="cautious, balanced or aggressive; omit to show the current one")
    ] = None,
) -> None:
    """How Surplus forecasts your own use for the rest of the week (default cautious; ADR 0025)."""
    from surplus import preferences

    if risk is None:
        value = _with_session(preferences.forecast_risk)
    else:
        try:
            value = _with_session(lambda s: preferences.set_forecast_risk(s, risk))
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
    explain = {
        "cautious": "plans for your busiest past week. After a heavy week, the next one mostly goes unused.",
        "balanced": "plans for your 75th-percentile week. Normal weeks fill up; in a deadline week heavier"
        " than that you can run short near the end, so pause Surplus when a deadline is coming.",
        "aggressive": "plans for your median week. Fills almost every normal week, with the highest chance"
        " of running short in a busy week.",
    }
    typer.echo(f"Forecast: {value}: {explain[value]}")


@app.command()
def target(
    pct: Annotated[
        float | None, typer.Argument(help="50-100; omit to show the current target", min=50, max=100)
    ] = None,
) -> None:
    """How full your week may end (default 90). Above 90 applies only in the last 48 h before the reset
    (from up to 96 h before it when quiet hours or holiday mode close most of those)."""
    from surplus import preferences

    if pct is None:
        value = _with_session(preferences.weekly_target)
    else:
        value = _with_session(lambda s: preferences.set_weekly_target(s, pct))
    extra = (
        f" Agents may fill the week up to 90% until 48 h before the reset (earlier, at most 96 h, when quiet"
        f" hours or holiday mode close most of those 48 h), then up to {value:.0f}%,"
        " always after what Surplus expects you to use and a small reserve."
        if value > 90
        else " This is the weekly hard stop for agent runs all week."
    )
    typer.echo(f"Weekly target: {value:.0f}%.{extra}")


@app.command("forecast-model")
def forecast_model(
    model: Annotated[str | None, typer.Argument(help="v1 to go back to the baseline; omit to show")] = None,
) -> None:
    """Show the near-term forecast model, or go back to v1 (ADR 0029). Promote v2 from the dashboard,
    which checks the backtest first."""
    from surplus import preferences
    from surplus.predictor.promotion import ForecastModel

    if model is None:
        current = _with_session(preferences.forecast_model)
    elif model == ForecastModel.V1.value:
        current = _with_session(lambda s: preferences.set_forecast_model(s, ForecastModel.V1))
    elif model == ForecastModel.V2.value:
        raise typer.BadParameter(
            "promote v2 on the Settings page (Forecast model): only the server can check that v2 beats v1"
        )
    else:
        raise typer.BadParameter("use v1, or omit it to show the current model")
    typer.echo(
        "Near-term forecast: v2 (promoted). The plan uses it only while it beats v1 on the backtest;"
        " `surplus forecast-model v1` goes back."
        if current is ForecastModel.V2
        else "Near-term forecast: v1 (the seasonal baseline)."
    )


@app.command()
def hours(
    spec: Annotated[
        str | None,
        typer.Argument(help="e.g. 'mon-fri 09:00-18:00' or 'mon-fri 9-18; sat 10-13'; 'none' removes it"),
    ] = None,
) -> None:
    """Show or set your typical working hours (the cold-start template of the predictor)."""
    from surplus import preferences

    if spec is None:
        current = _with_session(preferences.get_working_hours)
        typer.echo(f"Working hours: {current.describe()}" if current else "No working hours set.")
        return
    try:
        result = _with_session(
            lambda s: preferences.set_working_hours(s, None if spec.strip().lower() == "none" else spec)
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"Working hours: {result.describe()}" if result else "Working hours removed.")


@app.command()
def quiet(
    spec: Annotated[
        str | None,
        typer.Argument(help="e.g. 'mon-sun 22:00-24:00; mon-sun 0-7'; 'none' removes them; omit to show"),
    ] = None,
) -> None:
    """Quiet hours: when no automatic run may start or keep running (ADR 0030). Manual runs are unaffected."""
    from surplus import preferences

    if spec is None:
        current = _with_session(preferences.get_quiet_hours)
        typer.echo(f"Quiet hours: {current.describe()}" if current else "No quiet hours set.")
        return
    try:
        result = _with_session(
            lambda s: preferences.set_quiet_hours(s, None if spec.strip().lower() == "none" else spec)
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(f"Quiet hours: {result.describe()}" if result else "Quiet hours removed.")


@app.command()
def holiday(
    first: Annotated[
        str | None, typer.Argument(help="First day (YYYY-MM-DD), or 'off'; omit to show the current holiday")
    ] = None,
    last: Annotated[str | None, typer.Argument(help="Last day (YYYY-MM-DD), included")] = None,
    allow_runs: Annotated[
        bool,
        typer.Option(
            "--allow-runs/--block-runs",
            help="Allow automatic runs at any hour while away (quiet hours too), or block them (default)",
        ),
    ] = False,
) -> None:
    """Holiday mode: block automatic runs while you are away, or let them run around the clock (ADR 0030)."""
    from datetime import date

    from surplus import preferences
    from surplus.clock import SystemClock
    from surplus.optimizer.quiet import holiday_from_dates

    now = SystemClock().now()
    tz = Settings.from_env().tz()
    if first == "off":
        had = _with_session(preferences.clear_holiday)
        typer.echo("Holiday mode ended." if had else "No holiday was set.")
        return
    if first is None:
        current = _with_session(lambda s: preferences.get_holiday(s, now))
    else:
        try:
            h = holiday_from_dates(
                date.fromisoformat(first), date.fromisoformat(last or first), allow_runs, tz, now
            )
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
        current = _with_session(lambda s: preferences.set_holiday(s, h))
    if current is None:
        typer.echo("No holiday set.")
        return
    last_day = (current.end - timedelta(microseconds=1)).astimezone(tz).date()
    what = "automatic runs at any hour" if current.allow_runs else "no automatic runs"
    typer.echo(f"Holiday {current.start.astimezone(tz).date()} to {last_day}: {what}.")


@app.command("days-off")
def days_off(
    first: Annotated[str | None, typer.Argument(help="First day (YYYY-MM-DD); omit to show the list")] = None,
    last: Annotated[str | None, typer.Argument(help="Last day (YYYY-MM-DD), included")] = None,
    remove: Annotated[bool, typer.Option("--remove", help="Take these days off the list again")] = False,
) -> None:
    """Days off for the v2 forecast, past ones too: it learns from them (ADR 0049). They do not start or stop
    agents; `surplus holiday` does."""
    from datetime import date

    from surplus import preferences
    from surplus.predictor.context import day_ranges, days_in, without

    if first is None:
        days = _with_session(preferences.get_days_off)
    else:
        try:
            start, end = date.fromisoformat(first), date.fromisoformat(last or first)

            def change(session: Session) -> frozenset[date]:
                known = preferences.get_days_off(session)
                changed = without(known, start, end) if remove else known | days_in(start, end)
                return preferences.set_days_off(session, changed)

            days = _with_session(change)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
    typer.echo("Days off: " + ("; ".join(map(str, day_ranges(days))) or "none") + ".")


@app.command()
def simulate(
    profile: Annotated[
        str, typer.Option(help="light, heavy-weekday, irregular, deadline-weeks (a stress case) or all")
    ] = "all",
    weeks: Annotated[int, typer.Option(min=1, max=52)] = 4,
    seed: Annotated[int, typer.Option()] = 1,
    target: Annotated[float, typer.Option(help="the weekly target, 50-100", min=50, max=100)] = 90,
    parallel: Annotated[int, typer.Option(help="runs at once", min=1, max=4)] = 1,
    while_active: Annotated[bool, typer.Option(help="agents keep running while the user works")] = False,
    quiet_hours: Annotated[
        str | None, typer.Option(help="no automatic runs then, UTC, e.g. 'mon-sun 22-24; mon-sun 0-7'")
    ] = None,
) -> None:
    """Replay a synthetic user through predictor, planner and guard rails with a fake runner (plan §13).

    Exits with 1 if any user-blocked incident happened.
    """
    from surplus.optimizer.budget import BudgetConfig
    from surplus.simulator.engine import SimConfig
    from surplus.simulator.engine import simulate as run_sim
    from surplus.simulator.profiles import PROFILES, STRESS_PROFILES

    known = {**PROFILES, **STRESS_PROFILES}
    names = list(PROFILES) if profile == "all" else [profile]
    unknown = [n for n in names if n not in known]
    if unknown:
        raise typer.BadParameter(f"unknown profile {unknown[0]}; choose from {', '.join(known)} or all")
    if quiet_hours:
        from surplus.predictor.template import parse_working_hours

        try:
            parse_working_hours(quiet_hours)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
    incidents = 0
    for name in names:
        cfg = SimConfig(
            weeks=weeks,
            seed=seed,
            budget=BudgetConfig.for_target(target),
            parallel=parallel,
            while_active=while_active,
            quiet_hours=quiet_hours,
        )
        res = run_sim(known[name], cfg)
        incidents += len(res.incidents)
        typer.echo(res.summary())
        for w in res.weeks:
            typer.echo(
                f"  week of {w.start:%Y-%m-%d}: you {w.user_pct:5.1f}% + agents {w.agent_pct:5.1f}%"
                f" = {w.total_pct:5.1f}% of the weekly limit"
            )
    if incidents:
        raise typer.Exit(1)


@app.command("simulate-cost-fit")
def simulate_cost_fit(
    profile: Annotated[
        str, typer.Option(help="light, heavy-weekday, irregular, deadline-weeks or all")
    ] = "all",
    chat_share: Annotated[
        str, typer.Option(help="comma-separated shares of usage the logs cannot see, each 0-0.9")
    ] = "0,0.15,0.3,0.5",
    seeds: Annotated[int, typer.Option(help="seeds per cell (1..N)", min=1, max=50)] = 5,
    weeks: Annotated[int, typer.Option(min=1, max=12)] = 4,
    reading_every: Annotated[
        int,
        typer.Option(help="15-min slots between paired readings (1 = the collector's 15 min)", min=1, max=24),
    ] = 1,
) -> None:
    """Measure how much the invisible-usage filter improves the weekly cost coefficient (ADR 0027, 0033).

    Synthetic logs, whole-percent readings and chat usage the logs cannot see; the production cost fit runs
    with and without the filter, with and without the probe's surface breakdown. Spends no quota.
    """
    from surplus.simulator.cost_fit import format_table, summarise
    from surplus.simulator.profiles import PROFILES, STRESS_PROFILES

    known = {**PROFILES, **STRESS_PROFILES}
    names = list(known) if profile == "all" else [profile]
    if any(n not in known for n in names):
        raise typer.BadParameter(f"unknown profile {profile}; choose from {', '.join(known)} or all")
    try:
        shares = [float(x) for x in chat_share.split(",") if x.strip()]
    except ValueError as exc:
        raise typer.BadParameter(f"chat shares must be numbers: {chat_share}") from exc
    if not shares or any(not 0 <= s <= 0.9 for s in shares):
        raise typer.BadParameter("chat shares must be between 0 and 0.9")
    cells = [
        summarise(known[name], share, surfaces, range(1, seeds + 1), weeks=weeks, reading_every=reading_every)
        for name in names
        for share in shares
        for surfaces in (True, False)
    ]
    typer.echo(format_table(cells))
    typer.echo(
        "plain = fit without the filter, filter = with it (ADR 0027). Ratio = estimated / true cost of the "
        "logged usage (> 1 over-estimates spend, the safe side). lowc = fits flagged low_confidence. "
        "caught = dirty windows dropped, false = clean windows dropped per seed."
    )


@app.command()
def openapi(out: Path = Path("openapi.json")) -> None:
    """Write the OpenAPI schema (the frontend's typed client is generated from it)."""
    import tempfile

    from surplus.api.app import create_app

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        paths = Paths(data_dir=base / "data", config_dir=base / "config", claude_dir=base / "claude")
        schema = create_app(paths, Settings(), background=False).openapi()
    out.write_text(json.dumps(schema, indent=2) + "\n")
    typer.echo(f"wrote {out}")


@statusline_app.command("spool")
def statusline_spool() -> None:
    """Status-line command: spool rate limits from stdin, print a short status. Never fails."""
    try:
        from surplus.collector.sources.statusline import append_to_spool, spool_line

        line, text = spool_line(sys.stdin.read(), datetime.now(UTC))
        if line is not None:
            append_to_spool(Paths.from_env().statusline_spool, line)
        typer.echo(text)
    except Exception:
        typer.echo("")


@statusline_app.command("install")
def statusline_install(
    apply: Annotated[
        bool, typer.Option("--apply", help="Write ~/.claude/settings.json (a backup is made)")
    ] = False,
) -> None:
    """Show (or, with --apply, add) the statusLine entry. Refuses to replace an existing status line."""
    paths = Paths.from_env()
    settings_file = paths.claude_dir / "settings.json"
    exe = shutil.which("surplus") or str(Path(sys.argv[0]).resolve())
    entry = {"type": "command", "command": f"{exe} statusline spool"}
    current = json.loads(settings_file.read_text()) if settings_file.exists() else {}
    if "statusLine" in current:
        typer.secho(
            "A statusLine is already configured; not replacing it. To feed Surplus as well, pipe its stdin "
            f"through `{entry['command']}` in your own script.",
            fg="yellow",
        )
        raise typer.Exit(1)
    if not apply:
        typer.echo(f"Would add to {settings_file}:\n" + json.dumps({"statusLine": entry}, indent=2))
        typer.echo("Re-run with --apply to write it.")
        return
    if settings_file.exists():
        backup = settings_file.with_suffix(f".json.surplus-backup-{datetime.now(UTC):%Y%m%dT%H%M%SZ}")
        shutil.copy2(settings_file, backup)
        typer.echo(f"Backup: {backup}")
    current["statusLine"] = entry
    settings_file.write_text(json.dumps(current, indent=2) + "\n")
    typer.secho("Status line installed.", fg="green")


if __name__ == "__main__":
    app()


@runner_app.command("build")
def runner_build(
    containerfile: Annotated[Path, typer.Option(help="Containerfile to build")] = CONTAINERFILE,
    tag: Annotated[str | None, typer.Option(help="Image tag (default: the configured runner image)")] = None,
) -> None:
    """Build the runner image with rootless Podman (downloads Debian packages; no Claude quota)."""
    import subprocess

    image = tag or Settings.from_env().runner_image
    if not containerfile.is_file():
        typer.secho(f"{containerfile} not found", fg="red", err=True)
        raise typer.Exit(2)
    cmd = build_command(image, containerfile)
    typer.echo(" ".join(cmd))
    rc = subprocess.call(cmd)
    if rc != 0:
        raise typer.Exit(rc)
    typer.secho(f"built {image}", fg="green")
