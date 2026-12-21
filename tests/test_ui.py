"""Tests for the web UI — session auth, page rendering, and redirects."""

import json
import re

from httpx import AsyncClient
from itsdangerous import URLSafeTimedSerializer

from seesee import keys
from seesee.auth import SESSION_COOKIE_NAME, create_session_token
from seesee.config import settings
from seesee.csrf import CSRF_FIELD_NAME, make_csrf_token
from seesee.routes.ui import FLASH_COOKIE_NAME, _build_env_vars
from tests.conftest import create_test_app


def csrf_form(data: dict | None = None) -> dict:
    """Merge a valid CSRF token into form data for session-authenticated POSTs."""
    token = make_csrf_token("admin", "testpassword")
    return {**(data or {}), CSRF_FIELD_NAME: token}


def _get_session_cookie(username: str = "admin") -> str:
    """Create a valid session token for testing."""
    secret_key = settings.secret_key or settings.admin_password
    return create_session_token(username, secret_key)


# ---------------------------------------------------------------------------
# Login / Logout / Session
# ---------------------------------------------------------------------------


async def test_login_page_renders(client: AsyncClient) -> None:
    """GET /login returns the login form."""
    resp = await client.get("/login")
    assert resp.status_code == 200
    assert "Sign in" in resp.text
    assert "username" in resp.text
    assert "password" in resp.text


