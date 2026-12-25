"""FastAPI application entry point for SeeSee."""

import hashlib
import logging
import pathlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from seesee import __version__
from seesee.config import settings
from seesee.database import close_db, get_db, init_db
from seesee.mcp_server import build_mcp_asgi_app, create_mcp_server
from seesee.retention import start_retention_scheduler, stop_retention_scheduler
from seesee.routes import admin, apps, emails, export, ingest, metrics, stats, ui, webhooks
from seesee.security_headers import SecurityHeadersMiddleware
from seesee.smtp_server import start_smtp_server, stop_smtp_server
from seesee.throttle import PasswordThrottleMiddleware

logger = logging.getLogger("seesee")


def _warn_if_base_url_looks_wrong() -> None:
    """Warn when base_url is http:// on what looks like a real deployment.

    The Secure-cookie flag falls back to the live request scheme, so this is a
    diagnostic rather than the mechanism — but if the proxy's forwarded headers
    are ever distrusted, an http:// base_url is the difference between secure
    and insecure cookies, and nothing else would say so. base_url is also what
    builds the URLs in the integration ENV block, which are wrong either way.
    """
    if not settings.base_url.lower().startswith("http://"):
        return
    host = settings.base_url.split("://", 1)[-1].split("/")[0].split(":")[0].lower()
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or host.endswith(".local"):
        return
    logger.warning(
        "SEESEE_BASE_URL is %r — an http:// URL on a non-local host. If this "
        "deployment is reachable over HTTPS, set it to the https:// URL: it is "
        "used to build the integration ENV vars, and it is the fallback that "
        "marks session and flash cookies Secure when the reverse proxy's "
        "X-Forwarded-Proto is not trusted (see SEESEE_FORWARDED_ALLOW_IPS). "
        "The flash cookie briefly carries a plaintext API key.",
        settings.base_url,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage application startup and shutdown."""
    _warn_if_base_url_looks_wrong()
    await init_db()
    if settings.smtp_enabled:
        await start_smtp_server()
    await start_retention_scheduler()
    async with mcp_server.session_manager.run():
        yield
    await stop_retention_scheduler()
    if settings.smtp_enabled:
        await stop_smtp_server()
    await close_db()


app = FastAPI(
    title="SeeSee",
    description="Lightweight, self-hosted sent email log aggregator.",
    version=__version__,
    docs_url="/docs",
    lifespan=lifespan,
)


# Paths that programs call. They get JSON errors whatever they accept.
_PROGRAM_PATHS = ("/api/", "/mcp", "/metrics")


def _wants_page(request: Request) -> bool:
    """Whether a person in a browser is waiting for this response."""
    return "text/html" in request.headers.get("accept", "") and not request.url.path.startswith(
        _PROGRAM_PATHS
    )


def _error_page(request: Request, status_code: int, title: str, text: str) -> Response:
    return templates.TemplateResponse(
        request,
        "error.html",
        {"status_code": status_code, "title": title, "text": text},
        status_code=status_code,
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
    """Return a page to a browser, consistent JSON to a program, or a session redirect."""
    # Handle session auth redirects (303 from require_session)
    if exc.status_code == 303 and exc.headers and "Location" in exc.headers:
        return RedirectResponse(url=exc.headers["Location"], status_code=303)

    if _wants_page(request):
        if exc.status_code == 404 and exc.detail == "Not Found":
            return _error_page(request, 404, "Page not found", "There is nothing at this address.")
        if "CSRF" in str(exc.detail):
            text = "This page was open too long, or you signed in again elsewhere. Reload the page and try again."
            return _error_page(request, exc.status_code, "Nothing was changed", text)
        title = "Not found" if exc.status_code == 404 else "That did not work"
        return _error_page(request, exc.status_code, title, f"{exc.detail}.")

    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.detail, "detail": exc.detail},
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> Response:
    """Return a page to a browser and FastAPI's usual JSON to a program."""
    if not _wants_page(request):
        return await request_validation_exception_handler(request, exc)
    fields = ", ".join(dict.fromkeys(str(error["loc"][-1]) for error in exc.errors()))
    return _error_page(
        request, 422, "That address or form is not valid", f"Check this value: {fields}."
    )


@app.exception_handler(Exception)
async def crash_handler(request: Request, exc: Exception) -> Response:
    """Return a plain message. The details are in the server log only."""
    if _wants_page(request):
        text = "SeeSee could not finish this. The server log has the details."
        return _error_page(request, 500, "Something went wrong", text)
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error", "detail": "Internal server error"},
    )


# Static files and templates — use package-relative paths so it works
# regardless of the working directory (e.g. pytest runs from project root).
_pkg_dir = pathlib.Path(__file__).parent
_static_dir = _pkg_dir / "static"
if _static_dir.is_dir():
    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")
_templates_dir = _pkg_dir / "templates"
if _templates_dir.is_dir():
    templates = Jinja2Templates(directory=str(_templates_dir))

    # Register timezone display filter for server-rendered timestamp fallbacks.
    # Templates use: {{ timestamp | display_dt }} — shows time in SEESEE_DISPLAY_TIMEZONE.
    # JS enhances these to relative times with local-timezone tooltips.
    from seesee.timezone import format_for_display

    templates.env.filters["display_dt"] = format_for_display

    # Expose version + build metadata to all templates (sidebar brand + footer).
    templates.env.globals["app_version"] = __version__
    templates.env.globals["build_display"] = (
        format_for_display(settings.build_time, "%Y-%m-%d %H:%M:%S %Z")
        if settings.build_time
        else "local dev"
    )

    # Bundled assets carry a content hash, so a browser never pairs a new page
    # with a script it cached before an upgrade.
    _asset_versions: dict[str, str] = {}

    def static_url(name: str) -> str:
        """Return the URL of a bundled static file, with its content hash."""
        if name not in _asset_versions:
            content = (_static_dir / name).read_bytes()
            _asset_versions[name] = hashlib.sha256(content).hexdigest()[:12]
        return f"/static/{name}?v={_asset_versions[name]}"

    templates.env.globals["static_url"] = static_url

    from seesee.csrf import csrf_token_for

    templates.env.globals["csrf_token_for"] = csrf_token_for

# Register route modules
app.include_router(ingest.router)
app.include_router(apps.router)
app.include_router(emails.router)
app.include_router(export.router)
app.include_router(stats.router)
app.include_router(metrics.router)
app.include_router(admin.router)
app.include_router(webhooks.router)
app.include_router(ui.router)

mcp_server = create_mcp_server()
app.mount("/mcp", build_mcp_asgi_app(mcp_server))


class _MCPPathRewrite:
    """Serve POST /mcp without a trailing-slash 307 (mounted app lives at /mcp/)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/mcp":
            scope = dict(scope)
            scope["path"] = "/mcp/"
        await self.app(scope, receive, send)


app.add_middleware(_MCPPathRewrite)
app.add_middleware(PasswordThrottleMiddleware)
app.add_middleware(SecurityHeadersMiddleware)


@app.get("/api/v1/health")
async def health_check() -> dict:
    """Health check endpoint for monitoring and container orchestration."""
    db_status = "ok"
    try:
        db = await get_db()
        cursor = await db.execute("SELECT 1")
        await cursor.fetchone()
    except Exception:
        db_status = "error"

    overall = "ok" if db_status == "ok" else "degraded"

    return {
        "status": overall,
        "version": __version__,
        "database": db_status,
    }
