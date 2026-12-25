"""Prometheus metrics — GET /metrics. Counts and times only, never email content."""

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse

from seesee import __version__
from seesee.database import get_db
from seesee.dependencies import require_scope
from seesee.timezone import _parse_stored_iso

router = APIRouter(tags=["metrics"])


def _label(value: str) -> str:
    """Escape a label value. Statuses are free text chosen by the logging app."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _metric(name: str, text: str, samples: list[str]) -> list[str]:
    return [
        f"# HELP {name} {text}",
        f"# TYPE {name} gauge",
        *(f"{name}{sample}" for sample in samples),
    ]


@router.get(
    "/metrics",
    response_class=PlainTextResponse,
    dependencies=[Depends(require_scope("apps:read"))],
)
async def metrics() -> PlainTextResponse:
    """Metrics in the Prometheus text format.

    Everything is a gauge: retention deletes email, so the counts can go down.
    """
    db = await get_db()
    cursor = await db.execute(
        "SELECT a.slug, e.status, COUNT(*) AS n FROM emails e JOIN apps a ON a.id = e.app_id "
        "GROUP BY a.slug, e.status ORDER BY a.slug, e.status"
    )
    emails = [
        f'{{app="{_label(row["slug"])}",status="{_label(row["status"])}"}} {row["n"]}'
        for row in await cursor.fetchall()
    ]
    cursor = await db.execute("SELECT slug, last_activity_at FROM apps ORDER BY slug")
    apps = await cursor.fetchall()
    last_email = [
        f'{{app="{_label(row["slug"])}"}} {_parse_stored_iso(row["last_activity_at"]).timestamp():.0f}'
        for row in apps
        if row["last_activity_at"]
    ]
    cursor = await db.execute(
        "SELECT page_count * page_size AS size FROM pragma_page_count(), pragma_page_size()"
    )
    size = (await cursor.fetchone())["size"]
    lines = [
        *_metric("seesee_info", "Running version", [f'{{version="{__version__}"}} 1']),
        *_metric("seesee_apps", "Registered apps", [f" {len(apps)}"]),
        *_metric("seesee_emails", "Stored emails by app and status", emails),
        *_metric(
            "seesee_last_email_timestamp_seconds", "When an app last logged an email", last_email
        ),
        *_metric("seesee_database_size_bytes", "Size of the database", [f" {size}"]),
    ]
    return PlainTextResponse(
        "\n".join(lines) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8"
    )
