"""FastAPI dependency functions for authentication and database access."""

import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBasic,
    HTTPBasicCredentials,
    HTTPBearer,
)

from seesee import keys, users
from seesee.auth import API_KEY_PREFIX, SESSION_COOKIE_NAME, read_session_token
from seesee.config import settings
from seesee.database import get_db

# ---------------------------------------------------------------------------
# Bearer token scheme for API key auth
# ---------------------------------------------------------------------------
bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_app(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> dict:
    """Validate an app API key and return the authenticated app row.

    Resolution lives in seesee.keys (unified api_keys table). This dependency
    additionally requires an APP-bound key carrying emails:write — management
    keys cannot ingest.
    """
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header missing",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials
    if not token.startswith(API_KEY_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key format",
        )
    try:
        principal = await keys.resolve_key(token)
    except keys.KeyRevokedError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="API key revoked"
        ) from exc
    except keys.KeyExpiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="API key expired"
        ) from exc
    if principal is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
    if principal.app_id is None or "emails:write" not in principal.scopes:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="App API key required")
    db = await get_db()
    cursor = await db.execute("SELECT * FROM apps WHERE id = ?", (principal.app_id,))
    row = await cursor.fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
    return dict(row)


# ---------------------------------------------------------------------------
# HTTP Basic auth for admin endpoints
# ---------------------------------------------------------------------------
basic_scheme = HTTPBasic()


async def require_admin(
    credentials: Annotated[HTTPBasicCredentials, Depends(basic_scheme)],
) -> str:
    """Validate admin credentials via HTTP Basic Auth.

    Uses constant-time comparison to prevent timing attacks.
    """
    if not settings.admin_password:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin password not configured",
        )

    username_correct = secrets.compare_digest(
        credentials.username.lower().encode("utf-8"),
        settings.admin_username.lower().encode("utf-8"),
    )
    password_correct = secrets.compare_digest(
        credentials.password.encode("utf-8"),
        settings.admin_password.encode("utf-8"),
    )

    if not (username_correct and password_correct):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin credentials",
            headers={"WWW-Authenticate": "Basic"},
        )

    return credentials.username


# ---------------------------------------------------------------------------
# Session cookie auth for web UI routes
# ---------------------------------------------------------------------------


def _get_secret_key() -> str:
    """Get the secret key, falling back to admin_password if not configured."""
    return settings.secret_key or settings.admin_password


def _session_data(request: Request) -> dict | None:
    """Return the signed contents of the session cookie, or None if absent or invalid."""
    secret_key = _get_secret_key()
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not secret_key or not token:
        return None
    return read_session_token(token, secret_key, settings.session_max_age_days * 86400)


def _validate_session_cookie(request: Request) -> str | None:
    """Return the username in the session cookie, or None. Checks the signature only.

    Enough to bind a CSRF token to a session. Access needs resolve_session().
    """
    data = _session_data(request)
    return data.get("user") if data else None


async def resolve_session(request: Request) -> str | None:
    """Return the signed-in username, or None, and note on the request who that is.

    An added user is looked up on every request, so deleting the user, changing the
    password, or changing the role takes effect at once.
    """
    data = _session_data(request)
    if data is None or not data.get("user"):
        return None
    role = "owner"
    if "uid" in data:
        user = await users.get_user(data["uid"])
        if user is None or user["session_version"] != data.get("v"):
            return None
        role = user["role"]
    request.state.user_id = data.get("uid")
    request.state.can_edit = role in ("owner", "admin")
    return data["user"]


async def require_session(request: Request) -> str:
    """Validate session cookie and return username, or redirect to login.

    Raises a special HTTPException with 303 redirect for unauthenticated users.
    Reading only: a handler that changes something uses require_editor.
    """
    if not _get_secret_key():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not configured")
    username = await resolve_session(request)
    if username is None:
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/login"},
        )
    return username


async def require_editor(request: Request, user: str = Depends(require_session)) -> str:
    """Like require_session, but refuses a viewer."""
    if not request.state.can_edit:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Your account can only view"
        )
    return user


