"""Opt-in removal of personal data before an email is stored."""

import re
import time

import pytest
from httpx import AsyncClient
from pydantic import ValidationError

from seesee.auth import SESSION_COOKIE_NAME
from seesee.config import SeeSeeSettings, settings
from seesee.database import get_db
from seesee.helpers import strip_html_tags
from seesee.redaction import redact_html, redact_text
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie, csrf_form

ALL = {"email", "phone", "ip", "card"}


@pytest.mark.parametrize(
    ("raw", "gone"),
    [
        ("Write to jane.doe+x@example.co.uk now", "jane"),
        ("Call +1 (312) 555-0142 today", "555"),
        ("Call 312-555-0142.", "0142"),
        ("Call +493012345678", "3012"),
        ("From 203.0.113.9 at noon", "203"),
        ("From 2001:db8::8a2e:370:7334 at noon", "db8"),
        ("Card 4111 1111 1111 1111 ok", "4111"),
        ("Card 4111-1111-1111-1111", "4111"),
    ],
)
def test_text_loses_the_value_and_says_so(raw: str, gone: str) -> None:
    clean = redact_text(raw, ALL)
    assert gone not in clean
    assert re.search(r"\[(email|phone|ip|card) removed\]", clean)


@pytest.mark.parametrize(
    "raw",
    [
        "Order 1234567890 shipped 2026-12-25 at 12:30:45",
        "p::before { width: 1200px }",
        "Not a card: 4111 1111 1111 1112",
        "Version 0.22.0 costs 1,299.00",
    ],
)
def test_ordinary_text_is_left_alone(raw: str) -> None:
    assert redact_text(raw, ALL) == raw


@pytest.mark.parametrize(
    "raw",
    [
        "<p>jane@example.com</p>",
        "<p>jane&#64;example.com</p>",
        "<p>jane&#x40;example&#46;com</p>",
        '<a href="https://a.example/u?e=jane%40example.com&x=1">unsubscribe</a>',
        '<a href="mailto:jane@example.com">mail</a>',
        '<img alt="a > b jane@example.com">',
    ],
)
def test_html_text_and_links_are_covered(raw: str) -> None:
    assert "jane" not in redact_html(raw, {"email"})


def test_html_structure_and_other_links_survive() -> None:
    raw = '<style>p{margin:0 312px}</style><a href="https://a.example/x">312-555-0142 &amp; co</a>'
    clean = redact_html(raw, ALL)
    assert '<a href="https://a.example/x">' in clean
    assert "margin:0 312px" in clean
    assert "555" not in clean
    assert "&amp; co" in clean


def test_hostile_input_stays_fast() -> None:
    start = time.monotonic()
    for raw in ("<" * 300_000, "a" * 300_000, "1 " * 150_000, "a.b" * 100_000 + "@", ":" * 300_000):
        redact_html(raw, ALL)
        strip_html_tags(raw)
    assert time.monotonic() - start < 5


def test_a_typo_in_the_setting_stops_the_start() -> None:
    """Silently ignoring it would store the data the operator asked to remove."""
    with pytest.raises(ValidationError, match="emial"):
        SeeSeeSettings(redact="emial,phone")
    assert SeeSeeSettings(redact=" Email , phone ").redact == "email,phone"


async def _log(client: AsyncClient, app: dict, **extra) -> str:
    resp = await client.post(
        "/api/v1/log",
        json={
            "to": ["Jane@example.com"],
            "cc": ["Other Person <other@example.com>"],
            "from": "shop@shop.example",
            "reply_to": "jane@example.com",
            "subject": "Hi jane@example.com",
            "body_text": "Hi jane@example.com, call 312-555-0142",
            "body_html": "<p>jane@example.com</p>",
            "error_message": "550 <jane@example.com> unknown",
            "metadata": {"user": {"mail": "jane@example.com"}, "n": 3},
            "tags": ["jane@example.com"],
            "provider": "resend",
            "provider_message_id": "<abc@mail.example>",
            **extra,
        },
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


async def _dump() -> str:
    db = await get_db()
    rows = []
    for sql in ("SELECT * FROM emails", "SELECT * FROM emails_fts"):
        rows += [str(tuple(row)) for row in await (await db.execute(sql)).fetchall()]
    return "\n".join(rows)


async def test_nothing_changes_by_default(client: AsyncClient, admin_auth_header: dict) -> None:
    app = await create_test_app(client, admin_auth_header)
    assert app["redact"] == []
    await _log(client, app)
    assert "Hi jane@example.com, call 312-555-0142" in await _dump()


async def test_no_field_keeps_the_address(
    client: AsyncClient, admin_auth_header: dict, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "redact", "email,phone,recipients")
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app)
    dump = (await _dump()).lower()
    for private in ("jane", "other person", "other@", "0142"):
        assert private not in dump
    assert "shop@shop.example" in dump
    assert "<abc@mail.example>" in dump


