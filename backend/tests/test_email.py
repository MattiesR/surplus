# ruff: noqa: F811 - the run fixtures (`env`) are imported from test_runner_service
"""The digest by e-mail (Phase 6, ADR 0044), against a fake SMTP server on 127.0.0.1: opt-in, encrypted, once a day."""

from __future__ import annotations

import io
import stat
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
import structlog
from fixtures.fake_smtp import FakeSmtp
from structlog.testing import capture_logs
from test_runner_service import (  # noqa: F401 - fixtures
    Env,
    add_readings,
    env,
    git_identity,
    hello_agent,
    run_to_end,
)
from typer.testing import CliRunner

from surplus.cli import app as cli_app
from surplus.collector.service import Collector
from surplus.config import Paths, Settings
from surplus.inbox import Inbox
from surplus.notify import email as em
from surplus.notify import messages as msg
from surplus.secrets import SMTP_KEYS, parse_env, read_secrets, remove_secrets, replace_secrets, write_secret

PASSWORD = "Xq7v-K2mP-9wLr"
ME = "me@example.org"
NOW = datetime(2026, 12, 23, 7, 0, tzinfo=UTC)
VALUES = {"SMTP_HOST": "mail.example.org", "SMTP_USER": ME, "SMTP_PASSWORD": PASSWORD}


@pytest.fixture
def smtp(tmp_path: Path) -> Iterator[FakeSmtp]:
    with FakeSmtp(tmp_path) as server:
        server.script.password = PASSWORD
        yield server


def values_for(server: FakeSmtp, **extra: str) -> dict[str, str]:
    return {**VALUES, "SMTP_HOST": "127.0.0.1", "SMTP_PORT": str(server.port), **extra}


def settings_for(server: FakeSmtp, **extra: str) -> em.SmtpSettings:
    cfg = em.parse_settings(values_for(server, **extra))
    assert cfg is not None
    return cfg


def a_message(cfg: em.SmtpSettings) -> EmailMessage:
    return em.compose(cfg, "Hello ✅", "Week: 5% used · ☀️\n", NOW)


# ------------------------------------------------------------------ pure parts


def test_settings_have_safe_defaults() -> None:
    assert em.parse_settings({}) is None  # not set up
    cfg = em.parse_settings(VALUES)
    assert cfg == em.SmtpSettings("mail.example.org", 587, "starttls", ME, PASSWORD, ME, ME)
    assert PASSWORD not in repr(cfg)
    tls = em.parse_settings({**VALUES, "SMTP_PORT": "465", "SMTP_TO": "you@example.org"})
    assert tls is not None and (tls.security, tls.to) == ("tls", "you@example.org")
    local = em.parse_settings({"SMTP_HOST": "localhost", "SMTP_SECURITY": "none", "SMTP_FROM": ME})
    assert local is not None and local.user is None


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"SMTP_SECURITY": "none"}, "on this computer"),
        ({"SMTP_SECURITY": "ssl3"}, "starttls, tls or none"),
        ({"SMTP_PORT": "99999"}, "SMTP_PORT"),
        ({"SMTP_PORT": "mail"}, "SMTP_PORT"),
        ({"SMTP_HOST": "https://mail.example.org"}, "SMTP_HOST"),
        ({"SMTP_PASSWORD": ""}, "belong together"),
        ({"SMTP_USER": ""}, "belong together"),
        ({"SMTP_USER": "plainname"}, "SMTP_FROM"),
        ({"SMTP_TO": "a@example.org, b@example.org"}, "SMTP_TO"),
        ({"SMTP_TO": "a@example.org\nBcc: b@example.org"}, "SMTP_TO"),
    ],
)
def test_wrong_settings_are_refused_without_the_password(change: dict[str, str], why: str) -> None:
    with pytest.raises(ValueError, match=why) as info:
        em.parse_settings({**VALUES, **change})
    assert PASSWORD not in str(info.value)


# ------------------------------------------------------------------ SMTP


