"""Email ingest routes — POST /api/v1/log and /api/v1/log/batch."""

import logging

from fastapi import APIRouter, Depends, status

from seesee.database import get_db
from seesee.dependencies import get_current_app
from seesee.models import (
    BatchLogError,
    BatchLogRequest,
    BatchLogResponse,
    EmailLogRequest,
    EmailLogResponse,
)
from seesee.store import insert_email
from seesee.timezone import utc_now

logger = logging.getLogger("seesee.ingest")

router = APIRouter(prefix="/api/v1", tags=["ingest"])


@router.post(
    "/log",
    response_model=EmailLogResponse,
    status_code=status.HTTP_201_CREATED,
)
async def log_email(
    email: EmailLogRequest,
    app: dict = Depends(get_current_app),  # noqa: B008
) -> EmailLogResponse:
    """Log a single email. Requires API key authentication."""
    db = await get_db()

    email_id = await insert_email(email, app, ingest_method="api")
    await db.commit()

    return EmailLogResponse(
        id=email_id,
        status="logged",
        created_at=utc_now(),
    )


@router.post(
    "/log/batch",
    response_model=BatchLogResponse,
    status_code=status.HTTP_201_CREATED,
)
async def log_email_batch(
    request: BatchLogRequest,
    app: dict = Depends(get_current_app),  # noqa: B008
) -> BatchLogResponse:
    """Log a batch of emails (max 100). Requires API key authentication."""
    db = await get_db()
    logged = 0
    errors: list[BatchLogError] = []

    for i, email in enumerate(request.emails):
        try:
            await insert_email(email, app, ingest_method="api")
            logged += 1
        except Exception as exc:
            logger.warning("Batch item %d failed: %s", i, exc)
            errors.append(BatchLogError(index=i, error=str(exc)))

    await db.commit()

    return BatchLogResponse(logged=logged, errors=errors)
