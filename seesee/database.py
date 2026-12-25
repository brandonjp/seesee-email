"""SQLite database setup, schema creation, FTS5 indexing, and migrations.

Uses aiosqlite for async access. WAL mode is enabled for concurrent reads.
All queries must use parameterized values — never string-format SQL.
"""

import logging
import pathlib
import time

import aiosqlite

from seesee.config import settings

logger = logging.getLogger("seesee")

_db: aiosqlite.Connection | None = None
_startup_time: float = 0.0

SCHEMA_VERSION = 8

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS apps (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT NOT NULL UNIQUE,
    api_key TEXT NOT NULL,
    key_prefix TEXT,
    smtp_username TEXT,
    smtp_password TEXT,
    body_storage_mode TEXT NOT NULL DEFAULT 'full',
    retention_max_count INTEGER,
    retention_max_age_days INTEGER,
    retention_degrade_to_text_days INTEGER,
    retention_degrade_to_preview_days INTEGER,
    created_at DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    last_activity_at DATETIME,
    track_engagement INTEGER NOT NULL DEFAULT 0,
    redact TEXT NOT NULL DEFAULT '',
    quiet_alert_hours INTEGER,
    quiet_alerted_at DATETIME,
    check_unsubscribe INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_apps_key_prefix ON apps(key_prefix);

CREATE TABLE IF NOT EXISTS emails (
    id TEXT PRIMARY KEY,
    app_id TEXT NOT NULL REFERENCES apps(id),
    to_addresses TEXT NOT NULL,
    from_address TEXT NOT NULL,
    subject TEXT NOT NULL,
    body_html TEXT,
    body_text TEXT,
    body_preview TEXT,
    body_size_bytes INTEGER DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'sent',
    provider TEXT,
    provider_message_id TEXT,
    error_message TEXT,
    metadata TEXT,
    cc_addresses TEXT,
    bcc_addresses TEXT,
    reply_to TEXT,
    tags TEXT,
    ingest_method TEXT NOT NULL DEFAULT 'api',
    logged_at DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    created_at DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    body_degraded_at DATETIME
);

CREATE INDEX IF NOT EXISTS idx_emails_app_id ON emails(app_id);
CREATE INDEX IF NOT EXISTS idx_emails_status ON emails(status);
CREATE INDEX IF NOT EXISTS idx_emails_logged_at ON emails(logged_at);
CREATE INDEX IF NOT EXISTS idx_emails_created_at ON emails(created_at);
CREATE INDEX IF NOT EXISTS idx_emails_provider_message_id ON emails(provider_message_id);

CREATE VIRTUAL TABLE IF NOT EXISTS emails_fts USING fts5(
    subject,
    body_text,
    body_preview,
    to_addresses,
    from_address,
    error_message,
    content='emails',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS emails_ai AFTER INSERT ON emails BEGIN
    INSERT INTO emails_fts(rowid, subject, body_text, body_preview, to_addresses, from_address, error_message)
    VALUES (NEW.rowid, NEW.subject, NEW.body_text, NEW.body_preview, NEW.to_addresses, NEW.from_address, NEW.error_message);
END;

CREATE TRIGGER IF NOT EXISTS emails_ad AFTER DELETE ON emails BEGIN
    INSERT INTO emails_fts(emails_fts, rowid, subject, body_text, body_preview, to_addresses, from_address, error_message)
    VALUES ('delete', OLD.rowid, OLD.subject, OLD.body_text, OLD.body_preview, OLD.to_addresses, OLD.from_address, OLD.error_message);
END;

CREATE TRIGGER IF NOT EXISTS emails_au AFTER UPDATE ON emails BEGIN
    INSERT INTO emails_fts(emails_fts, rowid, subject, body_text, body_preview, to_addresses, from_address, error_message)
    VALUES ('delete', OLD.rowid, OLD.subject, OLD.body_text, OLD.body_preview, OLD.to_addresses, OLD.from_address, OLD.error_message);
    INSERT INTO emails_fts(rowid, subject, body_text, body_preview, to_addresses, from_address, error_message)
    VALUES (NEW.rowid, NEW.subject, NEW.body_text, NEW.body_preview, NEW.to_addresses, NEW.from_address, NEW.error_message);
END;

CREATE TABLE IF NOT EXISTS email_tracking (
    email_id             TEXT PRIMARY KEY REFERENCES emails(id) ON DELETE CASCADE,
    open_count           INTEGER NOT NULL DEFAULT 0,
    automatic_open_count INTEGER NOT NULL DEFAULT 0,
    first_opened_at      DATETIME,
    last_opened_at       DATETIME,
    click_count          INTEGER NOT NULL DEFAULT 0,
    first_clicked_at     DATETIME,
    last_clicked_at      DATETIME,
    clicked_links        TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS users (
    id              TEXT PRIMARY KEY,
    username        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash   TEXT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('viewer', 'admin')),
    session_version INTEGER NOT NULL DEFAULT 1,
    created_at      DATETIME NOT NULL,
    last_login_at   DATETIME
);

CREATE TABLE IF NOT EXISTS api_keys (
    id           TEXT PRIMARY KEY,
    key_hash     TEXT NOT NULL,
    key_prefix   TEXT NOT NULL,
    label        TEXT NOT NULL,
    app_id       TEXT REFERENCES apps(id),
    scopes       TEXT NOT NULL,
    created_by   TEXT NOT NULL,
    expires_at   DATETIME,
    last_used_at DATETIME,
    revoked_at   DATETIME,
    created_at   DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_api_keys_key_prefix ON api_keys(key_prefix);
CREATE INDEX IF NOT EXISTS idx_api_keys_app_id ON api_keys(app_id);
"""


async def get_db() -> aiosqlite.Connection:
    """Get the database connection, initializing if needed."""
    global _db
    if _db is None:
        await init_db()
    assert _db is not None
    return _db


async def init_db() -> None:
    """Initialize the database connection and create schema."""
    global _db, _startup_time

    db_path = pathlib.Path(settings.db_path)
    db_existed = db_path.exists()
    db_size_before = db_path.stat().st_size if db_existed else 0

    _db = await aiosqlite.connect(settings.db_path)
    _db.row_factory = aiosqlite.Row
    await _db.execute("PRAGMA journal_mode=WAL")
    await _db.execute("PRAGMA foreign_keys=ON")
    await _db.executescript(SCHEMA_SQL)
    await _db.execute(
        "INSERT OR IGNORE INTO metadata (key, value) VALUES (?, ?)",
        ("schema_version", str(SCHEMA_VERSION)),
    )
    await _db.commit()

    # --- Migrations ---
    await _run_migrations()

    _startup_time = time.monotonic()

    # --- Persistence diagnostics ---
    db_size_after = db_path.stat().st_size if db_path.exists() else 0

    cursor = await _db.execute("SELECT COUNT(*) FROM apps")
    app_count = (await cursor.fetchone())[0]

    cursor = await _db.execute("SELECT COUNT(*) FROM emails")
    email_count = (await cursor.fetchone())[0]

    mount_info = _get_mount_info(str(db_path.parent))

    logger.info("--- SeeSee Persistence Diagnostics ---")
    logger.info("Database path: %s", settings.db_path)
    logger.info(
        "Database file: %s (size before init: %d bytes, after: %d bytes)",
        "EXISTING" if db_existed else "NEW",
        db_size_before,
        db_size_after,
    )
    logger.info("Data: %d apps, %d emails", app_count, email_count)
    logger.info("Mount info for %s: %s", db_path.parent, mount_info)

    if not db_existed or app_count == 0:
        logger.warning(
            "DATABASE APPEARS FRESHLY CREATED (0 apps). "
            "If you expected existing data, your volume may not be persisting "
            "across deploys. Check your Coolify Storages configuration or "
            "docker-compose volume mounts."
        )

    logger.info("--- End Persistence Diagnostics ---")


async def _add_columns(table: str, columns: dict[str, str]) -> None:
    """Add the columns a table does not have yet. Names and types are literals."""
    assert _db is not None
    cursor = await _db.execute(f"PRAGMA table_info({table})")
    existing = {row[1] for row in await cursor.fetchall()}
    for name, definition in columns.items():
        if name not in existing:
            await _db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    await _db.commit()


async def _run_migrations() -> None:
    """Run schema migrations based on current version."""
    assert _db is not None
    cursor = await _db.execute("SELECT value FROM metadata WHERE key = 'schema_version'")
    row = await cursor.fetchone()
    current_version = int(row[0]) if row else 1

    if current_version < 2:
        # Add body degradation override columns to apps table
        cursor = await _db.execute("PRAGMA table_info(apps)")
        columns = {row[1] for row in await cursor.fetchall()}
        if "retention_degrade_to_text_days" not in columns:
            await _db.execute("ALTER TABLE apps ADD COLUMN retention_degrade_to_text_days INTEGER")
        if "retention_degrade_to_preview_days" not in columns:
            await _db.execute(
                "ALTER TABLE apps ADD COLUMN retention_degrade_to_preview_days INTEGER"
            )
        current_version = 2
        await _db.commit()
        logger.info("Database migrated to schema version 2")

    if current_version < 3:
        # Add body_degraded_at audit column to emails table
        cursor = await _db.execute("PRAGMA table_info(emails)")
        columns = {row[1] for row in await cursor.fetchall()}
        if "body_degraded_at" not in columns:
            await _db.execute("ALTER TABLE emails ADD COLUMN body_degraded_at DATETIME")
        current_version = 3
        await _db.commit()
        logger.info("Database migrated to schema version 3")

    if current_version < 4:
        # Backfill one api_keys row per existing app. Single INSERT..SELECT:
        # idempotent (NOT EXISTS) and atomic under SQLite's writer lock, so a
        # deploy-overlap re-run can neither duplicate nor interleave.
        await _db.execute(
            """INSERT INTO api_keys
                   (id, key_hash, key_prefix, label, app_id, scopes, created_by, created_at)
               SELECT lower(hex(randomblob(16))), a.api_key, COALESCE(a.key_prefix, ''),
                      'default', a.id, '["emails:read","emails:write"]', 'migration',
                      a.created_at
               FROM apps a
               WHERE NOT EXISTS (SELECT 1 FROM api_keys k WHERE k.app_id = a.id)"""
        )
        current_version = 4
        await _db.commit()
        logger.info("Database migrated to schema version 4")

    if current_version < 5:
        # From here on, only additions: an older SeeSee still runs on the newer
        # database, so going back to the previous image needs no restore.
        await _add_columns("apps", {"track_engagement": "INTEGER NOT NULL DEFAULT 0"})
        logger.info("Database migrated to schema version 5")

    if current_version < 6:
        await _add_columns("apps", {"redact": "TEXT NOT NULL DEFAULT ''"})
        logger.info("Database migrated to schema version 6")

    if current_version < 7:
        await _add_columns(
            "apps",
            {
                "quiet_alert_hours": "INTEGER",
                "quiet_alerted_at": "DATETIME",
                "check_unsubscribe": "INTEGER NOT NULL DEFAULT 0",
            },
        )
        logger.info("Database migrated to schema version 7")

    await _db.execute(
        "UPDATE metadata SET value = ? WHERE key = 'schema_version'",
        (str(SCHEMA_VERSION),),
    )
    await _db.commit()


def get_startup_time() -> float:
    """Return the monotonic timestamp recorded at startup."""
    return _startup_time


def _get_mount_info(directory: str) -> str:
    """Check /proc/mounts to determine what filesystem a directory is on.

    Returns a human-readable string describing the mount, or a fallback
    message on non-Linux systems.
    """
    proc_mounts = pathlib.Path("/proc/mounts")
    if not proc_mounts.exists():
        return "(/proc/mounts not available)"

    try:
        mounts_text = proc_mounts.read_text()
        best_match = ""
        best_line = ""
        for line in mounts_text.strip().splitlines():
            parts = line.split()
            if len(parts) >= 4:
                mount_point = parts[1]
                if directory.startswith(mount_point) and len(mount_point) > len(best_match):
                    best_match = mount_point
                    best_line = line
        if best_line:
            parts = best_line.split()
            return f"device={parts[0]} mount={parts[1]} fstype={parts[2]}"
        return "(no matching mount found)"
    except Exception as e:
        return f"(error reading /proc/mounts: {e})"


async def close_db() -> None:
    """Close the database connection."""
    global _db
    if _db is not None:
        await _db.close()
        _db = None
