#!/usr/bin/env python3
import sys
import json
from pathlib import Path
from src.chrome_client import LineChromeClient

query = sys.argv[1] if len(sys.argv) > 1 else "維尼"

tokens = json.loads((Path.home() / ".line-client" / "tokens.json").read_text())
client = LineChromeClient(auth_token=tokens["auth_token"])

contact_mids = client.get_all_contact_ids()
print(f"Total contact IDs fetched: {len(contact_mids)}")

found = []
# Batch query or iterate
for idx, mid in enumerate(contact_mids):
    try:
        c = client.get_contact(mid)
        name = c.get("displayName", "")
        if query.lower() in name.lower():
            found.append((name, mid))
            print(f"FOUND MATCH: {name} -> {mid}", flush=True)
    except Exception:
        pass

print("FINAL_RESULT:", found)
