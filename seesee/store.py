"""The one place that writes an email row, for REST, batch, and SMTP ingest."""

import json
import uuid

from seesee.database import get_db
from seesee.helpers import apply_body_storage_mode
from seesee.models import EmailLogRequest
from seesee.redaction import redact_email
from seesee.timezone import utc_iso, utc_now_iso


def _json_or_none(value: list | dict | None) -> str | None:
    return json.dumps(value) if value else None


async def insert_email(
    email: EmailLogRequest, app: dict, *, ingest_method: str, body_size_bytes: int | None = None
) -> str:
    """Store one email for an app and mark the app active. The caller commits.

    A refused row still opens a transaction, so that is closed before raising: left open,
    it would lock every other connection out of writing, SMTP sign-in included.

    `body_size_bytes` overrides the size measured from the bodies (SMTP counts the
    whole message). Returns the new email id.
    """
    db = await get_db()
    email = await redact_email(email, app)
    email_id = str(uuid.uuid4())
    now_iso = utc_now_iso()
    body_html, body_text, body_preview, measured_size = apply_body_storage_mode(
        email.body_html, email.body_text, app["body_storage_mode"]
    )
    try:
        await db.execute(
            """INSERT INTO emails (
                id, app_id, to_addresses, from_address, subject,
                body_html, body_text, body_preview, body_size_bytes,
                status, provider, provider_message_id, error_message,
                metadata, cc_addresses, bcc_addresses, reply_to, tags,
                ingest_method, logged_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                email_id,
                app["id"],
                json.dumps(email.to),
                email.from_address,
                email.subject,
                body_html,
                body_text,
                body_preview,
                measured_size if body_size_bytes is None else body_size_bytes,
                email.status,
                email.provider,
                email.provider_message_id,
                email.error_message,
                _json_or_none(email.metadata),
                _json_or_none(email.cc),
                _json_or_none(email.bcc),
                email.reply_to,
                _json_or_none(email.tags),
                ingest_method,
                utc_iso(email.logged_at) if email.logged_at else now_iso,
                now_iso,
            ),
        )
        await db.execute("UPDATE apps SET last_activity_at = ? WHERE id = ?", (now_iso, app["id"]))
    except Exception:
        await db.commit()
        raise
    return email_id
