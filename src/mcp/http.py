"""
The MCP server over HTTP, so that several clients (Claude Code, Antigravity, ...) share one process:

    scripts/mcp_server.py --transport sse      GET /sse + POST /messages/   (older MCP transport)
    scripts/mcp_server.py --transport http     /mcp                         (streamable HTTP)

Whoever reaches the port can read and send LINE messages and have local files sent. So: loopback
address by default, requests naming another Host or a foreign Origin are refused (a web page cannot
use it), and any other address needs LINE_MCP_TOKEN.
"""

from __future__ import annotations

import hmac
import ipaddress
import sys

DEFAULT_PORT = 8765
PATHS = {"sse": "/sse", "http": "/mcp"}


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class TokenAuth:
    """ASGI wrapper: every request needs `Authorization: Bearer <token>`."""

    def __init__(self, app, token: str):
        self.app, self.expected = app, b"Bearer " + token.encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            given = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(given, self.expected):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain"), (b"www-authenticate", b"Bearer")]})
                await send({"type": "http.response.body", "body": b"LINE_MCP_TOKEN required\n"})
                return
        await self.app(scope, receive, send)


def build_app(mcp, transport: str, host: str, port: int, token: str = ""):
    from mcp.server.transport_security import TransportSecuritySettings
    if is_loopback(host):
        names = ["127.0.0.1", "localhost", "[::1]"]
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=[f"{n}:{port}" for n in names],
            allowed_origins=[f"http://{n}:{port}" for n in names])
    elif not token:
        raise SystemExit(f"LINE MCP: {host} can be reached from other computers, so LINE_MCP_TOKEN must be set")
    else:
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)     # the token decides
    make = mcp.sse_app if transport == "sse" else mcp.streamable_http_app
    app = make(transport_security=security, host=host)
    return TokenAuth(app, token) if token else app


def serve(mcp, transport: str, host: str, port: int, token: str = "") -> None:
    import uvicorn
    app = build_app(mcp, transport, host, port, token)
    shown = f"[{host}]" if ":" in host else host
    print(f"LINE MCP server: http://{shown}:{port}{PATHS[transport]}" + (" (token required)" if token else ""),
          file=sys.stderr, flush=True)
    uvicorn.run(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=3)
