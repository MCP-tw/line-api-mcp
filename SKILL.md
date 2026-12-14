---
name: line-client
description: Personal LINE account access through the LINE Chrome extension 3.7.2 gateway — read and send messages (Letter Sealing / E2EE included), images and files, contacts, groups, unread overview, read status, mentions, replies, unsend, QR login. Prefer the `line` MCP server tools when they are available.
---

# LINE client skill

Full documentation: [docs/MCP.md](docs/MCP.md) (tools) and [docs/CHROME.md](docs/CHROME.md)
(client). This page is the short version for agents.

## Use the MCP tools when available

The `line` MCP server (`scripts/mcp_server.py`) exposes everything below with the extension's
request pattern, caching and human-like pacing built in. Typical flow:

1. Find the chat: `line_search_contacts` (people → `U…` mid), `line_search_groups` (`C…`),
   `line_list_unread` / `line_list_recent_chats`.
2. Read: `line_get_messages` (decrypted; **sends a read receipt for new messages by default** —
   pass `mark_as_read=false` to read without "Read"), `line_search_messages`, `line_get_media`,
   `line_get_read_status`, `line_get_group_members`.
3. Write: `line_send_message` (`reply_to_message_id`, `{@mid}` / `{@all}` mentions),
   `line_send_media`, `line_unsend_message`.

Rules:

- **Sending, unsending and logging out act on the user's real account.** Confirm the recipient
  and the exact text / file with the user before calling those tools. Never retry a send blindly.
- `line_list_unread` hides official accounts by default and never marks anything read.
- If a tool returns `login_required`: call `line_login` (`mode="web"` opens a page,
  `mode="terminal"` returns `qr_text` — show it verbatim in a code block), then poll
  `line_login_status` (`include_qr=true` in terminal mode). Relay a PIN to the user immediately
  (≈60 s); they type it **on the phone**. There is no password.
- MIDs are opaque tokens — pass them exactly as returned.
- Media from `line_get_media` is saved under `~/Downloads/LINE/<chat>/`.

## Without MCP (Python)

```python
from src.account import open_account

acct = open_account()                           # LINE_PLATFORM, default "chrome"; "mac" / "android" also work
acct.list_unread()                              # same results as the MCP tools
acct.get_messages("C…", mark_as_read=False)     # decrypted
acct.send_message("U…", "hi")                   # E2EE handled automatically; confirm first
```

Login from the command line: `.venv/bin/python scripts/qr_login_standalone.py` (prints QR + PIN).
Method list, E2EE / media / token-refresh internals, configuration and the procedure for new
extension versions: see [docs/CHROME.md](docs/CHROME.md).