async def test_an_app_can_add_to_the_global_setting_but_not_weaken_it(
    client: AsyncClient, admin_auth_header: dict, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "redact", "phone")
    app = await create_test_app(client, admin_auth_header)
    url = f"/api/v1/apps/{app['id']}"
    resp = await client.patch(url, json={"redact": ["email"]}, headers=admin_auth_header)
    assert resp.json()["redact"] == ["email"]
    await _log(client, app)
    dump = await _dump()
    assert "Hi [email removed], call [phone removed]" in dump
    assert "Jane@example.com" in dump  # the recipient field needs "recipients"
    resp = await client.patch(url, json={"redact": ["nope"]}, headers=admin_auth_header)
    assert resp.status_code == 422


async def test_export_search_and_erasure_still_find_a_hidden_recipient(
    client: AsyncClient, admin_auth_header: dict, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "redact", "recipients")
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app)
    for address in ("jane@example.com", "OTHER@example.com"):
        params = {"recipient": address}
        resp = await client.get("/api/v1/export", params=params, headers=admin_auth_header)
        assert resp.json()["total"] == 1, address
    params = {"q": "jane@example.com"}
    resp = await client.get("/api/v1/emails", params=params, headers=admin_auth_header)
    assert resp.json()["total"] == 1
    resp = await client.delete("/api/v1/emails", params=params, headers=admin_auth_header)
    assert resp.json()["deleted"] == 1


async def test_smtp_is_redacted_too(
    client: AsyncClient, admin_auth_header: dict, monkeypatch
) -> None:
    from seesee.smtp_server import SeeSeeHandler
    from tests.test_smtp import _build_simple_text_email, _make_envelope, _make_session

    monkeypatch.setattr(settings, "redact", "email,recipients")
    app = await create_test_app(client, admin_auth_header)
    row = await (await (await get_db()).execute("SELECT * FROM apps")).fetchone()
    raw = _build_simple_text_email(to_addr="Jane <jane@example.com>", body="Hi jane@example.com")
    result = await SeeSeeHandler().handle_DATA(
        None, _make_session(dict(row)), _make_envelope(content=raw)
    )
    assert result.startswith("250")
    assert "jane" not in (await _dump()).lower()
    assert app["id"] in await _dump()


async def test_export_matches_the_exact_address_only(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """An underscore is a LIKE wildcard: it used to return another person's email."""
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app, to=["jane_doe@example.com"], cc=None)
    await _log(client, app, to=["janeXdoe@example.com"], cc=None)
    await _log(client, app, to=["Jane <jane_doe@example.com>"], cc=None)
    params = {"recipient": "jane_doe@example.com"}
    resp = await client.get("/api/v1/export", params=params, headers=admin_auth_header)
    found = [email["to_addresses"][0] for email in resp.json()["emails"]]
    assert sorted(found) == ["Jane <jane_doe@example.com>", "jane_doe@example.com"]


async def test_ui_setting_promises_no_anonymity(
    client: AsyncClient, admin_auth_header: dict, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "redact", "ip")
    app = await create_test_app(client, admin_auth_header)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    page = (await client.get(f"/apps/{app['id']}")).text
    assert "does not make an email anonymous" in page
    form = csrf_form({"body_storage_mode": "full", "redact": "email"})
    await client.post(f"/apps/{app['id']}/settings", data=form)
    cursor = await (await get_db()).execute("SELECT redact FROM apps")
    assert (await cursor.fetchone())["redact"] == "email"
    client.cookies.clear()
    await _log(client, app)
    assert "Hi [email removed]" in await _dump()
