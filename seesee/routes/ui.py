"""Web UI routes — server-rendered HTML pages via Jinja2."""

import contextlib
import json
import math
import secrets
from datetime import timedelta
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from starlette.responses import Response

from seesee import dns_check, insights, keys, tracking, users
from seesee.app_service import APP_COLUMNS, create_app_record, delete_app_record, rotate_primary_key
from seesee.auth import (
    SESSION_COOKIE_NAME,
    create_session_token,
)
from seesee.config import settings
from seesee.csrf import require_csrf, require_csrf_if_session
from seesee.database import get_db
from seesee.dependencies import require_editor, require_session
from seesee.filters import EmailFilters, build_where
from seesee.helpers import VALID_BODY_STORAGE_MODES
from seesee.redaction import parse_kinds
from seesee.retention import DEGRADE_NEVER, run_cleanup
from seesee.routes.export import stream_search_export
from seesee.timezone import (
    display_day_start_utc,
    display_now,
    format_for_display,
    get_display_tz,
    iso_in_days,
    utc_cutoff_iso,
)

router = APIRouter(tags=["ui"])

FLASH_COOKIE_NAME = "seesee_flash"
_FLASH_MAX_AGE = 60  # seconds — only needs to survive one redirect

_templates: Jinja2Templates | None = None


def _get_templates() -> Jinja2Templates:
    """Get templates instance, importing from main to avoid circular imports."""
    global _templates
    if _templates is None:
        from seesee.main import templates

        _templates = templates
    return _templates


# ---------------------------------------------------------------------------
# Integration ENV vars
# ---------------------------------------------------------------------------


def _smtp_encryption() -> str:
    """The encryption setting a mail client needs: "tls" means STARTTLS, "null" none."""
    return "tls" if settings.smtp_tls_cert else "null"


API_KEY_PLACEHOLDER = "ss_YOUR_API_KEY"


def _smtp_host(base_url: str, smtp_port: int) -> str:
    """Derive the SMTP hostname from base_url, stripping the scheme and SMTP port."""
    host = base_url.replace("http://", "").replace("https://", "")
    return host.replace(f":{smtp_port}", "")


def _build_env_vars(app_id: str, slug: str, api_key: str, base_url: str, smtp_port: int) -> str:
    """Build the full .env block for integrating an app with SeeSee.

    api_key is the real key right after creation, or API_KEY_PLACEHOLDER once the
    credential is no longer shown. Easier for a developer to delete unused lines
    than to hunt down values that were never copied.
    """
    return "\n".join(
        [
            "# SeeSee API",
            f"MAIL_SEESEE_API_KEY={api_key}",
            "",
            "# SMTP connection",
            f"MAIL_SEESEE_SMTP_HOST={_smtp_host(base_url, smtp_port)}",
            f"MAIL_SEESEE_SMTP_PORT={smtp_port}",
            f"MAIL_SEESEE_SMTP_USERNAME={slug}",
            f"MAIL_SEESEE_SMTP_PASSWORD={api_key}",
            f"MAIL_SEESEE_SMTP_ENCRYPTION={_smtp_encryption()}",
            "",
            "# Base URL",
            f"MAIL_SEESEE_URL={base_url}",
            "",
            "# App identity (for linking into external dashboards / building log URLs)",
            f"MAIL_SEESEE_APP_ID={app_id}",
            f"MAIL_SEESEE_APP_URL={base_url}/apps/{app_id}",
            f"MAIL_SEESEE_LOG_URL={base_url}/emails?app_id={app_id}",
        ]
    )


def _get_secret_key() -> str:
    """Get the secret key, falling back to admin_password if not configured."""
    return settings.secret_key or settings.admin_password


def cookies_are_secure(request: Request) -> bool:
    """Whether to mark cookies `Secure` (HTTPS-only).

    True if EITHER the configured base_url is https, OR this particular request
    arrived over https. The second half is what makes the flag reliable: it is
    derived from how the client is actually talking to us, so an operator who
    never sets SEESEE_BASE_URL still gets secure cookies on an HTTPS
    deployment. Config alone was not enough — base_url defaults to
    `http://localhost:8080`, and leaving it at the default produced insecure
    cookies with no error and no visible symptom.

    Behind a TLS-terminating reverse proxy, `request.url.scheme` reflects
    X-Forwarded-Proto only because the server trusts the proxy to set it; see
    `forwarded_allow_ips` in seesee/config.py. base_url is kept as the first
    check so the flag is still correct if that trust is ever narrowed.

    Not hard-coded to True because a Secure cookie on an http:// origin is
    silently dropped by the browser, which would lock the admin out of an
    HTTP-only install (localhost, a LAN box) with no way to tell why. This
    matters most for the flash cookie, which briefly carries a PLAINTEXT API
    key on the redirect after minting one.
    """
    if settings.base_url.lower().startswith("https://"):
        return True
    return request.url.scheme == "https"


