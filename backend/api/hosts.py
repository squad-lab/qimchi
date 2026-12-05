"""
Accept requests only for configured host names.

This prevents DNS rebinding from exposing a local Qimchi instance. Additional
names can be set with ``QIMCHI_ALLOWED_HOSTS``.
"""

from __future__ import annotations

import logging
import os

from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger("qimchi")

LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
# Each refused host is logged once.
_MAX_LOGGED_HOSTS = 32


def allowed_hosts_from_env() -> list[str]:
    """Return the loopback names plus those in ``QIMCHI_ALLOWED_HOSTS``."""
    extra = os.environ.get("QIMCHI_ALLOWED_HOSTS", "")
    names = [name.strip().lower() for name in extra.split(",") if name.strip()]
    return [*LOOPBACK_HOSTS, *names]


def host_name(header: str) -> str:
    """Return the host name of a ``Host`` header, without its port."""
    header = header.strip().lower()
    if header.startswith("["):
        return header[1 : header.find("]")] if "]" in header else ""
    return header.rsplit(":", 1)[0] if header.count(":") == 1 else header


def is_allowed(name: str, allowed: list[str]) -> bool:
    """Match ``name`` against host names and ``*.domain`` patterns."""
    if not name:
        return False
    for pattern in allowed:
        if pattern == "*" or name == pattern:
            return True
        if pattern.startswith("*.") and name.endswith(pattern[1:]):
            return True
    return False


class AllowedHostsMiddleware:
    """Refuse HTTP and WebSocket requests addressed to other host names."""

    def __init__(self, app: ASGIApp, allowed: list[str] | None = None) -> None:
        self.app = app
        self.allowed = allowed if allowed is not None else allowed_hosts_from_env()
        self._logged: set[str] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        name = host_name(Headers(scope=scope).get("host", ""))
        if is_allowed(name, self.allowed):
            await self.app(scope, receive, send)
            return
        if name not in self._logged and len(self._logged) < _MAX_LOGGED_HOSTS:
            self._logged.add(name)
            logger.warning(
                "Refused a request for host %r. To reach Qimchi under this name, "
                "add it to QIMCHI_ALLOWED_HOSTS.",
                name,
            )
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await PlainTextResponse("Invalid host header", status_code=400)(
            scope, receive, send
        )
