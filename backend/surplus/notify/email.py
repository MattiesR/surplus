"""The daily digest by e-mail over SMTP (plan §10, Phase 6; ADR 0044). Outbound only: no mailbox is ever read.

- **Opt-in twice.** `SMTP_*` in `secrets.env` (`surplus email setup`) says where to send, and a digest time
  (`surplus email digest 08:00`) turns it on. Both are read again when a digest may be due: no restart.
- **The password is a secret.** It is never logged, printed or returned. A failed send keeps only a fixed
  sentence, the error's type and the SMTP status code, because a server's reply may repeat what it was sent.
- **Encrypted.** STARTTLS (default) or TLS from the first byte (port 465), with the certificate checked. A
  server without STARTTLS gets no password. Clear text is only allowed to this computer itself.
- **Same digest as Telegram** (`digest.py`, `messages.digest_text`): counts and percentages, no project names.
- **Failures.** A temporary failure is tried again every 15 minutes while the digest is still due (2 hours). A
  refused login, address or message is not retried that day unless the settings change, so a wrong password
  cannot lock the account.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import smtplib
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid

import structlog
from sqlalchemy.orm import Session, sessionmaker

from surplus.clock import Clock
from surplus.collector.service import Collector
from surplus.inbox import Inbox
from surplus.notify import digest, schedule
from surplus.notify import messages as msg
from surplus.notify.pairing import get_setting, put_setting
from surplus.planning import PlanService
from surplus.projects.service import ProjectService
from surplus.runner.service import RunService

log = structlog.get_logger(__name__)

TIMER_SECONDS = 60.0
TIMEOUT_SECONDS = 20.0  # per network step
RETRY_EVERY = timedelta(minutes=15)
DEFAULT_PORT = 587
TLS_PORT = 465
SECURITY = ("starttls", "tls", "none")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
# One plain ASCII address: no display name, no list, no header tricks.
_ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+")
_HOST = re.compile(r"[A-Za-z0-9.:-]+")

DIGEST_KEY = "email_digest"  # {"at": "HH:MM"} local time, or absent (off)
STATE_KEY = "email_state"  # {"digest_sent": "YYYY-MM-DD"}


class EmailError(Exception):
    """A failed send, in words for the user. Never contains the password or the server's reply."""

    def __init__(self, reason: str, *, permanent: bool = False) -> None:
        super().__init__(reason)
        self.permanent = permanent  # trying again with the same settings will not help


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    security: str  # one of SECURITY
    user: str | None
    password: str | None = field(repr=False)
    sender: str
    to: str


# ---------------------------------------------------------------------- pure parts


def parse_settings(values: Mapping[str, str]) -> SmtpSettings | None:
    """`SMTP_*` → settings; None when no host is set. Errors name the setting, never its value."""
    host = values.get("SMTP_HOST", "").strip()
    if not host:
        return None
    if not _HOST.fullmatch(host):
        raise ValueError("SMTP_HOST must be a host name, such as smtp.gmail.com")
    raw_port = values.get("SMTP_PORT", "").strip() or str(DEFAULT_PORT)
    if not (raw_port.isascii() and raw_port.isdigit() and 0 < int(raw_port) < 65536):
        raise ValueError("SMTP_PORT must be a number from 1 to 65535")
    port = int(raw_port)
    security = values.get("SMTP_SECURITY", "").strip().lower() or ("tls" if port == TLS_PORT else "starttls")
    if security not in SECURITY:
        raise ValueError("SMTP_SECURITY must be starttls, tls or none")
    if security == "none" and host.lower() not in LOOPBACK:
        raise ValueError("SMTP_SECURITY=none is only allowed for a mail server on this computer")
    user = values.get("SMTP_USER", "").strip() or None
    password = values.get("SMTP_PASSWORD") or None
    if (user is None) != (password is None):
        raise ValueError("SMTP_USER and SMTP_PASSWORD belong together: set both or neither")
    sender = values.get("SMTP_FROM", "").strip() or user or ""
    if not _ADDRESS.fullmatch(sender):
        raise ValueError("SMTP_FROM must be one e-mail address (it is needed when SMTP_USER is not one)")
    to = values.get("SMTP_TO", "").strip() or sender
    if not _ADDRESS.fullmatch(to):
        raise ValueError("SMTP_TO must be one e-mail address")
    return SmtpSettings(host, port, security, user, password, sender, to)


