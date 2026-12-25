"""Defects found by the independent review before 0.23.0-dev went live."""

import asyncio
import logging
import sqlite3

import pytest

from seesee import alerts, keys, throttle, users
from seesee.auth import SESSION_COOKIE_NAME, create_session_token, get_session_serializer
from seesee.config import settings
from seesee.database import get_db
from tests.conftest import create_test_app


def _smtp_login(app: dict):
    return keys.resolve_smtp_password(app["smtp_username"], app["api_key"])


def _assert_not_locked() -> None:
    """Another connection, such as the one SMTP sign-in uses, can write at once."""
    other = sqlite3.connect(settings.db_path, timeout=0.1)
    try:
        other.execute("UPDATE metadata SET value = value")
        other.rollback()
    finally:
        other.close()


async def _sign_in(client, username="admin", password="testpassword"):
    response = await client.post("/login", data={"username": username, "password": password})
    assert response.status_code == 303


async def test_searching_for_an_address_does_not_lock_the_database(client, admin_auth_header):
    """The search created the recipient key and left the transaction open, so every
    SMTP sign-in after it failed with "database is locked" and the email was lost."""
    app = await create_test_app(client, admin_auth_header)
    response = await client.get("/api/v1/emails?q=jane@example.com", headers=admin_auth_header)
    assert response.status_code == 200
    _assert_not_locked()
    assert _smtp_login(app) is not None


async def test_recipient_export_does_not_lock_the_database(client, admin_auth_header):
    await create_test_app(client, admin_auth_header)
    for _ in range(2):
        response = await client.get(
            "/api/v1/export?recipient=jane@example.com", headers=admin_auth_header
        )
        assert response.status_code == 200
        _assert_not_locked()


async def test_a_taken_username_does_not_lock_the_database():
    await users.create_user("jane", "long enough password", "viewer")
    with pytest.raises(ValueError, match="taken"):
        await users.create_user("jane", "long enough password", "viewer")
    _assert_not_locked()


async def test_alert_does_not_log_the_webhook_address(monkeypatch, caplog):
    """httpx logs every request with its full URL, and a Slack URL is a secret."""

    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    with caplog.at_level(logging.INFO):
        await alerts._post(f"http://127.0.0.1:{port}/services/SECRETPART", {"text": "x"})
    server.close()
    assert "SECRETPART" not in caplog.text


async def test_smtp_log_line_has_no_recipient(client, admin_auth_header, caplog):
    from types import SimpleNamespace

    from seesee.smtp_server import SeeSeeHandler

    app = await create_test_app(client, admin_auth_header)
    row = _smtp_login(app)
    envelope = SimpleNamespace(
        content=b"To: private.person@example.com\r\nFrom: a@b.co\r\nSubject: s\r\n\r\nhi",
        rcpt_tos=["private.person@example.com"],
        mail_from="a@b.co",
    )
    with caplog.at_level(logging.INFO):
        answer = await SeeSeeHandler().handle_DATA(None, SimpleNamespace(app=row), envelope)
    assert answer.startswith("250")
    assert "SMTP email logged" in caplog.text
    assert "private.person" not in caplog.text


async def test_added_user_is_not_an_admin_for_the_previous_version():
    """0.22 reads "user" from the cookie and treats whoever is named there as the admin.
    After going back to it, a viewer's open session must not have become an admin's."""
    user_id = await users.create_user("jane", "long enough password", "viewer")
    token = create_session_token("jane", "secret", await users.get_user(user_id))
    assert "user" not in get_session_serializer("secret").loads(token)


async def test_viewer_session_still_works(client):
    await users.create_user("jane", "long enough password", "viewer")
    await _sign_in(client, "jane", "long enough password")
    assert (await client.get("/emails")).status_code == 200
    assert client.cookies.get(SESSION_COOKIE_NAME)


def test_password_limit_counts_an_ipv6_network_as_one_client():
    """One subscriber gets a whole /64, so counting single addresses is no limit."""
    first = throttle.client_key({"client": ("2001:db8:1:2::1", 1)})
    assert first == throttle.client_key({"client": ("2001:db8:1:2:ffff::9", 1)})
    assert first != throttle.client_key({"client": ("2001:db8:1:3::1", 1)})
    assert throttle.client_key({"client": ("203.0.113.7", 1)}) == "203.0.113.7"
    assert throttle.client_key({"client": ("::ffff:203.0.113.7", 1)}) == "203.0.113.7"
    assert throttle.client_key({}) == "unknown"


@pytest.mark.parametrize("signature", ["v1,\u00e9", "v1,AAAA"])
async def test_garbage_webhook_is_refused_not_a_crash(client, monkeypatch, signature):
    import time

    monkeypatch.setattr(settings, "webhook_secret_resend", "whsec_c2VjcmV0")
    response = await client.post(
        "/api/v1/webhooks/resend",
        content=b"\xff\xfe",
        headers={
            "svix-id": "1",
            "svix-timestamp": str(int(time.time())),
            "svix-signature": signature.encode("latin-1"),
        },
    )
    assert response.status_code == 401


