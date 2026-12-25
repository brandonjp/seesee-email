"""SMTP ingest server using aiosmtpd.

Listens on a configurable port (default 2525) and:
1. Authenticates senders against per-app SMTP credentials
2. Parses MIME messages (extracts to, from, subject, HTML/text body)
3. Logs the email to the database
"""

import email
import email.policy
import logging
import warnings
from email.message import EmailMessage

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import SMTP, AuthResult, Envelope, LoginPassword, Session

from seesee.config import settings
from seesee.database import get_db
from seesee.keys import resolve_smtp_password
from seesee.models import EmailLogRequest
from seesee.store import insert_email

logger = logging.getLogger("seesee.smtp")

# ---------------------------------------------------------------------------
# Suppress aiosmtpd's noisy "AUTH without TLS" warnings.  TLS termination is
# handled by the reverse proxy (Traefik / Caddy / nginx), so this is expected.
#
# aiosmtpd emits TWO separate messages in SMTP.__init__:
#   1. warnings.warn("Requiring AUTH while not requiring TLS …")
#   2. log.warning("auth_required == True but auth_require_tls == False")
#
# We silence both at module level because the Controller creates the SMTP
# instance in a separate thread (so a context-manager approach is unreliable).
# ---------------------------------------------------------------------------
warnings.filterwarnings(
    "ignore",
    message="Requiring AUTH while not requiring TLS",
    category=UserWarning,
)


