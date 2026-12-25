"""Optional open and click records, taken only from verified provider webhooks."""

import json
import re

import pytest
from httpx import AsyncClient

from seesee.auth import SESSION_COOKIE_NAME
from seesee.config import settings
from seesee.database import get_db
from seesee.tracking import clean_link
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie, csrf_form

HOOK = "/api/v1/webhooks/sendgrid?verification_token=hook"
HTML = '<a href="https://shop.example/offer?u=1">Offer</a>'


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "webhook_secret_sendgrid", "hook")


async def _email(client: AsyncClient, admin: dict, *, track: bool = True) -> tuple[dict, str]:
    app = await create_test_app(client, admin)
    if track:
        resp = await client.patch(
            f"/api/v1/apps/{app['id']}", json={"track_engagement": True}, headers=admin
        )
        assert resp.json()["track_engagement"] is True
    resp = await client.post(
        "/api/v1/log",
        json={
            "to": ["reader@example.com"],
            "from": "b@example.com",
            "subject": "Offer",
            "body_html": HTML,
            "provider": "sendgrid",
            "provider_message_id": "m1",
        },
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    return app, resp.json()["id"]


def _event(kind: str, at: int = 1_780_000_000, **extra) -> dict:
    return {
        "event": kind,
        "sg_message_id": "m1.filter01.2",
        "timestamp": at,
        "ip": "203.0.113.9",
        "useragent": "SecretAgent/1.0",
        **extra,
    }


async def _detail(client: AsyncClient, admin: dict, email_id: str) -> dict:
    return (await client.get(f"/api/v1/emails/{email_id}", headers=admin)).json()


async def test_nothing_is_recorded_by_default(client: AsyncClient, admin_auth_header: dict) -> None:
    app, email_id = await _email(client, admin_auth_header, track=False)
    assert app["track_engagement"] is False
    resp = await client.post(HOOK, json=[_event("open"), _event("click", url="https://a.example")])
    assert resp.json() == {"processed": 0, "matched": 0, "events": []}
    detail = await _detail(client, admin_auth_header, email_id)
    assert detail["tracking"] is None
    db = await get_db()
    assert (await (await db.execute("SELECT COUNT(*) FROM email_tracking")).fetchone())[0] == 0


async def test_opens_and_clicks_are_recorded_without_ip_agent_or_query(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    _app, email_id = await _email(client, admin_auth_header)
    link = "https://user:pw@shop.example/offer?email=reader@example.com#x"
    events = [
        _event("open"),
        _event("open", 1_780_000_100),
        _event("click", 1_780_000_200, url=link),
        _event("click", 1_780_000_300, url=link),
    ]
    resp = await client.post(HOOK, json=events)
    assert resp.json()["matched"] == 4

    detail = await _detail(client, admin_auth_header, email_id)
    tracking = detail["tracking"]
    assert (tracking["open_count"], tracking["click_count"]) == (2, 2)
    assert tracking["first_opened_at"] < tracking["last_opened_at"]
    assert tracking["clicked_links"] == ["https://shop.example/offer"]
    assert detail["status"] == "sent"
    assert detail["body_html"] == HTML

    db = await get_db()
    cursor = await db.execute("SELECT * FROM email_tracking")
    stored = json.dumps([tuple(row) for row in await cursor.fetchall()])
    for private in ("203.0.113.9", "SecretAgent", "reader@example.com", "pw@"):
        assert private not in stored


async def test_automatic_opens_are_counted_apart(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """Apple's mail proxy loads images whether or not anybody reads the email."""
    _app, email_id = await _email(client, admin_auth_header)
    await client.post(HOOK, json=[_event("open", sg_machine_open=True)])
    tracking = (await _detail(client, admin_auth_header, email_id))["tracking"]
    assert (tracking["open_count"], tracking["automatic_open_count"]) == (0, 1)
    assert tracking["first_opened_at"] is None


async def test_an_unverified_webhook_never_records_tracking(
    client: AsyncClient, admin_auth_header: dict, monkeypatch
) -> None:
    _app, email_id = await _email(client, admin_auth_header)
    monkeypatch.setattr(settings, "webhook_secret_sendgrid", "")
    await client.post("/api/v1/webhooks/sendgrid", json=[_event("open")])
    assert (await _detail(client, admin_auth_header, email_id))["tracking"] is None


@pytest.mark.parametrize(
    "event",
    [
        _event("click", url="javascript:alert(1)"),
        _event("click", url=["x"]),
        _event("click", url="https://[bad"),
        _event("open", at="soon"),
        _event("open", at=10**30),
        "not an object",
        None,
    ],
)
async def test_odd_events_do_not_break_the_receiver(
    client: AsyncClient, admin_auth_header: dict, event: object
) -> None:
    _app, email_id = await _email(client, admin_auth_header)
    assert (await client.post(HOOK, json=[event, _event("open")])).status_code == 200
    tracking = (await _detail(client, admin_auth_header, email_id))["tracking"]
    assert not any("javascript" in link for link in tracking["clicked_links"])


async def test_resend_click(client: AsyncClient, admin_auth_header: dict, monkeypatch) -> None:
    from seesee.tracking import parse_event

    at = "2026-05-01T10:00:00.000Z"
    click = {"ipAddress": "203.0.113.9", "link": "https://a.example/x?y=1", "timestamp": at}
    event = parse_event("resend", {"type": "email.clicked", "data": {"click": click}})
    assert (event.kind, event.link, event.at) == (
        "click",
        "https://a.example/x",
        "2026-05-01T10:00:00",
    )
    event = parse_event("resend", {"type": "email.opened", "created_at": at, "data": {}})
    assert (event.kind, event.at) == ("open", "2026-05-01T10:00:00")


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("https://a.example/reset/3f9a8b7c6d5e4f3a2b1c", "https://a.example/reset/…"),
        (
            "https://a.example/blog/our-big-spring-sale",
            "https://a.example/blog/our-big-spring-sale",
        ),
        ("https://a.example/u/reader%40example.com", "https://a.example/u/…"),
        ("ftp://a.example/file", None),
        ("", None),
    ],
)
def test_links_lose_everything_that_could_be_a_secret(raw: str, stored: str | None) -> None:
    assert clean_link(raw) == stored


async def test_turning_it_off_stops_and_clearing_deletes(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app, email_id = await _email(client, admin_auth_header)
    await client.post(HOOK, json=[_event("open")])
    url = f"/api/v1/apps/{app['id']}"
    await client.patch(url, json={"track_engagement": False}, headers=admin_auth_header)
    await client.post(HOOK, json=[_event("open")])
    assert (await _detail(client, admin_auth_header, email_id))["tracking"]["open_count"] == 1
    resp = await client.delete(f"{url}/tracking", headers=admin_auth_header)
    assert resp.json()["deleted"] == 1
    assert (await _detail(client, admin_auth_header, email_id))["tracking"] is None


async def test_deleting_the_email_or_app_deletes_its_tracking(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app, _email_id = await _email(client, admin_auth_header)
    await client.post(HOOK, json=[_event("open")])
    resp = await client.delete(f"/api/v1/apps/{app['id']}", headers=admin_auth_header)
    assert resp.status_code == 200
    db = await get_db()
    assert (await (await db.execute("SELECT COUNT(*) FROM email_tracking")).fetchone())[0] == 0


async def test_a_persons_data_export_includes_tracking(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    await _email(client, admin_auth_header)
    await client.post(HOOK, json=[_event("open")])
    params = {"recipient": "reader@example.com"}
    resp = await client.get("/api/v1/export", params=params, headers=admin_auth_header)
    assert resp.json()["emails"][0]["tracking"]["open_count"] == 1


async def test_ui_says_what_is_recorded_and_shows_it(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app, email_id = await _email(client, admin_auth_header, track=False)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    page = (await client.get(f"/apps/{app['id']}")).text
    assert "Record opens and clicks" in page
    assert not re.search(r'name="track_engagement"[^>]*checked', page)
    assert "Opens and clicks" not in (await client.get(f"/emails/{email_id}")).text

    form = csrf_form({"body_storage_mode": "full", "track_engagement": "1"})
    await client.post(f"/apps/{app['id']}/settings", data=form)
    await client.post(HOOK, json=[_event("open"), _event("click", url="https://a.example/x")])
    page = (await client.get(f"/emails/{email_id}")).text
    assert "Probably opened" in page
    assert "https://a.example/x" in page
    assert 'href="https://a.example/x"' not in page

    await client.post(f"/apps/{app['id']}/tracking/clear", data=csrf_form({}))
    assert "Probably opened" not in (await client.get(f"/emails/{email_id}")).text


async def test_an_upgraded_database_gets_the_column_and_table(client: AsyncClient) -> None:
    from seesee.database import close_db, init_db

    db = await get_db()
    await db.execute("DROP TABLE email_tracking")
    await db.execute("ALTER TABLE apps DROP COLUMN track_engagement")
    await db.execute("UPDATE metadata SET value = '4' WHERE key = 'schema_version'")
    await db.commit()
    await close_db()
    await init_db()
    db = await get_db()
    await db.execute("SELECT track_engagement FROM apps")
    await db.execute("SELECT * FROM email_tracking")
