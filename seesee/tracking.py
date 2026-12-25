"""Optional open and click records.

SeeSee never adds a tracking pixel, rewrites a link, or redirects anybody. If the email
provider already tracks opens and clicks, and the operator turns this on for an app,
SeeSee records what the provider's verified webhook reports. It is off by default.

Recorded: counts, first and last times, and up to 20 clicked links without anything that
could identify a person or act as a secret. Never recorded: IP address, user agent, location.
"""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from seesee.database import get_db
from seesee.models import EmailTracking
from seesee.timezone import _parse_stored_iso, utc_iso, utc_now_iso

MAX_LINKS = 20
_MAX_LINK_LENGTH = 300

_KINDS = {
    "resend": {"email.opened": "open", "email.clicked": "click"},
    "sendgrid": {"open": "open", "click": "click"},
}
# A path segment that may be a token, id, or address: long with a digit, very long, or with @
_SECRET_SEGMENT = re.compile(r"(?=.*\d)[\w.~=%-]{16,}|[\w.~=%-]{40,}|.*@.*")


@dataclass(frozen=True)
class TrackingEvent:
    """One open or click, reduced to what SeeSee is willing to store."""

    kind: str
    at: str
    link: str | None = None
    automatic: bool = False


def clean_link(url: object) -> str | None:
    """Reduce a clicked URL to scheme, host, and path without credentials or tokens."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    path = "/".join(
        "…" if _SECRET_SEGMENT.fullmatch(unquote(segment)) else segment
        for segment in parts.path.split("/")
    )
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{path}"[:_MAX_LINK_LENGTH]


def _event_time(value: object) -> str:
    """Read a provider timestamp (Unix seconds or ISO 8601); now if it is unusable."""
    try:
        if isinstance(value, str) and not value.isdigit():
            return utc_iso(_parse_stored_iso(value))
        return utc_iso(datetime.fromtimestamp(int(value), UTC))
    except (ValueError, TypeError, OverflowError, OSError):
        return utc_now_iso()


def parse_event(provider: str, event: dict) -> TrackingEvent | None:
    """Return the open or click in a provider event, or None for any other event."""
    name = event.get("type") if provider == "resend" else event.get("event")
    kind = _KINDS[provider].get(name) if isinstance(name, str) else None
    if kind is None:
        return None
    if provider == "sendgrid":
        return TrackingEvent(
            kind,
            _event_time(event.get("timestamp")),
            clean_link(event.get("url")),
            automatic=event.get("sg_machine_open") is True,
        )
    data = event.get("data")
    click = data.get("click") if isinstance(data, dict) else None
    click = click if isinstance(click, dict) else {}
    at = click.get("timestamp") or event.get("created_at")
    return TrackingEvent(kind, _event_time(at), clean_link(click.get("link")))


async def is_enabled(email_id: str) -> bool:
    """Whether the app that logged this email records opens and clicks."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT a.track_engagement FROM emails e JOIN apps a ON a.id = e.app_id WHERE e.id = ?",
        (email_id,),
    )
    row = await cursor.fetchone()
    return bool(row and row["track_engagement"])


async def record(email_id: str, event: TrackingEvent) -> None:
    """Add one event to an email's record. The caller has checked is_enabled()."""
    db = await get_db()
    await db.execute("INSERT OR IGNORE INTO email_tracking (email_id) VALUES (?)", (email_id,))
    if event.kind == "open" and event.automatic:
        await db.execute(
            "UPDATE email_tracking SET automatic_open_count = automatic_open_count + 1 "
            "WHERE email_id = ?",
            (email_id,),
        )
    elif event.kind == "open":
        await db.execute(
            "UPDATE email_tracking SET open_count = open_count + 1, "
            "first_opened_at = MIN(COALESCE(first_opened_at, ?), ?), "
            "last_opened_at = MAX(COALESCE(last_opened_at, ?), ?) WHERE email_id = ?",
            (*[event.at] * 4, email_id),
        )
    else:
        cursor = await db.execute(
            "SELECT clicked_links FROM email_tracking WHERE email_id = ?", (email_id,)
        )
        links = json.loads((await cursor.fetchone())["clicked_links"])
        if event.link and event.link not in links and len(links) < MAX_LINKS:
            links.append(event.link)
        await db.execute(
            "UPDATE email_tracking SET click_count = click_count + 1, clicked_links = ?, "
            "first_clicked_at = MIN(COALESCE(first_clicked_at, ?), ?), "
            "last_clicked_at = MAX(COALESCE(last_clicked_at, ?), ?) WHERE email_id = ?",
            (json.dumps(links), *[event.at] * 4, email_id),
        )
    await db.commit()


async def load(email_ids: list[str]) -> dict[str, EmailTracking]:
    """Return the records that exist for these emails, by email id."""
    db = await get_db()
    marks = ",".join("?" for _ in email_ids)
    cursor = await db.execute(
        f"SELECT * FROM email_tracking WHERE email_id IN ({marks})",  # noqa: S608
        email_ids,
    )
    return {
        row["email_id"]: EmailTracking(
            **{**dict(row), "clicked_links": json.loads(row["clicked_links"])}
        )
        for row in await cursor.fetchall()
    }


async def app_has_records(app_id: str) -> bool:
    """Whether any email of this app has an open or click record."""
    db = await get_db()
    cursor = await db.execute(
        "SELECT 1 FROM email_tracking t JOIN emails e ON e.id = t.email_id "
        "WHERE e.app_id = ? LIMIT 1",
        (app_id,),
    )
    return await cursor.fetchone() is not None


async def clear_app(app_id: str) -> int:
    """Delete every open and click record of an app. Returns how many emails had one."""
    db = await get_db()
    cursor = await db.execute(
        "DELETE FROM email_tracking WHERE email_id IN (SELECT id FROM emails WHERE app_id = ?)",
        (app_id,),
    )
    await db.commit()
    return cursor.rowcount
