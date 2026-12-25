"""The email search filters shared by the REST API, the web UI, export, and bulk delete.

One builder, so that what a delete or an export covers is always what the list showed.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo

from seesee.redaction import recipient_code
from seesee.search import normalize_fts_query
from seesee.timezone import _parse_stored_iso, utc_iso

_DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")
_ADDRESS = re.compile(r"[^\s\"@<>]+@[^\s\"@<>]+\.[^\s\"@<>]+")
# An unescaped "+" in a query string arrives as a space: "...T10:00:00 02:00".
_LOST_PLUS = re.compile(r"(T\d{2}:\d{2}\S*) (\d{2}:\d{2})$")


@dataclass(frozen=True)
class EmailFilters:
    """Raw filter values as the caller supplied them. Empty means "not set"."""

    q: str = ""
    app_id: str = ""
    status: str = ""
    provider: str = ""
    date_from: str = ""
    date_to: str = ""

    def active(self) -> dict[str, str]:
        """Return only the filters that are set."""
        return {name: value for name, value in vars(self).items() if value}


def _bound(value: str, tz: tzinfo, *, end: bool) -> tuple[str, str]:
    """Return (operator, UTC timestamp) for one end of a date range.

    A bare date means that whole day in `tz`, so an end date is inclusive.
    """
    value = value.strip()
    try:
        if _DATE_ONLY.fullmatch(value):
            day = datetime.fromisoformat(value).replace(tzinfo=tz)
            return ("<", utc_iso(day + timedelta(days=1))) if end else (">=", utc_iso(day))
        moment = utc_iso(_parse_stored_iso(_LOST_PLUS.sub(r"\1+\2", value)))
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"Not a valid date: {value!r}. Use YYYY-MM-DD or ISO 8601.") from exc
    return ("<=" if end else ">=", moment)


async def build_where(db, filters: EmailFilters, tz: tzinfo = UTC) -> tuple[str, list[str]]:
    """Return a WHERE clause ('' if no filter is set) for the emails table, and its values.

    The clause contains only literals from this function; every value is bound.
    Raises ValueError for a date that cannot be read.
    """
    conditions: list[str] = []
    params: list[str] = []
    if filters.q:
        if _ADDRESS.fullmatch(filters.q.strip()):
            # One address: its words in order, or its stand-in if recipients are redacted
            address = filters.q.strip()
            match = f'"{address}" OR "{await recipient_code(address)}"'
        else:
            match = await normalize_fts_query(db, filters.q)
        if match is None:
            # Nothing searchable: match no rows. Dropping the condition instead
            # would list, export, or delete every email.
            conditions.append("1 = 0")
        else:
            conditions.append(
                "emails.rowid IN (SELECT rowid FROM emails_fts WHERE emails_fts MATCH ?)"
            )
            params.append(match)
    for column in ("app_id", "status", "provider"):
        value = getattr(filters, column)
        if value:
            conditions.append(f"emails.{column} = ?")
            params.append(value)
    for value, end in ((filters.date_from, False), (filters.date_to, True)):
        if value:
            operator, moment = _bound(value, tz, end=end)
            conditions.append(f"emails.logged_at {operator} ?")
            params.append(moment)
    return ("WHERE " + " AND ".join(conditions) if conditions else "", params)