def test_starttls_encrypts_before_login_and_mail(smtp: FakeSmtp) -> None:
    cfg = settings_for(smtp, SMTP_TO="you@example.org")
    em.send(cfg, a_message(cfg), smtp.client_context())
    [mail] = smtp.mails
    assert mail.encrypted and mail.user == ME and (mail.sender, mail.to) == (ME, ["you@example.org"])
    assert [c for c in smtp.commands if c.endswith("clear")] == ["EHLO clear", "STARTTLS clear"]
    assert set(smtp.greetings) == {"[127.0.0.1]"}  # not this computer's name
    m = message_from_bytes(mail.data, policy=policy.default)
    assert m["Subject"] == "Hello ✅" and m["To"] == "you@example.org" and ME in m["From"]
    assert m["Message-ID"].endswith("@example.org>") and m["Auto-Submitted"] == "auto-generated"
    assert "Week: 5% used · ☀️" in m.get_content()


def test_tls_from_the_first_byte(tmp_path: Path) -> None:
    with FakeSmtp(tmp_path, implicit_tls=True) as server:
        server.script.password = PASSWORD
        cfg = settings_for(server, SMTP_SECURITY="tls")
        em.send(cfg, a_message(cfg), server.client_context())
        assert len(server.mails) == 1 and all(c.endswith("tls") for c in server.commands)


def test_no_password_without_encryption_or_a_valid_certificate(smtp: FakeSmtp) -> None:
    cfg = settings_for(smtp)
    with pytest.raises(em.EmailError, match="certificate") as info:
        em.send(cfg, a_message(cfg))  # the default context does not trust the fake's certificate
    assert info.value.permanent
    smtp.script.starttls = False
    with pytest.raises(em.EmailError, match="STARTTLS") as info:
        em.send(cfg, a_message(cfg), smtp.client_context())
    assert info.value.permanent
    assert smtp.mails == [] and not any(c.startswith("AUTH") for c in smtp.commands)


@pytest.mark.parametrize(
    ("verb", "reply", "text", "permanent"),
    [
        ("AUTH", f"535 no {PASSWORD}", r"login \(535\)", True),
        ("AUTH", f"454 later {PASSWORD}", r"login \(454\)", False),
        ("MAIL", "550 no", r"SMTP_FROM \(550\)", True),
        ("RCPT", "550 no", r"SMTP_TO \(550\)", True),
        ("RCPT", "451 greylisted", r"SMTP_TO \(451\)", False),
        ("DATA", "554 spam", "error 554", True),
    ],
)
def test_refusals_keep_only_the_code(
    smtp: FakeSmtp, verb: str, reply: str, text: str, permanent: bool
) -> None:
    smtp.script.replies = {verb: reply}
    cfg = settings_for(smtp)
    with pytest.raises(em.EmailError, match=text) as info:
        em.send(cfg, a_message(cfg), smtp.client_context())
    assert info.value.permanent is permanent
    assert PASSWORD not in str(info.value) and info.value.__suppress_context__


def test_unreachable_server_and_odd_passwords() -> None:
    cfg = em.parse_settings({**VALUES, "SMTP_HOST": "127.0.0.1", "SMTP_PORT": "1"})
    assert cfg is not None
    with pytest.raises(em.EmailError, match="cannot be reached") as info:
        em.send(cfg, a_message(cfg))
    assert not info.value.permanent


def test_a_non_ascii_password_is_explained(smtp: FakeSmtp) -> None:
    cfg = settings_for(smtp, SMTP_PASSWORD="pässword")
    with pytest.raises(em.EmailError, match="ASCII") as info:
        em.send(cfg, a_message(cfg), smtp.client_context())
    assert "ä" not in str(info.value)


def test_a_failed_goodbye_after_delivery_is_not_a_failure(smtp: FakeSmtp) -> None:
    smtp.script.hang_up_on_quit = True
    cfg = settings_for(smtp)
    em.send(cfg, a_message(cfg), smtp.client_context())
    assert len(smtp.mails) == 1


# ------------------------------------------------------------------ the daily digest


def make(e: Env, paths: Paths, server: FakeSmtp, values: Mapping[str, str]) -> em.EmailDigest:
    inbox = Inbox(e.sm, e.clock, e.bus, e.projects)
    col = Collector(e.sm, paths, Settings(), e.clock, e.bus)

    def send(cfg: em.SmtpSettings, m: EmailMessage) -> None:
        em.send(cfg, m, server.client_context())

    return em.EmailDigest(e.sm, e.clock, lambda: values, e.svc, inbox, e.projects, col, sender=send)


