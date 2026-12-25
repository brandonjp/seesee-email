"""Read-only DNS look at an app's sending domain. Runs only when somebody asks for it."""

import asyncio
import re

import dns.asyncresolver
import dns.exception

_NAME = re.compile(
    r"(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]"
)
_SELECTOR = re.compile(r"[a-z0-9](?:[a-z0-9._-]{0,61}[a-z0-9])?", re.IGNORECASE)
# Names common email services use. Finding none of them proves nothing.
_COMMON_SELECTORS = ("resend", "s1", "s2", "google", "selector1", "k1", "pm", "default")


def domain_of(from_address: str) -> str | None:
    """Return the domain of a From value, or None if it has no usable one."""
    domain = from_address.rsplit("@", 1)[-1].strip(" >").lower() if "@" in from_address else ""
    return domain if _NAME.fullmatch(domain) else None


def valid_selector(value: str) -> bool:
    """Whether a DKIM selector is a plain DNS label sequence."""
    return bool(_SELECTOR.fullmatch(value)) and ".." not in value


async def _lookup(name: str, kind: str) -> list[str]:
    """Return the records of a name. An empty list if there are none.

    Raises dns.exception.DNSException if the question could not be answered.
    """
    try:
        answer = await dns.asyncresolver.resolve(name, kind, lifetime=5)
    except (dns.asyncresolver.NXDOMAIN, dns.asyncresolver.NoAnswer):
        return []
    if kind == "TXT":
        return [b"".join(record.strings).decode("utf-8", "replace") for record in answer]
    return [record.to_text() for record in answer]


def _row(name: str, state: str, text: str, records: list[str] | None = None) -> dict:
    return {"name": name, "state": state, "text": text, "records": records or []}


async def _spf(domain: str) -> dict:
    found = [r for r in await _lookup(domain, "TXT") if r.lower().startswith("v=spf1")]
    if len(found) > 1:
        return _row("SPF", "problem", "More than one SPF record. Receivers ignore them all.", found)
    if found and re.fullmatch(r"v=spf1\s+-all", found[0].strip(), re.IGNORECASE):
        text = "The record says that nobody sends email from this domain."
        return _row("SPF", "problem", text, found)
    if found:
        return _row("SPF", "ok", "Found.", found)
    text = "No SPF record on this domain. Some services use a subdomain of their own for it."
    return _row("SPF", "note", text)


async def _dkim(domain: str, selector: str) -> dict:
    names = [selector] if selector else list(_COMMON_SELECTORS)
    answers = await asyncio.gather(*(_lookup(f"{n}._domainkey.{domain}", "TXT") for n in names))
    for name, records in zip(names, answers, strict=True):
        if records and all(re.search(r"\bp=\s*(;|$)", record) for record in records):
            text = f"The key for selector “{name}” was withdrawn: the record holds no key."
            return _row("DKIM", "problem", text, records)
        if records:
            return _row("DKIM", "ok", f"Found for selector “{name}”.", records)
    if selector:
        return _row("DKIM", "problem", f"Nothing found for selector “{selector}”.")
    text = "None of the common selectors exist. Enter the selector your email service gave you."
    return _row("DKIM", "unknown", text)


async def _dmarc(domain: str) -> dict:
    labels = domain.split(".")
    for start in range(len(labels) - 1):
        parent = ".".join(labels[start:])
        records = await _lookup(f"_dmarc.{parent}", "TXT")
        found = [r for r in records if r.lower().startswith("v=dmarc1")]
        if found:
            where = "Found." if start == 0 else f"Inherited from {parent}."
            return _row("DMARC", "ok", where, found)
    return _row("DMARC", "problem", "No DMARC record. Large mail providers ask senders for one.")


async def _mx(domain: str) -> dict:
    records = await _lookup(domain, "MX")
    if records and all(record.split()[-1] == "." for record in records):
        text = "This domain says that it receives no email, so replies and bounces are lost."
        return _row("MX", "note", text, records)
    if records:
        return _row("MX", "ok", "This domain can receive replies and bounces.", records)
    return _row("MX", "note", "No MX record, so replies to this domain are not delivered.")


async def check(domain: str, selector: str = "") -> list[dict]:
    """Look up SPF, DKIM, DMARC, and MX for a domain."""

    async def guarded(name: str, task) -> dict:
        try:
            return await task
        except (dns.exception.DNSException, OSError):
            return _row(name, "unknown", "The DNS server did not answer. Try again later.")

    return await asyncio.gather(
        guarded("SPF", _spf(domain)),
        guarded("DKIM", _dkim(domain, selector)),
        guarded("DMARC", _dmarc(domain)),
        guarded("MX", _mx(domain)),
    )
