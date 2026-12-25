"""The admin UI loads nothing from other hosts and sends restrictive headers."""

import pathlib
import re

from httpx import AsyncClient

from seesee.auth import SESSION_COOKIE_NAME
from tests.conftest import create_test_app
from tests.test_ui import _get_session_cookie

PKG = pathlib.Path(__file__).parent.parent / "seesee"
UI_PATHS = ("/login", "/", "/emails", "/apps", "/settings")

# Classes that are hooks for our own CSS/JS, or grouping markers, not Tailwind utilities.
_NOT_UTILITIES = {"group", "group/code", "copy-icon", "check-icon", "dark"}


def _directives(csp: str) -> dict[str, str]:
    parts = (d.strip().partition(" ") for d in csp.split(";") if d.strip())
    return {name: value for name, _, value in parts}


async def test_pages_load_no_third_party_assets(client: AsyncClient) -> None:
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    for path in UI_PATHS:
        page = (await client.get(path)).text
        for url in re.findall(r"""<(?:script|link|img|iframe)[^>]+(?:src|href)="([^"]+)""", page):
            assert url.startswith("/"), f"{path} loads {url}"


async def test_bundled_assets_are_served(client: AsyncClient) -> None:
    page = (await client.get("/login")).text
    assets = re.findall(r"""(?:src|href)="(/static/[^"]+)""", page)
    assert len(assets) >= 5
    for url in assets:
        assert "?v=" in url, f"{url} would be served stale from cache after an upgrade"
        assert (await client.get(url)).status_code == 200, url


async def test_pages_run_only_our_own_script_files(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """No inline <script> and no on* handlers, so the CSP can forbid both."""
    app = await create_test_app(client, admin_auth_header)
    client.cookies.set(SESSION_COOKIE_NAME, _get_session_cookie())
    for path in (*UI_PATHS, f"/apps/{app['id']}", "/emails/none"):
        resp = await client.get(path)
        csp = _directives(resp.headers["content-security-policy"])
        assert "'unsafe-inline'" not in csp["script-src"]
        assert csp["frame-src"] == "'self'"
        assert csp["frame-ancestors"] == "'none'"
        assert csp["form-action"] == "'self'"
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["cache-control"] == "no-store"
        assert not re.search(r"<script(?![^>]*\ssrc=)", resp.text), path
        assert not re.search(r"\son(?:click|load|change|submit)=", resp.text), path


async def test_preview_keeps_its_own_stricter_policy(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    app = await create_test_app(client, admin_auth_header)
    logged = await client.post(
        "/api/v1/log",
        json={"to": ["a@example.com"], "from": "b@example.com", "subject": "x", "body_html": "<p>"},
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    resp = await client.get(
        f"/api/v1/emails/{logged.json()['id']}/preview", headers=admin_auth_header
    )
    csp = _directives(resp.headers["content-security-policy"])
    assert csp["default-src"] == "'none'"
    assert "script-src" not in csp
    assert "allow-scripts" not in csp["sandbox"]
    assert resp.headers["x-frame-options"] == "SAMEORIGIN"


def test_every_template_class_is_in_the_bundled_stylesheet() -> None:
    """Catches a template edit without scripts/build-css.sh."""
    css = (PKG / "static/tailwind.css").read_text() + (PKG / "static/style.css").read_text()
    css = css.replace("\\", "")
    missing = set()
    for template in PKG.glob("templates/*.html"):
        for value in re.findall(r'\sclass="([^"]*)"', template.read_text()):
            for token in re.sub(r"\{[{%].*?[%}]\}", " ", value).split():
                if token not in _NOT_UTILITIES and f".{token}" not in css:
                    missing.add(token)
    assert not missing