def at_tomorrow(e: Env, hour: int, minute: int = 0) -> None:
    day = e.clock.now().date() + timedelta(days=1)
    e.clock.set(datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC))
    add_readings(e.sm, e.clock)


def turn_on(e: Env, at: str | None = "07:30") -> None:
    with e.sm.begin() as s:
        em.set_digest_at(s, at)


async def test_digest_goes_out_once_a_day(env: Env, paths: Paths, smtp: FakeSmtp) -> None:
    values = values_for(smtp)
    d = make(env, paths, smtp, values)
    env.runtime.agents.append(hello_agent())
    run = await run_to_end(env)
    env.svc.rate(run.id, "good")
    at_tomorrow(env, 7, 45)
    await d.tick()
    assert smtp.commands == []  # settings alone are not enough: no digest time, no e-mail
    turn_on(env)
    await d.tick()
    await d.tick()
    [mail] = smtp.mails
    m = message_from_bytes(mail.data, policy=policy.default)
    assert m["Subject"].startswith("Surplus digest · ")
    body = m.get_content()
    assert "Week: 5% used" in body and "Waiting for you: 1 to review" in body
    assert "Your ratings: 👍 1 · 👎 0." in body
    assert "surplus email digest off" in body and "Demo" not in body  # no project names

    await make(env, paths, smtp, values).tick()  # a restart does not send it again
    assert len(smtp.mails) == 1
    at_tomorrow(env, 7)
    await d.tick()
    assert len(smtp.mails) == 1  # 07:00: not yet
    env.clock.advance(timedelta(minutes=30))
    await d.tick()
    assert len(smtp.mails) == 2
    turn_on(env, None)
    at_tomorrow(env, 7, 45)
    await d.tick()
    assert len(smtp.mails) == 2


async def test_temporary_failures_are_retried_every_15_minutes(
    env: Env, paths: Paths, smtp: FakeSmtp
) -> None:
    d = make(env, paths, smtp, values_for(smtp))
    turn_on(env)
    at_tomorrow(env, 7, 30)
    smtp.script.replies = {"RCPT": "451 later"}
    for _ in range(3):
        await d.tick()
        env.clock.advance(timedelta(minutes=1))
    assert smtp.commands.count("RCPT tls") == 1
    smtp.script.replies = {}
    env.clock.advance(timedelta(minutes=12))
    await d.tick()
    assert len(smtp.mails) == 1


async def test_a_refused_login_waits_for_new_settings_or_tomorrow(
    env: Env, paths: Paths, smtp: FakeSmtp
) -> None:
    values = values_for(smtp, SMTP_PASSWORD="wrong-" + PASSWORD)
    d = make(env, paths, smtp, values)
    turn_on(env)
    at_tomorrow(env, 7, 30)
    with capture_logs() as logs:
        for _ in range(8):
            await d.tick()
            env.clock.advance(timedelta(minutes=14))
        assert smtp.commands.count("AUTH tls") == 1  # no lock-out by a wrong password
        at_tomorrow(env, 7, 30)
        await d.tick()
        assert smtp.commands.count("AUTH tls") == 2
        values["SMTP_PASSWORD"] = PASSWORD
        await d.tick()
    assert len(smtp.mails) == 1
    events = [entry["event"] for entry in logs]
    assert events.count("email.digest_failed") == 2 and "email.digest_sent" in events
    assert PASSWORD not in repr(logs) and ME not in repr(logs)


async def test_missing_or_wrong_settings_are_logged_once(env: Env, paths: Paths, smtp: FakeSmtp) -> None:
    values: dict[str, str] = {}
    d = make(env, paths, smtp, values)
    turn_on(env)
    at_tomorrow(env, 7, 30)
    with capture_logs() as logs:
        await d.tick()
        await d.tick()
        values.update({**VALUES, "SMTP_SECURITY": "none"})
        await d.tick()
        await d.tick()
    problems = [entry["error"] for entry in logs if entry["event"] == "email.not_set_up"]
    assert len(problems) == 2 and "surplus email setup" in problems[0] and "SMTP_SECURITY" in problems[1]
    assert smtp.commands == [] and PASSWORD not in repr(logs)


