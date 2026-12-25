"""Extra UI users with a role, and the limit on failed sign-ins."""

import base64

import pytest
from fastapi.routing import APIRoute
from httpx import AsyncClient

from seesee import users
from seesee.auth import SESSION_COOKIE_NAME
from seesee.csrf import make_csrf_token
from seesee.database import get_db
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie, csrf_form

PASSWORD = "correct horse battery"


async def _add(client: AsyncClient, name: str = "vera", role: str = "viewer") -> str:
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    form = csrf_form({"username": name, "password": PASSWORD, "role": role})
    resp = await client.post("/settings/users", data=form)
    assert resp.status_code == 303
    client.cookies.clear()
    return next(u["id"] for u in await users.list_users() if u["username"] == name)


async def _sign_in(client: AsyncClient, name: str = "vera", password: str = PASSWORD):
    client.cookies.clear()
    return await client.post("/login", data={"username": name, "password": password})


def _form(name: str, data: dict | None = None) -> dict:
    return {**(data or {}), "csrf_token": make_csrf_token(name, "testpassword")}


async def test_a_viewer_can_read_everything(client: AsyncClient, admin_auth_header: dict) -> None:
    app = await create_test_app(client, admin_auth_header)
    resp = await client.post(
        "/api/v1/log",
        json={"to": ["a@example.com"], "from": "b@example.com", "subject": "S", "body_text": "x"},
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    email_id = resp.json()["id"]
    await _add(client)
    assert (await _sign_in(client)).headers["location"] == "/"
    for path in (
        "/",
        "/emails",
        f"/emails/{email_id}",
        "/emails/export?format=csv",
        "/apps",
        f"/apps/{app['id']}",
        "/settings",
        f"/api/v1/emails/{email_id}/preview",
    ):
        page = await client.get(path)
        assert page.status_code == 200, path
        for action in ("/delete", "/rotate-key", "/purge", "/keys", "/rename", "/cleanup"):
            assert f'{action}"' not in page.text, (path, action)


def _post_paths() -> list[str]:
    from seesee.routes import ui

    allowed = {"/login", "/logout", "/settings/password"}
    return sorted(
        route.path
        for route in ui.router.routes
        if isinstance(route, APIRoute) and "POST" in route.methods and route.path not in allowed
    )


@pytest.mark.parametrize("path", _post_paths())
async def test_a_viewer_cannot_change_anything(client: AsyncClient, path: str) -> None:
    """Covers every UI form there is, including ones added later."""
    await _add(client)
    await _sign_in(client)
    for name in ("app_id", "key_id", "email_id", "user_id"):
        path = path.replace(f"{{{name}}}", "x")
    fields = {"name": "n", "label": "l", "scopes": "emails:read", "body_storage_mode": "full"}
    fields |= {"domain": "a.example", "username": "eve", "password": PASSWORD, "role": "admin"}
    resp = await client.post(path, data=_form("vera", fields))
    assert resp.status_code == 403
    assert len(await users.list_users()) == 1


async def test_a_second_admin_can_manage(client: AsyncClient) -> None:
    await _add(client, "ada", "admin")
    await _sign_in(client, "ada")
    resp = await client.post("/apps", data=_form("ada", {"name": "New"}))
    assert resp.status_code == 303
    db = await get_db()
    assert (await (await db.execute("SELECT COUNT(*) FROM apps")).fetchone())[0] == 1


async def test_deleting_a_user_or_changing_the_password_ends_the_session(
    client: AsyncClient,
) -> None:
    user_id = await _add(client)
    await _sign_in(client)
    cookie = client.cookies[SESSION_COOKIE_NAME]

    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    form = csrf_form({"role": "viewer", "password": "another long one"})
    await client.post(f"/settings/users/{user_id}", data=form)
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_NAME, cookie)
    assert (await client.get("/")).status_code == 303
    assert (await client.get("/api/v1/emails")).status_code == 401

    assert (await _sign_in(client, password="another long one")).status_code == 303
    cookie = client.cookies[SESSION_COOKIE_NAME]
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    await client.post(f"/settings/users/{user_id}/delete", data=csrf_form({}))
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_NAME, cookie)
    assert (await client.get("/")).status_code == 303
    assert (await _sign_in(client, password="another long one")).status_code == 401


async def test_a_demoted_admin_loses_the_rights_at_once(client: AsyncClient) -> None:
    user_id = await _add(client, "ada", "admin")
    await _sign_in(client, "ada")
    await users.update_user(user_id, role="viewer")
    assert (await client.post("/apps", data=_form("ada", {"name": "New"}))).status_code == 403


async def test_a_user_can_change_their_own_password(client: AsyncClient) -> None:
    await _add(client)
    await _sign_in(client)
    form = _form("vera", {"current_password": "wrong", "new_password": "brand new password"})
    await client.post("/settings/password", data=form)
    assert (await _sign_in(client, password="brand new password")).status_code == 401
    await _sign_in(client)
    form["current_password"] = PASSWORD
    await client.post("/settings/password", data=form)
    assert (await client.get("/")).status_code == 200  # this browser stays signed in
    assert (await _sign_in(client)).status_code == 401


@pytest.mark.parametrize(
    ("name", "password", "role"),
    [
        ("Admin", PASSWORD, "viewer"),
        ("vera", "short", "viewer"),
        ("a b", PASSWORD, "viewer"),
        ("vera", PASSWORD, "owner"),
        ("vera", "x" * 80, "viewer"),
    ],
)
async def test_bad_users_are_refused(
    client: AsyncClient, name: str, password: str, role: str
) -> None:
    """The name in SEESEE_ADMIN_USERNAME belongs to the owner, in any letter case."""
    with pytest.raises(ValueError, match="."):
        await users.create_user(name, password, role)


async def test_names_are_unique_in_any_letter_case(client: AsyncClient) -> None:
    await _add(client)
    with pytest.raises(ValueError, match="taken"):
        await users.create_user("VERA", PASSWORD, "admin")


async def test_the_api_password_is_still_only_the_owners(client: AsyncClient) -> None:
    await _add(client, "ada", "admin")
    token = base64.b64encode(f"ada:{PASSWORD}".encode()).decode()
    resp = await client.get("/api/v1/stats", headers={"Authorization": f"Basic {token}"})
    assert resp.status_code == 401


async def test_password_hashes_never_reach_a_page(client: AsyncClient) -> None:
    await _add(client)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    page = (await client.get("/settings")).text
    assert "vera" in page
    assert "$2b$" not in page


async def test_guessing_is_slowed_down(client: AsyncClient, admin_auth_header: dict) -> None:
    for _ in range(10):
        assert (await _sign_in(client, "admin", "nope")).status_code == 401
    resp = await _sign_in(client, "admin", "testpassword")
    assert resp.status_code == 429
    assert int(resp.headers["retry-after"]) > 0
    # The same limit covers the API password, and leaves everything else alone
    resp = await client.get("/api/v1/stats", headers=admin_auth_header)
    assert resp.status_code == 429
    assert (await client.get("/api/v1/health")).status_code == 200
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    assert (await client.get("/")).status_code == 200


async def test_the_limit_ends(client: AsyncClient, monkeypatch) -> None:
    from seesee import throttle

    for _ in range(10):
        await _sign_in(client, "admin", "nope")
    now = throttle.time.monotonic()
    monkeypatch.setattr(throttle.time, "monotonic", lambda: now + throttle.WINDOW_SECONDS + 1)
    assert (await _sign_in(client, "admin", "testpassword")).status_code == 303