class _SuppressAuthTlsLogFilter(logging.Filter):
    """Drop the single 'auth_required == True but auth_require_tls == False' record."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "auth_required" not in record.getMessage()


logging.getLogger("mail.log").addFilter(_SuppressAuthTlsLogFilter())


# ---------------------------------------------------------------------------
# SMTP Authenticator
# ---------------------------------------------------------------------------


class SmtpAuthenticator:
    """Authenticate SMTP clients against per-app credentials in the database.

    MUST be a plain synchronous callable: aiosmtpd invokes the authenticator
    without awaiting it (``SMTP._authenticate`` is sync). An ``async def``
    here returns a coroutine object, which aiosmtpd's legacy result handling
    treats as a successful login — the credential check never runs,
    ``session.authenticated`` is never set, and every MAIL FROM afterwards is
    rejected with ``530 Authentication required``. That is why we use stdlib
    sqlite3 instead of the app's aiosqlite connection. The blocking query +
    bcrypt check run on the SMTP server's own event-loop thread; at SeeSee's
    scale that is acceptable.
    """

    def __call__(
        self,
        server: SMTP,
        session: Session,
        envelope: Envelope,
        mechanism: str,
        auth_data: LoginPassword,
    ) -> AuthResult:
        """Validate LOGIN/PLAIN credentials against app smtp_username + API key."""
        username = (
            auth_data.login.decode() if isinstance(auth_data.login, bytes) else auth_data.login
        )
        password = (
            auth_data.password.decode()
            if isinstance(auth_data.password, bytes)
            else auth_data.password
        )

        try:
            app_row = resolve_smtp_password(username, password)
            if app_row is None:
                logger.warning("SMTP AUTH failed for %r", username)
                return AuthResult(success=False, handled=False)
            session.app = app_row  # type: ignore[attr-defined]
            logger.info("SMTP AUTH success for app %r (id=%s)", app_row["name"], app_row["id"])
            return AuthResult(success=True)
        except Exception:
            logger.exception("SMTP AUTH error")
            return AuthResult(success=False, handled=False)


# ---------------------------------------------------------------------------
# MIME message parsing
# ---------------------------------------------------------------------------


def parse_mime_message(raw_data: bytes) -> dict:
    """Parse a raw MIME message and extract email fields.

    Returns a dict with: subject, from_address, to_addresses, cc_addresses,
    reply_to, body_html, body_text, body_size_bytes.
    """
    msg = email.message_from_bytes(raw_data, policy=email.policy.default)

    subject = msg.get("Subject", "") or ""
    from_address = msg.get("From", "") or ""
    reply_to = msg.get("Reply-To") or None

    # Parse address lists
    to_addresses = _parse_address_list(msg.get_all("To"))
    cc_addresses = _parse_address_list(msg.get_all("Cc"))

    # Extract bodies
    body_html = None
    body_text = None

    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            # Skip multipart containers and attachments
            disposition = str(part.get("Content-Disposition", ""))
            if "attachment" in disposition:
                continue
            if content_type == "text/plain" and body_text is None:
                body_text = _decode_payload(part)
            elif content_type == "text/html" and body_html is None:
                body_html = _decode_payload(part)
    else:
        content_type = msg.get_content_type()
        if content_type == "text/plain":
            body_text = _decode_payload(msg)
        elif content_type == "text/html":
            body_html = _decode_payload(msg)

    body_size_bytes = len(raw_data)

    return {
        "subject": subject,
        "from_address": from_address,
        "to_addresses": to_addresses,
        "cc_addresses": cc_addresses,
        "reply_to": reply_to,
        "body_html": body_html,
        "body_text": body_text,
        "body_size_bytes": body_size_bytes,
    }


def _decode_payload(part: EmailMessage) -> str | None:
    """Safely decode a MIME part payload to a string."""
    try:
        payload = part.get_content()
        if isinstance(payload, str):
            return payload
        if isinstance(payload, bytes):
            return payload.decode("utf-8", errors="replace")
    except Exception:
        logger.debug("Failed to decode MIME part", exc_info=True)
    return None


def _parse_address_list(header_values: list | None) -> list[str]:
    """Parse a list of address header values into a flat list of addresses."""
    if not header_values:
        return []
    addresses: list[str] = []
    for val in header_values:
        if val is None:
            continue
        val_str = str(val)
        for addr in val_str.split(","):
            addr = addr.strip()
            if addr:
                addresses.append(addr)
    return addresses


# ---------------------------------------------------------------------------
# SMTP Handler — receives messages after AUTH
# ---------------------------------------------------------------------------


class SeeSeeHandler:
    """aiosmtpd handler that logs emails to the database."""

    async def handle_RCPT(  # noqa: N802
        self,
        server: SMTP,
        session: Session,
        envelope: Envelope,
        address: str,
        rcpt_options: list[str],
    ) -> str:
        """Accept recipient addresses (require prior AUTH)."""
        if not getattr(session, "app", None):
            return "530 5.7.0 Authentication required"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_MAIL(  # noqa: N802
        self,
        server: SMTP,
        session: Session,
        envelope: Envelope,
        address: str,
        mail_options: list[str],
    ) -> str:
        """Accept sender address (require prior AUTH)."""
        if not getattr(session, "app", None):
            return "530 5.7.0 Authentication required"
        envelope.mail_from = address
        return "250 OK"

    async def handle_DATA(  # noqa: N802
        self,
        server: SMTP,
        session: Session,
        envelope: Envelope,
    ) -> str:
        """Process the received message: parse and store in DB."""
        app = getattr(session, "app", None)
        if not app:
            return "530 5.7.0 Authentication required"

        try:
            raw_data = envelope.content
            if isinstance(raw_data, str):
                raw_data = raw_data.encode("utf-8")

            parsed = parse_mime_message(raw_data)

            # Use envelope addresses if MIME headers are missing/empty
            to_addresses = parsed["to_addresses"]
            if not to_addresses and envelope.rcpt_tos:
                to_addresses = list(envelope.rcpt_tos)

            from_address = parsed["from_address"]
            if not from_address and envelope.mail_from:
                from_address = envelope.mail_from

            # Store to database
            # model_construct: a real message may have no subject or recipient, which
            # the REST validation would refuse
            email_id = await insert_email(
                EmailLogRequest.model_construct(
                    to=to_addresses,
                    from_address=from_address,
                    subject=parsed["subject"],
                    body_html=parsed["body_html"],
                    body_text=parsed["body_text"],
                    cc=parsed["cc_addresses"],
                    reply_to=parsed["reply_to"],
                ),
                app,
                ingest_method="smtp",
                body_size_bytes=parsed["body_size_bytes"],
            )
            await (await get_db()).commit()

            logger.info(
                "SMTP email logged: id=%s app=%s to=%s",
                email_id,
                app["name"],
                to_addresses,
            )
            return "250 Message accepted for delivery"

        except Exception:
            logger.exception("Failed to process SMTP message")
            return "451 Requested action aborted: error in processing"


# ---------------------------------------------------------------------------
# Server lifecycle
# ---------------------------------------------------------------------------


_controller: Controller | None = None


async def start_smtp_server() -> None:
    """Start the SMTP server on the configured port."""
    global _controller

    handler = SeeSeeHandler()
    authenticator = SmtpAuthenticator()

    _controller = Controller(
        handler,
        hostname="0.0.0.0",
        port=settings.smtp_port,
        authenticator=authenticator,
        auth_required=True,
        auth_require_tls=False,
    )
    _controller.start()
    logger.info("SMTP server started on port %d", settings.smtp_port)


async def stop_smtp_server() -> None:
    """Stop the SMTP server gracefully."""
    global _controller
    if _controller is not None:
        _controller.stop()
        _controller = None
        logger.info("SMTP server stopped")
