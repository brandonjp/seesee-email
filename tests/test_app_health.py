"""Dashboard insights, quiet-app alerts, and the app setup check."""

import httpx
import pytest
from httpx import AsyncClient

from seesee import alerts, dns_check, insights
from seesee.auth import SESSION_COOKIE_NAME
from seesee.config import settings
from seesee.database import get_db
from seesee.timezone import utc_cutoff_iso
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie, csrf_form


async def _log(client: AsyncClient, app: dict, **extra) -> str:
    resp = await client.post(
        "/api/v1/log",
        json={
            "to": ["a@example.com"],
            "from": "Shop <hello@mail.shop.example>",
            "subject": "Receipt",
            "body_html": "<p>x</p>",
            "body_text": "x",
            **extra,
        },
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


async def _kinds() -> list[str]:
    return [item["kind"] for item in await insights.find()]


async def _age_app(app: dict, days: int) -> None:
    db = await get_db()
    at = utc_cutoff_iso(days)
    await db.execute(
        "UPDATE apps SET created_at = ?, last_activity_at = "
        "CASE WHEN last_activity_at IS NULL THEN NULL ELSE ? END WHERE id = ?",
        (at, at, app["id"]),
    )
    await db.commit()


async def test_healthy_apps_raise_nothing(client: AsyncClient, admin_auth_header: dict) -> None:
    app = await create_test_app(client, admin_auth_header)
    for number in range(6):
        await _log(client, app, subject=f"Receipt {number}")
    assert await insights.find() == []


async def test_same_email_twice_within_minutes(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app, logged_at="2099-01-01T10:00:00")
    await _log(client, app, logged_at="2099-01-01T10:30:00")
    await _log(client, app, to=["b@example.com"], logged_at="2099-01-01T10:31:00")
    assert await insights.find() == []
    last = await _log(client, app, logged_at="2099-01-01T10:32:00")
    (item,) = await insights.find()
    assert (item["kind"], item["count"]) == ("duplicate", 1)
    assert item["url"] == f"/emails/{last}"


async def test_failure_rate_needs_more_than_one_bad_email(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app = await create_test_app(client, admin_auth_header)
    for number in range(20):
        await _log(client, app, subject=str(number), status="failed" if number < 2 else "sent")
    assert await insights.find() == []
    await _log(client, app, subject="x", status="bounced")
    (item,) = await insights.find()
    assert (item["kind"], item["count"]) == ("failing", 3)


async def test_html_without_a_text_part(client: AsyncClient, admin_auth_header: dict) -> None:
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app, body_text=None)
    assert await _kinds() == ["no_text"]


async def test_unsubscribe_check_only_where_asked(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """A receipt or a password reset needs no unsubscribe link."""
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app)
    assert await insights.find() == []
    url = f"/api/v1/apps/{app['id']}"
    await client.patch(url, json={"check_unsubscribe": True}, headers=admin_auth_header)
    assert await _kinds() == ["no_unsubscribe"]
    db = await get_db()
    await db.execute("UPDATE emails SET body_html = '<a>Unsubscribe</a>'")
    await db.commit()
    assert await insights.find() == []


async def test_never_sent_and_went_quiet(client: AsyncClient, admin_auth_header: dict) -> None:
    app = await create_test_app(client, admin_auth_header)
    assert await insights.find() == []  # registered just now
    await _age_app(app, 3)
    assert await _kinds() == ["never_sent"]
    await _log(client, app)
    url = f"/api/v1/apps/{app['id']}"
    await client.patch(url, json={"quiet_alert_hours": 24}, headers=admin_auth_header)
    assert await insights.find() == []
    await _age_app(app, 2)
    assert await _kinds() == ["quiet"]


async def test_dashboard_and_api_show_them(client: AsyncClient, admin_auth_header: dict) -> None:
    app = await create_test_app(client, admin_auth_header, name="<b>Shop</b>")
    await _log(client, app, body_text=None)
    resp = await client.get("/api/v1/insights", headers=admin_auth_header)
    assert resp.json()["insights"][0]["app_id"] == app["id"]
    assert (await client.get("/api/v1/insights")).status_code == 401
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    page = (await client.get("/")).text
    assert "Needs attention" in page
    assert "<b>Shop</b>" not in page


@pytest.fixture
def sent(monkeypatch) -> list[dict]:
    posts: list[dict] = []

    async def fake_post(url: str, payload: dict) -> None:
        posts.append({"url": url, **payload})

    monkeypatch.setattr(alerts, "_post", fake_post)
    return posts


async def test_quiet_alert_is_sent_once_per_quiet_spell(
    client: AsyncClient, admin_auth_header: dict, monkeypatch, sent: list[dict]
) -> None:
    monkeypatch.setattr(settings, "alert_webhook_url", "https://hooks.example/x")
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app)
    await _age_app(app, 2)
    await alerts.check_quiet_apps()
    assert sent == []  # no limit set for this app
    url = f"/api/v1/apps/{app['id']}"
    await client.patch(url, json={"quiet_alert_hours": 24}, headers=admin_auth_header)
    await alerts.check_quiet_apps()
    await alerts.check_quiet_apps()
    assert len(sent) == 1
    assert "Test App" in sent[0]["text"]
    assert "a@example.com" not in str(sent)
    await _log(client, app)
    await alerts.check_quiet_apps()
    assert len(sent) == 1
    db = await get_db()
    await db.execute(
        "UPDATE apps SET last_activity_at = ?, quiet_alerted_at = ?",
        ("2020-01-01T00:00:00", "2019-01-01T00:00:00"),
    )
    await db.commit()
    await alerts.check_quiet_apps()
    assert len(sent) == 2


