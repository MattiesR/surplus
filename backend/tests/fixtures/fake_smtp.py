"""A small SMTP server on 127.0.0.1 for tests: STARTTLS, TLS, AUTH PLAIN, and refusals on demand. No network."""

from __future__ import annotations

import base64
import contextlib
import ipaddress
import socketserver
import ssl
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


@dataclass
class Mail:
    sender: str
    to: list[str]
    data: bytes
    encrypted: bool
    user: str | None


@dataclass
class Script:
    """What the server does; tests change it while it runs."""

    starttls: bool = True
    user: str = "me@example.org"
    password: str = "secret"
    replies: dict[str, str] = field(default_factory=dict)  # verb → a refusal, such as {"RCPT": "550 no"}
    hang_up_on_quit: bool = False


class FakeSmtp:
    def __init__(self, folder: Path, *, implicit_tls: bool = False) -> None:
        self.script = Script()
        self.mails: list[Mail] = []
        self.commands: list[str] = []  # verbs, with their encryption: "AUTH tls", "MAIL clear"
        self.greetings: list[str] = []
        self.cert = folder / "smtp-cert.pem"
        key_file = folder / "smtp-key.pem"
        make_certificate(self.cert, key_file)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(self.cert, key_file)
        self.implicit_tls = implicit_tls
        fake = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                with contextlib.suppress(OSError):  # the client hung up, or refused the certificate
                    Session(fake, self.request).run()

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True)

    def client_context(self) -> ssl.SSLContext:
        """A context that trusts this server's certificate, and still checks it."""
        return ssl.create_default_context(cafile=str(self.cert))

    def __enter__(self) -> FakeSmtp:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


class Session:
    def __init__(self, fake: FakeSmtp, sock: Any) -> None:
        self.fake, self.sock = fake, sock
        self.encrypted = False
        self.user: str | None = None
        sock.settimeout(10)
        if fake.implicit_tls:
            self._encrypt()
        self.file = self.sock.makefile("rb")

    def _encrypt(self) -> None:
        self.sock = self.fake.tls.wrap_socket(self.sock, server_side=True)
        self.encrypted = True

    def say(self, *lines: str) -> None:
        self.sock.sendall("".join(f"{ln}\r\n" for ln in lines).encode())

    def run(self) -> None:
        script = self.fake.script
        sender, to = "", list[str]()
        self.say("220 fake ESMTP")
        while line := self.file.readline():
            text = line.decode().strip()
            verb = text.partition(" ")[0].upper()
            self.fake.commands.append(f"{verb} {'tls' if self.encrypted else 'clear'}")
            if verb in script.replies:
                self.say(script.replies[verb])
            elif verb == "EHLO":
                self.fake.greetings.append(text.partition(" ")[2])
                offers_tls = script.starttls and not self.encrypted
                self.say("250-fake", *(["250-STARTTLS"] if offers_tls else []), "250 AUTH PLAIN")
            elif verb == "STARTTLS":
                self.say("220 go ahead")
                self._encrypt()
                self.file = self.sock.makefile("rb")
            elif verb == "AUTH":
                _, user, password = base64.b64decode(text.split()[2]).decode().split("\0")
                if (user, password) == (script.user, script.password):
                    self.user = user
                    self.say("235 welcome")
                else:
                    self.say(f"535 bad login {user} {password}")  # a rude server repeats the password
            elif verb == "MAIL":
                sender = text.partition("<")[2].partition(">")[0]
                self.say("250 ok")
            elif verb == "RCPT":
                to.append(text.partition("<")[2].partition(">")[0])
                self.say("250 ok")
            elif verb == "DATA":
                self.say("354 go on")
                data = b""
                while (part := self.file.readline()) not in (b".\r\n", b""):
                    data += part.removeprefix(b".") if part.startswith(b"..") else part
                self.fake.mails.append(Mail(sender, to, data, self.encrypted, self.user))
                to = []
                self.say("250 accepted")
            elif verb == "QUIT":
                if not script.hang_up_on_quit:
                    self.say("221 bye")
                return
            else:
                self.say("250 ok")


def make_certificate(cert_file: Path, key_file: Path) -> None:
    """Self-signed, for 127.0.0.1 only."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fake smtp")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