async def test_garbage_sendgrid_token_is_refused(client, monkeypatch):
    monkeypatch.setattr(settings, "webhook_secret_sendgrid", "token")
    response = await client.post(
        "/api/v1/webhooks/sendgrid?verification_token=%C3%A9", content=b"[]"
    )
    assert response.status_code == 401


@pytest.mark.parametrize("cell", ["\n=1+1", "=1+1", "\uff1d1+1"])
def test_csv_cells_that_run_as_formulas(cell):
    from seesee.routes.export import _csv_cell

    assert _csv_cell(cell).startswith("'")


async def test_rows_of_a_failed_email_do_not_lock_the_database(client, admin_auth_header):
    app = await create_test_app(client, admin_auth_header)
    await get_db()
    response = await client.post(
        "/api/v1/log",
        headers={"Authorization": f"Bearer {app['api_key']}"},
        json={"to": ["a@b.co"], "from": "a@b.co", "subject": "s", "body_text": "x"},
    )
    assert response.status_code == 201
    _assert_not_locked()


async def _deliver(session, subject="s"):
    from types import SimpleNamespace

    from seesee.smtp_server import SeeSeeHandler

    handler = SeeSeeHandler()
    envelope = SimpleNamespace(
        content=f"To: a@b.co\r\nFrom: a@b.co\r\nSubject: {subject}\r\n\r\nhi".encode(),
        rcpt_tos=[],
        mail_from=None,
    )
    answer = await handler.handle_MAIL(None, session, envelope, "a@b.co", [])
    if not answer.startswith("250"):
        return answer
    return await handler.handle_DATA(None, session, envelope)


async def test_an_open_smtp_connection_stops_with_its_key(client, admin_auth_header):
    from types import SimpleNamespace

    app = await create_test_app(client, admin_auth_header)
    session = SimpleNamespace(app=_smtp_login(app))
    assert (await _deliver(session)).startswith("250")
    await client.post(f"/api/v1/apps/{app['id']}/rotate-key", headers=admin_auth_header)
    assert (await _deliver(session)).startswith("530")
    assert _smtp_login(app) is None


async def test_redaction_applies_to_an_open_smtp_connection(client, admin_auth_header):
    from types import SimpleNamespace

    app = await create_test_app(client, admin_auth_header)
    session = SimpleNamespace(app=_smtp_login(app))
    response = await client.patch(
        f"/api/v1/apps/{app['id']}", json={"redact": ["email"]}, headers=admin_auth_header
    )
    assert response.status_code == 200
    assert (await _deliver(session, "for jane@example.com")).startswith("250")
    cursor = await (await get_db()).execute("SELECT subject FROM emails")
    assert (await cursor.fetchone())["subject"] == "for [email removed]"


async def test_a_refused_email_does_not_lock_the_database(client, admin_auth_header):
    from types import SimpleNamespace

    from seesee.smtp_server import SeeSeeHandler

    app = await create_test_app(client, admin_auth_header)
    row = _smtp_login(app)
    await client.delete(f"/api/v1/apps/{app['id']}", headers=admin_auth_header)
    envelope = SimpleNamespace(content=b"To: a@b.co\r\n\r\nhi", rcpt_tos=[], mail_from="a@b.co")
    answer = await SeeSeeHandler().handle_DATA(None, SimpleNamespace(app=row), envelope)
    assert answer.startswith("451")
    _assert_not_locked()


async def test_webhook_event_with_a_strange_type_is_skipped(client, monkeypatch):
    monkeypatch.setattr(settings, "webhook_secret_sendgrid", "token")
    response = await client.post(
        "/api/v1/webhooks/sendgrid?verification_token=token",
        json=[{"event": ["delivered"], "sg_message_id": "x"}],
    )
    assert response.status_code == 200


async def test_dashboard_hints_do_not_use_the_connection_that_logs_email(monkeypatch):
    """They read a week of email. On the shared connection, logging waited for seconds."""
    from seesee import insights

    db = await get_db()
    statements = []
    await db.set_trace_callback(statements.append)
    await insights.find()
    assert [s for s in statements if "FROM emails" in s] == []


async def test_a_failed_key_check_asks_the_sender_to_retry(client, admin_auth_header, monkeypatch):
    """When the key cannot be checked, the email is neither taken on trust nor refused for
    good, and the connection works again as soon as the database does."""
    from types import SimpleNamespace

    from seesee import smtp_server

    app = await create_test_app(client, admin_auth_header)
    session = SimpleNamespace(app=_smtp_login(app))
    envelope = SimpleNamespace(mail_from=None)
    handler = smtp_server.SeeSeeHandler()

    async def broken():
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(smtp_server, "get_db", broken)
        reply = await handler.handle_MAIL(None, session, envelope, "a@example.com", [])
    assert reply.startswith("451 ")
    assert envelope.mail_from is None

    reply = await handler.handle_MAIL(None, session, envelope, "a@example.com", [])
    assert reply == "250 OK"
