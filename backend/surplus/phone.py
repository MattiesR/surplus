"""`surplus phone`: the dashboard on your own devices through `tailscale serve` (ADR 0034).

Surplus keeps listening on 127.0.0.1; Tailscale terminates HTTPS and forwards your own devices to it. Nothing
here ever calls `tailscale funnel`, which would make the dashboard public.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from typing import Any

HOST_PATTERN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){2,}ts\.net")
LOGIN_HINT = "Run `sudo tailscale up --operator=$USER`, open the link it prints and log in. Then try again."
OPERATOR_HINT = "Run `sudo tailscale set --operator=$USER` once, then try again."
HTTPS_HINT = (
    "Turn on MagicDNS and HTTPS Certificates at https://login.tailscale.com/admin/dns, then try again."
    " (The PC's name then appears in public certificate logs.)"
)

Run = Callable[[list[str]], subprocess.CompletedProcess[str]]


class PhoneError(Exception):
    """Phone access cannot be changed; the message says what to do."""


def valid_host(host: str) -> bool:
    return HOST_PATTERN.fullmatch(host) is not None


def run_tailscale(args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["tailscale", *args],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        raise PhoneError("Tailscale is not installed: https://tailscale.com/download") from None
    except subprocess.TimeoutExpired:
        raise PhoneError(f"`tailscale {args[0]}` did not answer within 20 s.") from None


def _checked(run: Run, args: list[str]) -> str:
    done = run(args)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        if "access denied" in detail.lower():
            raise PhoneError(f"Tailscale does not let you change this. {OPERATOR_HINT}")
        raise PhoneError(f"`tailscale {' '.join(args)}` failed: {detail}")
    return done.stdout


def _json(run: Run, args: list[str]) -> dict[str, Any]:
    try:
        data = json.loads(_checked(run, args) or "{}")
    except json.JSONDecodeError:
        raise PhoneError(f"`tailscale {' '.join(args)}` gave unreadable output.") from None
    return data if isinstance(data, dict) else {}


def tailnet_host(run: Run) -> str:
    """This PC's HTTPS name, or a PhoneError that says what is still missing."""
    status = _json(run, ["status", "--json"])
    state = status.get("BackendState")
    if state in ("NeedsLogin", "NoState"):
        raise PhoneError(f"Tailscale is not logged in. {LOGIN_HINT}")
    if state != "Running":
        raise PhoneError(f"Tailscale is not connected ({state}). Run `tailscale up`, then try again.")
    host = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
    if not valid_host(host) or host not in (status.get("CertDomains") or []):
        raise PhoneError(f"HTTPS is off in your Tailscale network. {HTTPS_HINT}")
    return host


def _is_ours(config: dict[str, Any], host: str, port: int) -> bool:
    """Exactly the one entry `serve_on` creates: `/` on 443, private, to this port."""
    key = f"{host}:443"
    proxy = {"/": {"Proxy": f"http://127.0.0.1:{port}"}}
    web = config.get("Web") or {}
    return (web.get(key) or {}).get("Handlers") == proxy and not (config.get("AllowFunnel") or {}).get(key)


def serve_on(run: Run, port: int) -> str:
    """Forward this PC's tailnet name to Surplus and return that name."""
    host = tailnet_host(run)
    config = _json(run, ["serve", "status", "--json"])
    if _is_ours(config, host, port):
        return host
    if any(config.values()):
        raise PhoneError(
            "`tailscale serve` is already used for something else, and Surplus will not overwrite it."
            " See `tailscale serve status`."
        )
    _checked(run, ["serve", "--bg", "--https=443", f"http://127.0.0.1:{port}"])
    if not _is_ours(_json(run, ["serve", "status", "--json"]), host, port):
        raise PhoneError("Tailscale did not set up the address as expected. See `tailscale serve status`.")
    return host


def serve_off(run: Run, host: str, port: int) -> bool:
    """Remove Surplus's own entry; False when it was not there (anything else is left alone)."""
    if not _is_ours(_json(run, ["serve", "status", "--json"]), host, port):
        return False
    _checked(run, ["serve", "--https=443", "off"])
    return True