def compose(cfg: SmtpSettings, subject: str, body: str, now: datetime) -> EmailMessage:
    m = EmailMessage()
    m["Subject"] = subject
    m["From"] = formataddr(("Surplus", cfg.sender))
    m["To"] = cfg.to
    m["Date"] = format_datetime(now)
    m["Message-ID"] = make_msgid(domain=cfg.sender.rpartition("@")[2])  # the default is this PC's name
    m["Auto-Submitted"] = "auto-generated"  # no out-of-office replies (RFC 3834)
    m.set_content(body)
    return m


def digest_message(cfg: SmtpSettings, d: msg.DigestView, now: datetime) -> EmailMessage:
    body = (
        f"{msg.digest_text(d, now)}\n\n"
        "Act on it in the dashboard, in Telegram or with `surplus runs`. Replies are not read.\n"
        "Stop these e-mails: surplus email digest off\n"
    )
    return compose(cfg, f"Surplus digest · {d.day:%a %d %b}", body, now)


# ---------------------------------------------------------------------- SMTP


def tls_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def send(cfg: SmtpSettings, message: EmailMessage, context: ssl.SSLContext | None = None) -> None:
    """Deliver one message (blocking). Every failure becomes an `EmailError` without the original text."""
    try:
        _deliver(cfg, message, context or tls_context())
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailError(
            f"the mail server refused the login ({exc.smtp_code})", permanent=exc.smtp_code >= 500
        ) from None
    except smtplib.SMTPNotSupportedError:
        raise EmailError(
            "the mail server does not offer what is needed (STARTTLS, or a login method)", permanent=True
        ) from None
    except smtplib.SMTPRecipientsRefused as exc:
        code = next((c for c, _ in exc.recipients.values()), 0)
        raise EmailError(f"the mail server refused SMTP_TO ({code})", permanent=code >= 500) from None
    except smtplib.SMTPSenderRefused as exc:
        raise EmailError(
            f"the mail server refused SMTP_FROM ({exc.smtp_code})", permanent=exc.smtp_code >= 500
        ) from None
    except smtplib.SMTPResponseException as exc:
        raise EmailError(
            f"the mail server answered with error {exc.smtp_code}", permanent=exc.smtp_code >= 500
        ) from None
    except ssl.SSLCertVerificationError:
        raise EmailError("the mail server's certificate is not valid for SMTP_HOST", permanent=True) from None
    except UnicodeError:
        raise EmailError("SMTP_USER and SMTP_PASSWORD must be plain ASCII", permanent=True) from None
    except Exception as exc:  # any error text may repeat what was sent: keep only its type
        raise EmailError(f"the mail server cannot be reached ({type(exc).__name__})") from None


def _deliver(cfg: SmtpSettings, message: EmailMessage, context: ssl.SSLContext) -> None:
    # The greeting carries a neutral name: the default is this computer's full host name.
    name = "[127.0.0.1]"
    server = (
        smtplib.SMTP_SSL(cfg.host, cfg.port, name, timeout=TIMEOUT_SECONDS, context=context)
        if cfg.security == "tls"
        else smtplib.SMTP(cfg.host, cfg.port, name, timeout=TIMEOUT_SECONDS)
    )
    try:
        if cfg.security == "starttls":
            server.starttls(context=context)  # raises when it is not offered, so nothing goes in clear text
        if cfg.user is not None and cfg.password is not None:
            server.login(cfg.user, cfg.password)
        server.send_message(message, cfg.sender, [cfg.to])
        with contextlib.suppress(smtplib.SMTPException, OSError):
            server.quit()  # the message is already accepted: a failed goodbye must not send it again
    finally:
        server.close()


