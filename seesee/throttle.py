"""Limit on wrong passwords, for the sign-in form and for the admin password on the API.

API keys are long and random, so guessing them is hopeless and they are not limited.
"""

import ipaddress
import time

from starlette.requests import Request
from starlette.responses import JSONResponse

from seesee.routes.ui import _get_templates

MAX_FAILURES = 10
WINDOW_SECONDS = 300
_MAX_CLIENTS = 10_000

_failures: dict[str, list[float]] = {}


def reset() -> None:
    """Forget every failure."""
    _failures.clear()


def client_key(scope) -> str:
    """Return what to count failures by: the address, or the /64 network for IPv6."""
    host = scope["client"][0] if scope.get("client") else "unknown"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if address.version == 4:
        return host
    if address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network((int(address), 64), strict=False))


def _recent(client: str) -> list[float]:
    cutoff = time.monotonic() - WINDOW_SECONDS
    recent = [at for at in _failures.get(client, []) if at > cutoff]
    if recent:
        _failures[client] = recent
    else:
        _failures.pop(client, None)
    return recent


def _uses_password(scope) -> bool:
    if scope["path"] == "/login" and scope["method"] == "POST":
        return True
    return any(
        name == b"authorization" and value[:6].lower() == b"basic "
        for name, value in scope["headers"]
    )


class PasswordThrottleMiddleware:
    """Refuse further password attempts from a client after too many wrong ones.

    The client is the address uvicorn reports. Behind a proxy that is the real client
    only if the proxy is trusted (SEESEE_FORWARDED_ALLOW_IPS); otherwise everybody
    behind the proxy shares one limit. Signed-in sessions are never affected.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not _uses_password(scope):
            return await self.app(scope, receive, send)
        client = client_key(scope)
        recent = _recent(client)
        if len(recent) >= MAX_FAILURES:
            wait = max(1, int(recent[0] + WINDOW_SECONDS - time.monotonic()) + 1)
            text = f"Too many wrong passwords. Try again in {wait // 60 + 1} minutes."
            headers = {"Retry-After": str(wait)}
            if scope["path"] == "/login":
                response = _get_templates().TemplateResponse(
                    Request(scope), "login.html", {"error": text}, status_code=429, headers=headers
                )
            else:
                response = JSONResponse(
                    {"error": text, "detail": text}, status_code=429, headers=headers
                )
            return await response(scope, receive, send)

        async def watch(message) -> None:
            if message["type"] == "http.response.start" and message["status"] == 401:
                if len(_failures) >= _MAX_CLIENTS:
                    _failures.pop(next(iter(_failures)))
                _failures.setdefault(client, []).append(time.monotonic())
            await send(message)

        await self.app(scope, receive, watch)
