# Chrome client (LINE Chrome extension 3.7.2)

> **LINE for Chrome ends on 2027-01-26 (Tue).** LINE announced it on 2026-11-24 ([Bangkok Post](https://www.bangkokpost.com/life/tech/3371621/line-to-end-chrome-whale-browser-extensions-in-jan-2027)).
> From 00:00 that day, Taiwan time, every request of this client is refused before it is sent
> (`src/chrome/eol.py`); logging out still deletes the local files. The announcement as reported gives no
> hour. Use `LINE_PLATFORM=android` or `mac` instead.

`src/chrome/` talks to LINE's JSON gateway exactly as the LINE Chrome extension (**3.7.2**) does.
It is the client behind the MCP server ([MCP.md](MCP.md)).

- Letter Sealing (E2EE) for 1:1 and groups: text, images and files, sent and received
- Contacts, groups, chat list, unread overview, read status (who read / who did not)
- Replies, group @mentions, unsend, message search
- QR login (web page or QR printed in the terminal), automatic token refresh, logout
- Request pattern, caching and media handling modelled on the extension's own code

Status next to the other platforms, and what changed in every call from 3.7.1 to 3.7.2:
[API_STATUS.md](API_STATUS.md).

## Log in

LINE's QR login has **no password**: scan the QR with the LINE app on your phone; if a PIN is
shown, type it **on the phone** (within about a minute). When the saved login certificate is still
valid the PIN step is skipped.

| Way | How |
|---|---|
| From Claude (MCP) | ask "log in to LINE" → `line_login` opens a local web page (`mode="web"`), or prints the QR in the chat (`mode="terminal"`, `theme="light"` for light terminals), or both |
| Command line | `.venv/bin/python scripts/qr_login_standalone.py` prints the QR and PIN in the terminal and also writes `LINE_QR_PATH` / `LINE_PIN_PATH` / `LINE_STATUS_PATH` / `LINE_DONE_PATH` files for automation |

Login stores in `~/.line-client/` (all `0600`):

- `tokens.json`: the full `tokenV3IssueResult` (access + refresh token, expiry, retry policy)
- `e2ee_keys.json`: your E2EE private keys, unwrapped from the key chain the phone sends during QR login
- `sqr_cert`: login certificate (lets the next login skip the PIN)

The access token is refreshed automatically (see [Token refresh](#token-refresh)); after a
logout, or if the refresh token is no longer valid, log in again.

## Python client

```python
from src.chrome.client import LineChromeClient
from src.common.token_store import load, save_token_v3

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

A runnable version: `examples/chrome_basic.py`.

Errors raise `APIError(code, message, data)`; `data["code"]` is the TalkException code
(e.g. `82` E2EE_RETRY_ENCRYPT, `119` MUST_REFRESH_V3_TOKEN, handled automatically).

### Methods

`sync_reason` (default 1 = UNKNOWN) is the trailing argument the extension sends on reads.

**Profile & settings**: `get_profile(sync_reason)`, `get_settings(sync_reason)`,
`get_settings_attributes(attrs)`, `update_settings_attributes(attrs, settings)`,
`update_profile_attributes(attr, value, meta)`, `update_status_message(message)`,
`update_display_name(name)`, `get_configurations(region, sync_reason)` → `{"configMap": …}`,
`get_server_time()`, `get_rsa_key_info()`

**Contacts**: `get_all_contact_ids(sync_reason)`, `get_contact(mid, forcibly)`,
`get_contacts(mids, forcibly, sync_reason)` (cached, batched, 3 concurrent),
`get_contacts_v2(mids, sync_reason)` (raw), `find_contact_by_userid(userid)`,
`find_contacts_by_phone(phones)`, `add_friend_by_mid(mid, tracking_meta)`,
`find_and_add_contact_by_mid(mid)`, `block_contact(mid)`, `unblock_contact(mid)`,
`get_blocked_contact_ids(sync_reason)`, `get_favorite_mids()`, `update_contact_setting(mid, flag, value)`,
`get_recommendation_ids(sync_reason)`, `get_blocked_recommendation_ids(sync_reason)`,
`block_recommendation(mid)`, `get_buddy_detail(mid)`

**Chats & groups**: `get_all_chat_mids(sync_reason)`, `get_chats(chat_ids, with_members, with_invitees, sync_reason)`,
`get_groups(chat_mids, forcibly, sync_reason)` (cached, batched), `create_chat(name, target_mids)`,
`update_chat(chat, updated_attribute)`, `invite_into_chat(chat_id, mids)`, `cancel_chat_invitation(chat_id, mids)`,
`accept_chat_invitation(chat_id)`, `reject_chat_invitation(chat_id)`, `delete_other_from_chat(chat_id, mids)`,
`leave_chat(chat_id)`, `set_chat_hidden_status(chat_id, last_message_id, hidden)`,
`get_rooms(room_ids)`, `invite_into_room(room_id, mids)`, `leave_room(room_id)`

**Messages**: `send_message(to, text, content_type, content_metadata, reply_to)`,
`compose_mentions(parts)` → `(text, metadata)` for @mentions, `unsend_message(message_id)`,
`get_recent_messages(chat_id, count, decrypt)`, `get_recent_messages_multi(chat_ids, count)`,
`get_previous_messages(chat_id, end_message_id, delivered_time, count, sync_reason)`,
`get_messages_by_ids(message_ids)`, `get_message_boxes(count, page_size, active_only)`,
`get_message_boxes_by_ids(chat_ids, sync_reason)`, `get_message_read_range(chat_ids, sync_reason)`,
`send_chat_checked(chat_id, last_message_id)`, `send_chat_removed(chat_id, last_message_id)`,
`react(message_id, reaction_type)`, `cancel_reaction(message_id)`,
`send_postback(message_id, url, chat_mid, origin_mid)`, `decrypt_messages(messages)`, `is_e2ee_chat(chat_id)`

**Media**: `send_media(to, data, name, photo_resolution, as_file)`,
`download_media(message, preview, max_bytes)`, `media_object_info(message)`, `media_path(message, preview)`,
`get_encrypted_access_token(feature, renew)`, `obs_upload(...)`, `encrypt_media(...)`, `decrypt_media(...)`,
`talk_meta(message_id)`

**Auth**: `renew_token()`, `token_expires_at()`, `logout()`, `issue_channel_token(channel_id)`,
`report_abuse(abuse_report_entry)`

**Events**: `get_last_op_revision()`, `fetch_ops(count)`, `poll()`, `on_message(handler)`, `stop()`.
The 3.7.2 extension no longer uses `fetchOps` (it receives operations over SSE at
`/api/operation/receive`), so these may stop working.

### MID format

`U…` user (toType 0), `C…` group (2), `R…` room (1). Gateway MIDs are opaque tokens: pass them
exactly as returned (case-sensitive). E2EE uses them in the authenticated data.

## How it works

```
Phone (LINE app) ──scan QR / PIN──┐
                                  ▼
LINE servers: line-chrome-gw.line-apps.com (JSON ↔ Thrift)   obs.line-apps.com (media)
        ▲  JSON + X-Hmac                                       ▲  encrypted OBS token
        │                                                      │
LineChromeClient (src/chrome/client.py) ── E2EEManager (src/chrome/e2ee.py)
        │  sign / E2EE ops over localhost
        ▼
Node signer (src/chrome/hmac/signer.js) running the extension's lstm.wasm
```

### Browser fidelity

Every gateway request carries the same headers as the extension in Chrome (checked against a
real Chrome 157 capture, `tests/test_headers_offline.py`): `accept-language`, `cache-control`,
`pragma`, `priority`, `sec-ch-ua*`, `sec-fetch-*`, Chrome user-agent, `x-lal`, `accept-encoding:
gzip, deflate, br, zstd`, and the `lct` cookie, which is simply the access token as the browser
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
`MUST_REFRESH_V3_TOKEN` (119), then resends that call. `AUTH_RETRY_REQUIRED` backs off per
`refreshApiRetryPolicy`; `AUTH_INVALID_REQUEST` means the refresh token is dead → log in again.

## Configuration

Environment variables for the Chrome client (pacing and cache settings: [MCP.md](MCP.md#configuration)):

| Variable | Default | Meaning |
|---|---|---|
| `LINE_CHROME_VERSION` | `3.7.2` | extension version used for request signing |
| `LINE_LOCALE` | `zh_TW` | `x-lal` / `accept-language` (zh-TW) and SSE `language`, like the extension |
| `LINE_BROWSER_VERSION` / `LINE_BROWSER_PLATFORM` | `157` / `macOS` | Chrome version / OS in `user-agent` and `sec-ch-ua*` |
| `LINE_TERMINAL_QR` / `LINE_QR_THEME` | `1` / `dark` | standalone login: print QR in the terminal / terminal background |
| `LINE_QR_PATH`, `LINE_PIN_PATH`, `LINE_STATUS_PATH`, `LINE_DONE_PATH` | `/data/workspace/…` | standalone login output files |

## When the extension updates

1. Compare `…/Extensions/ophjlpahpchlmihnnnihgmmeilfjmjjc/<version>/static/js/ltsm.wasm` with
   `lstm.wasm` (`shasum`).
2. Same hash → only bump the version: `LINE_CHROME_VERSION` (or `VERSION` in `src/chrome/hmac/signer.js`,
   `EXPECTED_VERSION` in `src/chrome/hmac/__init__.py`, `CHROME_VERSION` / headers in `src/chrome/client.py`,
   `src/chrome/qr_login.py`).
3. Different hash → also copy `ltsm.wasm` → `lstm.wasm` and `ltsmSandbox.js` → `lstmSandbox.js`
   (same version together), and check the Emscripten module ids (`75511`, `1426`) and the
   extension token in the sandbox. A text dump for reading the WASM: `wasm2wat lstm.wasm -o lstm.wat`
   (git-ignored).
4. Diff the new `main.js` for changed request shapes (`SD("talk/thrift/…")` wrappers and their
   call sites) and run the offline tests.
