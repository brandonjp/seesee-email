"""Behaviour of the pages that the UX review of 2026-12-25 changed."""

import re
from html.parser import HTMLParser

import pytest
from httpx import AsyncClient

from seesee.auth import SESSION_COOKIE_NAME
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie


async def _log(client: AsyncClient, app: dict, **fields) -> str:
    entry = {"to": ["reader@example.com"], "from": "shop@example.com", "subject": "Hello"}
    resp = await client.post(
        "/api/v1/log",
        json={**entry, **fields},
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    assert resp.status_code == 201
    return resp.json()["id"]


@pytest.fixture
async def app(client: AsyncClient, admin_auth_header: dict) -> dict:
    app = await create_test_app(client, admin_auth_header)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    return app


async def test_each_row_is_a_link_with_the_facts_a_phone_needs(
    client: AsyncClient, app: dict
) -> None:
    email_id = await _log(client, app)
    page = (await client.get("/emails")).text
    assert re.search(rf'<a [^>]*href="/emails/{email_id}"[^>]*>\s*Hello', page)
    phone_line = re.search(r"<p data-phone-line.*?</p>", page, re.DOTALL).group()
    assert "reader@example.com" in phone_line
    assert "data-timestamp" in phone_line


async def test_the_list_names_the_app_when_there_are_several(
    client: AsyncClient, app: dict, admin_auth_header: dict
) -> None:
    await _log(client, app)
    assert "data-app-name" not in (await client.get("/emails")).text
    await create_test_app(client, admin_auth_header, name="Second")
    assert "data-app-name" in (await client.get("/emails")).text
    assert "data-app-name" not in (await client.get(f"/emails?app_id={app['id']}")).text


async def test_the_pager_shows_one_gap(client: AsyncClient, app: dict) -> None:
    for _ in range(9):
        await _log(client, app)
    page = (await client.get("/emails?per_page=1")).text
    assert page.count("&hellip;</span>") == 1
    assert 'aria-current="page">1<' in page


async def test_a_failed_email_says_why_at_the_top(client: AsyncClient, app: dict) -> None:
    email_id = await _log(client, app, status="failed", error_message="550 no <such> mailbox")
    page = (await client.get(f"/emails/{email_id}")).text
    reason = page.index("550 no &lt;such&gt; mailbox")
    assert reason < page.index("Address block")


async def test_long_recipient_lists_are_folded(client: AsyncClient, app: dict) -> None:
    people = [f"p{i}@example.com" for i in range(20)]
    email_id = await _log(client, app, to=people)
    page = (await client.get(f"/emails/{email_id}")).text
    assert re.search(r"<summary[^>]*>\s*and 15 more", page)
    assert "p19@example.com" in page


async def test_a_wrong_password_keeps_the_username(client: AsyncClient) -> None:
    resp = await client.post("/login", data={"username": 'a"b', "password": "x"})
    assert 'role="alert"' in resp.text
    assert 'value="a&#34;b"' in resp.text


class _Controls(HTMLParser):
    """Collect the form controls that have no label."""

    def __init__(self) -> None:
        super().__init__()
        self.targets: set[str] = set()
        self.controls: list[dict] = []
        self.in_label = False

    def handle_starttag(self, tag: str, attrs: list) -> None:
        found = dict(attrs)
        if tag == "label":
            self.in_label = True
            self.targets.add(found.get("for", ""))
        if tag in ("input", "select", "textarea") and found.get("type") != "hidden":
            labelled = self.in_label or "aria-label" in found
            self.controls.append({"id": found.get("id"), "ok": labelled, "name": found.get("name")})

    def handle_endtag(self, tag: str) -> None:
        if tag == "label":
            self.in_label = False

    def unlabelled(self) -> list:
        return [c["name"] for c in self.controls if not c["ok"] and c["id"] not in self.targets]


async def test_every_form_control_has_a_label(client: AsyncClient, app: dict) -> None:
    email_id = await _log(client, app)
    for path in ("/emails", f"/emails/{email_id}", "/apps", f"/apps/{app['id']}", "/settings"):
        parser = _Controls()
        parser.feed((await client.get(path)).text)
        assert not parser.unlabelled(), path


async def test_every_dialog_uses_the_shared_keyboard_handling(
    client: AsyncClient, app: dict
) -> None:
    """x-dialog adds the role, moves focus in and back, keeps Tab inside, and closes on Esc."""
    email_id = await _log(client, app)
    for path in ("/emails?q=Hello", f"/emails/{email_id}", "/apps", f"/apps/{app['id']}"):
        page = (await client.get(path)).text
        assert page.count("fixed inset-0 z-50") == page.count("x-dialog=") > 1, path


async def test_navigation_marks_the_current_page_and_can_be_skipped(
    client: AsyncClient, app: dict
) -> None:
    page = (await client.get("/apps")).text
    assert page.count('aria-current="page"') == 1
    assert 'href="#main"' in page
    assert 'id="main"' in page


async def test_deleting_actions_ask_first(client: AsyncClient, app: dict) -> None:
    page = (await client.get("/settings")).text
    assert re.search(r'action="/settings/cleanup"[^>]*data-confirm=', page)
    page = (await client.get(f"/apps/{app['id']}")).text
    assert re.search(r'/revoke"[^>]*data-confirm=', page)