# ---------------------------------------------------------------------- the stored digest time


def digest_at(session: Session) -> str | None:
    v = get_setting(session, DIGEST_KEY)
    return str(v["at"]) if v and v.get("at") else None


def set_digest_at(session: Session, at: str | None) -> None:
    """`at` is validated by the caller (`schedule.parse_time`); None turns the digest off."""
    put_setting(session, DIGEST_KEY, {"at": at} if at else None)


def last_sent(session: Session) -> date | None:
    v = get_setting(session, STATE_KEY) or {}
    try:
        return date.fromisoformat(str(v.get("digest_sent")))
    except ValueError:
        return None


# ---------------------------------------------------------------------- the timer


class EmailDigest:
    """Once a minute: is the digest due? Then build it and send it, once a day."""

    def __init__(
        self,
        sm: sessionmaker[Session],
        clock: Clock,
        settings: Callable[[], Mapping[str, str]],
        runs: RunService,
        inbox: Inbox,
        projects: ProjectService,
        collector: Collector,
        planner: PlanService | None = None,
        tz: tzinfo = UTC,
        sender: Callable[[SmtpSettings, EmailMessage], None] = send,
    ) -> None:
        self.sm, self.clock, self.settings = sm, clock, settings
        self.runs, self.inbox, self.projects, self.collector = runs, inbox, projects, collector
        self.planner, self.tz, self.sender = planner, tz, sender
        self._sent_on: date | None = None  # also kept here: a failed save must not send it every minute
        self._failed: SmtpSettings | None = None
        self._retry_at: datetime | None = None
        self._bad_settings: str | None = None

    async def run_forever(self) -> None:
        while True:
            await asyncio.sleep(TIMER_SECONDS)
            await self.tick()

    async def tick(self) -> None:
        try:
            await self._check_digest()
        except Exception:
            log.exception("email.tick_failed")

    def _schedule(self) -> tuple[str | None, date | None]:
        with self.sm() as session:
            return digest_at(session), last_sent(session)

    def _save_sent(self, day: date) -> None:
        with self.sm.begin() as session:
            put_setting(session, STATE_KEY, {"digest_sent": day.isoformat()})

    async def _check_digest(self) -> None:
        at_text, last = await asyncio.to_thread(self._schedule)
        try:
            at = schedule.parse_time(at_text) if at_text else None
        except ValueError:
            return
        now = self.clock.now()
        today = now.astimezone(self.tz).date()
        if self._sent_on == today or not schedule.digest_due(now.astimezone(self.tz), at, last):
            return
        cfg = await self._config()
        if cfg is None or (cfg == self._failed and self._retry_at is not None and now < self._retry_at):
            return
        view = await asyncio.to_thread(
            digest.build,
            self.clock,
            self.tz,
            self.runs,
            self.collector,
            self.inbox,
            self.projects,
            self.planner,
        )
        try:
            await asyncio.to_thread(self.sender, cfg, digest_message(cfg, view, now))
        except EmailError as exc:
            # Longer than the 2 hours a digest is due, shorter than a day: tomorrow it is tried again.
            wait = 2 * schedule.DIGEST_WINDOW if exc.permanent else RETRY_EVERY
            self._failed, self._retry_at = cfg, now + wait
            log.warning("email.digest_failed", error=str(exc), permanent=exc.permanent)
            return
        self._sent_on, self._failed, self._retry_at = today, None, None
        await asyncio.to_thread(self._save_sent, today)
        log.info("email.digest_sent")

    async def _config(self) -> SmtpSettings | None:
        """The current settings, or None while they are missing or wrong (said once per reason)."""
        try:
            cfg = parse_settings(await asyncio.to_thread(self.settings))
            problem = None if cfg else "no SMTP settings (surplus email setup)"
        except ValueError as exc:
            cfg, problem = None, str(exc)
        if problem and problem != self._bad_settings:
            log.warning("email.not_set_up", error=problem)
        self._bad_settings = problem
        return cfg
