"""CSV/JSON export of the current email search, and the date filters it shares."""

import csv
import io

import pytest
from httpx import AsyncClient

from seesee.auth import SESSION_COOKIE_NAME
from seesee.config import settings
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie, csrf_form


@pytest.fixture
async def logged(client: AsyncClient, admin_auth_header: dict) -> dict:
    app = await create_test_app(client, admin_auth_header)
    other = await create_test_app(client, admin_auth_header, name="Other")
    rows = [
        (app, "Alpha & Omega", "sent", "2026-03-01T12:00:00"),
        (app, "Beta", "failed", "2026-03-02T23:30:00"),
        (app, '=HYPERLINK("https://example.com","x")', "sent", "2026-03-03T03:00:00"),
        (other, "Gamma", "sent", "2026-03-04T12:00:00"),
    ]
    for owner, subject, status, at in rows:
        resp = await client.post(
            "/api/v1/log",
            json={
                "to": ["a@example.com"],
                "from": "b@example.com",
                "subject": subject,
                "body_text": f"text of {subject}",
                "status": status,
                "logged_at": at,
            },
            headers={"Authorization": f"Bearer {owner['api_key']}"},
        )
        assert resp.status_code == 201
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    return {"app": app, "other": other}


async def test_csv_export_uses_the_current_filters(client: AsyncClient, logged: dict) -> None:
    resp = await client.get(
        "/emails/export", params={"format": "csv", "app_id": logged["app"]["id"], "status": "sent"}
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in resp.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(resp.text)))
    assert [r["subject"] for r in rows][1:] == ["Alpha & Omega"]
    assert rows[1]["body_text"] == "text of Alpha & Omega"


async def test_csv_export_defuses_spreadsheet_formulas(client: AsyncClient, logged: dict) -> None:
    """A subject is untrusted; a cell starting with = runs when the file is opened."""
    resp = await client.get("/emails/export", params={"format": "csv", "q": "hyperlink"})
    assert next(csv.DictReader(io.StringIO(resp.text)))["subject"].startswith("'=")


async def test_json_export_returns_every_match_not_one_page(
    client: AsyncClient, logged: dict
) -> None:
    resp = await client.get("/emails/export", params={"format": "json", "per_page": 1})
    data = resp.json()
    assert data["total"] == len(data["emails"]) == 4
    assert data["emails"][0]["subject"] == "Gamma"
    assert data["emails"][0]["to_addresses"] == ["a@example.com"]


async def test_export_that_matches_nothing_is_still_a_valid_file(
    client: AsyncClient, logged: dict
) -> None:
    resp = await client.get("/emails/export", params={"format": "json", "q": "((("})
    assert resp.json()["emails"] == []


async def test_export_needs_a_session_and_a_known_format(client: AsyncClient) -> None:
    assert (await client.get("/emails/export?format=csv")).status_code == 303
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    assert (await client.get("/emails/export?format=xml")).status_code == 422


async def test_ui_date_filter_covers_the_whole_last_day_in_display_time(
    client: AsyncClient, logged: dict, monkeypatch
) -> None:
    """03:00 UTC on the 3rd is still the evening of the 2nd in Chicago."""
    monkeypatch.setattr(settings, "display_timezone", "America/Chicago")
    params = {"date_from": "2026-03-02", "date_to": "2026-03-02"}
    page = (await client.get("/emails", params=params)).text
    assert "Beta" in page
    assert "HYPERLINK" in page
    assert "Alpha" not in page
    assert "Gamma" not in page


async def test_api_date_to_includes_that_day(
    client: AsyncClient, logged: dict, admin_auth_header: dict
) -> None:
    client.cookies.clear()
    resp = await client.get(
        "/api/v1/emails", params={"date_to": "2026-03-02"}, headers=admin_auth_header
    )
    assert resp.json()["total"] == 2


@pytest.mark.parametrize("path", ["/api/v1/emails"])
async def test_api_rejects_a_date_it_cannot_read(
    client: AsyncClient, admin_auth_header: dict, path: str
) -> None:
    """On DELETE a misread date could widen what gets deleted."""
    params = {"date_from": "yesterday"}
    for method in ("GET", "DELETE"):
        resp = await client.request(method, path, params=params, headers=admin_auth_header)
        assert resp.status_code == 422, method


async def test_bulk_delete_honours_the_same_dates_as_the_list(
    client: AsyncClient, logged: dict
) -> None:
    form = csrf_form({"date_from": "2026-03-02", "date_to": "2026-03-03"})
    resp = await client.post("/emails/bulk-delete", data=form)
    assert resp.headers["location"] == "/emails?bulk_deleted=2"


async def test_links_keep_a_search_with_special_characters(
    client: AsyncClient, logged: dict
) -> None:
    page = (await client.get("/emails", params={"q": "alpha & omega="})).text
    assert "q=alpha+%26+omega%3D" in page
    assert "q=alpha &amp; omega" not in page
