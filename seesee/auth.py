"""Authentication utilities for API keys, SMTP credentials, and UI sessions.

API keys are prefixed with `ss_` and stored as bcrypt hashes.
Session auth uses secure signed cookies via itsdangerous.
"""

import re
import secrets
import unicodedata

import bcrypt
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

API_KEY_PREFIX = "ss_"
API_KEY_LENGTH = 32
SESSION_COOKIE_NAME = "seesee_session"


def generate_api_key() -> str:
    """Generate a new API key with the `ss_` prefix."""
    return f"{API_KEY_PREFIX}{secrets.token_urlsafe(API_KEY_LENGTH)}"


def hash_secret(plaintext: str) -> str:
    """Hash a plaintext secret (API key or SMTP password) with bcrypt."""
    return bcrypt.hashpw(plaintext.encode(), bcrypt.gensalt()).decode()


def verify_secret(plaintext: str, hashed: str) -> bool:
    """Verify a plaintext secret against its bcrypt hash."""
    return bcrypt.checkpw(plaintext.encode(), hashed.encode())


def get_session_serializer(secret_key: str) -> URLSafeTimedSerializer:
    """Create a timed serializer for session cookies."""
    return URLSafeTimedSerializer(secret_key, salt="seesee-session")


def create_session_token(username: str, secret_key: str, user: dict | None = None) -> str:
    """Create a signed session token.

    `user` is the database row of an added user; without it the session is the owner's.
    """
    data = {"user": username}
    if user is not None:
        # Not "user": versions before 0.23 take whoever is named there for the admin, so
        # after going back to one, this session must mean nothing.
        data = {"member": username, "uid": user["id"], "v": user["session_version"]}
    return get_session_serializer(secret_key).dumps(data)


def read_session_token(token: str, secret_key: str, max_age_seconds: int) -> dict | None:
    """Return the contents of a validly signed session token, or None."""
    try:
        data = get_session_serializer(secret_key).loads(token, max_age=max_age_seconds)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(data, dict):
        return None
    if "member" in data:
        data["user"] = data["member"]
    return data


def validate_session_token(token: str, secret_key: str, max_age_seconds: int) -> str | None:
    """Validate a session token and return the username, or None if invalid."""
    data = read_session_token(token, secret_key, max_age_seconds)
    return data.get("user") if data else None


def generate_slug(name: str) -> str:
    """Generate a URL-safe slug from an app name.

    Converts to lowercase, replaces non-alphanumeric characters with hyphens,
    collapses multiple hyphens, and strips leading/trailing hyphens.
    """
    slug = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = slug.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    slug = slug.strip("-")
    return slug or "app"