async def test_failed_alert_is_tried_again(
    client: AsyncClient, admin_auth_header: dict, monkeypatch, sent: list[dict]
) -> None:
    monkeypatch.setattr(settings, "alert_webhook_url", "https://hooks.example/x")
    app = await create_test_app(client, admin_auth_header)
    url = f"/api/v1/apps/{app['id']}"
    await client.patch(url, json={"quiet_alert_hours": 1}, headers=admin_auth_header)
    await _age_app(app, 2)
    good = alerts._post

    async def broken(url: str, payload: dict) -> None:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(alerts, "_post", broken)
    await alerts.check_quiet_apps()
    monkeypatch.setattr(alerts, "_post", good)
    await alerts.check_quiet_apps()
    assert len(sent) == 1


async def test_app_page_says_what_it_is_waiting_for(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app = await create_test_app(client, admin_auth_header)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    page = (await client.get(f"/apps/{app['id']}")).text
    assert "Waiting for the first email" in page
    client.cookies.clear()
    await _log(client, app)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    page = (await client.get(f"/apps/{app['id']}")).text
    assert "Receiving email" in page
    assert f"/apps/{app['id']}/domain" in page


ZONE = {
    ("mail.shop.example", "TXT"): ["other", "v=spf1 include:x.example ~all"],
    ("shop.example", "MX"): ["10 mx.shop.example."],
    ("_dmarc.shop.example", "TXT"): ["v=DMARC1; p=reject"],
    ("resend._domainkey.mail.shop.example", "TXT"): ["v=DKIM1; p=abc<script>"],
}


@pytest.fixture
def lookups(monkeypatch) -> list[tuple[str, str]]:
    seen = []

    async def fake(name: str, kind: str) -> list[str]:
        seen.append((name, kind))
        return ZONE.get((name, kind), [])

    monkeypatch.setattr(dns_check, "_lookup", fake)
    return seen


async def test_dns_is_only_asked_on_request(
    client: AsyncClient, admin_auth_header: dict, lookups: list
) -> None:
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    url = f"/apps/{app['id']}/domain"
    page = (await client.get(url)).text
    assert "mail.shop.example" in page
    assert lookups == []
    assert (await client.post(url, data={"domain": "mail.shop.example"})).status_code == 403
    assert lookups == []

    page = (await client.post(url, data=csrf_form({"domain": "mail.shop.example"}))).text
    assert "v=spf1 include:x.example" in page
    assert "p=reject" in page  # inherited from the parent domain
    assert "<script>" not in page.split("<main")[1].split("</main")[0]


async def test_dns_check_refuses_a_domain_the_app_never_used(
    client: AsyncClient, admin_auth_header: dict, lookups: list
) -> None:
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    url = f"/apps/{app['id']}/domain"
    for form in ({"domain": "internal.lan"}, {"domain": "mail.shop.example", "selector": "a b/.."}):
        assert (await client.post(url, data=csrf_form(form))).status_code == 422
    assert lookups == []


async def test_two_spf_records_are_an_error(monkeypatch) -> None:
    async def fake(name: str, kind: str) -> list[str]:
        return ["v=spf1 -all", "v=spf1 ~all"] if name == "a.example" and kind == "TXT" else []

    monkeypatch.setattr(dns_check, "_lookup", fake)
    results = {row["name"]: row["state"] for row in await dns_check.check("a.example")}
    assert results == {"SPF": "problem", "DKIM": "unknown", "DMARC": "problem", "MX": "note"}


async def test_records_that_forbid_sending_are_not_ok(monkeypatch) -> None:
    """What example.com publishes: present, but it means "this domain sends no email"."""
    records = {
        ("a.example", "TXT"): ["v=spf1 -all"],
        ("key._domainkey.a.example", "TXT"): ["v=DKIM1; p="],
        ("a.example", "MX"): ["0 ."],
    }

    async def fake(name: str, kind: str) -> list[str]:
        return records.get((name, kind), [])

    monkeypatch.setattr(dns_check, "_lookup", fake)
    rows = {row["name"]: row for row in await dns_check.check("a.example", "key")}
    assert rows["SPF"]["state"] == rows["DKIM"]["state"] == "problem"
    assert "withdrawn" in rows["DKIM"]["text"]
    assert rows["MX"]["state"] == "note"
    assert "receives no email" in rows["MX"]["text"]