async def test_a_failed_save_does_not_send_twice(
    env: Env, paths: Paths, smtp: FakeSmtp, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = make(env, paths, smtp, values_for(smtp))
    turn_on(env)
    at_tomorrow(env, 7, 30)

    def broken(_day: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(d, "_save_sent", broken)
    await d.tick()
    await d.tick()
    assert len(smtp.mails) == 1


async def test_a_traceback_with_local_variables_hides_the_password(
    env: Env, paths: Paths, smtp: FakeSmtp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """structlog's development output prints every frame's variables, so the settings must hide it themselves."""
    d = make(env, paths, smtp, values_for(smtp))
    turn_on(env)
    at_tomorrow(env, 7, 30)

    def broken(*_: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(em.digest, "build", broken)
    with pytest.raises(RuntimeError) as info:
        await d._check_digest()
    out = io.StringIO()
    structlog.dev.rich_traceback(out, (info.type, info.value, info.tb))
    assert "SmtpSettings(" in out.getvalue() and PASSWORD not in out.getvalue()


def test_digest_text_is_the_telegram_one() -> None:
    cfg = em.parse_settings(VALUES)
    assert cfg is not None
    view = msg.DigestView(NOW, 2, 1, 1, 0, 12.0, 40.0, NOW + timedelta(days=2), 20.0, 1, 0, 3)
    m = em.digest_message(cfg, view, NOW)
    assert m.get_content().startswith(msg.digest_text(view, NOW))
    assert m["Subject"] == "Surplus digest · Wed 23 Dec"


# ------------------------------------------------------------------ the secrets file and the CLI


def test_secrets_are_replaced_in_one_step_and_read_back_exactly(tmp_path: Path) -> None:
    f = tmp_path / "secrets.env"
    f.write_text("# mine\nNTFY_URL=abc\nSMTP_FROM=old@example.org\n")
    odd = {"SMTP_HOST": "mail", "SMTP_PASSWORD": '"quoted" #1="'}
    replace_secrets(f, SMTP_KEYS, odd)
    assert read_secrets(f, SMTP_KEYS) == odd  # SMTP_FROM of the old setup is gone
    assert "# mine" in f.read_text() and stat.S_IMODE(f.stat().st_mode) == 0o600
    with pytest.raises(ValueError, match="one line"):
        write_secret(f, "SMTP_PASSWORD", "a\nNTFY_URL=evil")
    assert remove_secrets(f, SMTP_KEYS) and not remove_secrets(f, SMTP_KEYS)
    assert parse_env(f.read_text()) == {"NTFY_URL": "abc"}
    f.chmod(0o644)
    assert read_secrets(f, ("NTFY_URL",)) == {}


def test_cli_never_shows_the_password(paths: Paths, smtp: FakeSmtp, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SURPLUS_CONFIG_DIR", str(paths.config_dir))
    monkeypatch.setenv("SURPLUS_DATA_DIR", str(paths.data_dir))
    monkeypatch.setattr("getpass.getpass", lambda _prompt: PASSWORD)
    monkeypatch.setattr(em, "tls_context", smtp.client_context)
    outputs: list[str] = []

    def run(*args: str, typed: str | None = None, code: int = 0) -> str:
        result: Any = CliRunner().invoke(cli_app, ["email", *args], input=typed)
        assert result.exit_code == code, result.output
        outputs.append(result.output)
        return str(result.output)

    assert "not set" in run("status") and "surplus email setup" in run("test", code=1)
    assert "run `surplus email setup`" in run("digest", "7:30")
    run("setup", typed=f"mail server\n587\n{ME}\n\n", code=2)
    assert not paths.secrets_file.exists()  # wrong settings are not stored
    run("setup", typed=f"127.0.0.1\n{smtp.port}\nstarttls\n{ME}\nyou@example.org\n")
    status = run("status")
    assert f"127.0.0.1:{smtp.port} (starttls), to you@example.org" in status and "at 07:30" in status
    assert "Sent a test e-mail to you@example.org" in run("test")
    assert smtp.mails[0].to == ["you@example.org"] and smtp.mails[0].encrypted
    smtp.script.password = "changed"
    assert "refused the login (535)" in run("test", code=1)
    run("digest", "noon", code=2)
    assert "removed" in run("off") and "SMTP" not in paths.secrets_file.read_text()
    assert "Daily e-mail digest off" in run("digest")
    assert PASSWORD not in "".join(outputs)
