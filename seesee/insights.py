"""Hints for the dashboard, worked out from the email of the last 7 days."""

from datetime import timedelta
from urllib.parse import urlencode

import aiosqlite

from seesee.config import settings
from seesee.database import get_db
from seesee.timezone import display_now, utc_cutoff_iso, utc_iso, utc_now

WINDOW_DAYS = 7
DUPLICATE_MINUTES = 10
_BAD_STATUSES = ("failed", "bounced", "dropped", "complained")
_MIN_BAD = 3
_MIN_BAD_RATE = 0.05
# Quiet without a limit of its own: was busy in the last month, then nothing for a week
_BUSY_COUNT = 10


def _plural(count: int, word: str = "email") -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def quiet_cutoff(hours: int) -> str:
    """Return the UTC time before which a last email counts as "too long ago"."""
    return utc_iso(utc_now() - timedelta(hours=hours))


async def find() -> list[dict]:
    """Return what needs attention, most serious first.

    Reads a week of email, which takes seconds on a large log. That runs on a connection of
    its own: on the shared one, every app that logs an email would wait for it.
    """
    await get_db()  # creates the database on first use
    async with aiosqlite.connect(settings.db_path) as db:
        db.row_factory = aiosqlite.Row
        return await _find(db)


async def _find(db: aiosqlite.Connection) -> list[dict]:
    since = utc_cutoff_iso(WINDOW_DAYS)
    from_day = (display_now() - timedelta(days=WINDOW_DAYS)).date().isoformat()
    found: list[dict] = []

    def add(kind: str, row, text: str, count: int = 0, url: str = "") -> None:
        found.append(
            {
                "kind": kind,
                "app_id": row["id"],
                "app_name": row["name"],
                "text": text,
                "count": count,
                "url": url or f"/apps/{row['id']}",
            }
        )

    marks = ",".join("?" for _ in _BAD_STATUSES)
    cursor = await db.execute(
        f"SELECT a.id, a.name, COUNT(*) AS total, SUM(e.status IN ({marks})) AS bad, "  # noqa: S608
        "SUM(e.body_html IS NOT NULL AND e.body_text IS NULL) AS no_text, "
        "SUM(a.check_unsubscribe AND COALESCE(e.body_html, e.body_text) IS NOT NULL "
        "AND lower(COALESCE(e.body_html, '') || COALESCE(e.body_text, '')) NOT LIKE '%unsubscribe%' "
        "AND lower(COALESCE(e.body_html, '') || COALESCE(e.body_text, '')) NOT LIKE '%opt out%' "
        "AND lower(COALESCE(e.body_html, '') || COALESCE(e.body_text, '')) NOT LIKE '%preferences%'"
        ") AS no_unsubscribe "
        "FROM emails e JOIN apps a ON a.id = e.app_id WHERE e.logged_at >= ? GROUP BY a.id",
        (*_BAD_STATUSES, since),
    )
    recent = await cursor.fetchall()
    for row in recent:
        if row["bad"] >= _MIN_BAD and row["bad"] / row["total"] >= _MIN_BAD_RATE:
            share = round(100 * row["bad"] / row["total"])
            add(
                "failing",
                row,
                f"{row['bad']} of {_plural(row['total'])} failed, bounced, or drew a complaint "
                f"({share}%)",
                row["bad"],
                "/emails?" + urlencode({"app_id": row["id"], "date_from": from_day}),
            )

    cursor = await db.execute(
        "SELECT a.*, (SELECT COUNT(*) FROM emails e WHERE e.app_id = a.id AND e.logged_at >= ?) "
        "AS month_count FROM apps a",
        (utc_cutoff_iso(30),),
    )
    for row in await cursor.fetchall():
        last = row["last_activity_at"]
        limit = row["quiet_alert_hours"]
        if last is None:
            if row["created_at"] < utc_cutoff_iso(1):
                add("never_sent", row, "has not logged any email yet")
        elif limit and last < quiet_cutoff(limit):
            add("quiet", row, f"has logged nothing for more than {_plural(limit, 'hour')}")
        elif not limit and last < since and row["month_count"] >= _BUSY_COUNT:
            add("quiet", row, f"has logged nothing for {WINDOW_DAYS} days, and was active before")

    cursor = await db.execute(
        "SELECT a.id, a.name, COUNT(*) AS n, MAX(d.logged_at) AS latest, d.email_id FROM ("
        "  SELECT id AS email_id, app_id, logged_at, "
        "  LAG(logged_at) OVER (PARTITION BY app_id, to_addresses, subject ORDER BY logged_at) "
        "  AS previous FROM emails WHERE logged_at >= ?"
        ") d JOIN apps a ON a.id = d.app_id "
        "WHERE (julianday(d.logged_at) - julianday(d.previous)) * 1440 <= ? GROUP BY a.id",
        (since, DUPLICATE_MINUTES),
    )
    for row in await cursor.fetchall():
        text = (
            f"{_plural(row['n'])} may be a duplicate: same recipient and subject "
            f"within {DUPLICATE_MINUTES} minutes"
        )
        add("duplicate", row, text, row["n"], f"/emails/{row['email_id']}")

    for row in recent:
        if row["no_unsubscribe"]:
            text = f"{_plural(row['no_unsubscribe'])} without an unsubscribe link"
            add("no_unsubscribe", row, text, row["no_unsubscribe"])
    for row in recent:
        if row["no_text"]:
            text = f"{_plural(row['no_text'])} with HTML but no plain-text version"
            add("no_text", row, text, row["no_text"])
    return found
