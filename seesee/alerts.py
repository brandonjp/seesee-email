"""Alerts for apps that stopped logging email. Off until an app gets a time limit."""

import logging

import httpx

from seesee.config import settings
from seesee.database import get_db
from seesee.insights import quiet_cutoff
from seesee.timezone import utc_now_iso

logger = logging.getLogger("seesee.alerts")
# httpx logs the full URL of every request at INFO, and a webhook URL is often a secret
logging.getLogger("httpx").setLevel(logging.WARNING)


async def _post(url: str, payload: dict) -> None:
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        (await client.post(url, json=payload)).raise_for_status()


async def check_quiet_apps() -> None:
    """Alert once for each app that has been quiet for longer than its own limit.

    The message names the app and the time, never an address or a subject. It is marked
    as sent only when the webhook accepted it, so a failed one is tried at the next check.
    """
    db = await get_db()
    cursor = await db.execute(
        "SELECT id, name, quiet_alert_hours, quiet_alerted_at, last_activity_at, "
        "COALESCE(last_activity_at, created_at) AS since FROM apps WHERE quiet_alert_hours > 0"
    )
    for app in await cursor.fetchall():
        hours = app["quiet_alert_hours"]
        if app["since"] >= quiet_cutoff(hours):
            continue
        if app["quiet_alerted_at"] and app["quiet_alerted_at"] >= app["since"]:
            continue  # already told them about this quiet spell
        text = f"SeeSee: {app['name']} has not logged an email for more than {hours} hours."
        logger.warning("%s", text)
        if settings.alert_webhook_url:
            try:
                await _post(
                    settings.alert_webhook_url,
                    {
                        "text": text,
                        "event": "app_quiet",
                        "app_id": app["id"],
                        "app_name": app["name"],
                        "last_email_at": app["last_activity_at"],
                        "url": f"{settings.base_url}/apps/{app['id']}",
                    },
                )
            except httpx.HTTPError as exc:
                # The URL itself is often a secret, so only name the kind of failure
                logger.warning("Alert webhook failed (%s); will retry", type(exc).__name__)
                continue
        await db.execute(
            "UPDATE apps SET quiet_alerted_at = ? WHERE id = ?", (utc_now_iso(), app["id"])
        )
        await db.commit()
