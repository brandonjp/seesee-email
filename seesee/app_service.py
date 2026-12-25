"""App provisioning service — shared by the REST route and MCP tools."""

import uuid

from seesee.auth import (
    API_KEY_PREFIX,
    generate_api_key,
    generate_slug,
    hash_secret,
)
from seesee.database import get_db
from seesee.helpers import VALID_BODY_STORAGE_MODES
from seesee.redaction import parse_kinds
from seesee.timezone import utc_now, utc_now_iso

# The app fields that are safe to show: everything except credentials.
APP_COLUMNS = (
    "id, name, slug, body_storage_mode, retention_max_count, retention_max_age_days, "
    "retention_degrade_to_text_days, retention_degrade_to_preview_days, track_engagement, "
    "redact, quiet_alert_hours, check_unsubscribe, created_at, last_activity_at"
)


async def create_app_record(
    *,
    name,
    body_storage_mode="full",
    retention_max_count=None,
    retention_max_age_days=None,
    retention_degrade_to_text_days=None,
    retention_degrade_to_preview_days=None,
    track_engagement=False,
    redact=None,
    quiet_alert_hours=None,
    check_unsubscribe=False,
    created_by="admin",
) -> dict:
    """Register a new application. Returns API key and SMTP credentials (shown once)."""
    if body_storage_mode not in VALID_BODY_STORAGE_MODES:
        raise ValueError(
            f"body_storage_mode must be one of: {', '.join(sorted(VALID_BODY_STORAGE_MODES))}"
        )

    redact_csv = ",".join(parse_kinds(redact))
    db = await get_db()

    # Generate slug with collision handling
    base_slug = generate_slug(name)
    slug = base_slug
    suffix = 2
    while True:
        cursor = await db.execute("SELECT 1 FROM apps WHERE slug = ?", (slug,))
        if await cursor.fetchone() is None:
            break
        slug = f"{base_slug}-{suffix}"
        suffix += 1

    # Generate credentials
    app_id = str(uuid.uuid4())
    api_key = generate_api_key()
    key_prefix = api_key[len(API_KEY_PREFIX) : len(API_KEY_PREFIX) + 8]
    api_key_hash = hash_secret(api_key)

    smtp_username = slug

    now = utc_now()
    now_iso = utc_now_iso()

    await db.execute(
        """INSERT INTO apps (id, name, slug, api_key, key_prefix, smtp_username, smtp_password,
                             body_storage_mode, retention_max_count, retention_max_age_days,
                             retention_degrade_to_text_days, retention_degrade_to_preview_days,
                             track_engagement, redact, quiet_alert_hours,
                             check_unsubscribe, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            app_id,
            name,
            slug,
            api_key_hash,
            key_prefix,
            smtp_username,
            api_key_hash,
            body_storage_mode,
            retention_max_count,
            retention_max_age_days,
            retention_degrade_to_text_days,
            retention_degrade_to_preview_days,
            bool(track_engagement),
            redact_csv,
            quiet_alert_hours or None,
            bool(check_unsubscribe),
            now_iso,
        ),
    )

    await db.execute(
        "INSERT INTO api_keys (id, key_hash, key_prefix, label, app_id, scopes, "
        "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(uuid.uuid4()),
            api_key_hash,
            key_prefix,
            "default",
            app_id,
            '["emails:read","emails:write"]',
            created_by,
            now_iso,
        ),
    )

    await db.commit()

    return {
        "id": app_id,
        "name": name,
        "slug": slug,
        "body_storage_mode": body_storage_mode,
        "retention_max_count": retention_max_count,
        "retention_max_age_days": retention_max_age_days,
        "retention_degrade_to_text_days": retention_degrade_to_text_days,
        "retention_degrade_to_preview_days": retention_degrade_to_preview_days,
        "track_engagement": bool(track_engagement),
        "redact": redact_csv,
        "quiet_alert_hours": quiet_alert_hours or None,
        "check_unsubscribe": bool(check_unsubscribe),
        "created_at": now,
        "last_activity_at": None,
        "api_key": api_key,
        "smtp_username": smtp_username,
    }


async def rotate_primary_key(app_id: str, created_by: str) -> str | None:
    """Replace an app's primary key and revoke the old one in the same transaction.

    Returns the new plaintext key, or None if the app does not exist. Shared by the
    REST route and the web UI so that "rotate" always kills the old key.
    """
    db = await get_db()
    cursor = await db.execute("SELECT api_key FROM apps WHERE id = ?", (app_id,))
    row = await cursor.fetchone()
    if row is None:
        return None

    new_key = generate_api_key()
    new_prefix = new_key[len(API_KEY_PREFIX) : len(API_KEY_PREFIX) + 8]
    new_hash = hash_secret(new_key)
    now_iso = utc_now_iso()

    await db.execute(
        "UPDATE apps SET api_key = ?, key_prefix = ?, smtp_password = ? WHERE id = ?",
        (new_hash, new_prefix, new_hash, app_id),
    )
    await db.execute(
        "UPDATE api_keys SET revoked_at = ? "
        "WHERE app_id = ? AND key_hash = ? AND revoked_at IS NULL",
        (now_iso, app_id, row["api_key"]),
    )
    await db.execute(
        "INSERT INTO api_keys (id, key_hash, key_prefix, label, app_id, scopes, "
        "created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(uuid.uuid4()),
            new_hash,
            new_prefix,
            "default",
            app_id,
            '["emails:read","emails:write"]',
            created_by,
            now_iso,
        ),
    )
    await db.commit()
    return new_key


async def delete_app_record(app_id: str) -> dict | None:
    """Delete an app with its emails and keys. Returns its name and email count, or None."""
    db = await get_db()
    cursor = await db.execute("SELECT name FROM apps WHERE id = ?", (app_id,))
    app = await cursor.fetchone()
    if app is None:
        return None
    cursor = await db.execute("SELECT COUNT(*) as cnt FROM emails WHERE app_id = ?", (app_id,))
    email_count = (await cursor.fetchone())["cnt"]

    # Children first: the foreign keys have no CASCADE.
    await db.execute("DELETE FROM emails WHERE app_id = ?", (app_id,))
    await db.execute("DELETE FROM api_keys WHERE app_id = ?", (app_id,))
    await db.execute("DELETE FROM apps WHERE id = ?", (app_id,))
    await db.commit()
    return {"name": app["name"], "email_count": email_count}
