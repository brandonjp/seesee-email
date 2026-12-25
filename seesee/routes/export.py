"""Data export routes — GET /api/v1/export (GDPR right of access)."""

import csv
import io
import json
from collections.abc import AsyncGenerator, Iterable
from datetime import UTC, datetime

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from seesee import tracking
from seesee.database import get_db
from seesee.dependencies import require_admin
from seesee.models import ExportEmail, ExportResponse
from seesee.redaction import recipient_code

router = APIRouter(prefix="/api/v1", tags=["export"])

_EXPORT_BATCH = 200

_EXPORT_COLS = (
    "id, app_id, to_addresses, from_address, subject, body_preview, "
    "body_html, body_text, status, provider, ingest_method, logged_at, "
    "cc_addresses, bcc_addresses"
)

# CSV column headers and corresponding field names
_CSV_COLUMNS = [
    "id",
    "app_id",
    "to_addresses",
    "from_address",
    "subject",
    "body_preview",
    "body_html",
    "body_text",
    "status",
    "provider",
    "ingest_method",
    "logged_at",
    "cc_addresses",
    "bcc_addresses",
    "tracking",
]


def _parse_json_or_none(value: str | None) -> list | None:
    """Parse a JSON string from SQLite, returning None if empty."""
    if value is None:
        return None
    return json.loads(value)


async def _rows_to_export_emails(rows: Iterable[aiosqlite.Row]) -> list[ExportEmail]:
    """Convert database rows to ExportEmails, with tracking records where they exist."""
    emails = [_row_to_export_email(dict(row)) for row in rows]
    for start in range(0, len(emails), _EXPORT_BATCH):
        batch = emails[start : start + _EXPORT_BATCH]
        records = await tracking.load([email.id for email in batch])
        for email in batch:
            email.tracking = records.get(email.id)
    return emails


def _row_to_export_email(row: dict) -> ExportEmail:
    """Convert a database row to an ExportEmail."""
    return ExportEmail(
        id=row["id"],
        app_id=row["app_id"],
        to_addresses=json.loads(row["to_addresses"]),
        from_address=row["from_address"],
        subject=row["subject"],
        body_preview=row["body_preview"],
        body_html=row["body_html"],
        body_text=row["body_text"],
        status=row["status"],
        provider=row["provider"],
        ingest_method=row["ingest_method"],
        logged_at=row["logged_at"],
        cc_addresses=_parse_json_or_none(row["cc_addresses"]),
        bcc_addresses=_parse_json_or_none(row["bcc_addresses"]),
    )


def _wants_csv(request: Request, format_param: str | None) -> bool:
    """Determine if the client wants CSV output."""
    if format_param and format_param.lower() == "csv":
        return True
    accept = request.headers.get("accept", "")
    return "text/csv" in accept


def _csv_cell(value: str) -> str:
    """Defuse a cell a spreadsheet would run as a formula. Email content is untrusted."""
    starts = ("=", "+", "-", "@", "\t", "\r", "\n", "＝", "＋", "－", "＠")
    return f"'{value}" if value.startswith(starts) else value


def _csv_rows(emails: list[ExportEmail], header: bool = True) -> str:
    """Build CSV text from export emails."""
    output = io.StringIO()
    writer = csv.writer(output)
    if header:
        writer.writerow(_CSV_COLUMNS)
    for email in emails:
        writer.writerow(
            _csv_cell(cell)
            for cell in [
                email.id,
                email.app_id,
                json.dumps(email.to_addresses),
                email.from_address,
                email.subject,
                email.body_preview or "",
                email.body_html or "",
                email.body_text or "",
                email.status,
                email.provider or "",
                email.ingest_method,
                str(email.logged_at),
                json.dumps(email.cc_addresses) if email.cc_addresses else "",
                json.dumps(email.bcc_addresses) if email.bcc_addresses else "",
                email.tracking.model_dump_json() if email.tracking else "",
            ]
        )
    return output.getvalue()


async def stream_search_export(
    db, where_clause: str, params: list[str], order_by: str, as_csv: bool
) -> AsyncGenerator[str, None]:
    """Yield the emails matching a prepared WHERE clause as one CSV or JSON document.

    Ids are read first and bodies in batches, so a large export neither holds every
    body in memory nor shifts while new email arrives.
    """
    cursor = await db.execute(
        f"SELECT id FROM emails {where_clause} ORDER BY {order_by}",  # noqa: S608
        params,
    )
    ids = [row["id"] for row in await cursor.fetchall()]
    if as_csv:
        yield _csv_rows([])
    else:
        exported_at = json.dumps(datetime.now(UTC).isoformat())
        yield f'{{"total": {len(ids)}, "exported_at": {exported_at}, "emails": ['
    first = True
    for start in range(0, len(ids), _EXPORT_BATCH):
        batch = ids[start : start + _EXPORT_BATCH]
        placeholders = ",".join("?" for _ in batch)
        cursor = await db.execute(
            f"SELECT {_EXPORT_COLS} FROM emails WHERE id IN ({placeholders})",  # noqa: S608
            batch,
        )
        by_id = {email.id: email for email in await _rows_to_export_emails(await cursor.fetchall())}
        emails = [by_id[email_id] for email_id in batch if email_id in by_id]
        if as_csv:
            yield _csv_rows(emails, header=False)
            continue
        for email in emails:
            yield ("" if first else ",") + email.model_dump_json()
            first = False
    if not as_csv:
        yield "]}"


@router.get(
    "/export",
    response_model=ExportResponse,
    dependencies=[Depends(require_admin)],
)
async def export_recipient_data(
    request: Request,
    recipient: str = Query(..., description="Recipient email address to export data for"),
    format: str | None = Query(None, description="Response format: json (default) or csv"),
) -> ExportResponse | StreamingResponse:
    """Export all emails associated with a recipient address (GDPR Article 15).

    Searches to_addresses, cc_addresses, and bcc_addresses fields for the
    given recipient email. Returns all matching emails with metadata and body
    content.

    Supports JSON (default) and CSV output via the `format` query parameter
    or the `Accept: text/csv` header.
    """
    db = await get_db()

    # Validate recipient is a non-empty email-like string
    recipient = recipient.strip().lower()
    if not recipient or "@" not in recipient:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A valid recipient email address is required",
        )

    # The three fields hold JSON arrays: match the address as a whole entry, bare or as
    # "Name <address>", or its stand-in if recipients were redacted. LIKE wildcards in
    # the address are escaped; otherwise "_" would match other people's addresses.
    stored = json.dumps(recipient)[1:-1]
    escaped = stored.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    patterns = [f'%"{escaped}"%', f'%<{escaped}>"%', f'%"{await recipient_code(recipient)}"%']
    fields = ("to_addresses", "cc_addresses", "bcc_addresses")
    condition = " OR ".join(
        f"lower({name}) LIKE ? ESCAPE '\\'" for name in fields for _ in patterns
    )
    cursor = await db.execute(
        f"SELECT {_EXPORT_COLS} FROM emails WHERE {condition} "  # noqa: S608
        "ORDER BY logged_at ASC",
        patterns * len(fields),
    )
    rows = await cursor.fetchall()

    emails = await _rows_to_export_emails(rows)

    if _wants_csv(request, format):
        csv_content = _csv_rows(emails)
        return StreamingResponse(
            iter([csv_content]),
            media_type="text/csv",
            headers={
                "Content-Disposition": f'attachment; filename="export-{recipient}.csv"',
            },
        )

    return ExportResponse(
        recipient=recipient,
        total=len(emails),
        exported_at=datetime.now(UTC),
        emails=emails,
    )
