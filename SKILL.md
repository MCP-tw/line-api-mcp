---
name: line-client
description: LINE messaging integration via Chrome extension gateway. Send/read LINE messages, manage contacts, groups, profile, and reactions. Authenticate with QR code login. Provides HMAC-signed API access through the Chrome extension gateway (line-chrome-gw.line-apps.com).
---

# LINE Client Skill

Full LINE messaging client via the Chrome extension gateway JSON API.

## Repo & Files

- **Repo:** `/data/workspace/line-client` ([github.com/2manslkh/line-api](https://github.com/2manslkh/line-api))
- **Main client:** `src/chrome_client.py` → `LineChromeClient`
- **QR login:** `src/auth/qr_login.py` → `QRLogin`
- **HMAC signer:** `src/hmac/signer.js` (Node.js, auto-starts on port 18944)
- **Token storage:** `~/.line-client/tokens.json`
- **Certificate cache:** `~/.line-client/sqr_cert`
- **WASM files:** `lstm.wasm` + `lstmSandbox.js` (required, in repo root)

## Quick Start

```python
import json
from pathlib import Path
from src.chrome_client import LineChromeClient

tokens = json.loads((Path.home() / ".line-client" / "tokens.json").read_text())
client = LineChromeClient(auth_token=tokens["auth_token"])

# Send a message (E2EE chats are encrypted automatically if keys are stored)
client.send_message("C...", "Hello!")
client.send_message("U...", "Hello!")

# Get profile
profile = client.get_profile()
```

Tokens expire in ~7 days. If expired (`APIError(10051)`), re-run QR login.

## E2EE (Letter Sealing)

`send_message()` encrypts automatically and `get_recent_messages()` / `get_previous_messages()` /
`on_message()` decrypt automatically, once E2EE keys are stored.

- Keys come from **QR login**: the phone sends its key chain encrypted to a Curve25519 key generated
  inside the LTSM WASM; `QRLogin` unwraps it and saves exported keys to `~/.line-client/e2ee_keys.json` (0600).
  Accounts logged in before this change must **re-run QR login** once.
- All crypto runs in the extension's own `lstm.wasm` via the Node signer (`/ltsm` route); Python side is
  `src/e2ee/manager.py` (port of the 3.7.2 extension's E2EE manager).
- `LineChromeClient(token, e2ee=None)` — `None`: use keys if present; `True`: require; `False`: disable.
- Supported: text (contentType 0) and location (15), 1:1 and groups, spec V1/V2. Media (images/files) is not.
- Error 82 (`E2EE_RETRY_ENCRYPT`) means the chat requires encryption but no keys are loaded.
- Messages that fail to decrypt keep their `chunks` and get an `_e2eeError` field.

## MCP Server

`src/mcp_server.py` exposes the client as an MCP server (stdio), so Claude Code / Claude Desktop
can search contacts and groups, list recent chats, read messages (E2EE decrypted) and send messages.

```bash
uv pip install --python .venv/bin/python -r requirements.txt   # needs mcp>=2
claude mcp add line -- /path/to/repo/.venv/bin/python /path/to/repo/scripts/mcp_server.py
```

Claude Desktop (`claude_desktop_config.json`):

```json
{"mcpServers": {"line": {"command": "/path/to/repo/.venv/bin/python",
                         "args": ["/path/to/repo/scripts/mcp_server.py"]}}}
```

| Tool | What it does | LINE API calls |
|---|---|---|
| `line_login(mode, theme, open_browser)` | `mode="web"` (default) opens a local page with the QR code / PIN; `"terminal"` returns the QR as text (`qr_text`) to show in the chat / terminal (`theme` dark/light); `"both"`; stores token + E2EE keys | QR login flow |
| `line_logout(forget_certificate)` | logoutV2, then delete local token + this account's E2EE keys (certificate kept so the next login skips the PIN, like the extension) | `logoutV2` |
| `line_login_status(include_qr, theme)` | login progress (`waiting_scan` → `waiting_pin` + PIN → `done`); `include_qr` returns the current QR text (it is replaced when the old one expires) | none |
| `line_whoami` | logged-in account, E2EE status | none after start-up |
| `line_search_contacts(query, limit, refresh)` | friends by name / your nickname → `mid` | `getAllContactIds`, `getContactsV2` (once, cached) |
| `line_search_groups(query, limit, include_invited, refresh)` | groups by name → `chat_id` | `getAllChatMids`, `getChats` (once, cached) |
| `line_list_recent_chats(limit, refresh, exclude_official)` | recent chats by latest activity, unread count, last message | `getMessageBoxes` (+ names for unknown chats) |
| `line_get_messages(chat_id, count, before_message_id, mark_as_read, refresh)` | messages, oldest first, decrypted; sends a read receipt for new incoming messages (default, like opening the chat) | `getRecentMessagesV2` / `getPreviousMessagesV2WithRequest` |
| `line_send_message(chat_id, text, reply_to_message_id)` | send text (auto E2EE); reply to a message; `{@mid}` / `{@all}` mentions in groups | `negotiateE2EEPublicKey` / group key (first time), `sendMessage` |
| `line_list_unread(limit, messages_per_chat, exclude_official)` | unread chats by latest activity, counts, @mention flag, last ≤5 messages; hides official accounts by default (contact.type 8) | `getMessageBoxes` (+ `getContactsV2`, cached) |
| `line_get_media(chat_id, message_id, original, save)` | image thumbnail (default) / original shown to the model; files, video, audio saved to `~/Downloads/LINE/<chat>/` (text files inline); E2EE media decrypted | `acquireEncryptedAccessToken` (once), OBS `object_info.obs` + GET |
| `line_get_group_members(chat_id, include_invitees)` | members of a group (mid, name, your nickname, friend?) | `getChats`, `getContactsV2` (cached) |
| `line_search_messages(chat_id, query, max_pages, limit)` | text search in one chat by scrolling back (50/page, random pause per page, ≤10 pages) | `getRecentMessagesV2`, `getPreviousMessagesV2WithRequest` |
| `line_send_media(chat_id, file_path, quality, as_file)` | send an image (original by default, GPS stripped; or "standard" ~1280² JPEG) or any file (video/audio as file); V1 plain upload or V2 encrypted media chosen like the extension | V1: `sendMessage` → OBS POST `/r/talk/m/{id}`; V2: `determineMediaMessageFlow`, OBS POST `/r/talk/emi\|emf/reqid-…` + `__ud-preview` → encrypted `sendMessage` |
| `line_get_read_status(chat_id, message_ids, count, mine_only, refresh)` | who read a message — yours or anyone's (groups: read / not read per member, sender and you excluded); `line_get_messages` also adds `read_count` to your messages like the extension's "Read N" | `getMessageReadRange` (cached 30 s) |
| `line_unsend_message(chat_id, message_id)` | retract your own message (within `function.chatroom.message.unsend.timelimit`, 24h default) | `unsendMessage` (+ `getRecentMessagesV2` if the message isn't cached) |

Login from the AI: when a tool returns `login_required`, the model calls `line_login` (web page, or the QR printed
in the chat with `mode="terminal"`), the page opens in
your browser, you scan the QR with the LINE app and type the PIN (if shown) on the phone. No password.

Request pattern mirrors the LINE Chrome extension 3.7.2: `getProfile` + `getConfigurations` at start,
lists fetched once and cached like the extension's store, page sizes from the server's `limit.sync.*`
config, at most 3 concurrent batched requests, 50 messages per page. Tool calls are serialised.

**Token refresh** (like the extension): the full `tokenV3IssueResult` is stored in `~/.line-client/tokens.json`;
the access token is renewed via `/api/auth/tokenRefresh` when `tokenIssueTimeEpochSec + durationUntilRefreshInSec`
passes, or when a call returns `MUST_REFRESH_V3_TOKEN` (119) — then the call is resent. `AUTH_RETRY_REQUIRED`
backs off per `refreshApiRetryPolicy`; `AUTH_INVALID_REQUEST` means the refresh token is dead → `line_login`.

**Caching** (no SSE, so short TTLs stand in for the extension's live store): friends / groups once per
session; chat list 30 s (`LINE_CACHE_BOXES_TTL`); a chat's latest 50 messages 60 s (`LINE_CACHE_MESSAGES_TTL`);
media in memory (64 MB, like react-query `obsResource`); sent / unsent messages update the cache directly.
Tools take `refresh=true` to force a reload.

**Human-like pacing** (`src/pacing.py`): the extension never sleeps because a person drives it; the MCP adds
that rhythm back with random, right-skewed delays (never the same twice):
think time before each action (0.8–2.5 s, occasional extra 1–3 s pause), reading time before replying to a
chat just read (2–4 s), typing time from the text length (5–8 chars/s, capped ~6–8 s), 1–2 s before unsending.
Tune with `LINE_DELAY_*` / `LINE_TYPING_*` env vars, disable with `LINE_PACING=0`.
`line_get_messages(mark_as_read=true)` also sends a read receipt (`sendChatChecked`); off by default.
Transient errors are retried like the extension's axios config (3 times, 1 s → 2 s → 4 s, ±20%).

## QR Login (Authentication)

QR login requires user interaction: scan QR on phone + enter PIN.

```python
from src.hmac import HmacSigner
from src.auth.qr_login import QRLogin
import qrcode

signer = HmacSigner(mode="server")
login = QRLogin(signer)
result = login.run(
    on_qr=lambda url: send_qr_image_to_user(qrcode.make(url)),
    on_pin=lambda pin: send_pin_to_user_IMMEDIATELY(pin),  # TIME SENSITIVE!
    on_status=lambda msg: print(msg),
)
# result.auth_token, result.mid, result.refresh_token
```

**Critical:** The PIN must reach the user within ~60 seconds. Send it the instant `on_pin` fires.

### QR Login State Machine
1. `createSession` → session ID
2. `createQrCode` → callback URL (append `?secret={curve25519_pubkey}&e2eeVersion=1`)
3. `checkQrCodeVerified` — poll until scan (uses `X-Line-Session-ID`, no `origin` header)
4. **`verifyCertificate`** — MUST be called even if it fails (required state transition!)
5. `createPinCode` → 6-digit PIN (skip if cert verified in step 4)
6. `checkPinCodeVerified` — poll until user enters PIN
7. `qrCodeLoginV2` → JWT token + certificate + refresh token

### Server-Side Login Script
```bash
python scripts/qr_login_server.py /tmp/qr.png
```
Emits JSON events on stdout: `{"event": "qr", "path": "...", "url": "..."}`, `{"event": "pin", "pin": "123456"}`, `{"event": "done", "mid": "U..."}`.

### Standalone Login (Recommended for Agents)

Best for automation — writes QR/PIN/status to files for fast pickup:

```bash
# 1. Start HMAC signer
cd /path/to/line-client && node src/hmac/signer.js serve &

# 2. Run login (background)
python3 scripts/qr_login_standalone.py &

# 3. Watch for QR (send to user via messaging)
# File: /data/workspace/line_qr.png

# 4. Watch for PIN (relay to user IMMEDIATELY — 60s window!)
# File: /data/workspace/line_pin.txt

# 5. Check completion
# File: /data/workspace/line_done.txt → "OK:<mid>" or "FAILED"
```

**Agent orchestration pattern:**
```bash
# Start login in background
nohup python3 scripts/qr_login_standalone.py > /tmp/line_login.log 2>&1 &

# Poll for QR ready
while [ ! -f /data/workspace/line_status.txt ] || ! grep -q QR_READY /data/workspace/line_status.txt; do
  sleep 0.5
done
# → Send /data/workspace/line_qr.png to user

# Poll for PIN (fast — check every 0.2s)
while [ ! -f /data/workspace/line_pin.txt ]; do
  sleep 0.2
done
PIN=$(cat /data/workspace/line_pin.txt)
# → Send PIN to user IMMEDIATELY

# Poll for completion
while [ ! -f /data/workspace/line_done.txt ]; do
  sleep 1
done
# → Check result
```

**Critical learnings:**
- Always clear `~/.line-client/sqr_cert` before login to force PIN prompt
- PIN window is ~60 seconds — relay speed is everything
- The standalone script clears cert automatically
- If running from a subagent, the subagent tool-call latency can eat the PIN window
- Best approach: poll PIN file from main thread with minimal sleep interval

### Dependencies

```bash
# Debian/Ubuntu (no pip needed)
apt-get install -y python3-requests python3-qrcode python3-pil python3-nacl python3-cryptography python3-httpx python3-rsa python3-pycryptodome

# Also need Crypto alias if pycryptodome installs as Cryptodome
ln -sf /usr/lib/python3/dist-packages/Cryptodome /usr/lib/python3/dist-packages/Crypto
```

## All API Methods

### Contacts & Friends

| Method | Args | Description |
|--------|------|-------------|
| `get_profile()` | — | Get your own profile (displayName, mid, statusMessage, etc.) |
| `get_contact(mid)` | mid: str | Get a single contact's profile |
| `get_contacts(mids)` | mids: list[str] | Get multiple contacts |
| `get_all_contact_ids()` | — | List all friend MIDs |
| `find_contact_by_userid(userid)` | userid: str | Search by LINE ID |
| `find_and_add_contact_by_mid(mid)` | mid: str | Add friend by MID |
| `find_contacts_by_phone(phones)` | phones: list[str] | Search by phone numbers |
| `add_friend_by_mid(mid)` | mid: str | Add friend (RelationService) |
| `get_blocked_contact_ids()` | — | List blocked MIDs |
| `get_blocked_recommendation_ids()` | — | List blocked recommendations |
| `block_contact(mid)` | mid: str | Block a contact |
| `unblock_contact(mid)` | mid: str | Unblock a contact |
| `block_recommendation(mid)` | mid: str | Block a friend suggestion |
| `update_contact_setting(mid, flag, value)` | mid, flag: int, value: str | Update contact setting (e.g. mute) |
| `get_favorite_mids()` | — | List favorited contact MIDs |
| `get_recommendation_ids()` | — | List friend suggestions |

### Messages

| Method | Args | Description |
|--------|------|-------------|
| `send_message(to, text, ...)` | to: str, text: str, reply_to: str (opt) | Send a text message. Supports replies via `reply_to=message_id` |
| `unsend_message(message_id)` | message_id: str | Unsend/delete a sent message |
| `get_recent_messages(chat_id, count=50)` | chat_id: str | Get latest messages in a chat |
| `get_previous_messages(chat_id, end_seq, count=50)` | chat_id, end_seq: int | Paginated history (older messages) |
| `get_messages_by_ids(message_ids)` | message_ids: list[str] | Fetch specific messages |
| `get_message_boxes(count=50)` | — | Get chat list with last message (inbox view) |
| `get_message_boxes_by_ids(chat_ids)` | chat_ids: list[str] | Get specific chats with last message |
| `get_message_read_range(chat_ids)` | chat_ids: list[str] | Get read receipt info |
| `send_chat_checked(chat_id, last_message_id)` | chat_id, last_message_id: str | Mark messages as read |
| `send_chat_removed(chat_id, last_message_id)` | chat_id, last_message_id: str | Remove chat from inbox |
| `send_postback(to, postback_data)` | to, postback_data: str | Send postback (bot interactions) |

### Chats & Groups

| Method | Args | Description |
|--------|------|-------------|
| `get_chats(chat_ids, with_members=True, with_invitees=True)` | chat_ids: list[str] | Get chat/group details |
| `get_all_chat_mids()` | — | List all chat MIDs (groups + invites) |
| `create_chat(name, target_mids)` | name: str, target_mids: list[str] | Create a new group chat |
| `accept_chat_invitation(chat_id)` | chat_id: str | Accept group invite |
| `reject_chat_invitation(chat_id)` | chat_id: str | Reject group invite |
| `invite_into_chat(chat_id, mids)` | chat_id: str, mids: list[str] | Invite users to group |
| `cancel_chat_invitation(chat_id, mids)` | chat_id: str, mids: list[str] | Cancel pending invites |
| `delete_other_from_chat(chat_id, mids)` | chat_id: str, mids: list[str] | Kick members from group |
| `leave_chat(chat_id)` | chat_id: str | Leave a group chat |
| `update_chat(chat_id, updates)` | chat_id: str, updates: dict | Update group name/settings |
| `set_chat_hidden_status(chat_id, hidden)` | chat_id: str, hidden: bool | Archive/unarchive a chat |
| `get_rooms(room_ids)` | room_ids: list[str] | Get legacy room info |
| `invite_into_room(room_id, mids)` | room_id: str, mids: list[str] | Invite to legacy room |
| `leave_room(room_id)` | room_id: str | Leave legacy room |

### Reactions

| Method | Args | Description |
|--------|------|-------------|
| `react(message_id, reaction_type)` | message_id: str, type: int | React to a message. Types: 2=like, 3=love, 4=laugh, 5=surprised, 6=sad, 7=angry |
| `cancel_reaction(message_id)` | message_id: str | Remove your reaction |

### Profile & Settings

| Method | Args | Description |
|--------|------|-------------|
| `update_profile_attributes(attr, value, meta={})` | attr: int, value: str | Update profile. Attrs: 2=DISPLAY_NAME, 16=STATUS_MESSAGE, 4=PICTURE_STATUS |
| `update_status_message(message)` | message: str | Shortcut: update status message |
| `update_display_name(name)` | name: str | Shortcut: update display name |
| `get_settings()` | — | Get all account settings |
| `get_settings_attributes(attr_bitset)` | attr_bitset: int | Get specific settings |
| `update_settings_attributes(attr_bitset, settings)` | attr_bitset: int, settings: dict | Update settings |

### Polling & Events

| Method | Args | Description |
|--------|------|-------------|
| `get_last_op_revision()` | — | Get latest operation revision number |
| `fetch_ops(count=50)` | — | Fetch pending operations (may long-poll) |
| `poll()` | — | Generator yielding operations as they arrive |
| `on_message(handler)` | handler: Callable(msg, client) | Start polling thread, calls handler on new messages. Op types: 26=SEND_MESSAGE, 27=RECEIVE_MESSAGE |
| `stop()` | — | Stop the polling thread |

### Other Services

| Method | Args | Description |
|--------|------|-------------|
| `get_server_time()` | — | Get LINE server timestamp |
| `get_configurations()` | — | Get server configurations |
| `get_rsa_key_info()` | — | Get RSA key for auth |
| `issue_channel_token(channel_id)` | channel_id: str | Issue channel token (LINE Login/LIFF) |
| `get_buddy_detail(mid)` | mid: str | Get official account info |
| `report_abuse(mid, category=0, reason="")` | mid: str | Report a user |
| `add_friend_by_mid(mid)` | mid: str | Add friend (RelationService) |
| `logout()` | — | Logout and invalidate token |

## MID Format

LINE identifies entities by MID:
- `U...` or `u...` → User (toType=0)
- `C...` or `c...` → Group chat (toType=2)
- `R...` or `r...` → Room (toType=1)

The client auto-detects `toType` from the MID prefix when sending messages.

## HMAC Signing

All API calls require `X-Hmac` header. The WASM signer handles this automatically:
- Derives key from version "3.7.1" + access token via proprietary KDF (in lstm.wasm)
- Signs `path + body` → base64 → `X-Hmac`
- Server mode: ~13ms/sign (Node.js HTTP server on port 18944, auto-started)
- Subprocess mode: ~2s/sign (fallback)

## Error Handling

```python
from src.chrome_client import APIError

try:
    client.send_message(mid, "test")
except APIError as e:
    print(e.code, e.api_message)
    # 10051 = session expired / invalid
    # 10052 = HTTP error from backend
    # 10102 = invalid arguments
```

## Architecture

```
User's Phone (LINE app)
    ↕ (scan QR / enter PIN)
LINE Servers (line-chrome-gw.line-apps.com)
    ↕ (JSON REST + X-Hmac signing)
LineChromeClient (this repo)
    ↕ (WASM HMAC via Node.js signer)
lstm.wasm + lstmSandbox.js
```

The Chrome Gateway translates JSON ↔ Thrift internally. We never deal with Thrift binary — everything is clean JSON.