def _set_session(
    request: Request, response: Response, username: str, member: dict | None = None
) -> None:
    """Sign the browser in as the owner, or as an added user."""
    response.set_cookie(
        SESSION_COOKIE_NAME,
        create_session_token(username, _get_secret_key(), member),
        max_age=settings.session_max_age_days * 86400,
        httponly=True,
        samesite="lax",
        secure=cookies_are_secure(request),
    )


def _set_flash(request: Request, response: Response, data: dict) -> None:
    """Store flash data in a signed, short-lived cookie."""
    serializer = URLSafeTimedSerializer(_get_secret_key(), salt="seesee-flash")
    response.set_cookie(
        FLASH_COOKIE_NAME,
        serializer.dumps(data),
        max_age=_FLASH_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=cookies_are_secure(request),
    )


def _pop_flash(request: Request) -> dict | None:
    """Read and return flash data from the cookie, or None."""
    cookie = request.cookies.get(FLASH_COOKIE_NAME)
    if not cookie:
        return None
    serializer = URLSafeTimedSerializer(_get_secret_key(), salt="seesee-flash")
    with contextlib.suppress(BadSignature, SignatureExpired):
        return serializer.loads(cookie, max_age=_FLASH_MAX_AGE)
    return None


# ---------------------------------------------------------------------------
# Auth routes (no session required)
# ---------------------------------------------------------------------------


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, error: str | None = None) -> HTMLResponse:
    """Render the login page."""
    tmpl = _get_templates()
    return tmpl.TemplateResponse(request, "login.html", {"error": error})


@router.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
) -> RedirectResponse:
    """Validate credentials and set session cookie."""
    secret_key = _get_secret_key()
    if not secret_key or not settings.admin_password:
        tmpl = _get_templates()
        return tmpl.TemplateResponse(
            request,
            "login.html",
            {"error": "Admin password not configured"},
            status_code=403,
        )

    username_ok = secrets.compare_digest(
        username.lower().encode("utf-8"),
        settings.admin_username.lower().encode("utf-8"),
    )
    password_ok = secrets.compare_digest(
        password.encode("utf-8"),
        settings.admin_password.encode("utf-8"),
    )

    member = None
    if not (username_ok and password_ok) and not username_ok:
        member = await users.authenticate(username, password)

    if not (username_ok and password_ok) and member is None:
        tmpl = _get_templates()
        return tmpl.TemplateResponse(
            request,
            "login.html",
            {"error": "Invalid username or password", "username": username},
            status_code=401,
        )

    response = RedirectResponse(url="/", status_code=303)
    _set_session(request, response, member["username"] if member else username, member)
    return response


@router.post("/logout")
async def logout(
    request: Request, _csrf: None = Depends(require_csrf_if_session)
) -> RedirectResponse:
    """Clear session cookie and redirect to login."""
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(
        SESSION_COOKIE_NAME, httponly=True, samesite="lax", secure=cookies_are_secure(request)
    )
    return response


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, user: str = Depends(require_session)) -> HTMLResponse:
    """Dashboard page with email stats."""
    db = await get_db()
    tmpl = _get_templates()

    # Total emails
    cursor = await db.execute("SELECT COUNT(*) as cnt FROM emails")
    total_emails = (await cursor.fetchone())["cnt"]

    # Time-window counts (use Python-computed UTC cutoffs for format consistency)
    cutoff_1d = utc_cutoff_iso(1)
    cutoff_7d = utc_cutoff_iso(7)
    cutoff_30d = utc_cutoff_iso(30)

    cursor = await db.execute(
        "SELECT COUNT(*) as cnt FROM emails WHERE logged_at >= ?", (cutoff_1d,)
    )
    emails_24h = (await cursor.fetchone())["cnt"]

    cursor = await db.execute(
        "SELECT COUNT(*) as cnt FROM emails WHERE logged_at >= ?", (cutoff_7d,)
    )
    emails_7d = (await cursor.fetchone())["cnt"]

    cursor = await db.execute(
        "SELECT COUNT(*) as cnt FROM emails WHERE logged_at >= ?", (cutoff_30d,)
    )
    emails_30d = (await cursor.fetchone())["cnt"]

    # Total apps
    cursor = await db.execute("SELECT COUNT(*) as cnt FROM apps")
    total_apps = (await cursor.fetchone())["cnt"]

    # Status breakdown
    cursor = await db.execute(
        "SELECT status, COUNT(*) as cnt FROM emails GROUP BY status ORDER BY cnt DESC"
    )
    by_status = {row["status"]: row["cnt"] for row in await cursor.fetchall()}

    # Per-app counts
    cursor = await db.execute(
        "SELECT a.id, a.name, COUNT(e.id) as count "
        "FROM apps a LEFT JOIN emails e ON e.app_id = a.id "
        "GROUP BY a.id ORDER BY count DESC"
    )
    by_app = [
        {"id": row["id"], "name": row["name"], "count": row["count"]}
        for row in await cursor.fetchall()
    ]

    # Daily volume for the last 30 display-timezone days, including days with no email
    today = display_now().date()
    volume_by_day = {(today - timedelta(days=n)).isoformat(): 0 for n in range(29, -1, -1)}
    cursor = await db.execute(
        "SELECT logged_at FROM emails WHERE logged_at >= ?", (display_day_start_utc(-29),)
    )
    for row in await cursor.fetchall():
        day = format_for_display(row["logged_at"], "%Y-%m-%d")
        if day in volume_by_day:
            volume_by_day[day] += 1
    daily_volume = [{"day": day, "count": count} for day, count in volume_by_day.items()]

    return tmpl.TemplateResponse(
        request,
        "dashboard.html",
        {
            "user": user,
            "current_page": "dashboard",
            "total_emails": total_emails,
            "emails_24h": emails_24h,
            "emails_7d": emails_7d,
            "emails_30d": emails_30d,
            "total_apps": total_apps,
            "by_status": by_status,
            "by_app": by_app,
            "daily_volume": daily_volume,
            "insights": await insights.find(),
            "insight_days": insights.WINDOW_DAYS,
            "base_url": settings.base_url,
        },
    )


