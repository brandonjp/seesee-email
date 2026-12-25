"""Extra people who can sign in to the web UI.

The owner is the account in SEESEE_ADMIN_USERNAME / SEESEE_ADMIN_PASSWORD. It is not in
the database, so nobody can lock the operator out from the UI. Everybody else is a row here
with a role: "admin" can do what the owner can do in the UI, "viewer" can only read.
"""

import re
import sqlite3
import uuid

from seesee.auth import hash_secret, verify_secret
from seesee.config import settings
from seesee.database import get_db
from seesee.timezone import utc_now_iso

ROLES = ("viewer", "admin")
MIN_PASSWORD_LENGTH = 10
# bcrypt reads no more than this
MAX_PASSWORD_BYTES = 72
_USERNAME = re.compile(r"[\w.@+-]{1,64}")

_dummy_hash = ""


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"The password needs at least {MIN_PASSWORD_LENGTH} characters")
    if len(password.encode()) > MAX_PASSWORD_BYTES:
        raise ValueError(f"The password can have at most {MAX_PASSWORD_BYTES} bytes")


def _check_role(role: str) -> None:
    if role not in ROLES:
        raise ValueError("Choose viewer or admin")


async def list_users() -> list[dict]:
    """Return every user, without password hashes."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT id, username, role, created_at, last_login_at FROM users ORDER BY username"
    )
    return [dict(row) for row in await cursor.fetchall()]


async def get_user(user_id: str) -> dict | None:
    """Return one user with the fields a session check needs, or None."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT id, username, role, session_version FROM users WHERE id = ?", (user_id,)
    )
    row = await cursor.fetchone()
    return dict(row) if row else None


async def create_user(username: str, password: str, role: str) -> str:
    """Add a user and return its id. Raises ValueError with a message for the form."""
    username = username.strip()
    if not _USERNAME.fullmatch(username):
        raise ValueError("The username can have letters, digits, and . @ + - _")
    if username.lower() == settings.admin_username.lower():
        raise ValueError("That username belongs to the owner account")
    _check_role(role)
    _check_password(password)
    db = await get_db()
    user_id = str(uuid.uuid4())
    try:
        await db.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, username, hash_secret(password), role, utc_now_iso()),
        )
    except sqlite3.IntegrityError as exc:
        await db.commit()  # the refused INSERT opened a transaction, which holds the write lock
        raise ValueError("That username is taken") from exc
    await db.commit()
    return user_id


async def update_user(user_id: str, *, role: str | None = None, password: str = "") -> None:
    """Change a role or a password. A new password ends the user's other sessions."""
    db = await get_db()
    if role is not None:
        _check_role(role)
    if password:
        _check_password(password)
        await db.execute(
            "UPDATE users SET password_hash = ?, session_version = session_version + 1 "
            "WHERE id = ?",
            (hash_secret(password), user_id),
        )
    if role is not None:
        await db.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
    await db.commit()


async def delete_user(user_id: str) -> None:
    """Remove a user. Their sessions stop working at once."""
    db = await get_db()
    await db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    await db.commit()


async def authenticate(username: str, password: str) -> dict | None:
    """Return the user for these credentials, or None.

    An unknown name costs one hash check too, so timing does not reveal which names exist.
    """
    global _dummy_hash
    if len(password.encode()) > MAX_PASSWORD_BYTES:
        return None
    db = await get_db()
    cursor = await db.execute("SELECT * FROM users WHERE username = ?", (username.strip(),))
    row = await cursor.fetchone()
    if row is None:
        _dummy_hash = _dummy_hash or hash_secret("no such user")
        verify_secret(password, _dummy_hash)
        return None
    if not verify_secret(password, row["password_hash"]):
        return None
    await db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (utc_now_iso(), row["id"]))
    await db.commit()
    return dict(row)
