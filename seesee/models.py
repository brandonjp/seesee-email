"""Pydantic models for SeeSee API request and response validation."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field

# ---------------------------------------------------------------------------
# Ingest models
# ---------------------------------------------------------------------------


class EmailLogRequest(BaseModel):
    """Request body for POST /api/v1/log."""

    to: list[str] = Field(..., min_length=1, description="Recipient addresses")
    from_address: str = Field(..., alias="from", description="Sender address")
    subject: str = Field(..., min_length=1, description="Email subject")
    body_html: str | None = None
    body_text: str | None = None
    status: str = "sent"
    provider: str | None = None
    provider_message_id: str | None = None
    error_message: str | None = None
    metadata: dict | None = None
    cc: list[str] | None = None
    bcc: list[str] | None = None
    reply_to: str | None = None
    tags: list[str] | None = None
    logged_at: datetime | None = None

    model_config = {"populate_by_name": True}


class EmailLogResponse(BaseModel):
    """Response body for POST /api/v1/log."""

    id: str
    status: str = "logged"
    created_at: datetime


class BatchLogRequest(BaseModel):
    """Request body for POST /api/v1/log/batch."""

    emails: list[EmailLogRequest] = Field(..., min_length=1, max_length=100)


class BatchLogError(BaseModel):
    """Individual error in a batch log response."""

    index: int
    error: str


class BatchLogResponse(BaseModel):
    """Response body for POST /api/v1/log/batch."""

    logged: int
    errors: list[BatchLogError] = []


class StatusUpdateRequest(BaseModel):
    """Request body for PATCH /api/v1/emails/{id}/status."""

    status: str = Field(..., min_length=1)


class BulkDeleteResponse(BaseModel):
    """Response body for DELETE /api/v1/emails (bulk delete)."""

    deleted: int
    message: str


class CleanupResponse(BaseModel):
    """Response body for POST /api/v1/admin/cleanup."""

    message: str = "Cleanup completed"


# ---------------------------------------------------------------------------
# Email query models
# ---------------------------------------------------------------------------


class EmailSummary(BaseModel):
    """Email summary for list views."""

    id: str
    app_id: str
    to_addresses: list[str]
    from_address: str
    subject: str
    body_preview: str | None = None
    status: str
    provider: str | None = None
    ingest_method: str
    logged_at: datetime
    created_at: datetime


class EmailTracking(BaseModel):
    """What a provider reported about opens and clicks, if the app records them."""

    open_count: int = 0
    automatic_open_count: int = Field(
        0, description="Opens the provider flagged as made by a mail proxy, not a person"
    )
    first_opened_at: datetime | None = None
    last_opened_at: datetime | None = None
    click_count: int = 0
    first_clicked_at: datetime | None = None
    last_clicked_at: datetime | None = None
    clicked_links: list[str] = []


class EmailDetail(EmailSummary):
    """Full email detail including body content."""

    body_html: str | None = None
    body_text: str | None = None
    body_size_bytes: int = 0
    body_degraded_at: datetime | None = None
    provider_message_id: str | None = None
    error_message: str | None = None
    metadata: dict | None = None
    cc_addresses: list[str] | None = None
    bcc_addresses: list[str] | None = None
    reply_to: str | None = None
    tags: list[str] | None = None
    tracking: EmailTracking | None = None


class EmailListResponse(BaseModel):
    """Paginated email list response."""

    emails: list[EmailSummary]
    total: int
    page: int
    per_page: int
    pages: int


# ---------------------------------------------------------------------------
# App models
# ---------------------------------------------------------------------------


_DEGRADE_HELP = "Days before degrading. 0 or null inherits the global setting, -1 means never."


RedactKind = Literal["email", "phone", "ip", "card", "recipients"]


class AppCreateRequest(BaseModel):
    """Request body for POST /api/v1/apps."""

    name: str = Field(..., min_length=1, description="Human-readable app name")
    body_storage_mode: str = "full"
    retention_max_count: int | None = None
    retention_max_age_days: int | None = None
    retention_degrade_to_text_days: int | None = Field(None, ge=-1, description=_DEGRADE_HELP)
    retention_degrade_to_preview_days: int | None = Field(None, ge=-1, description=_DEGRADE_HELP)
    track_engagement: bool = False
    redact: list[RedactKind] = []
    quiet_alert_hours: int | None = Field(
        None,
        ge=0,
        le=8760,
        description="Alert after this many hours without email; 0 or null = off",
    )
    check_unsubscribe: bool = False


class AppUpdateRequest(BaseModel):
    """Request body for PATCH /api/v1/apps/{id}. All fields optional."""

    name: str | None = Field(None, min_length=1, description="Human-readable app name")
    body_storage_mode: str | None = None
    retention_max_count: int | None = None
    retention_max_age_days: int | None = None
    retention_degrade_to_text_days: int | None = Field(None, ge=-1, description=_DEGRADE_HELP)
    retention_degrade_to_preview_days: int | None = Field(None, ge=-1, description=_DEGRADE_HELP)
    track_engagement: bool | None = None
    redact: list[RedactKind] | None = None
    quiet_alert_hours: int | None = Field(
        None,
        ge=0,
        le=8760,
        description="Alert after this many hours without email; 0 or null = off",
    )
    check_unsubscribe: bool | None = None


class AppResponse(BaseModel):
    """App detail response."""

    id: str
    name: str
    slug: str
    body_storage_mode: str
    retention_max_count: int | None = None
    retention_max_age_days: int | None = None
    retention_degrade_to_text_days: int | None = None
    retention_degrade_to_preview_days: int | None = None
    track_engagement: bool = False
    # Stored comma-separated
    redact: Annotated[
        list[str], BeforeValidator(lambda v: v.split(",") if isinstance(v, str) and v else v or [])
    ] = []
    quiet_alert_hours: int | None = None
    check_unsubscribe: bool = False
    created_at: datetime
    last_activity_at: datetime | None = None


class AppCreateResponse(AppResponse):
    """App creation response (includes plaintext credentials, shown once)."""

    api_key: str
    smtp_username: str


class KeyRotateResponse(BaseModel):
    """Response body for POST /api/v1/apps/{id}/rotate-key."""

    api_key: str
    message: str = "API key rotated successfully. Store the new key — it cannot be retrieved later."


# ---------------------------------------------------------------------------
# Key management models
# ---------------------------------------------------------------------------


class KeyCreateRequest(BaseModel):
    """Mint a new key for an app."""

    label: str = Field(..., min_length=1, max_length=100)
    scopes: list[str] = Field(default=["emails:read", "emails:write"])
    expires_days: int | None = Field(default=None, ge=1, le=3650)


class KeyMetadata(BaseModel):
    """Key metadata — never includes hashes or plaintext."""

    id: str
    label: str
    key_prefix: str
    scopes: list[str]
    created_by: str
    created_at: str
    last_used_at: str | None
    expires_at: str | None
    revoked_at: str | None


class KeyCreateResponse(KeyMetadata):
    """Returned once at mint time — the only time plaintext is available."""

    api_key: str


# ---------------------------------------------------------------------------
# Stats models
# ---------------------------------------------------------------------------


class DashboardStats(BaseModel):
    """Response body for GET /api/v1/stats."""

    total_emails: int
    emails_24h: int
    emails_7d: int
    emails_30d: int
    total_apps: int
    by_status: dict[str, int] = {}
    by_app: list[dict] = []


# ---------------------------------------------------------------------------
# Admin diagnostic models
# ---------------------------------------------------------------------------


class PersistenceDiagnostics(BaseModel):
    """Response body for GET /api/v1/admin/debug/persistence."""

    db_path: str
    db_size_bytes: int
    db_modified_at: str | None = None
    app_count: int
    email_count: int
    schema_version: str | None = None
    oldest_app_created_at: str | None = None
    uptime_seconds: float
    hostname: str
    volume_mounted: bool
    mount_info: str


# ---------------------------------------------------------------------------
# Export models (GDPR right of access)
# ---------------------------------------------------------------------------


class ExportEmail(BaseModel):
    """Single email record in a data export."""

    id: str
    app_id: str
    to_addresses: list[str]
    from_address: str
    subject: str
    body_preview: str | None = None
    body_html: str | None = None
    body_text: str | None = None
    status: str
    provider: str | None = None
    ingest_method: str
    logged_at: datetime
    cc_addresses: list[str] | None = None
    bcc_addresses: list[str] | None = None
    tracking: EmailTracking | None = None


class ExportResponse(BaseModel):
    """Response body for GET /api/v1/export."""

    recipient: str
    total: int
    exported_at: datetime
    emails: list[ExportEmail]


# ---------------------------------------------------------------------------
# Webhook models
# ---------------------------------------------------------------------------


class WebhookEventResult(BaseModel):
    """Result of processing a single webhook event."""

    provider_message_id: str
    event_type: str
    new_status: str | None = None
    email_id: str | None = None
    matched: bool = False


class WebhookResponse(BaseModel):
    """Response body for POST /api/v1/webhooks/{provider}."""

    processed: int = 0
    matched: int = 0
    events: list[WebhookEventResult] = []