# ---------------------------------------------------------------------------
# Email list
# ---------------------------------------------------------------------------

_SUMMARY_COLS = (
    "id, app_id, to_addresses, from_address, subject, body_preview, "
    "status, provider, ingest_method, logged_at, created_at"
)
_ALLOWED_SORT = {"logged_at", "created_at", "subject"}


async def _ui_where(db, filters: EmailFilters) -> tuple[str, list[str], str]:
    """Build the WHERE clause in display time. An unreadable date matches nothing."""
    try:
        return (*await build_where(db, filters, get_display_tz()), "")
    except ValueError as exc:
        return "WHERE 1 = 0", [], str(exc)


@router.get("/emails", response_class=HTMLResponse)
async def email_list(
    request: Request,
    user: str = Depends(require_session),
    q: str | None = Query(None),
    app_id: str | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    provider: str | None = Query(None),
    date_from: str = Query(""),
    date_to: str = Query(""),
    sort: str = Query("logged_at"),
    order: str = Query("desc"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
) -> HTMLResponse:
    """Email list with search, filters, and pagination."""
    db = await get_db()
    tmpl = _get_templates()

    if sort not in _ALLOWED_SORT:
        sort = "logged_at"
    sort_order = "ASC" if order.lower() == "asc" else "DESC"

    filters = EmailFilters(
        q=q or "",
        app_id=app_id or "",
        status=status_filter or "",
        provider=provider or "",
        date_from=date_from,
        date_to=date_to,
    )
    where_clause, params, filter_error = await _ui_where(db, filters)

    # Count
    cursor = await db.execute(
        f"SELECT COUNT(*) as cnt FROM emails {where_clause}",  # noqa: S608
        params,
    )
    total = (await cursor.fetchone())["cnt"]

    # Fetch page
    offset = (page - 1) * per_page
    cursor = await db.execute(
        f"SELECT {_SUMMARY_COLS} FROM emails {where_clause} "  # noqa: S608
        f"ORDER BY emails.{sort} {sort_order} LIMIT ? OFFSET ?",
        [*params, per_page, offset],
    )
    rows = await cursor.fetchall()
    emails_list = []
    for row in rows:
        r = dict(row)
        r["to_addresses"] = json.loads(r["to_addresses"]) if r["to_addresses"] else []
        emails_list.append(r)

    pages = max(1, math.ceil(total / per_page))

    def list_url(path: str = "/emails", **changes: str | int) -> str:
        """Link to this list with the current filters, sort, and page size plus changes."""
        query = {**filters.active(), "sort": sort, "order": order, "per_page": per_page, **changes}
        return f"{path}?{urlencode(query)}"

    # Get apps for filter dropdown
    cursor = await db.execute("SELECT id, name FROM apps ORDER BY name")
    apps = [dict(row) for row in await cursor.fetchall()]

    # Get distinct statuses for filter
    cursor = await db.execute("SELECT DISTINCT status FROM emails ORDER BY status")
    statuses = [row["status"] for row in await cursor.fetchall()]

    # Get distinct providers for filter
    cursor = await db.execute(
        "SELECT DISTINCT provider FROM emails WHERE provider IS NOT NULL ORDER BY provider"
    )
    providers = [row["provider"] for row in await cursor.fetchall()]

    return tmpl.TemplateResponse(
        request,
        "emails.html",
        {
            "user": user,
            "current_page": "emails",
            "emails": emails_list,
            "total": total,
            "page": page,
            "per_page": per_page,
            "pages": pages,
            "q": q or "",
            "app_id": app_id or "",
            "status_filter": status_filter or "",
            "provider_filter": provider or "",
            "sort": sort,
            "order": order,
            "date_from": date_from,
            "date_to": date_to,
            "filters": filters.active(),
            "filter_error": filter_error,
            "list_url": list_url,
            "apps": apps,
            # Naming the app on each row only helps when rows can differ
            "app_names": {a["id"]: a["name"] for a in apps} if len(apps) > 1 and not app_id else {},
            "statuses": statuses,
            "providers": providers,
        },
    )


@router.get("/emails/export")
async def export_search(
    user: str = Depends(require_session),
    file_format: Literal["csv", "json"] = Query(..., alias="format"),
    q: str = Query(""),
    app_id: str = Query(""),
    status_filter: str = Query("", alias="status"),
    provider: str = Query(""),
    date_from: str = Query(""),
    date_to: str = Query(""),
    sort: str = Query("logged_at"),
    order: str = Query("desc"),
) -> StreamingResponse:
    """Download every email matching the current search, not just the page on screen."""
    db = await get_db()
    filters = EmailFilters(q, app_id, status_filter, provider, date_from, date_to)
    where_clause, params, _error = await _ui_where(db, filters)
    if sort not in _ALLOWED_SORT:
        sort = "logged_at"
    order_by = f"{sort} {'ASC' if order.lower() == 'asc' else 'DESC'}"
    as_csv = file_format == "csv"
    filename = f"seesee-emails-{display_now():%Y%m%d-%H%M}.{file_format}"
    return StreamingResponse(
        stream_search_export(db, where_clause, params, order_by, as_csv),
        media_type="text/csv" if as_csv else "application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


# ---------------------------------------------------------------------------
# Email detail
# ---------------------------------------------------------------------------


@router.get("/emails/{email_id}", response_class=HTMLResponse)
async def email_detail(
    request: Request,
    email_id: str,
    user: str = Depends(require_session),
) -> HTMLResponse:
    """Email detail with tabbed content (preview, HTML source, text, metadata)."""
    db = await get_db()
    tmpl = _get_templates()

    cursor = await db.execute(
        "SELECT e.*, a.name as app_name FROM emails e "
        "LEFT JOIN apps a ON a.id = e.app_id WHERE e.id = ?",
        (email_id,),
    )
    row = await cursor.fetchone()
    if row is None:
        return tmpl.TemplateResponse(
            request,
            "email_detail.html",
            {"user": user, "current_page": "emails", "email": None},
            status_code=404,
        )

    email = dict(row)
    email["to_addresses"] = json.loads(email["to_addresses"]) if email["to_addresses"] else []
    email["cc_addresses"] = json.loads(email["cc_addresses"]) if email.get("cc_addresses") else None
    email["bcc_addresses"] = (
        json.loads(email["bcc_addresses"]) if email.get("bcc_addresses") else None
    )
    email["tags"] = json.loads(email["tags"]) if email.get("tags") else None
    email["metadata"] = json.loads(email["metadata"]) if email.get("metadata") else None

    return tmpl.TemplateResponse(
        request,
        "email_detail.html",
        {
            "user": user,
            "current_page": "emails",
            "email": email,
            "tracking": (await tracking.load([email_id])).get(email_id),
        },
    )


# ---------------------------------------------------------------------------
# App management
# ---------------------------------------------------------------------------


@router.get("/apps", response_class=HTMLResponse)
async def app_list(
    request: Request,
    user: str = Depends(require_session),
) -> HTMLResponse:
    """App management page — list apps, add new, manage credentials."""
    db = await get_db()
    tmpl = _get_templates()

    cursor = await db.execute(
        "SELECT a.id, a.name, a.slug, a.body_storage_mode, a.retention_max_count, "
        "a.retention_max_age_days, a.created_at, a.last_activity_at, "
        "COUNT(e.id) as email_count "
        "FROM apps a LEFT JOIN emails e ON e.app_id = a.id "
        "GROUP BY a.id ORDER BY a.created_at DESC"
    )
    apps = [dict(row) for row in await cursor.fetchall()]

    # Read one-time flash data from signed cookie
    flash = _pop_flash(request)
    created_credentials = flash.get("created_credentials") if flash else None
    rotated_key = flash.get("rotated_key") if flash else None
    deleted_app = flash.get("deleted_app") if flash else None

    response = tmpl.TemplateResponse(
        request,
        "apps.html",
        {
            "user": user,
            "current_page": "apps",
            "apps": apps,
            "created_credentials": created_credentials,
            "rotated_key": rotated_key,
            "deleted_app": deleted_app,
        },
    )
    if flash:
        response.delete_cookie(
            FLASH_COOKIE_NAME, httponly=True, samesite="lax", secure=cookies_are_secure(request)
        )
    return response


@router.post("/apps", response_class=HTMLResponse)
async def create_app_ui(
    request: Request,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
    name: str = Form(...),
    body_storage_mode: str = Form("full"),
) -> RedirectResponse:
    """Create a new app via the web UI form."""
    if body_storage_mode not in VALID_BODY_STORAGE_MODES:
        body_storage_mode = "full"
    app = await create_app_record(name=name, body_storage_mode=body_storage_mode, created_by=user)

    # Flash credentials via signed cookie (consumed on next page load)
    response = RedirectResponse(url="/apps", status_code=303)
    _set_flash(
        request,
        response,
        {
            "created_credentials": {
                "api_key": app["api_key"],
                "smtp_username": app["smtp_username"],
                "env_vars": _build_env_vars(
                    app["id"], app["slug"], app["api_key"], settings.base_url, settings.smtp_port
                ),
            }
        },
    )
    return response


@router.post("/apps/{app_id}/rotate-key")
async def rotate_key_ui(
    request: Request,
    app_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    """Rotate an app's API key via the web UI."""
    new_key = await rotate_primary_key(app_id, created_by=user)
    if new_key is None:
        return RedirectResponse(url="/apps", status_code=303)

    response = RedirectResponse(url="/apps", status_code=303)
    _set_flash(request, response, {"rotated_key": new_key})
    return response


# ---------------------------------------------------------------------------
# App detail
# ---------------------------------------------------------------------------


@router.get("/apps/{app_id}", response_class=HTMLResponse)
async def app_detail(
    request: Request,
    app_id: str,
    user: str = Depends(require_session),
) -> HTMLResponse:
    """App detail page — stats, integration snippets, management."""
    db = await get_db()
    tmpl = _get_templates()

    cursor = await db.execute(
        f"SELECT {APP_COLUMNS} FROM apps WHERE id = ?",  # noqa: S608
        (app_id,),
    )
    app = await cursor.fetchone()
    if app is None:
        return tmpl.TemplateResponse(
            request,
            "app_detail.html",
            {"user": user, "current_page": "apps", "app": None},
            status_code=404,
        )
    app = dict(app)
    app["redact"] = parse_kinds(app["redact"])

    # Email stats
    cursor = await db.execute("SELECT COUNT(*) as cnt FROM emails WHERE app_id = ?", (app_id,))
    app["email_count"] = (await cursor.fetchone())["cnt"]

    # Emails by status
    cursor = await db.execute(
        "SELECT status, COUNT(*) as cnt FROM emails WHERE app_id = ? GROUP BY status ORDER BY cnt DESC",
        (app_id,),
    )
    app["by_status"] = {row["status"]: row["cnt"] for row in await cursor.fetchall()}

    # Last activity
    cursor = await db.execute(
        "SELECT logged_at FROM emails WHERE app_id = ? ORDER BY logged_at DESC LIMIT 1",
        (app_id,),
    )
    row = await cursor.fetchone()
    app["last_email_at"] = row["logged_at"] if row else None

    # Read one-time flash data from signed cookie
    flash = _pop_flash(request)
    rotated_key = flash.get("rotated_key") if flash else None

    response = tmpl.TemplateResponse(
        request,
        "app_detail.html",
        {
            "user": user,
            "current_page": "apps",
            "app": app,
            "base_url": settings.base_url,
            "smtp_port": settings.smtp_port,
            "smtp_tls": "required"
            if settings.smtp_require_tls
            else ("available" if settings.smtp_tls_cert else ""),
            "smtp_host": _smtp_host(settings.base_url, settings.smtp_port),
            "env_vars": _build_env_vars(
                app["id"],
                app["slug"],
                API_KEY_PLACEHOLDER,
                settings.base_url,
                settings.smtp_port,
            ),
            "rotated_key": rotated_key,
            "retention_defaults": {
                "max_count": settings.retention_max_count,
                "max_age_days": settings.retention_max_age_days,
                "degrade_to_text_days": settings.retention_degrade_to_text_days,
                "degrade_to_preview_days": settings.retention_degrade_to_preview_days,
            },
            "app_keys": (app_keys := await keys.list_keys(app_id)),
            "last_key_use": max((k["last_used_at"] or "" for k in app_keys), default=""),
            "alerts_ready": bool(settings.alert_webhook_url),
            "redact_global": parse_kinds(settings.redact),
            "has_tracking": await tracking.app_has_records(app_id),
            "tracking_ready": bool(
                settings.webhook_secret_resend or settings.webhook_secret_sendgrid
            ),
            "flash": flash or {},
        },
    )
    if flash:
        response.delete_cookie(
            FLASH_COOKIE_NAME, httponly=True, samesite="lax", secure=cookies_are_secure(request)
        )
    return response


async def _domain_page(
    request: Request, app_id: str, domain: str = "", selector: str = "", *, run: bool = False
) -> HTMLResponse:
    """Render the sending-domain check. DNS is asked only when `run` is set."""
    db = await get_db()
    cursor = await db.execute("SELECT id, name FROM apps WHERE id = ?", (app_id,))
    app = await cursor.fetchone()
    if app is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="App not found")
    cursor = await db.execute(
        "SELECT from_address FROM emails WHERE app_id = ? "
        "GROUP BY from_address ORDER BY MAX(logged_at) DESC LIMIT 100",
        (app_id,),
    )
    senders = [dns_check.domain_of(row["from_address"]) for row in await cursor.fetchall()]
    domains = list(dict.fromkeys(name for name in senders if name))
    results = None
    if run:
        if domain not in domains or (selector and not dns_check.valid_selector(selector)):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Choose a domain this app sends from, and a valid DKIM selector",
            )
        results = await dns_check.check(domain, selector)
    return _get_templates().TemplateResponse(
        request,
        "app_domain.html",
        {
            "current_page": "apps",
            "app": app,
            "domains": domains,
            "domain": domain,
            "selector": selector,
            "results": results,
        },
    )


@router.get("/apps/{app_id}/domain", response_class=HTMLResponse)
async def app_domain_page(
    request: Request, app_id: str, user: str = Depends(require_session)
) -> HTMLResponse:
    """Sending-domain check: choose a domain. Makes no DNS request."""
    return await _domain_page(request, app_id)


@router.post("/apps/{app_id}/domain", response_class=HTMLResponse)
async def app_domain_check(
    request: Request,
    app_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
    domain: str = Form(...),
    selector: str = Form(""),
) -> HTMLResponse:
    """Look up SPF, DKIM, DMARC, and MX for a domain the app has sent from."""
    return await _domain_page(request, app_id, domain, selector.strip(), run=True)


def _parse_expiry(expires: str) -> str | None:
    """Read the expiry <select>: "never", or a number of days."""
    if expires == "never":
        return None
    if not expires.isascii() or not expires.isdigit() or not 1 <= int(expires[:6]) <= 3650:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid expiry"
        )
    return iso_in_days(int(expires))


