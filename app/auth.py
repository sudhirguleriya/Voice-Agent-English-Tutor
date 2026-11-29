"""Owner-only backstop for the Azure deployment.

Azure App Service Authentication ("Easy Auth") signs the user in with Microsoft before any request reaches the app,
and only the owner is assigned to the sign-in app. Easy Auth then adds the signed-in user's name in the
X-MS-CLIENT-PRINCIPAL-NAME header (and removes that header if a client sends it). This middleware checks that name
against ALLOWED_EMAILS as a second lock, for ordinary HTTP requests and for WebSocket connections alike.

When ALLOWED_EMAILS is not set (running on the laptop) it does nothing.
"""
import json
import os

PRINCIPAL_HEADER = b"x-ms-client-principal-name"


def allowed_emails() -> set[str]:
    """Lower-case emails from the comma-separated ALLOWED_EMAILS; an empty set means "no check" (local use)."""
    return {e.strip().lower() for e in os.getenv("ALLOWED_EMAILS", "").split(",") if e.strip()}


def principal_allowed(name: str | None, allowed: set[str]) -> bool:
    """Personal Microsoft accounts appear in a directory as "live.com#user@outlook.com"; compare without that
    prefix and without case."""
    if not name:
        return False
    name = name.strip().lower()
    if name.startswith("live.com#"):
        name = name[len("live.com#"):]
    return name in allowed


class OwnerOnlyMiddleware:
    """Pure ASGI middleware, so it also sees WebSocket handshakes (Starlette's HTTP middleware does not)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        allowed = allowed_emails()
        if not allowed:
            return await self.app(scope, receive, send)
        name = dict(scope.get("headers") or []).get(PRINCIPAL_HEADER, b"").decode("latin-1")
        if principal_allowed(name, allowed):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})  # policy violation, before accepting
            return
        body = json.dumps({"detail": "Not allowed"}).encode()
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