async def test_login_success_sets_cookie(client: AsyncClient) -> None:
    """POST /login with valid credentials sets session cookie and redirects."""
    resp = await client.post(
        "/login",
        data={"username": "admin", "password": "testpassword"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in resp.cookies


async def test_login_invalid_password(client: AsyncClient) -> None:
    """POST /login with wrong password returns 401 with error."""
    resp = await client.post(
        "/login",
        data={"username": "admin", "password": "wrongpassword"},
    )
    assert resp.status_code == 401
    assert "Invalid username or password" in resp.text


async def test_login_invalid_username(client: AsyncClient) -> None:
    """POST /login with wrong username returns 401 with error."""
    resp = await client.post(
        "/login",
        data={"username": "notadmin", "password": "testpassword"},
    )
    assert resp.status_code == 401
    assert "Invalid username or password" in resp.text


async def test_login_username_case_insensitive(client: AsyncClient) -> None:
    """POST /login accepts username regardless of case."""
    for variant in ["Admin", "ADMIN", "aDmIn"]:
        resp = await client.post(
            "/login",
            data={"username": variant, "password": "testpassword"},
            follow_redirects=False,
        )
        assert resp.status_code == 303, (
            f"Expected 303 for username '{variant}', got {resp.status_code}"
        )
        assert SESSION_COOKIE_NAME in resp.cookies


async def test_logout_clears_cookie(client: AsyncClient) -> None:
    """POST /logout clears the session cookie and redirects to login."""
    resp = await client.post("/logout", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
    # Cookie should be cleared (max-age=0 or deleted)
    cookie_header = resp.headers.get("set-cookie", "")
    assert SESSION_COOKIE_NAME in cookie_header


async def test_unauthenticated_redirect_to_login(client: AsyncClient) -> None:
    """Accessing protected pages without session redirects to /login."""
    for path in ["/", "/emails", "/apps"]:
        resp = await client.get(path, follow_redirects=False)
        assert resp.status_code == 303, f"Expected 303 for {path}, got {resp.status_code}"
        assert resp.headers["location"] == "/login"


async def test_expired_session_redirects_to_login(client: AsyncClient) -> None:
    """An expired session token should redirect to /login."""
    # Create a token with a different secret so it won't validate
    token = create_session_token("admin", "wrong-secret-key")
    resp = await client.get(
        "/",
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


async def test_invalid_session_token_redirects(client: AsyncClient) -> None:
    """A garbage session token redirects to /login."""
    resp = await client.get(
        "/",
        cookies={SESSION_COOKIE_NAME: "garbage-token"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


async def test_dashboard_renders_empty(client: AsyncClient) -> None:
    """Dashboard shows empty/onboarding state when no apps exist."""
    token = _get_session_cookie()
    resp = await client.get("/", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "Dashboard" in resp.text
    assert "No apps registered yet" in resp.text


async def test_dashboard_renders_with_data(client: AsyncClient, admin_auth_header: dict) -> None:
    """Dashboard shows stats when apps and emails exist."""
    # Create an app
    app_resp = await client.post(
        "/api/v1/apps",
        json={"name": "Dashboard Test"},
        headers=admin_auth_header,
    )
    assert app_resp.status_code == 201
    app_data = app_resp.json()

    # Log an email
    await client.post(
        "/api/v1/log",
        json={
            "to": ["user@example.com"],
            "from": "sender@example.com",
            "subject": "Dashboard test email",
        },
        headers={"Authorization": f"Bearer {app_data['api_key']}"},
    )

    token = _get_session_cookie()
    resp = await client.get("/", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "Dashboard" in resp.text
    assert "Total Emails" in resp.text
    assert "Dashboard Test" in resp.text


# ---------------------------------------------------------------------------
# Email list
# ---------------------------------------------------------------------------


async def test_emails_page_empty(client: AsyncClient) -> None:
    """Email list shows empty state when no emails exist."""
    token = _get_session_cookie()
    resp = await client.get("/emails", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "Emails" in resp.text
    assert "No emails yet" in resp.text


async def test_emails_page_with_data(client: AsyncClient, admin_auth_header: dict) -> None:
    """Email list shows emails when they exist."""
    # Create app + email
    app_resp = await client.post(
        "/api/v1/apps",
        json={"name": "Email List Test"},
        headers=admin_auth_header,
    )
    app_data = app_resp.json()
    await client.post(
        "/api/v1/log",
        json={
            "to": ["recipient@example.com"],
            "from": "sender@example.com",
            "subject": "Test Subject Line",
            "status": "sent",
        },
        headers={"Authorization": f"Bearer {app_data['api_key']}"},
    )

    token = _get_session_cookie()
    resp = await client.get("/emails", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "Test Subject Line" in resp.text
    assert "sender@example.com" in resp.text


async def test_emails_page_search(client: AsyncClient, admin_auth_header: dict) -> None:
    """Email list supports search via q param."""
    app_resp = await client.post(
        "/api/v1/apps",
        json={"name": "Search Test"},
        headers=admin_auth_header,
    )
    app_data = app_resp.json()
    await client.post(
        "/api/v1/log",
        json={
            "to": ["user@example.com"],
            "from": "sender@example.com",
            "subject": "Unique Searchable Subject",
        },
        headers={"Authorization": f"Bearer {app_data['api_key']}"},
    )

    token = _get_session_cookie()
    # Search should find it
    resp = await client.get("/emails?q=Searchable", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "Unique Searchable Subject" in resp.text


async def test_emails_page_no_results_filter(client: AsyncClient) -> None:
    """Email list shows 'no match' state when filters produce no results."""
    token = _get_session_cookie()
    resp = await client.get("/emails?status=nonexistent", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "No emails match" in resp.text


# ---------------------------------------------------------------------------
# Email detail
# ---------------------------------------------------------------------------


async def test_email_detail_renders(client: AsyncClient, admin_auth_header: dict) -> None:
    """Email detail page shows the email data."""
    app_resp = await client.post(
        "/api/v1/apps",
        json={"name": "Detail Test"},
        headers=admin_auth_header,
    )
    app_data = app_resp.json()
    log_resp = await client.post(
        "/api/v1/log",
        json={
            "to": ["to@example.com"],
            "from": "from@example.com",
            "subject": "Detail Page Subject",
            "body_html": "<p>Hello</p>",
            "body_text": "Hello",
            "provider": "resend",
        },
        headers={"Authorization": f"Bearer {app_data['api_key']}"},
    )
    email_id = log_resp.json()["id"]

    token = _get_session_cookie()
    resp = await client.get(f"/emails/{email_id}", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "Detail Page Subject" in resp.text
    assert "from@example.com" in resp.text
    assert "to@example.com" in resp.text
    assert "Preview" in resp.text
    assert "HTML Source" in resp.text
    assert "Metadata" in resp.text
    assert "resend" in resp.text


async def test_email_detail_not_found(client: AsyncClient) -> None:
    """Email detail returns 404 for non-existent ID."""
    token = _get_session_cookie()
    resp = await client.get("/emails/nonexistent-id", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 404
    assert "Email not found" in resp.text


# ---------------------------------------------------------------------------
# Apps page
# ---------------------------------------------------------------------------


async def test_apps_page_empty(client: AsyncClient) -> None:
    """Apps page shows empty state when no apps exist."""
    token = _get_session_cookie()
    resp = await client.get("/apps", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "Apps" in resp.text
    assert "No apps yet" in resp.text


async def test_apps_page_with_data(client: AsyncClient, admin_auth_header: dict) -> None:
    """Apps page lists registered apps."""
    await client.post(
        "/api/v1/apps",
        json={"name": "Listed App"},
        headers=admin_auth_header,
    )

    token = _get_session_cookie()
    resp = await client.get("/apps", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "Listed App" in resp.text


def _read_flash(resp) -> dict | None:
    """Decode the flash cookie from a response."""
    cookie = resp.cookies.get(FLASH_COOKIE_NAME)
    if not cookie:
        return None
    secret_key = settings.secret_key or settings.admin_password
    serializer = URLSafeTimedSerializer(secret_key, salt="seesee-flash")
    return serializer.loads(cookie, max_age=60)


async def test_apps_create_via_form(client: AsyncClient) -> None:
    """POST /apps creates an app and redirects with credentials in flash cookie."""
    token = _get_session_cookie()
    resp = await client.post(
        "/apps",
        data=csrf_form({"name": "Form Created App", "body_storage_mode": "full"}),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/apps"
    # Credentials must be in the flash cookie, not the URL
    flash = _read_flash(resp)
    assert flash is not None
    creds = flash["created_credentials"]
    assert creds["api_key"].startswith("ss_")
    assert creds["smtp_username"]


async def test_apps_rotate_key(client: AsyncClient, admin_auth_header: dict) -> None:
    """POST /apps/{id}/rotate-key rotates key and redirects with key in flash cookie."""
    app_resp = await client.post(
        "/api/v1/apps",
        json={"name": "Rotate Test"},
        headers=admin_auth_header,
    )
    app_id = app_resp.json()["id"]

    token = _get_session_cookie()
    resp = await client.post(
        f"/apps/{app_id}/rotate-key",
        data=csrf_form(),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/apps"
    # Key must be in the flash cookie, not the URL
    flash = _read_flash(resp)
    assert flash is not None
    assert flash["rotated_key"].startswith("ss_")


async def test_apps_update_settings(client: AsyncClient, admin_auth_header: dict) -> None:
    """POST /apps/{id}/settings updates storage mode and retention values."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Settings App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]
    token = _get_session_cookie()

    resp = await client.post(
        f"/apps/{app_id}/settings",
        data=csrf_form(
            {
                "body_storage_mode": "preview",
                "retention_max_count": "250",
                "retention_max_age_days": "30",
                "retention_degrade_to_text_days": "",
                "retention_degrade_to_preview_days": "",
            }
        ),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/apps/{app_id}"

    listed = await client.get("/api/v1/apps", headers=admin_auth_header)
    updated = next(a for a in listed.json() if a["id"] == app_id)
    assert updated["body_storage_mode"] == "preview"
    assert updated["retention_max_count"] == 250
    assert updated["retention_max_age_days"] == 30


async def test_apps_update_settings_clears_retention(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """Submitting empty retention fields clears the overrides to null."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Clear App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]
    token = _get_session_cookie()

    # First set overrides
    await client.post(
        f"/apps/{app_id}/settings",
        data=csrf_form(
            {
                "body_storage_mode": "full",
                "retention_max_count": "500",
                "retention_max_age_days": "45",
                "retention_degrade_to_text_days": "",
                "retention_degrade_to_preview_days": "",
            }
        ),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    # Then clear them
    resp = await client.post(
        f"/apps/{app_id}/settings",
        data=csrf_form(
            {
                "body_storage_mode": "full",
                "retention_max_count": "",
                "retention_max_age_days": "",
                "retention_degrade_to_text_days": "",
                "retention_degrade_to_preview_days": "",
            }
        ),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    listed = await client.get("/api/v1/apps", headers=admin_auth_header)
    updated = next(a for a in listed.json() if a["id"] == app_id)
    assert updated["retention_max_count"] is None
    assert updated["retention_max_age_days"] is None


async def test_apps_update_settings_rejects_invalid_mode(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """An invalid body_storage_mode is rejected — no DB change."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Bad Mode App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]
    token = _get_session_cookie()

    resp = await client.post(
        f"/apps/{app_id}/settings",
        data=csrf_form(
            {
                "body_storage_mode": "bogus",
                "retention_max_count": "",
                "retention_max_age_days": "",
                "retention_degrade_to_text_days": "",
                "retention_degrade_to_preview_days": "",
            }
        ),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    listed = await client.get("/api/v1/apps", headers=admin_auth_header)
    updated = next(a for a in listed.json() if a["id"] == app_id)
    assert updated["body_storage_mode"] == "full"  # unchanged from creation default


async def test_apps_update_settings_rejects_negative_retention(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """A negative retention value is rejected — prior value is left intact."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Neg App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]
    token = _get_session_cookie()

    # Set a known value first
    await client.post(
        f"/apps/{app_id}/settings",
        data=csrf_form(
            {
                "body_storage_mode": "full",
                "retention_max_count": "100",
                "retention_max_age_days": "",
                "retention_degrade_to_text_days": "",
                "retention_degrade_to_preview_days": "",
            }
        ),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    # Negative value must be rejected
    resp = await client.post(
        f"/apps/{app_id}/settings",
        data=csrf_form(
            {
                "body_storage_mode": "full",
                "retention_max_count": "-5",
                "retention_max_age_days": "",
                "retention_degrade_to_text_days": "",
                "retention_degrade_to_preview_days": "",
            }
        ),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    listed = await client.get("/api/v1/apps", headers=admin_auth_header)
    updated = next(a for a in listed.json() if a["id"] == app_id)
    assert updated["retention_max_count"] == 100  # unchanged


async def test_apps_update_settings_zero_means_system_default(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """A retention value of 0 is stored as NULL — the engine treats them identically."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Zero App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]
    token = _get_session_cookie()

    # Set real overrides first so the coercion has something to clear
    await client.post(
        f"/apps/{app_id}/settings",
        data=csrf_form(
            {
                "body_storage_mode": "full",
                "retention_max_count": "100",
                "retention_max_age_days": "30",
                "retention_degrade_to_text_days": "7",
                "retention_degrade_to_preview_days": "14",
            }
        ),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    resp = await client.post(
        f"/apps/{app_id}/settings",
        data=csrf_form(
            {
                "body_storage_mode": "full",
                "retention_max_count": "0",
                "retention_max_age_days": "0",
                "retention_degrade_to_text_days": "0",
                "retention_degrade_to_preview_days": "0",
            }
        ),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    listed = await client.get("/api/v1/apps", headers=admin_auth_header)
    updated = next(a for a in listed.json() if a["id"] == app_id)
    assert updated["retention_max_count"] is None
    assert updated["retention_max_age_days"] is None
    assert updated["retention_degrade_to_text_days"] is None
    assert updated["retention_degrade_to_preview_days"] is None

    # Read view shows "System default", not a literal 0
    detail = await client.get(f"/apps/{app_id}", cookies={SESSION_COOKIE_NAME: token})
    assert "System default" in detail.text


async def test_app_detail_settings_card(client: AsyncClient, admin_auth_header: dict) -> None:
    """Detail page renders the Settings card; set retention values round-trip."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Card App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]
    token = _get_session_cookie()

    await client.post(
        f"/apps/{app_id}/settings",
        data=csrf_form(
            {
                "body_storage_mode": "preview",
                "retention_max_count": "111",
                "retention_max_age_days": "22",
                "retention_degrade_to_text_days": "7",
                "retention_degrade_to_preview_days": "14",
            }
        ),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )

    resp = await client.get(f"/apps/{app_id}", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert f'action="/apps/{app_id}/settings"' in resp.text
    assert 'name="body_storage_mode"' in resp.text
    assert 'name="retention_max_count"' in resp.text
    assert 'name="retention_degrade_to_preview_days"' in resp.text
    # The degrade-field values prove the detail SELECT fetches all four columns.
    assert 'value="7"' in resp.text
    assert 'value="14"' in resp.text


# ---------------------------------------------------------------------------
# Integration ENV vars
# ---------------------------------------------------------------------------


def test_build_env_vars_includes_all_sections() -> None:
    """_build_env_vars produces the full var block with section comments."""
    env = _build_env_vars(
        app_id="abc-123",
        slug="my-app",
        api_key="ss_realkey",
        base_url="https://seesee.example.com",
        smtp_port=2525,
    )
    assert "# SeeSee API" in env
    assert "# SMTP connection" in env
    assert "# App identity" in env
    assert "MAIL_SEESEE_API_KEY=ss_realkey" in env
    assert "MAIL_SEESEE_SMTP_HOST=seesee.example.com" in env
    assert "MAIL_SEESEE_SMTP_PORT=2525" in env
    assert "MAIL_SEESEE_SMTP_USERNAME=my-app" in env
    assert "MAIL_SEESEE_SMTP_PASSWORD=ss_realkey" in env
    assert "MAIL_SEESEE_SMTP_ENCRYPTION=null" in env
    assert "MAIL_SEESEE_URL=https://seesee.example.com" in env
    assert "MAIL_SEESEE_APP_ID=abc-123" in env
    assert "MAIL_SEESEE_APP_URL=https://seesee.example.com/apps/abc-123" in env
    assert "MAIL_SEESEE_LOG_URL=https://seesee.example.com/emails?app_id=abc-123" in env


async def test_apps_create_flash_includes_env_vars(client: AsyncClient) -> None:
    """The post-creation flash carries a complete ENV block with the real key."""
    token = _get_session_cookie()
    resp = await client.post(
        "/apps",
        data=csrf_form({"name": "Env Block App", "body_storage_mode": "full"}),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    flash = _read_flash(resp)
    assert flash is not None
    creds = flash["created_credentials"]
    env = creds["env_vars"]
    # Location 1 uses the real key for both API key and SMTP password
    assert f"MAIL_SEESEE_API_KEY={creds['api_key']}" in env
    assert f"MAIL_SEESEE_SMTP_PASSWORD={creds['api_key']}" in env
    assert "MAIL_SEESEE_APP_ID=" in env
    assert "MAIL_SEESEE_APP_URL=" in env
    assert "MAIL_SEESEE_LOG_URL=" in env
    assert "MAIL_SEESEE_SMTP_ENCRYPTION=null" in env


async def test_app_detail_smtp_tab_env_vars(client: AsyncClient, admin_auth_header: dict) -> None:
    """App detail SMTP tab offers the full ENV block with the API key placeholder."""
    app_resp = await client.post(
        "/api/v1/apps",
        json={"name": "Detail Env App"},
        headers=admin_auth_header,
    )
    app_id = app_resp.json()["id"]

    token = _get_session_cookie()
    resp = await client.get(f"/apps/{app_id}", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    # env_vars is rendered via the |tojson filter — credentials not re-shown,
    # so both key and password use the placeholder.
    assert "MAIL_SEESEE_API_KEY=ss_YOUR_API_KEY" in resp.text
    assert "MAIL_SEESEE_SMTP_PASSWORD=ss_YOUR_API_KEY" in resp.text
    assert f"MAIL_SEESEE_APP_ID={app_id}" in resp.text
    assert "MAIL_SEESEE_APP_URL=" in resp.text
    assert "MAIL_SEESEE_LOG_URL=" in resp.text
    assert "MAIL_SEESEE_SMTP_ENCRYPTION=null" in resp.text


# ---------------------------------------------------------------------------
# Settings — management keys
# ---------------------------------------------------------------------------


async def test_settings_shows_keys_section(client: AsyncClient) -> None:
    """Settings page renders the API Keys card."""
    token = _get_session_cookie()
    resp = await client.get("/settings", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert "API Keys" in resp.text


async def test_create_mgmt_key_ui_flow(client: AsyncClient) -> None:
    """POST /settings/keys mints a management key; the plaintext is flashed once."""
    token = _get_session_cookie()
    resp = await client.post(
        "/settings/keys",
        data=csrf_form({"label": "agent", "scopes": ["emails:read", "apps:read"], "expires": "90"}),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings"

    resp2 = await client.get(
        "/settings",
        cookies={SESSION_COOKIE_NAME: token, FLASH_COOKIE_NAME: resp.cookies[FLASH_COOKIE_NAME]},
    )
    assert resp2.status_code == 200
    assert "ss_mgmt_" in resp2.text
    assert "agent" in resp2.text


async def test_create_mgmt_key_invalid_scope_shows_error(client: AsyncClient) -> None:
    """An invalid scope for a management key flashes an error and creates nothing."""
    token = _get_session_cookie()
    resp = await client.post(
        "/settings/keys",
        data=csrf_form({"label": "bad-agent", "scopes": ["emails:write"], "expires": "90"}),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    resp2 = await client.get(
        "/settings",
        cookies={SESSION_COOKIE_NAME: token, FLASH_COOKIE_NAME: resp.cookies[FLASH_COOKIE_NAME]},
    )
    assert resp2.status_code == 200
    assert "Invalid scope" in resp2.text
    assert "bad-agent" not in resp2.text


async def test_revoke_mgmt_key_ui(client: AsyncClient) -> None:
    """Revoking a management key via Settings marks it revoked in the table."""
    token = _get_session_cookie()
    await client.post(
        "/settings/keys",
        data=csrf_form({"label": "revoke-me", "scopes": ["emails:read"], "expires": "90"}),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    key_id = [k["id"] for k in await keys.list_keys(None) if k["label"] == "revoke-me"][0]

    resp = await client.post(
        f"/settings/keys/{key_id}/revoke",
        data=csrf_form(),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/settings"

    resp2 = await client.get("/settings", cookies={SESSION_COOKIE_NAME: token})
    assert resp2.status_code == 200
    assert "revoked" in resp2.text


async def test_revoke_app_key_via_settings_404(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """An app key's id cannot be revoked via the management-keys settings route."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Settings Revoke App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]
    app_key_id = (await keys.list_keys(app_id))[0]["id"]

    token = _get_session_cookie()
    resp = await client.post(
        f"/settings/keys/{app_key_id}/revoke",
        data=csrf_form(),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# App detail — per-app keys
# ---------------------------------------------------------------------------


async def test_app_detail_shows_keys_table(client: AsyncClient, admin_auth_header: dict) -> None:
    """App detail page lists the app's default key by prefix."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Keys Table App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]
    key_prefix = (await keys.list_keys(app_id))[0]["key_prefix"]

    token = _get_session_cookie()
    resp = await client.get(f"/apps/{app_id}", cookies={SESSION_COOKIE_NAME: token})
    assert resp.status_code == 200
    assert key_prefix in resp.text


async def test_mint_app_key_ui_flow(client: AsyncClient, admin_auth_header: dict) -> None:
    """POST /apps/{id}/keys mints an app key; the plaintext is flashed once."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Mint Key App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]

    token = _get_session_cookie()
    resp = await client.post(
        f"/apps/{app_id}/keys",
        data=csrf_form({"label": "second-key", "scopes": ["emails:read", "emails:write"]}),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/apps/{app_id}"

    resp2 = await client.get(
        f"/apps/{app_id}",
        cookies={SESSION_COOKIE_NAME: token, FLASH_COOKIE_NAME: resp.cookies[FLASH_COOKIE_NAME]},
    )
    assert resp2.status_code == 200
    assert "ss_" in resp2.text
    assert "second-key" in resp2.text

    app_keys = await keys.list_keys(app_id)
    assert len(app_keys) == 2


async def test_revoke_app_key_ui(client: AsyncClient, admin_auth_header: dict) -> None:
    """Revoking a minted app key via the app detail page marks it revoked."""
    app_resp = await client.post(
        "/api/v1/apps", json={"name": "Revoke Key App"}, headers=admin_auth_header
    )
    app_id = app_resp.json()["id"]

    token = _get_session_cookie()
    await client.post(
        f"/apps/{app_id}/keys",
        data=csrf_form({"label": "revoke-me", "scopes": ["emails:read"]}),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    key_id = [k["id"] for k in await keys.list_keys(app_id) if k["label"] == "revoke-me"][0]

    resp = await client.post(
        f"/apps/{app_id}/keys/{key_id}/revoke",
        data=csrf_form(),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/apps/{app_id}"

    resp2 = await client.get(f"/apps/{app_id}", cookies={SESSION_COOKIE_NAME: token})
    assert resp2.status_code == 200
    assert "revoked" in resp2.text


async def test_cross_app_revoke_ui_404(client: AsyncClient, admin_auth_header: dict) -> None:
    """A key id from another app cannot be revoked via this app's route."""
    app_a_resp = await client.post(
        "/api/v1/apps", json={"name": "Cross Revoke App A"}, headers=admin_auth_header
    )
    app_a_id = app_a_resp.json()["id"]
    app_b_resp = await client.post(
        "/api/v1/apps", json={"name": "Cross Revoke App B"}, headers=admin_auth_header
    )
    app_b_id = app_b_resp.json()["id"]
    app_a_key_id = (await keys.list_keys(app_a_id))[0]["id"]

    token = _get_session_cookie()
    resp = await client.post(
        f"/apps/{app_b_id}/keys/{app_a_key_id}/revoke",
        data=csrf_form(),
        cookies={SESSION_COOKIE_NAME: token},
        follow_redirects=False,
    )
    assert resp.status_code == 404


async def test_ui_create_app_key_unknown_app_404(client):
    """Minting against a nonexistent app hit the FK constraint and 500'd."""
    await client.post("/login", data={"username": "admin", "password": "testpassword"})
    page = await client.get("/settings")
    import re

    token = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
    response = await client.post(
        "/apps/does-not-exist/keys",
        data={"label": "x", "scopes": ["emails:read"], "csrf_token": token},
    )
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# Cookie Secure flag — base_url OR the live request scheme
# (code review 2026-07-27; request-scheme fallback added 2026-07-27)
# ---------------------------------------------------------------------------


def _session_cookie(response):
    """The Set-Cookie header for the session cookie.

    Indexing `headers["set-cookie"]` returns only the first of several, so
    select by name rather than trusting the ordering.
    """
    matches = [c for c in response.headers.get_list("set-cookie") if SESSION_COOKIE_NAME in c]
    assert matches, "expected a session cookie to be set"
    return matches[0]


async def https_client_for(app):
    """An AsyncClient whose requests arrive with scheme == "https"."""
    from httpx import ASGITransport
    from httpx import AsyncClient as _AsyncClient

    return _AsyncClient(transport=ASGITransport(app=app), base_url="https://seesee.example.com")


async def test_cookies_not_secure_over_plain_http(client, monkeypatch):
    """A Secure cookie on an http:// deployment is dropped by the browser and
    would lock the admin out of the UI entirely."""
    monkeypatch.setattr(settings, "base_url", "http://localhost:8080")
    response = await client.post("/login", data={"username": "admin", "password": "testpassword"})
    assert response.status_code == 303
    assert "secure" not in _session_cookie(response).lower()


async def test_cookies_secure_from_request_scheme_when_base_url_unset(monkeypatch):
    """The gap this closes: base_url left at its `http://localhost:8080`
    default on an HTTPS deployment.

    Config alone produced insecure cookies here, with no error and no visible
    symptom — the operator had no way to notice. The live request scheme now
    decides it instead. Behind a reverse proxy this is X-Forwarded-Proto, which
    uvicorn translates into the ASGI scheme (see SEESEE_FORWARDED_ALLOW_IPS).
    """
    from seesee.main import app

    monkeypatch.setattr(settings, "base_url", "http://localhost:8080")
    async with await https_client_for(app) as https_client:
        response = await https_client.post(
            "/login", data={"username": "admin", "password": "testpassword"}
        )
    assert response.status_code == 303
    assert "secure" in _session_cookie(response).lower()


async def test_logout_clears_cookie_with_matching_secure_flag(monkeypatch):
    """`logout` is the one handler that had no `request` to consult. If its
    delete_cookie flags stop matching the ones used to set it, the browser can
    refuse the deletion and leave the session cookie in place.
    """
    from seesee.main import app

    monkeypatch.setattr(settings, "base_url", "http://localhost:8080")
    async with await https_client_for(app) as https_client:
        await https_client.post("/login", data={"username": "admin", "password": "testpassword"})
        page = await https_client.get("/")
        token = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
        response = await https_client.post("/logout", data={"csrf_token": token})
    assert response.status_code == 303
    assert "secure" in _session_cookie(response).lower()


async def test_cookies_secure_over_https(client, monkeypatch):
    from seesee.config import settings

    monkeypatch.setattr(settings, "base_url", "https://seesee.example.com")
    response = await client.post("/login", data={"username": "admin", "password": "testpassword"})
    assert response.status_code == 303
    assert "secure" in response.headers["set-cookie"].lower()


async def test_forwarded_proto_is_trusted_from_a_containerized_proxy(monkeypatch):
    """The half of the fix that lives outside this module.

    `request.url.scheme` only reports "https" behind a TLS-terminating proxy if
    the server trusts that proxy to set X-Forwarded-Proto. uvicorn's default
    `forwarded_allow_ips="127.0.0.1"` never matches a proxy running in its own
    container — Coolify, Compose, and Kubernetes all connect from a private
    network address — so the header was dropped and the request-scheme check
    would have been a no-op in exactly the deployment it was written for.

    Drives uvicorn's own ProxyHeadersMiddleware from a non-loopback client
    address to prove all three directions, since `uvicorn.run()` kwargs are not
    otherwise exercised by any test.
    """
    from httpx import ASGITransport
    from httpx import AsyncClient as _AsyncClient
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from seesee.main import app

    monkeypatch.setattr(settings, "base_url", "http://localhost:8080")

    async def login_over_forwarded_https(trusted_hosts: str, client_addr: tuple) -> str:
        transport = ASGITransport(
            app=ProxyHeadersMiddleware(app, trusted_hosts=trusted_hosts),
            client=client_addr,
        )
        async with _AsyncClient(transport=transport, base_url="http://test") as c:
            response = await c.post(
                "/login",
                data={"username": "admin", "password": "testpassword"},
                headers={"X-Forwarded-Proto": "https"},
            )
        return _session_cookie(response).lower()

    proxy_addr = ("10.0.1.5", 54321)  # a proxy container, not loopback
    default = settings.forwarded_allow_ips

    # uvicorn's default: proxy is not trusted, header ignored, cookie in the clear
    assert "secure" not in await login_over_forwarded_https("127.0.0.1", proxy_addr)
    # SeeSee's default does trust a proxy on a private network — the whole point
    assert "secure" in await login_over_forwarded_https(default, proxy_addr)
    # ...but not an arbitrary public client, which is why the default is not "*".
    # A directly-exposed instance would otherwise let anyone forge X-Forwarded-For
    # and choose what the access log records as the source of their requests.
    assert "secure" not in await login_over_forwarded_https(default, ("203.0.113.7", 41234))


def test_forwarded_allow_ips_default_covers_container_networks():
    """Each entry has to parse as an IP or CIDR under uvicorn's `_TrustedHosts`.

    A malformed entry is not an error there — it falls through to a literal
    string match that can never match a real client address, so the trust would
    silently narrow to nothing and un-Secure cookies with no symptom. Needs
    uvicorn >= 0.31; on 0.30.x every one of these is treated as a literal.
    """
    from uvicorn.middleware.proxy_headers import _TrustedHosts

    trusted = _TrustedHosts(settings.forwarded_allow_ips)
    assert not trusted.always_trust
    assert not trusted.trusted_literals, "an entry failed to parse as an IP/CIDR"

    # the addresses real container runtimes put a reverse proxy on
    for private in ("127.0.0.1", "::1", "10.0.1.5", "172.17.0.3", "192.168.1.2", "100.64.0.9"):
        assert private in trusted, private
    # ...and not the public internet
    for public in ("203.0.113.7", "8.8.8.8", "2001:db8::1"):
        assert public not in trusted, public


def test_startup_warns_when_base_url_is_http_on_a_real_host(monkeypatch, caplog):
    """The diagnostic half: if the proxy's forwarded headers are ever
    distrusted, an http:// base_url silently decides the cookie flag."""
    import logging

    from seesee.main import _warn_if_base_url_looks_wrong

    monkeypatch.setattr(settings, "base_url", "http://seesee.example.com")
    with caplog.at_level(logging.WARNING, logger="seesee"):
        _warn_if_base_url_looks_wrong()
    assert "SEESEE_BASE_URL" in caplog.text


def test_startup_does_not_warn_for_local_or_https_base_urls(monkeypatch, caplog):
    """No crying wolf: a localhost dev box and a correct https:// deployment
    are both fine, and a warning on every boot would train the operator to
    ignore the one that matters."""
    import logging

    from seesee.main import _warn_if_base_url_looks_wrong

    for url in (
        "http://localhost:8080",
        "http://127.0.0.1:8080",
        "http://seesee.local",
        "https://seesee.example.com",
    ):
        caplog.clear()
        monkeypatch.setattr(settings, "base_url", url)
        with caplog.at_level(logging.WARNING, logger="seesee"):
            _warn_if_base_url_looks_wrong()
        assert caplog.text == "", f"unexpected warning for {url}"


async def test_flash_cookie_carrying_a_plaintext_key_is_secure_over_https(monkeypatch):
    """The flash cookie briefly holds a plaintext API key — it must not travel
    in the clear on an HTTPS deployment.

    Uses its own https:// client: a Secure cookie is not stored by a client on
    a plain-http origin, so the shared fixture could never stay logged in here.
    """
    import re

    from httpx import ASGITransport, AsyncClient

    from seesee.config import settings
    from seesee.main import app

    monkeypatch.setattr(settings, "base_url", "https://seesee.example.com")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://seesee.example.com"
    ) as https_client:
        await https_client.post("/login", data={"username": "admin", "password": "testpassword"})
        page = await https_client.get("/settings")
        token = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
        response = await https_client.post(
            "/settings/keys",
            data={
                "label": "agent",
                "scopes": ["apps:read"],
                "expires": "90",
                "csrf_token": token,
            },
        )
        assert response.status_code == 303
        flash = [c for c in response.headers.get_list("set-cookie") if "seesee_flash" in c]
        assert flash, "minting a key should set the flash cookie"
        assert "secure" in flash[0].lower()


# ---------------------------------------------------------------------------
# December 2026 UX batch
# ---------------------------------------------------------------------------


async def test_tailwind_loads_before_its_config(client: AsyncClient) -> None:
    """The config assignment throws, and every accent class vanishes, if it runs first."""
    html = (await client.get("/login")).text
    assert html.index("https://cdn.tailwindcss.com") < html.index("tailwind.config =")


async def test_dashboard_links_apps_to_emails_and_fills_quiet_days(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """App rows open that app's emails, and the chart covers all 30 days."""
    app = await create_test_app(client, admin_auth_header)
    await client.post(
        "/api/v1/log",
        json={"to": ["a@example.com"], "from": "b@example.com", "subject": "Hi"},
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    html = (await client.get("/", cookies={SESSION_COOKIE_NAME: _get_session_cookie()})).text
    assert f'href="/emails?app_id={app["id"]}"' in html
    assert f'href="/apps/{app["id"]}"' in html
    days = re.findall(r'title="\d{4}-\d\d-\d\d: (\d+) emails?"', html)
    assert len(days) == 30
    assert days[-1] == "1"
    assert sum(map(int, days)) == 1


async def test_app_page_snippets_use_the_real_ingest_endpoint(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """The curl snippet's path and payload are accepted by the API as written."""
    app = await create_test_app(client, admin_auth_header)
    resp = await client.get(
        f"/apps/{app['id']}", cookies={SESSION_COOKIE_NAME: _get_session_cookie()}
    )
    match = re.search(r"curl -X POST \S*?(/api/\S+) .*?-d '(\{.*?\})'", resp.text, re.S)
    assert match
    logged = await client.post(
        match[1],
        json=json.loads(match[2]),
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    assert logged.status_code == 201


async def test_email_preview_links_can_open_new_tabs(
    client: AsyncClient, admin_auth_header: dict
) -> None:
    """The preview targets new tabs and the sandbox allows them, still without scripts."""
    app = await create_test_app(client, admin_auth_header)
    logged = await client.post(
        "/api/v1/log",
        json={
            "to": ["a@example.com"],
            "from": "b@example.com",
            "subject": "Hi",
            "body_html": '<a href="https://example.com">x</a>',
        },
        headers={"Authorization": f"Bearer {app['api_key']}"},
    )
    email_id = logged.json()["id"]
    cookies = {SESSION_COOKIE_NAME: _get_session_cookie()}
    page = (await client.get(f"/emails/{email_id}", cookies=cookies)).text
    assert 'sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox"' in page
    preview = await client.get(f"/api/v1/emails/{email_id}/preview", cookies=cookies)
    assert '<base target="_blank">' in preview.text
    csp = preview.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "sandbox allow-same-origin" in csp
    assert "allow-scripts" not in csp + page
