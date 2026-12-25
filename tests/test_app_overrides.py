"""Per-app degradation opt-out and app key expiry."""

from httpx import AsyncClient

from seesee import keys
from seesee.auth import SESSION_COOKIE_NAME
from seesee.config import settings
from seesee.database import get_db
from seesee.retention import _effective_degrade_days, run_cleanup
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie, _read_flash, csrf_form

SETTINGS_FORM = {
    "body_storage_mode": "full",
    "retention_max_count": "",
    "retention_max_age_days": "",
    "retention_degrade_to_text_days": "",
    "retention_degrade_to_preview_days": "",
}


async def _log_old_email(client: AsyncClient, app: dict) -> str:
    resp = await client.post(
        "/api/v1/log",
        json={
            "to": ["a@example.com"],
            "from": "b@example.com",
            "subject": "Old",
            "body_html": "<p>kept</p>",
            "body_text": "kept",
        },
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    db = await get_db()
    await db.execute(
        "UPDATE emails SET logged_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', '-20 days') "
        "WHERE id = ?",
        (resp.json()["id"],),
    )
    await db.commit()
    return resp.json()["id"]


def test_minus_one_turns_degradation_off_whatever_the_default() -> None:
    assert _effective_degrade_days(-1, 30) == 0
    assert _effective_degrade_days(-1, 0) == 0
    assert _effective_degrade_days(None, 30) == 30
    assert _effective_degrade_days(0, 30) == 30


async def test_an_app_can_opt_out_of_a_global_schedule(
    client: AsyncClient, admin_auth_header: dict, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "retention_degrade_to_text_days", 7)
    kept_app = await create_test_app(client, admin_auth_header, name="Kept")
    other_app = await create_test_app(client, admin_auth_header, name="Other")
    kept, stripped = (
        await _log_old_email(client, kept_app),
        await _log_old_email(client, other_app),
    )
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    form = csrf_form({**SETTINGS_FORM, "retention_degrade_to_text_never": "1"})
    await client.post(f"/apps/{kept_app['id']}/settings", data=form)
    await run_cleanup()

    db = await get_db()
    cursor = await db.execute("SELECT id, body_html FROM emails")
    html = {row["id"]: row["body_html"] for row in await cursor.fetchall()}
    assert html[kept] == "<p>kept</p>"
    assert html[stripped] is None
    page = (await client.get(f"/apps/{kept_app['id']}")).text
    assert ">Never</dd>" in page


async def test_api_accepts_minus_one_and_nothing_below(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app = await create_test_app(client, admin_auth_header)
    for value, expected in ((-1, 200), (-2, 422)):
        resp = await client.patch(
            f"/api/v1/apps/{app['id']}",
            json={"retention_degrade_to_preview_days": value},
            headers=admin_auth_header,
        )
        assert resp.status_code == expected


async def test_app_key_can_be_minted_with_an_expiry(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app = await create_test_app(client, admin_auth_header)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    for expires, has_expiry in (("90", True), ("never", False)):
        form = csrf_form({"label": f"k{expires}", "scopes": "emails:write", "expires": expires})
        resp = await client.post(f"/apps/{app['id']}/keys", data=form)
        assert _read_flash(resp)["new_app_key"]
        key = next(k for k in await keys.list_keys(app["id"]) if k["label"] == f"k{expires}")
        assert bool(key["expires_at"]) is has_expiry
    bad = csrf_form({"label": "x", "scopes": "emails:write", "expires": "-5"})
    assert (await client.post(f"/apps/{app['id']}/keys", data=bad)).status_code == 422
