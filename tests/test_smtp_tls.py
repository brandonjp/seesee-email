"""Optional STARTTLS on the SMTP ingest port."""

import asyncio
import smtplib
import ssl
import subprocess

import pytest
from httpx import AsyncClient

from seesee.config import settings
from seesee.database import get_db
from seesee.routes.ui import _build_env_vars
from seesee.smtp_server import build_controller
from tests.conftest import create_test_app
from tests.test_smtp_integration import _free_port


def _make_cert(directory, name: str) -> tuple[str, str]:
    cert, key = str(directory / "cert.pem"), str(directory / "key.pem")
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"]
        + ["-nodes", "-keyout", key, "-out", cert, "-days", "2", "-subj", f"/CN={name}"],
        check=True,
        capture_output=True,
    )
    return cert, key


@pytest.fixture
async def tls_port(client, tmp_path, monkeypatch):
    cert, key = _make_cert(tmp_path, "first.example")
    monkeypatch.setattr(settings, "smtp_tls_cert", cert)
    monkeypatch.setattr(settings, "smtp_tls_key", key)
    monkeypatch.setattr(settings, "smtp_port", _free_port())
    controllers = []

    def start() -> int:
        controller = build_controller("127.0.0.1")
        controller.start()
        controllers.append(controller)
        return settings.smtp_port

    yield start
    for controller in controllers:
        controller.stop()


def _insecure_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def _send(port: int, app: dict, *, tls: bool) -> None:
    with smtplib.SMTP("127.0.0.1", port, timeout=10) as smtp:
        if tls:
            smtp.starttls(context=_insecure_context())
        smtp.login(app["smtp_username"], app["api_key"])
        smtp.sendmail("a@example.com", ["b@example.com"], "Subject: Over TLS\r\n\r\nHi")


async def _count() -> int:
    return (await (await (await get_db()).execute("SELECT COUNT(*) FROM emails")).fetchone())[0]


async def test_starttls_accepts_mail_and_stays_optional(
    client: AsyncClient, admin_auth_header: dict, tls_port
) -> None:
    app = await create_test_app(client, admin_auth_header)
    port = tls_port()
    await asyncio.to_thread(_send, port, app, tls=True)
    await asyncio.to_thread(_send, port, app, tls=False)
    assert await _count() == 2


async def test_required_tls_refuses_a_password_in_the_clear(
    client: AsyncClient, admin_auth_header: dict, tls_port, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "smtp_require_tls", True)
    app = await create_test_app(client, admin_auth_header)
    port = tls_port()
    with pytest.raises(smtplib.SMTPException):
        await asyncio.to_thread(_send, port, app, tls=False)
    await asyncio.to_thread(_send, port, app, tls=True)
    assert await _count() == 1


async def test_a_renewed_certificate_is_used_without_a_restart(
    client: AsyncClient, tls_port, tmp_path
) -> None:
    port = tls_port()

    def served() -> bytes:
        with smtplib.SMTP("127.0.0.1", port, timeout=10) as smtp:
            smtp.starttls(context=_insecure_context())
            return smtp.sock.getpeercert(binary_form=True)

    before = await asyncio.to_thread(served)
    await asyncio.to_thread(_make_cert, tmp_path, "second.example")
    assert await asyncio.to_thread(served) != before


@pytest.mark.parametrize(
    ("cert", "require"), [("/nowhere/cert.pem", False), ("", True)], ids=["missing", "no-cert"]
)
def test_a_broken_tls_setup_stops_the_start(monkeypatch, cert: str, require: bool) -> None:
    """Falling back to plain text would expose the passwords TLS was meant to protect."""
    monkeypatch.setattr(settings, "smtp_tls_cert", cert)
    monkeypatch.setattr(settings, "smtp_tls_key", cert)
    monkeypatch.setattr(settings, "smtp_require_tls", require)
    with pytest.raises((OSError, ValueError)):
        build_controller("127.0.0.1")


def test_env_block_names_the_encryption_in_use(monkeypatch) -> None:
    args = ("id", "slug", "key", "http://localhost:8080", 2525)
    assert "SMTP_ENCRYPTION=null" in _build_env_vars(*args)
    monkeypatch.setattr(settings, "smtp_tls_cert", "/x/cert.pem")
    assert "SMTP_ENCRYPTION=tls" in _build_env_vars(*args)
