# line-api-mcp

An unofficial client for a **personal LINE account**, speaking the same JSON gateway as the
LINE Chrome extension (**3.7.2**), plus an **MCP server** so Claude Code / Claude Desktop can
read and send LINE messages for you.

- Letter Sealing (E2EE) for 1:1 and groups: text, images and files, sent and received
- Contacts, groups, chat list, unread overview, read status (who read / who did not)
- Replies, group @mentions, unsend, message search
- QR login (web page or QR printed in the terminal), automatic token refresh, logout
- Request pattern, caching and media handling modelled on the extension's own code, plus
  random human-like pacing when driven by an AI

> **Unofficial.** This talks to LINE's servers the way the Chrome extension does, using your own
> account. It is not endorsed by LINE and may break whenever the extension changes; automating
> a personal account can violate LINE's terms of use. Use it for your own account, gently.

Based on [2manslkh/line-api](https://github.com/2manslkh/line-api), updated for extension 3.7.2.

- **[docs/API_STATUS.md](docs/API_STATUS.md)** — every API before / after the 3.7.2 update, whether it was checked against the extension's code and whether it was tested live.
- **[README_LEGACY.md](README_LEGACY.md)** — the README as it was before the update (3.7.1).
- **[docs/NATIVE.md](docs/NATIVE.md)** — the separate **native client** (`src/native/`). It talks to LINE as the LINE for Mac app does: Thrift Compact over HTTP/2 to legy, pure-Python E2EE and sync long polling. The doc covers its status and what is still unverified. It shares the desktop login slot with LINE for Mac / Windows.

---

## Contents

1. [Install](#install)
2. [Log in](#log-in)
3. [MCP server](#mcp-server)
4. [Python client](#python-client)
5. [How it works](#how-it-works)
6. [Configuration](#configuration)
7. [Tests](#tests)
8. [When the extension updates](#when-the-extension-updates)
9. [Files](#files)

---

## Install

Requirements: Python 3.12, Node.js (runs the extension's WASM for request signing and E2EE).

```bash
git clone https://github.com/CH-Chang/line-api-mcp.git
cd line-api-mcp
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

`lstm.wasm` / `lstmSandbox.js` in the repo root come from the extension (3.7.2) and are required.

## Log in

LINE's QR login has **no password**: scan the QR with the LINE app on your phone; if a PIN is
shown, type it **on the phone** (within about a minute). When the saved login certificate is still
valid the PIN step is skipped.

| Way | How |
|---|---|
| From Claude (MCP) | ask "log in to LINE" → `line_login` opens a local web page (`mode="web"`), or prints the QR in the chat (`mode="terminal"`, `theme="light"` for light terminals), or both |
| Command line | `.venv/bin/python scripts/qr_login_standalone.py` — prints the QR and PIN in the terminal and also writes `LINE_QR_PATH` / `LINE_PIN_PATH` / `LINE_STATUS_PATH` / `LINE_DONE_PATH` files for automation |

Login stores in `~/.line-client/` (all `0600`):

- `tokens.json` — the full `tokenV3IssueResult` (access + refresh token, expiry, retry policy)
- `e2ee_keys.json` — your E2EE private keys, unwrapped from the key chain the phone sends during QR login
- `sqr_cert` — login certificate (lets the next login skip the PIN)

The access token is refreshed automatically (see [Token refresh](#token-refresh)); after a
`line_logout`, or if the refresh token is no longer valid, log in again.

## MCP server

Register it once (any directory works):

```bash
claude mcp add -s user line -- /path/to/line-api-mcp/.venv/bin/python /path/to/line-api-mcp/scripts/mcp_server.py
```

Claude Desktop (`claude_desktop_config.json`):

```json
{"mcpServers": {"line": {"command": "/path/to/line-api-mcp/.venv/bin/python",
                         "args": ["/path/to/line-api-mcp/scripts/mcp_server.py"]}}}
```

After changing the code, reconnect it in Claude Code with `/mcp` → `line` → Reconnect.

### Tools

| Tool | What it does |
|---|---|
| **Session** | |
| `line_login(mode, theme, open_browser)` | QR login: `mode="web"` (local page with QR / PIN), `"terminal"` (QR as text, `qr_text`), `"both"` |
| `line_login_status(include_qr, theme)` | progress: `waiting_scan` → `waiting_pin` (+ PIN) → `done`; `include_qr` returns the refreshed QR text |
| `line_logout(forget_certificate)` | `logoutV2`, delete local token and this account's E2EE keys; certificate kept unless asked |
| `line_whoami()` | logged-in account, E2EE status |
| **Find** | |
| `line_search_contacts(query, limit, refresh)` | friends by display name or your nickname → `mid` |
| `line_search_groups(query, limit, include_invited, refresh)` | groups by name → `chat_id` |
| `line_get_group_members(chat_id, include_invitees)` | members of a group (name, your nickname, friend or not) |
| `line_list_recent_chats(limit, refresh, exclude_official)` | chats by latest activity, unread count, last message |
| `line_list_unread(limit, messages_per_chat, exclude_official, refresh)` | unread chats, counts, whether you were @mentioned, last ≤5 messages; official accounts hidden by default; does **not** mark read |
| **Read** | |
| `line_get_messages(chat_id, count, before_message_id, mark_as_read, refresh)` | messages oldest first, decrypted; your messages carry `read_count`; sends a read receipt for new incoming messages by default (like opening the chat) |
| `line_search_messages(chat_id, query, max_pages, limit)` | text search by scrolling back (50 per page, ≤10 pages) |
| `line_get_read_status(chat_id, message_ids, count, mine_only, refresh)` | who read a message and who did not (groups: current members only) |
| `line_get_media(chat_id, message_id, original, save)` | image thumbnail / original shown to the model; files, video, audio saved to `~/Downloads/LINE/<chat>/` (small text files inline) |
| **Write** | |
| `line_send_message(chat_id, text, reply_to_message_id)` | send text; reply to a message; `{@mid}` / `{@all}` become @mentions in groups |
| `line_send_media(chat_id, file_path, quality, as_file)` | send an image (`"original"` default, GPS removed; or `"standard"` ≈1280² JPEG) or a file (video/audio are sent as files) |
| `line_unsend_message(chat_id, message_id)` | retract your own message (within the server limit, 24 h default) |

Write tools ask the model to confirm the recipient and content with you first.

### Behaviour

- **Like the extension:** start-up calls `getProfile` + `getConfigurations`; lists use the server's
  `limit.sync.*` page sizes and at most 3 concurrent requests; transient errors are retried
  (network, 5xx, `UNKNOWN_ERROR`, `SHOULD_RETRY`: 3 times, 1 s → 2 s → 4 s); thumbnails before
  originals, `object_info.obs` before saving a file.
- **Caching** (the extension keeps a live store fed by SSE; this has no SSE, so short TTLs):
  friends / groups once per session, chat list 30 s, a chat's latest 50 messages 60 s, media in
  memory (64 MB). Sending / unsending updates the cache directly. `refresh=true` forces a reload.
- **Read receipts:** same rule as the extension — only up to the newest incoming message newer than
  your last-seen one; nothing is sent when there is nothing new.
- **Human-like pacing:** the extension never sleeps (a person drives it), so when an AI drives it
  random, right-skewed delays are added: think time before actions (0.8–2.5 s, occasional longer
  pause), reading time before replying (2–4 s), typing time from the text length (5–8 chars/s),
  choosing a file (1.5–4 s), scrolling (0.6–1.8 s per page), thumbnails (0.3–1 s), unsend (1–2 s).
  Tool calls are serialised, one action at a time.

## Python client

```python
from src.chrome_client import LineChromeClient
from src.auth.token_store import load, save_token_v3

rec = load()
client = LineChromeClient(
    auth_token=rec["auth_token"],
    refresh_token=rec.get("refresh_token"), token_v3=rec.get("token_v3"),
    on_token_refresh=save_token_v3,        # persist refreshed tokens
)                                          # E2EE keys are loaded automatically if stored

mid = next(c["mid"] for c in client.get_contacts(client.get_all_contact_ids())
           if c and c.get("displayName") == "Alice")
client.send_message(mid, "hi")                                    # encrypted if the chat is Letter Sealed
client.send_media(mid, open("photo.jpg", "rb").read(), "photo.jpg")
for m in client.get_recent_messages(mid):                         # decrypted
    print(m.get("from"), m.get("text"))
```

Errors raise `APIError(code, message, data)`; `data["code"]` is the TalkException code
(e.g. `82` E2EE_RETRY_ENCRYPT, `119` MUST_REFRESH_V3_TOKEN — handled automatically).

### Methods

`sync_reason` (default 1 = UNKNOWN) is the trailing argument the extension sends on reads.

**Profile & settings** — `get_profile(sync_reason)`, `get_settings(sync_reason)`,
`get_settings_attributes(attrs)`, `update_settings_attributes(attrs, settings)`,
`update_profile_attributes(attr, value, meta)`, `update_status_message(message)`,
`update_display_name(name)`, `get_configurations(region, sync_reason)` → `{"configMap": …}`,
`get_server_time()`, `get_rsa_key_info()`

**Contacts** — `get_all_contact_ids(sync_reason)`, `get_contact(mid, forcibly)`,
`get_contacts(mids, forcibly, sync_reason)` (cached, batched, 3 concurrent),
`get_contacts_v2(mids, sync_reason)` (raw), `find_contact_by_userid(userid)`,
`find_contacts_by_phone(phones)`, `add_friend_by_mid(mid, tracking_meta)`,
`find_and_add_contact_by_mid(mid)`, `block_contact(mid)`, `unblock_contact(mid)`,
`get_blocked_contact_ids(sync_reason)`, `get_favorite_mids()`, `update_contact_setting(mid, flag, value)`,
`get_recommendation_ids(sync_reason)`, `get_blocked_recommendation_ids(sync_reason)`,
`block_recommendation(mid)`, `get_buddy_detail(mid)`

**Chats & groups** — `get_all_chat_mids(sync_reason)`, `get_chats(chat_ids, with_members, with_invitees, sync_reason)`,
`get_groups(chat_mids, forcibly, sync_reason)` (cached, batched), `create_chat(name, target_mids)`,
`update_chat(chat, updated_attribute)`, `invite_into_chat(chat_id, mids)`, `cancel_chat_invitation(chat_id, mids)`,
`accept_chat_invitation(chat_id)`, `reject_chat_invitation(chat_id)`, `delete_other_from_chat(chat_id, mids)`,
`leave_chat(chat_id)`, `set_chat_hidden_status(chat_id, last_message_id, hidden)`,
`get_rooms(room_ids)`, `invite_into_room(room_id, mids)`, `leave_room(room_id)`

**Messages** — `send_message(to, text, content_type, content_metadata, reply_to)`,
`compose_mentions(parts)` → `(text, metadata)` for @mentions, `unsend_message(message_id)`,
`get_recent_messages(chat_id, count, decrypt)`, `get_recent_messages_multi(chat_ids, count)`,
`get_previous_messages(chat_id, end_message_id, delivered_time, count, sync_reason)`,
`get_messages_by_ids(message_ids)`, `get_message_boxes(count, page_size, active_only)`,
`get_message_boxes_by_ids(chat_ids, sync_reason)`, `get_message_read_range(chat_ids, sync_reason)`,
`send_chat_checked(chat_id, last_message_id)`, `send_chat_removed(chat_id, last_message_id)`,
`react(message_id, reaction_type)`, `cancel_reaction(message_id)`,
`send_postback(message_id, url, chat_mid, origin_mid)`, `decrypt_messages(messages)`, `is_e2ee_chat(chat_id)`

**Media** — `send_media(to, data, name, photo_resolution, as_file)`,
`download_media(message, preview, max_bytes)`, `media_object_info(message)`, `media_path(message, preview)`,
`get_encrypted_access_token(feature, renew)`, `obs_upload(...)`, `encrypt_media(...)`, `decrypt_media(...)`,
`talk_meta(message_id)`

**Auth** — `renew_token()`, `token_expires_at()`, `logout()`, `issue_channel_token(channel_id)`,
`report_abuse(abuse_report_entry)`

**Events** — `get_last_op_revision()`, `fetch_ops(count)`, `poll()`, `on_message(handler)`, `stop()`.
The 3.7.2 extension no longer uses `fetchOps` (it receives operations over SSE at
`/api/operation/receive`), so these may stop working.

### MID format

`U…` user (toType 0), `C…` group (2), `R…` room (1). Gateway MIDs are opaque tokens: pass them
exactly as returned (case-sensitive) — E2EE uses them in the authenticated data.

## How it works

```
Phone (LINE app) ──scan QR / PIN──┐
                                  ▼
LINE servers: line-chrome-gw.line-apps.com (JSON ↔ Thrift)   obs.line-apps.com (media)
        ▲  JSON + X-Hmac                                       ▲  encrypted OBS token
        │                                                      │
LineChromeClient (src/chrome_client.py) ── E2EEManager (src/e2ee/manager.py)
        │  sign / E2EE ops over localhost
        ▼
Node signer (src/hmac/signer.js) running the extension's lstm.wasm
```

### Browser fidelity

Every gateway request carries the same headers as the extension in Chrome (checked against a
real Chrome 157 capture, `tests/test_headers_offline.py`): `accept-language`, `cache-control`,
`pragma`, `priority`, `sec-ch-ua*`, `sec-fetch-*`, Chrome user-agent, `x-lal`, `accept-encoding:
gzip, deflate, br, zstd`, and the `lct` cookie — which is simply the access token, as the browser
keeps it. The SSE stream authenticates with that cookie only, like `EventSource`. Remaining
differences: TLS fingerprint and HTTP/2 (Python `requests` speaks HTTP/1.1), avatar / sticker
image loads, Sentry telemetry.

Sessions created by older versions of this tool (no stored cookies) are logged out automatically
by the MCP server on first use, which then asks for a fresh `line_login`.

### Request signing

Every gateway call carries `X-Hmac` = HMAC(key, path + body), where key =
`deriveKey(sha256(version), sha256(accessToken))` computed inside the extension's WASM
(`SecureKey` loaded with the extension's public token). The version string is part of the key,
which is why a version bump breaks every call until `3.7.x` is updated.

### E2EE (Letter Sealing)

All cryptography runs in the extension's own WASM, hosted by the Node signer (`/ltsm` route):
Curve25519 key exchange, key-chain unwrap, group shared keys, `encryptV1/V2`, `decryptV1/V2`.
Python handles the protocol around it (ported from the extension): negotiate keys
(`negotiateE2EEPublicKey`, `getLastE2EEGroupSharedKey`, `registerE2EEGroupKey`, …), build / parse
`chunks` (V2: salt | ciphertext | nonce | sender key id | receiver key id), and the extension's
send-retry table (82 retry encrypt, 98/100 send plain, 99 recreate group key, 83 key replaced → log in again).

### Media

Downloads and uploads go to OBS with the encrypted access token from `acquireEncryptedAccessToken`.
**V1** (plain) media: `sendMessage` first, then upload to `/r/talk/m/{messageId}`. **V2** (E2EE
"next", chosen via `determineMediaMessageFlow` like the extension): AES-256-CTR + HMAC-SHA256 with
keys from HKDF(`ENC_KM`, "FileEncryption"), upload to `/r/talk/{emi|emf|…}/reqid-…` (server returns
the OID) plus an encrypted 384² preview, then an encrypted `sendMessage` whose body carries the key.
Images are preprocessed like the extension: GPS EXIF zeroed, original by default, `standard` =
maxPixel 1280² JPEG q0.6, >20 MB / >100 MP → file.

### Token refresh

`tokens.json` holds the full `tokenV3IssueResult`. The client renews via `/api/auth/tokenRefresh`
when `tokenIssueTimeEpochSec + durationUntilRefreshInSec` has passed, or when a call fails with
`MUST_REFRESH_V3_TOKEN` (119) — then it resends that call. `AUTH_RETRY_REQUIRED` backs off per
`refreshApiRetryPolicy`; `AUTH_INVALID_REQUEST` means the refresh token is dead → log in again.

## Configuration

Environment variables (seconds unless noted):

| Variable | Default | Meaning |
|---|---|---|
| `LINE_CHROME_VERSION` | `3.7.2` | extension version used for request signing |
| `LINE_LOCALE` | `zh_TW` | `x-lal` / `accept-language` (zh-TW) and SSE `language`, like the extension |
| `LINE_BROWSER_VERSION` / `LINE_BROWSER_PLATFORM` | `157` / `macOS` | Chrome version / OS in `user-agent` and `sec-ch-ua*` |
| `LINE_PACING` | `1` | `0` disables human-like delays |
| `LINE_DELAY_ACTION` | `0.8,2.5` | think time before an action |
| `LINE_DELAY_READ_REPLY` | `2,4` | reading time before replying to a chat just read |
| `LINE_TYPING_CPS` / `LINE_TYPING_MAX` | `5,8` / `8` | typing speed (chars/s) / cap |
| `LINE_DELAY_ATTACH` | `1.5,4` | choosing a file and pressing send |
| `LINE_DELAY_SCROLL` | `0.6,1.8` | between history pages |
| `LINE_DELAY_THUMBNAIL` | `0.3,1.0` | before loading a thumbnail |
| `LINE_DELAY_UNSEND` | `1,2` | before unsending |
| `LINE_DELAY_DISTRACTION` | `0.08,1,3` | probability, min, max of an extra pause |
| `LINE_CACHE_BOXES_TTL` | `30` | chat list / read status cache |
| `LINE_CACHE_MESSAGES_TTL` | `60` | a chat's latest messages cache |
| `LINE_TERMINAL_QR` / `LINE_QR_THEME` | `1` / `dark` | standalone login: print QR in the terminal / terminal background |
| `LINE_QR_PATH`, `LINE_PIN_PATH`, `LINE_STATUS_PATH`, `LINE_DONE_PATH` | `/data/workspace/…` | standalone login output files |

## Tests

Offline (no network, no account; they use the real WASM and fake servers):

```bash
.venv/bin/python tests/test_e2ee_offline.py          # E2EE V1/V2, groups, retry table
.venv/bin/python tests/test_media_offline.py         # sending media V1/V2, upload failure
.venv/bin/python tests/test_token_refresh_offline.py # refresh, 119 interceptor, back-off

# native client (docs/NATIVE.md)
.venv/bin/python tests/test_native_offline.py         # native QR login flow
.venv/bin/python tests/test_native_e2ee_offline.py    # pure-Python E2EE vs the extension's WASM, both ways
.venv/bin/python tests/test_native_client_offline.py  # Thrift calls, path discovery, refresh, E2EE send, sync
.venv/bin/python tests/test_native_media_offline.py   # media crypto / paths / V2 send
.venv/bin/python tests/test_native_account_offline.py # caches, read receipts, read status, search
```

## When the extension updates

1. Compare `…/Extensions/ophjlpahpchlmihnnnihgmmeilfjmjjc/<version>/static/js/ltsm.wasm` with
   `lstm.wasm` (`shasum`).
2. Same hash → only bump the version: `LINE_CHROME_VERSION` (or `VERSION` in `src/hmac/signer.js`,
   `EXPECTED_VERSION` in `src/hmac/__init__.py`, `CHROME_VERSION` / headers in `src/chrome_client.py`,
   `src/auth/qr_login.py`).
3. Different hash → also copy `ltsm.wasm` → `lstm.wasm` and `ltsmSandbox.js` → `lstmSandbox.js`
   (same version together), and check the Emscripten module ids (`75511`, `1426`) and the
   extension token in the sandbox.
4. Diff the new `main.js` for changed request shapes (`SD("talk/thrift/…")` wrappers and their
   call sites) and run the offline tests.

## Files

```
src/chrome_client.py      gateway client: API methods, retries, caching, media, token refresh
src/e2ee/manager.py       Letter Sealing: keys, negotiation, encrypt / decrypt, media flow
src/media.py              attachment preprocessing (GPS strip, resize, preview, limits)
src/pacing.py             random human-like delays
src/mcp_server.py         MCP server (tools above)
src/auth/qr_login.py      QR login + E2EE key-chain unwrap
src/auth/login_web.py     login web page / terminal QR
src/auth/token_store.py   ~/.line-client/tokens.json
src/hmac/                 Node signer (HMAC + /ltsm E2EE ops) and its Python bridge
scripts/mcp_server.py     MCP entry point
scripts/qr_login_standalone.py  command-line login
src/native/               native (LINE for Mac) client — see docs/NATIVE.md
scripts/native_qr_login.py  native QR login in the terminal
tests/                    offline tests
lstm.wasm, lstmSandbox.js extension WASM + loader (3.7.2)
```
