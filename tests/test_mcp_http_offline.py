"""Offline tests: the MCP server over SSE / streamable HTTP (src/mcp/http.py), on 127.0.0.1 only."""
import _isolate  # noqa: F401
import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.mcp import http as H


def start(transport, token="", platform="android", via_env=False):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "LINE_PLATFORM": platform, "LINE_MCP_TOKEN": token}
    args = ["--transport", transport, "--port", str(port)]
    if via_env:
        env.update(LINE_MCP_TRANSPORT=transport, LINE_MCP_PORT=str(port))
        args = []
    err_file = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
    p = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "mcp_server.py"), *args], env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err_file)
    p._err_file = err_file
    end = time.monotonic() + 20
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), 0.5).close()
            return p, port
        except OSError:
            if p.poll() is not None or time.monotonic() >= end:
                err_file.seek(0)
                raise AssertionError(err_file.read())
            time.sleep(0.1)


def stop(p):
    p.terminate()
    p.wait(timeout=15)
    p._err_file.close()


@asynccontextmanager
async def session(transport, port, token=""):
    from mcp import ClientSession
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    url = f"http://127.0.0.1:{port}{H.PATHS[transport]}"
    if transport == "sse":
        from mcp.client.sse import sse_client
        cm = sse_client(url, headers=headers)
    else:
        from mcp.client.streamable_http import streamable_http_client
        cm = streamable_http_client(url, http_client=httpx.AsyncClient(headers=headers))
    async with cm as streams:
        async with ClientSession(streams[0], streams[1]) as s:
            await s.initialize()
            yield s


def test_two_clients_share_one_server():
    for transport, via_env in (("sse", False), ("http", True)):
        p, port = start(transport, via_env=via_env)
        try:
            async def run():
                async with session(transport, port) as a, session(transport, port) as b:
                    for s in (a, b):
                        names = {t.name for t in (await s.list_tools()).tools}
                        assert {"line_send_message", "line_subscribe"} <= names
                        r = await s.call_tool("line_whoami", {})
                        assert "line_login" in str(r.content), r       # not logged in (empty HOME)
            asyncio.run(asyncio.wait_for(run(), 40))
        finally:
            stop(p)


def test_token():
    p, port = start("sse", token="s3cret")
    try:
        url = f"http://127.0.0.1:{port}"
        for h in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret"}):
            assert httpx.get(url + "/sse", headers=h).status_code == 401
            assert httpx.post(url + "/messages/?session_id=0", headers=h, json={}).status_code == 401

        async def run():
            async with session("sse", port, "s3cret") as s:
                assert (await s.list_tools()).tools
        asyncio.run(asyncio.wait_for(run(), 20))
    finally:
        stop(p)


def test_web_pages_are_refused():
    for transport in ("sse", "http"):
        p, port = start(transport)
        try:
            url = f"http://127.0.0.1:{port}{H.PATHS[transport]}"
            body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
            accept = {"Accept": "application/json, text/event-stream"}
            for bad in ({"Host": f"evil.example:{port}"}, {"Origin": "https://evil.example"},
                        {"Origin": "http://localhost:3000"}):
                if transport == "sse":
                    with httpx.stream("GET", url, headers=bad, timeout=10) as r:
                        code, hdrs = r.status_code, dict(r.headers)
                else:
                    r = httpx.post(url, headers={**bad, **accept}, json=body, timeout=10)
                    code, hdrs = r.status_code, dict(r.headers)
                if code not in (403, 421):
                    p.terminate()
                    p.wait(timeout=5)
                    p._err_file.seek(0)
                    err = p._err_file.read()
                    raise AssertionError(f"{transport} {bad} -> {code} headers={hdrs} stderr={err!r}")
        finally:
            stop(p)


def test_other_addresses_need_a_token():
    from src.mcp.server import mcp
    assert H.is_loopback("127.0.0.1") and H.is_loopback("::1") and not H.is_loopback("0.0.0.0")
    try:
        H.build_app(mcp, "sse", "0.0.0.0", 1)
        raise AssertionError("open to the network without a token")
    except SystemExit as e:
        assert "LINE_MCP_TOKEN" in str(e)
    H.build_app(mcp, "sse", "0.0.0.0", 1, "t")


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok", k)
    print("all MCP HTTP offline tests passed")
