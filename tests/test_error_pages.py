"""People get a page when something goes wrong, programs get JSON. Preview image switch."""

import pytest
from httpx import ASGITransport, AsyncClient

from seesee.auth import SESSION_COOKIE_NAME
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


@pytest.mark.parametrize(
    ("method", "path", "status", "text"),
    [
        ("GET", "/nothing-here", 404, "Page not found"),
        ("GET", "/emails?page=0", 422, "That address or form is not valid"),
        ("GET", "/emails/export?format=xml", 422, "That address or form is not valid"),
        ("POST", "/settings/cleanup", 403, "Reload the page"),
        ("GET", "/apps/x/domain", 404, "App not found"),
    ],
)
async def test_a_browser_gets_a_page_with_a_way_back(
    client: AsyncClient, method: str, path: str, status: int, text: str
) -> None:
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    resp = await client.request(method, path, headers=BROWSER)
    assert resp.status_code == status
    assert resp.headers["content-type"].startswith("text/html")
    assert text in resp.text
    assert 'href="/"' in resp.text
    assert "script-src 'self'" in resp.headers["content-security-policy"]


async def test_programs_still_get_json(client: AsyncClient, admin_auth_header: dict) -> None:
    for path in ("/api/v1/emails/nope", "/api/v1/nope"):
        resp = await client.get(path, headers={**BROWSER, **admin_auth_header})
        assert resp.status_code == 404
        assert resp.json()["detail"]
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    assert (await client.get("/nothing-here")).json()["detail"] == "Not Found"


async def test_a_crash_shows_a_page_without_details(client: AsyncClient, monkeypatch) -> None:
    from seesee.main import app
    from seesee.routes import ui

    async def boom(*args) -> None:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(ui.insights, "find", boom)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    cookies = {SESSION_COOKIE_NAME: _get_session_cookie()}
    async with AsyncClient(transport=transport, base_url="http://test", cookies=cookies) as quiet:
        db_app = await create_test_app(quiet, {"Authorization": "Basic YWRtaW46dGVzdHBhc3N3b3Jk"})
        await quiet.post(
            "/api/v1/log",
            json={"to": ["a@example.com"], "from": "b@example.com", "subject": "S"},
            headers={"Authorization": f"Bearer {db_app['api_key']}"},
        )
        resp = await quiet.get("/", headers=BROWSER)
    assert resp.status_code == 500
    assert "Something went wrong" in resp.text
    assert "secret detail" not in resp.text


async def test_the_sign_in_limit_is_a_page_too(client: AsyncClient) -> None:
    for _ in range(11):
        resp = await client.post("/login", data={"username": "a", "password": "b"})
    assert resp.status_code == 429
    assert "Too many wrong passwords" in resp.text
    assert 'name="password"' in resp.text


async def test_preview_can_leave_out_remote_images(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app = await create_test_app(client, admin_auth_header)
    resp = await client.post(
        "/api/v1/log",
        json={
            "to": ["a@example.com"],
            "from": "b@example.com",
            "subject": "S",
            "body_html": '<img src="https://track.example/p.gif">',
        },
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    url = f"/api/v1/emails/{resp.json()['id']}/preview"
    shown = await client.get(url, headers=admin_auth_header)
    hidden = await client.get(f"{url}?images=0", headers=admin_auth_header)
    assert "img-src data: https:;" in shown.headers["content-security-policy"]
    assert "img-src data:;" in hidden.headers["content-security-policy"]
    assert "sandbox" in hidden.headers["content-security-policy"]
