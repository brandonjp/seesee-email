"""Response headers that limit what a hostile email could do if it got past escaping."""

from starlette.datastructures import MutableHeaders

# 'unsafe-eval' is required by Alpine's expression evaluator. Everything else a
# page runs is a file in /static, so inline scripts and handlers stay forbidden.
# frame-src keeps the email preview from navigating its frame to another site,
# which a <meta http-equiv="refresh"> in the email could otherwise do.
UI_CSP = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self' 'unsafe-eval'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "frame-src 'self'",
        "form-action 'self'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    ]
)
# FastAPI's Swagger and ReDoc pages load their own assets from a CDN with inline scripts.
_API_DOCS_CSP = "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
_API_DOCS_PATHS = ("/docs", "/redoc")


class SecurityHeadersMiddleware:
    """Pure-ASGI middleware. A header set by the route itself always wins."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "same-origin")
                if headers.get("content-type", "").startswith("text/html"):
                    is_docs = scope["path"].startswith(_API_DOCS_PATHS)
                    headers.setdefault(
                        "Content-Security-Policy", _API_DOCS_CSP if is_docs else UI_CSP
                    )
                    # Pages hold logged email and, right after minting, a plaintext key.
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        await self.app(scope, receive, send_with_headers)
