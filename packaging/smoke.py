import json
import os
import subprocess
import sys
import tempfile

requests = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "0"}}},
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
]

with tempfile.TemporaryDirectory() as home:
    env = {**os.environ, "HOME": home, "USERPROFILE": home, "LINE_CLIENT_DB": os.path.join(home, "line.db")}
    proc = subprocess.run(
        [sys.argv[1]],
        input="".join(json.dumps(r) + "\n" for r in requests),
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, check=True,
    )

replies = {r["id"]: r for r in map(json.loads, proc.stdout.splitlines())}
info = replies[1]["result"]["serverInfo"]
tools = replies[2]["result"]["tools"]
assert info["name"] == "line" and isinstance(tools, list), replies
print(f"{sys.argv[1]}: {info['name']} {info['version']}, {len(tools)} tools")
