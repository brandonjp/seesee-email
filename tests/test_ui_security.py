"""Security regressions in the web UI: key lifecycle and hostile stored values."""

import html
import re

import pytest
from httpx import AsyncClient

from seesee.auth import SESSION_COOKIE_NAME
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie, _read_flash, csrf_form

# Closes a JS string and runs code. HTML autoescaping alone does not stop it in an
# event handler or x-data attribute, because the browser decodes entities first.
HOSTILE = "x'-alert(1)-'"
# Survives a naive replace("'", "\\'"), which turns \' into \\' and re-opens the string.
HOSTILE_BACKSLASH = "x\\'-alert(1)-\\'"

# Attributes the browser or Alpine evaluates as JavaScript.
_JS_ATTR = re.compile(r"""\s(?:on\w+|x-[\w:.-]+|@[\w:.-]+|:[\w:.-]+)=("[^"]*"|'[^']*')""")


def _js_attributes(page: str) -> list[str]:
    return [html.unescape(match.group(1)[1:-1]) for match in _JS_ATTR.finditer(page)]


async def _log(client: AsyncClient, api_key: str, key: str = "", **fields) -> str:
    payload = {"to": ["to@example.com"], "from": "from@example.com", "subject": "Hi", **fields}
    resp = await client.post(
        "/api/v1/log", json=payload, headers={"Authorization": f"Bearer {api_key}"}
    )
    return resp.json().get("id", "") if resp.status_code == 201 else f"error {resp.status_code}"


@pytest.mark.parametrize("hostile", [HOSTILE, HOSTILE_BACKSLASH])
async def test_hostile_email_fields_never_reach_a_script_context(
    client: AsyncClient, admin_auth_header: dict, hostile: str
) -> None:
    """Anyone who can put text in a logged email (a contact form's reply-to) is untrusted."""
    app = await create_test_app(client, admin_auth_header)
    email_id = await _log(
        client,
        app["api_key"],
        **{
            "from": f"{hostile}@example.com",
            "to": [hostile],
            "cc": [hostile],
            "bcc": [hostile],
            "reply_to": hostile,
            "subject": hostile,
            "provider": hostile,
            "provider_message_id": hostile,
            "status": hostile,
        },
    )
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    for path in (f"/emails/{email_id}", "/emails", f"/apps/{app['id']}", "/"):
        page = (await client.get(path)).text
        assert not [a for a in _js_attributes(page) if "alert(1)" in a], path


@pytest.mark.parametrize("hostile", [HOSTILE, HOSTILE_BACKSLASH])
async def test_hostile_app_name_never_reaches_a_script_context(
    client: AsyncClient, admin_auth_header: dict, hostile: str
) -> None:
    """App names can be set by any apps:write key, including one held by an agent."""
    app = await create_test_app(client, admin_auth_header, name=hostile)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    for path in (f"/apps/{app['id']}", "/apps", "/", "/emails"):
        page = (await client.get(path)).text
        assert not [a for a in _js_attributes(page) if "alert(1)" in a], path


async def test_ui_rotation_kills_the_old_key(client: AsyncClient, admin_auth_header: dict) -> None:
    """The dialog promises the current key stops working immediately."""
    app = await create_test_app(client, admin_auth_header)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    resp = await client.post(f"/apps/{app['id']}/rotate-key", data=csrf_form())
    new_key = _read_flash(resp)["rotated_key"]

    assert await _log(client, app["api_key"]) == "error 401"
    assert not (await _log(client, new_key)).startswith("error")


async def test_ui_created_app_lists_its_key_straight_away(client: AsyncClient) -> None:
    """Without a key row the first key could not be revoked until it had been used."""
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    resp = await client.post("/apps", data=csrf_form({"name": "Fresh"}))
    assert _read_flash(resp)["created_credentials"]["api_key"].startswith("ss_")
    app_id = re.search(r'data-href="/apps/([^"]+)"', (await client.get("/apps")).text).group(1)
    assert "No keys yet" not in (await client.get(f"/apps/{app_id}")).text


async def test_ui_deletes_an_app_that_has_keys(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """The key rows reference the app, so they have to go first."""
    app = await create_test_app(client, admin_auth_header)
    await _log(client, app["api_key"])
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    resp = await client.post(f"/apps/{app['id']}/delete", data=csrf_form())
    assert resp.status_code == 303
    assert (await client.get(f"/apps/{app['id']}")).status_code == 404