# ---------------------------------------------------------------------------
# Combined auth for routes that accept either admin credential
# ---------------------------------------------------------------------------
basic_scheme_optional = HTTPBasic(auto_error=False)


async def require_admin_or_session(
    request: Request,
    credentials: Annotated[HTTPBasicCredentials | None, Depends(basic_scheme_optional)],
) -> str:
    """Validate admin auth via session cookie first, then HTTP Basic.

    Used for routes (like the email preview iframe) that must accept the
    web UI's session cookie in addition to Basic auth, without triggering
    the browser's native Basic auth prompt for cookie-bearing requests.
    """
    username = await resolve_session(request)
    if username is not None:
        return username

    if credentials is not None and settings.admin_password:
        username_correct = secrets.compare_digest(
            credentials.username.lower().encode("utf-8"),
            settings.admin_username.lower().encode("utf-8"),
        )
        password_correct = secrets.compare_digest(
            credentials.password.encode("utf-8"),
            settings.admin_password.encode("utf-8"),
        )
        if username_correct and password_correct:
            return credentials.username

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
    )


def _verify_basic_admin(basic_credentials: HTTPBasicCredentials | None) -> str | None:
    """Constant-time Basic admin check. Returns username or None."""
    if basic_credentials is None or not settings.admin_password:
        return None
    username_correct = secrets.compare_digest(
        basic_credentials.username.lower().encode("utf-8"),
        settings.admin_username.lower().encode("utf-8"),
    )
    password_correct = secrets.compare_digest(
        basic_credentials.password.encode("utf-8"),
        settings.admin_password.encode("utf-8"),
    )
    return basic_credentials.username if (username_correct and password_correct) else None


def require_scope(*required_scopes: str):
    """Dependency factory: management-key Bearer OR HTTP Basic admin.

    NEVER reads the session cookie — state-changing API routes must not be
    reachable with an ambient credential (design review B1). UI forms post to
    ui.py handlers (session + CSRF) which share service code with these routes.
    Basic admin implicitly holds all scopes. 401 = unresolvable credential;
    403 = resolved key missing a scope.
    """

    async def _dep(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
        basic_credentials: Annotated[HTTPBasicCredentials | None, Depends(basic_scheme_optional)],
    ) -> keys.Principal:
        username = _verify_basic_admin(basic_credentials)
        if username is not None:
            return keys.Principal(
                key_id="admin", app_id=None, scopes=keys.ALL_SCOPES, label="admin"
            )
        if credentials is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Not authenticated",
                headers={"WWW-Authenticate": "Bearer"},
            )
        try:
            principal = await keys.resolve_key(credentials.credentials)
        except keys.KeyRevokedError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="API key revoked"
            ) from exc
        except keys.KeyExpiredError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="API key expired"
            ) from exc
        if principal is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
        missing = [s for s in required_scopes if s not in principal.scopes]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required scope: {', '.join(missing)}",
            )
        return principal

    return _dep


async def require_admin_or_app(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    basic_credentials: Annotated[HTTPBasicCredentials | None, Depends(basic_scheme_optional)],
) -> dict:
    """Validate admin auth (session or Basic) first, then fall back to an app Bearer key.

    Returns a principal dict: {"admin": True, "username": ...} for admin
    callers, or {"admin": False, "app": <app row>} for an authenticated app.
    """
    username = await resolve_session(request)
    if username is not None:
        return {"admin": True, "username": username}

    if basic_credentials is not None and settings.admin_password:
        username_correct = secrets.compare_digest(
            basic_credentials.username.lower().encode("utf-8"),
            settings.admin_username.lower().encode("utf-8"),
        )
        password_correct = secrets.compare_digest(
            basic_credentials.password.encode("utf-8"),
            settings.admin_password.encode("utf-8"),
        )
        if username_correct and password_correct:
            return {"admin": True, "username": basic_credentials.username}

    if credentials is not None:
        app = await get_current_app(credentials)
        return {"admin": False, "app": app}

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
    )
