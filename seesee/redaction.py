"""Opt-in removal of personal data from an email before it is stored.

Runs before the database, the search index, and the preview see anything. It finds
values that have a recognisable shape. Names, street addresses, and anything written in
an unusual way are not found, so a redacted email is less personal, not anonymous.

`recipients` replaces the To, Cc, Bcc, and Reply-To addresses with a keyed code. The same
address always gets the same code, so data export and erasure for a person keep working.
"""

import hashlib
import hmac
import html
import ipaddress
import re
import secrets
from email.utils import parseaddr

from seesee.config import settings
from seesee.database import get_db
from seesee.models import EmailLogRequest

PATTERN_KINDS = ("email", "phone", "ip", "card")
KINDS = (*PATTERN_KINDS, "recipients")

# "@" as written in text, in a URL, and as an HTML entity
_AT = r"(?:@|%40|&#0{0,4}64;|&#x0{0,4}40;|&commat;)"
# Every repetition is bounded, so hostile input cannot make matching slow
_EMAIL = re.compile(
    rf"[\w.%+'-]{{1,64}}{_AT}(?:[\w-]{{1,63}}\.){{1,8}}[^\W\d_][\w-]{{1,23}}", re.IGNORECASE
)
_PHONE = re.compile(
    r"(?<![\w.+-])(?:"
    r"\+\d{1,3}[ .()-]{0,3}\d(?:[ .()-]{0,2}\d){6,12}"  # +49 30 12345678, +13125550142
    r"|\(\d{2,5}\)[ .-]?\d{3,4}[ .-]?\d{3,4}"  # (312) 555-0142
    r"|\d{3}([ .-])\d{3}\1\d{4}"  # 312-555-0142
    r")(?![\w-])"
)
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")
_IPV6 = re.compile(r"(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])")
_CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")
_TAG = re.compile(r"(<[^<>]*>)")
_RAW_BLOCK = re.compile(r"<\s*(/?)\s*(style|script)\b", re.IGNORECASE)


def parse_kinds(value: str | list[str] | None) -> list[str]:
    """Read a list or comma-separated list of kinds. Raises ValueError for an unknown one."""
    items = value.split(",") if isinstance(value, str) else (value or [])
    wanted = {item.strip().lower() for item in items} - {""}
    unknown = wanted - set(KINDS)
    if unknown:
        raise ValueError(
            f"Unknown redaction kind: {', '.join(sorted(unknown))}. Use: {', '.join(KINDS)}"
        )
    return [kind for kind in KINDS if kind in wanted]


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _is_card(value: str) -> bool:
    """Luhn check, so ordinary long numbers survive."""
    digits = [int(char) for char in value if char.isdigit()]
    doubled = [sum(divmod(digit * 2, 10)) for digit in digits[-2::-2]]
    return (sum(digits[-1::-2]) + sum(doubled)) % 10 == 0


def redact_text(text: str, kinds: set[str]) -> str:
    """Replace every recognised value of the given kinds with a note in brackets."""
    if "email" in kinds:
        text = _EMAIL.sub("[email removed]", text)
    if "card" in kinds:
        text = _CARD.sub(lambda m: "[card removed]" if _is_card(m[0]) else m[0], text)
    if "ip" in kinds:
        for pattern in (_IPV4, _IPV6):
            text = pattern.sub(lambda m: "[ip removed]" if _is_ip(m[0]) else m[0], text)
    if "phone" in kinds:
        text = _PHONE.sub("[phone removed]", text)
    return text


def _map_html(source: str, clean) -> str:
    """Apply `clean` to the text and the tags of an HTML document, leaving CSS alone.

    Text is also checked with its entities decoded, because `&#46;` hides a dot.
    """
    parts = _TAG.split(source)
    raw_block = False
    for index, part in enumerate(parts):
        if index % 2:
            block = _RAW_BLOCK.match(part)
            if block:
                raw_block = not block[1]
        elif raw_block:
            continue
        part = clean(part)
        if "&" in part:
            decoded = html.unescape(part)
            cleaned = clean(decoded)
            if cleaned != decoded:
                if index % 2:
                    # A tag: escape everything but its own brackets and quotes
                    part = "<" + html.escape(cleaned[1:-1], quote=False) + ">"
                else:
                    part = html.escape(cleaned, quote=False)
        parts[index] = part
    return "".join(parts)


def redact_html(source: str, kinds: set[str]) -> str:
    """Redact the text and the attributes of an HTML body without breaking its markup."""
    return _map_html(source, lambda part: redact_text(part, kinds))


async def _hash_key() -> bytes:
    """Return this instance's recipient key, creating it on first use.

    Kept in the database rather than derived from the session secret: changing that
    secret must not make people's stored email impossible to find.
    """
    db = await get_db()
    select = "SELECT value FROM metadata WHERE key = 'recipient_hash_key'"
    row = await (await db.execute(select)).fetchone()
    if row is None:
        await db.execute(
            "INSERT OR IGNORE INTO metadata (key, value) VALUES ('recipient_hash_key', ?)",
            (secrets.token_hex(32),),
        )
        # At once: a search gets here too, and an open transaction locks SMTP sign-in out
        await db.commit()
        row = await (await db.execute(select)).fetchone()
    return bytes.fromhex(row["value"])


async def recipient_code(address: str) -> str:
    """Return the stand-in for an address. The same address always gives the same one."""
    digest = hmac.new(await _hash_key(), address.strip().lower().encode(), hashlib.sha256)
    return f"r{digest.hexdigest()[:24]}@redacted.invalid"


async def redact_email(email: EmailLogRequest, app: dict) -> EmailLogRequest:
    """Return the email as it may be stored under the global and the app's settings."""
    kinds = set(parse_kinds(settings.redact)) | set(parse_kinds(app.get("redact")))
    if not kinds:
        return email

    codes: dict[str, str] = {}
    changes: dict = {}
    if "recipients" in kinds:

        async def code_for(value: str) -> str:
            address = parseaddr(value)[1] or value
            codes[address.lower()] = code = await recipient_code(address)
            return code

        for field in ("to", "cc", "bcc"):
            values = getattr(email, field)
            if values:
                changes[field] = [await code_for(value) for value in values]
        if email.reply_to:
            changes["reply_to"] = await code_for(email.reply_to)

    # The recipients' own addresses wherever else they appear, also inside links.
    # Longest first, so one address cannot cut another short.
    found = [
        (re.compile(re.escape(address).replace("@", _AT), re.IGNORECASE), code)
        for address, code in sorted(codes.items(), key=lambda item: -len(item[0]))
    ]

    def clean(value: str) -> str:
        for pattern, code in found:
            value = pattern.sub(code, value)
        if not kinds & set(PATTERN_KINDS):
            return value
        # The stand-ins look like addresses; keep them
        pieces = re.split(r"(r[0-9a-f]{24}@redacted\.invalid)", value)
        return "".join(
            piece if index % 2 else redact_text(piece, kinds) for index, piece in enumerate(pieces)
        )

    def clean_any(value):
        if isinstance(value, str):
            return clean(value)
        if isinstance(value, dict):
            return {clean(str(key)): clean_any(item) for key, item in value.items()}
        if isinstance(value, list):
            return [clean_any(item) for item in value]
        if isinstance(value, int | float) and not isinstance(value, bool):
            cleaned = clean(str(value))
            return value if cleaned == str(value) else cleaned
        return value

    for field in ("subject", "body_text", "error_message", "metadata", "tags"):
        changes[field] = clean_any(getattr(email, field))
    changes["body_html"] = _map_html(email.body_html, clean) if email.body_html else None
    return email.model_copy(update=changes)