@router.post("/apps/{app_id}/keys")
async def create_app_key_ui(
    app_id: str,
    request: Request,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
    label: str = Form(...),
    scopes: list[str] = Form([]),  # noqa: B008
    expires: str = Form("never"),
) -> RedirectResponse:
    """Mint an additional key for an app. Plaintext flashed once."""
    db = await get_db()
    cursor = await db.execute("SELECT id FROM apps WHERE id = ?", (app_id,))
    if await cursor.fetchone() is None:
        # Without this the FK constraint raises IntegrityError and the request
        # 500s (the REST route returns 404 here).
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="App not found")
    expires_at = _parse_expiry(expires)
    response = RedirectResponse(url=f"/apps/{app_id}", status_code=303)
    try:
        _key_id, plaintext = await keys.create_key(
            label=label,
            app_id=app_id,
            scopes=scopes,
            expires_at=expires_at,
            created_by=user,
        )
    except ValueError as exc:
        _set_flash(request, response, {"key_error": str(exc)})
        return response
    _set_flash(request, response, {"new_app_key": plaintext, "new_app_key_label": label})
    return response


@router.post("/apps/{app_id}/keys/{key_id}/revoke")
async def revoke_app_key_ui(
    app_id: str,
    key_id: str,
    request: Request,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    """Revoke one of an app's keys."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT id FROM api_keys WHERE id = ? AND app_id = ?", (key_id, app_id)
    )
    if await cursor.fetchone() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Key not found")
    await keys.revoke_key(key_id)
    return RedirectResponse(url=f"/apps/{app_id}", status_code=303)


@router.post("/apps/{app_id}/rename")
async def rename_app_ui(
    app_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
    name: str = Form(...),
) -> RedirectResponse:
    """Rename an app via the web UI."""
    db = await get_db()

    cursor = await db.execute("SELECT id FROM apps WHERE id = ?", (app_id,))
    if await cursor.fetchone() is None:
        return RedirectResponse(url="/apps", status_code=303)

    name = name.strip()
    if not name:
        return RedirectResponse(url=f"/apps/{app_id}", status_code=303)

    await db.execute("UPDATE apps SET name = ? WHERE id = ?", (name, app_id))
    await db.commit()

    return RedirectResponse(url=f"/apps/{app_id}", status_code=303)


@router.post("/apps/{app_id}/settings")
async def update_app_settings_ui(
    app_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
    body_storage_mode: str = Form(...),
    retention_max_count: str = Form(""),
    retention_max_age_days: str = Form(""),
    retention_degrade_to_text_days: str = Form(""),
    retention_degrade_to_preview_days: str = Form(""),
    retention_degrade_to_text_never: bool = Form(False),
    retention_degrade_to_preview_never: bool = Form(False),
    track_engagement: bool = Form(False),
    redact: list[str] = Form([]),  # noqa: B008
    quiet_alert_hours: str = Form(""),
    check_unsubscribe: bool = Form(False),
) -> RedirectResponse:
    """Update an app's storage mode and retention overrides via the web UI."""
    db = await get_db()

    cursor = await db.execute("SELECT id FROM apps WHERE id = ?", (app_id,))
    if await cursor.fetchone() is None:
        return RedirectResponse(url="/apps", status_code=303)

    # The <select> only emits valid modes; reject anything else as a
    # defense-in-depth safety net (no write).
    if body_storage_mode not in VALID_BODY_STORAGE_MODES:
        return RedirectResponse(url=f"/apps/{app_id}", status_code=303)

    try:
        redact_csv = ",".join(parse_kinds(redact))
    except ValueError:
        return RedirectResponse(url=f"/apps/{app_id}", status_code=303)

    # Empty string clears the override (NULL); otherwise a non-negative integer.
    # type="number" min="0" guards this client-side.
    retention: dict[str, int | None] = {}
    for field, raw in (
        ("retention_max_count", retention_max_count),
        ("retention_max_age_days", retention_max_age_days),
        ("retention_degrade_to_text_days", retention_degrade_to_text_days),
        ("retention_degrade_to_preview_days", retention_degrade_to_preview_days),
        ("quiet_alert_hours", quiet_alert_hours),
    ):
        stripped = raw.strip()
        if stripped == "":
            retention[field] = None
            continue
        try:
            parsed = int(stripped)
        except ValueError:
            return RedirectResponse(url=f"/apps/{app_id}", status_code=303)
        if parsed < 0:
            return RedirectResponse(url=f"/apps/{app_id}", status_code=303)
        # The retention engine treats 0 the same as unset (_effective_limit /
        # _effective_degrade_days ignore values <= 0), so store NULL to keep
        # the read view honest ("System default" instead of a literal 0).
        retention[field] = parsed if parsed > 0 else None
    if retention_degrade_to_text_never:
        retention["retention_degrade_to_text_days"] = DEGRADE_NEVER
    if retention_degrade_to_preview_never:
        retention["retention_degrade_to_preview_days"] = DEGRADE_NEVER

    await db.execute(
        "UPDATE apps SET body_storage_mode = ?, retention_max_count = ?, "
        "retention_max_age_days = ?, retention_degrade_to_text_days = ?, "
        "retention_degrade_to_preview_days = ?, track_engagement = ?, "
        "redact = ?, quiet_alert_hours = ?, check_unsubscribe = ? WHERE id = ?",
        (
            body_storage_mode,
            retention["retention_max_count"],
            retention["retention_max_age_days"],
            retention["retention_degrade_to_text_days"],
            retention["retention_degrade_to_preview_days"],
            track_engagement,
            redact_csv,
            retention["quiet_alert_hours"],
            check_unsubscribe,
            app_id,
        ),
    )
    await db.commit()

    return RedirectResponse(url=f"/apps/{app_id}", status_code=303)


@router.post("/apps/{app_id}/tracking/clear")
async def clear_app_tracking_ui(
    app_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    """Delete the recorded opens and clicks of an app. The emails stay."""
    await tracking.clear_app(app_id)
    return RedirectResponse(url=f"/apps/{app_id}?tracking_cleared=1", status_code=303)


@router.post("/apps/{app_id}/purge")
async def purge_app_emails_ui(
    app_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    """Purge all emails for an app via the web UI."""
    db = await get_db()

    cursor = await db.execute("SELECT id FROM apps WHERE id = ?", (app_id,))
    if await cursor.fetchone() is None:
        return RedirectResponse(url="/apps", status_code=303)

    await db.execute("DELETE FROM emails WHERE app_id = ?", (app_id,))
    await db.commit()

    return RedirectResponse(url=f"/apps/{app_id}?purged=1", status_code=303)


@router.post("/apps/{app_id}/delete")
async def delete_app_ui(
    request: Request,
    app_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    """Delete an app and all its emails via the web UI."""
    deleted = await delete_app_record(app_id)
    if deleted is None:
        return RedirectResponse(url="/apps", status_code=303)

    response = RedirectResponse(url="/apps", status_code=303)
    _set_flash(request, response, {"deleted_app": deleted})
    return response


@router.post("/emails/bulk-delete")
async def bulk_delete_emails_ui(
    request: Request,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
    q: str = Form(""),
    app_id: str = Form(""),
    status_val: str = Form("", alias="status"),
    provider: str = Form(""),
    date_from: str = Form(""),
    date_to: str = Form(""),
) -> RedirectResponse:
    """Bulk delete emails matching search criteria via the web UI."""
    db = await get_db()

    filters = EmailFilters(q, app_id, status_val, provider, date_from, date_to)
    if not filters.active():
        return RedirectResponse(url="/emails", status_code=303)
    where_clause, params, _error = await _ui_where(db, filters)

    count_sql = f"SELECT COUNT(*) as cnt FROM emails {where_clause}"  # noqa: S608
    cursor = await db.execute(count_sql, params)
    count = (await cursor.fetchone())["cnt"]

    delete_sql = f"DELETE FROM emails {where_clause}"  # noqa: S608
    await db.execute(delete_sql, params)
    await db.commit()

    return RedirectResponse(url=f"/emails?bulk_deleted={count}", status_code=303)


@router.post("/emails/{email_id}/delete")
async def delete_email_ui(
    email_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    """Delete a single email via the web UI."""
    db = await get_db()

    cursor = await db.execute("SELECT id FROM emails WHERE id = ?", (email_id,))
    if await cursor.fetchone() is None:
        return RedirectResponse(url="/emails", status_code=303)

    await db.execute("DELETE FROM emails WHERE id = ?", (email_id,))
    await db.commit()

    return RedirectResponse(url="/emails?deleted=1", status_code=303)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    user: str = Depends(require_session),
) -> HTMLResponse:
    """Settings page — display retention config, storage usage."""
    db = await get_db()
    tmpl = _get_templates()

    # Storage stats
    cursor = await db.execute("SELECT COUNT(*) as cnt FROM emails")
    email_count = (await cursor.fetchone())["cnt"]

    cursor = await db.execute("SELECT COALESCE(SUM(body_size_bytes), 0) as total FROM emails")
    storage_bytes = (await cursor.fetchone())["total"]

    # Database file size
    cursor = await db.execute(
        "SELECT page_count * page_size as size FROM pragma_page_count(), pragma_page_size()"
    )
    row = await cursor.fetchone()
    db_size_bytes = row["size"] if row else 0

    flash = _pop_flash(request)

    response = tmpl.TemplateResponse(
        request,
        "settings.html",
        {
            "user": user,
            "current_page": "settings",
            "settings": settings,
            "email_count": email_count,
            "storage_bytes": storage_bytes,
            "db_size_bytes": db_size_bytes,
            "mgmt_keys": await keys.list_keys(None),
            "users": await users.list_users(),
            "min_password": users.MIN_PASSWORD_LENGTH,
            "flash": flash or {},
        },
    )
    if flash:
        response.delete_cookie(
            FLASH_COOKIE_NAME, httponly=True, samesite="lax", secure=cookies_are_secure(request)
        )
    return response


@router.post("/settings/cleanup")
async def run_cleanup_ui(
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    """Trigger an immediate retention cleanup via the web UI."""
    await run_cleanup()
    return RedirectResponse(url="/settings?cleanup=1", status_code=303)


@router.post("/settings/keys")
async def create_mgmt_key_ui(
    request: Request,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
    label: str = Form(...),
    scopes: list[str] = Form([]),  # noqa: B008
    expires: str = Form("90"),
) -> RedirectResponse:
    """Mint a management key from the Settings page. Plaintext flashed once."""
    expires_at = _parse_expiry(expires)
    response = RedirectResponse(url="/settings", status_code=303)
    try:
        _key_id, plaintext = await keys.create_key(
            label=label,
            app_id=None,
            scopes=scopes,
            expires_at=expires_at,
            created_by=user,
        )
    except ValueError as exc:
        _set_flash(request, response, {"key_error": str(exc)})
        return response
    _set_flash(request, response, {"new_mgmt_key": plaintext, "new_mgmt_key_label": label})
    return response


@router.post("/settings/keys/{key_id}/revoke")
async def revoke_mgmt_key_ui(
    key_id: str,
    request: Request,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    """Revoke a management key. Only management keys — app keys are revoked
    from their app's detail page."""
    db = await get_db()
    cursor = await db.execute("SELECT id FROM api_keys WHERE id = ? AND app_id IS NULL", (key_id,))
    if await cursor.fetchone() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Key not found")
    await keys.revoke_key(key_id)
    return RedirectResponse(url="/settings", status_code=303)


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


@router.post("/settings/users")
async def create_user_ui(
    request: Request,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
    username: str = Form(...),
    password: str = Form(...),
    role: str = Form("viewer"),
) -> RedirectResponse:
    """Add somebody who can sign in to the web UI."""
    response = RedirectResponse(url="/settings#users", status_code=303)
    try:
        await users.create_user(username, password, role)
    except ValueError as exc:
        _set_flash(request, response, {"user_error": str(exc), "username": username[:64]})
        return response
    _set_flash(request, response, {"user_message": f"{username.strip()} can now sign in"})
    return response


@router.post("/settings/users/{user_id}")
async def update_user_ui(
    request: Request,
    user_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
    role: str = Form(...),
    password: str = Form(""),
) -> RedirectResponse:
    """Change somebody's role, and their password if one is given."""
    response = RedirectResponse(url="/settings#users", status_code=303)
    try:
        await users.update_user(user_id, role=role, password=password)
    except ValueError as exc:
        _set_flash(request, response, {"user_error": str(exc)})
        return response
    _set_flash(request, response, {"user_message": "User saved"})
    return response


@router.post("/settings/users/{user_id}/delete")
async def delete_user_ui(
    request: Request,
    user_id: str,
    user: str = Depends(require_editor),
    _csrf: None = Depends(require_csrf),
) -> RedirectResponse:
    """Remove somebody. Their sessions end at once."""
    await users.delete_user(user_id)
    response = RedirectResponse(url="/settings#users", status_code=303)
    _set_flash(request, response, {"user_message": "User deleted"})
    return response


@router.post("/settings/password")
async def change_own_password(
    request: Request,
    user: str = Depends(require_session),
    _csrf: None = Depends(require_csrf),
    current_password: str = Form(...),
    new_password: str = Form(...),
) -> RedirectResponse:
    """Let an added user change their own password. The owner's is an env variable."""
    response = RedirectResponse(url="/settings#password", status_code=303)
    user_id = request.state.user_id
    try:
        if user_id is None or await users.authenticate(user, current_password) is None:
            raise ValueError("The current password is not right")
        await users.update_user(user_id, password=new_password)
    except ValueError as exc:
        _set_flash(request, response, {"password_error": str(exc)})
        return response
    # Every other session has ended; keep this browser signed in
    _set_session(request, response, user, await users.get_user(user_id))
    _set_flash(request, response, {"user_message": "Password changed"})
    return response
