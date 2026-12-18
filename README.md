# line-api-mcp

An unofficial client for a **personal LINE account**, plus an **MCP server** so Claude Code /
Claude Desktop can read and send LINE messages for you.

> **Unofficial.** This talks to LINE's servers with your own account, the way LINE's own apps do.
> It is not endorsed by LINE and may break whenever LINE changes something; automating a personal
> account can violate LINE's terms of use. Use it for your own account, gently.

Based on [2manslkh/line-api](https://github.com/2manslkh/line-api).

## One API, several platforms

```python
from src.account import open_account, start_login

acct = open_account("chrome")          # or "mac" / "android"; LINE_PLATFORM sets the default
acct.list_unread()
acct.get_messages(chat_id)
acct.send_message(chat_id, "hi {@U…}", reply_to_message_id=None)
```

`Account` (`src/account/`) is the same on every platform: caching, read-receipt rules, read
status, search, mentions, unsend limits, media saving and human-like pacing are written once.
A platform only supplies the low-level calls.

| Platform | Acts as | Login slot | Status |
|---|---|---|---|
| `chrome` (`src/chrome/`) | LINE Chrome extension 3.7.2: JSON gateway, `X-Hmac`, E2EE in the extension's WASM | the Chrome extension's own | tested live; MCP default. **Ends on 2027-01-26**, refused from then on |
| `mac` (`src/native/`) | LINE for Mac 26.5.0: Thrift Compact over HTTP/2, pure-Python E2EE | **desktop, shared with LINE for Mac / Windows** (logging in signs the desktop app out) | checked against the app binary and offline tests; live login not tested yet |
| `android` (`src/android/`) | LINE for Android 26.19.0 in tablet mode (`ANDROIDSECONDARY`): the native client with the Android app's headers and calls | **tablet, shared with LINE for iPad** | checked against the app (APK); main functions tested live 2026-12-17 ([docs/ANDROID.md](docs/ANDROID.md)) |
| `ipad` | — | tablet | planned |

> **LINE for Chrome ends on 2027-01-26 (Tue).** LINE announced it on 2026-11-24 ([Bangkok Post](https://www.bangkokpost.com/life/tech/3371621/line-to-end-chrome-whale-browser-extensions-in-jan-2027)).
> From that day (Taiwan time) the `chrome` platform refuses to log in or send anything; use `android` or
> `mac`.

Per-method status on every platform: [docs/API_STATUS.md](docs/API_STATUS.md).
`chrome/` and `native/` never import each other; both build on `src/common/`.

## Install

Requirements: Python 3.12; Node.js for the Chrome client (it runs the extension's WASM).

```bash
git clone https://github.com/CH-Chang/line-api-mcp.git
cd line-api-mcp
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
```

`lstm.wasm` / `lstmSandbox.js` in the repo root come from the Chrome extension (3.7.2) and are
required by the Chrome client.

## Install to Claude Desktop

macOS (Apple Silicon / Intel) and Windows (x64) users can install the server as a single `.mcpb`
extension without installing Python or `ffmpeg`:

1. Download the `.mcpb` for your platform from **GitHub Releases**:
   - `line-mcp-*-macos-arm64.mcpb` (Apple Silicon Mac)
   - `line-mcp-*-macos-x86_64.mcpb` (Intel Mac)
   - `line-mcp-*-windows-x64.mcpb` (Windows x64)
2. Drag the `.mcpb` file into **Claude Desktop** (or open **Settings → Extensions** and install it).
3. Review the settings when prompted:
   - **LINE Platform**: `android` (default, tablet mode, pure Python), `mac`, or `chrome`
   - **Android Density DPI**: `320` (default, used for Android E2EE video previews)
   - **Auto-Reply Limit Per Hour**: leave blank (or `0`) for unlimited
   - **Media Download Folder** / **Human-Like Pacing**: optional overrides
4. Ask Claude to run `line_login` and scan the QR code with LINE on your phone.

Notes:
- **Gatekeeper (unsigned / unnotarized macOS builds):** if the release was built without Apple
  Developer ID signing and notarization, macOS Gatekeeper may block the downloaded `.mcpb` binary on
  first launch (quarantine attribute from the browser). Allow it in **System Settings → Privacy &
  Security → Open Anyway** (or remove the quarantine attribute on the unpacked extension directory with
  `xattr -dr com.apple.quarantine <extension-dir>`), then restart Claude Desktop.
- **External tools:** static `ffmpeg` and `ffprobe` binaries are bundled inside each platform's
  `.mcpb` so sending videos works out of the box (license and source details are in
  `THIRD_PARTY_NOTICES.txt` inside the bundle). The default `android` (and `mac`) platforms are
  pure Python and do not need Node.js (`LINE_PLATFORM=chrome` requires Node.js).
- **Subscriptions & shared login:** see [Claude Desktop notes](docs/MCP.md#claude-desktop).

## Quick start

**With Claude (MCP):** register the server once, then ask Claude to log in to LINE.

```bash
claude mcp add -s user line -- /path/to/line-api-mcp/.venv/bin/python /path/to/line-api-mcp/scripts/mcp_server.py
```

Add `-e LINE_PLATFORM=android` (or `mac`) before `--` for another platform. On Android, Claude can also be
woken by new messages and answer them if you ask for it: "subscribe to Amy"
([Subscriptions](docs/MCP.md#subscriptions)).

One server can also be shared by several clients over SSE / HTTP
([SSE / HTTP](docs/MCP.md#sse--http)).

Tools, behaviour and settings: [docs/MCP.md](docs/MCP.md).

**From the command line:**

```bash
.venv/bin/python scripts/qr_login_standalone.py    # Chrome client: QR + PIN in the terminal
.venv/bin/python scripts/native_qr_login.py        # native client (signs out LINE for Mac / Windows)
```

Login has no password: scan the QR with the LINE app on your phone and, if a PIN is shown,
type it on the phone within about a minute. Tokens and keys are kept in `~/.line-client/` (`0600`).

## Project layout

```
src/
  account/                  the SDK entry point, same on every platform
    __init__.py             open_account(), start_login(), logout(), PLATFORMS
    account.py              Account: every platform-independent rule, results as JSON-friendly dicts
    backend.py              Backend / Platform interfaces a platform implements, LineError
  chrome/                   Chrome-extension platform (JSON gateway)
    backend.py              ChromeBackend / ChromePlatform for Account
    client.py               gateway client: API methods, retries, caching, media, token refresh
    e2ee.py                 Letter Sealing: keys, negotiation, encrypt / decrypt, media flow
    qr_login.py             QR login + E2EE key-chain unwrap
    browser.py              Chrome-identical request headers
    hmac/                   Node signer (HMAC + /ltsm E2EE ops) and its Python bridge
  native/                   LINE for Mac platform (docs/NATIVE.md)
    backend.py              NativeBackend / NativePlatform for Account (+ get_db_key)
    transport.py, client.py, qr_login.py, keychain.py, e2ee.py, media.py, structs.py
    device.py               per-app identity / paths / state files (Mac, Android tablet)
  android/                  LINE for Android tablet-mode platform on top of native/ (docs/ANDROID.md)
    config.py               ANDROIDSECONDARY identity read from the 26.19.0 APK
    client.py, backend.py   calls and AndroidBackend / AndroidPlatform for Account
    push.py, events.py      push stream + full sync, run in the background by the MCP server
    local_db.py             android_local.db: chats, messages, sync state
  mcp/
    server.py               MCP server: the Account methods as tools (LINE_PLATFORM picks the platform)
    http.py                 the same server over SSE / HTTP for several clients
    watch.py                subscriptions: wake Claude on new messages (Android)
  common/                   shared by every platform
    thrift/                 Thrift Compact / Binary codec
    login_web.py            local QR login page for any platform's login flow
    media.py                attachment preprocessing (GPS strip, resize, preview, limits)
    pacing.py               random human-like delays
    token_store.py          ~/.line-client/ token files
    qr_text.py              terminal QR rendering

scripts/
  mcp_server.py             MCP entry point
  line_watch.py             prints subscription events for Claude's Monitor tool
  qr_login_standalone.py    Chrome client login on the command line
  native_qr_login.py        native client login on the command line
examples/chrome_basic.py    minimal Chrome client script
tests/                      offline tests
docs/                       documentation (below)
lstm.wasm, lstmSandbox.js   Chrome extension WASM + loader (3.7.2)
```

Dependencies only point one way: `mcp/` → `account/` → (`chrome/` | `native/`) → `common/`.
A platform's `backend.py` implements `account/backend.py`; `chrome/` and `native/` never import each other.

## Tests

Offline: no network, no account. They use the real WASM and fake servers.

```bash
for t in tests/test_*.py; do .venv/bin/python "$t" || break; done
```

| Test | Covers |
|---|---|
| `test_account_offline.py` | `Account` rules (read receipts, read status, unread, search, mentions, unsend), Mac and Chrome adapters, DB key |
| `test_e2ee_offline.py` | Chrome E2EE V1/V2, groups, retry table |
| `test_media_offline.py` | Chrome media send V1/V2, upload failure |
| `test_token_refresh_offline.py` | Chrome token refresh, 119 interceptor, back-off |
| `test_headers_offline.py` | Chrome-identical request headers |
| `test_sse_offline.py` | SSE event stream |
| `test_native_offline.py` | native QR login flow |
| `test_native_e2ee_offline.py` | native pure-Python E2EE vs the extension's WASM, both ways |
| `test_native_client_offline.py` | native Thrift calls, path discovery, refresh, E2EE send, sync |
| `test_native_media_offline.py` | native media crypto / paths / V2 send |

## Documentation

| Doc | Contents |
|---|---|
| [docs/API_STATUS.md](docs/API_STATUS.md) | every SDK method on every platform (Chrome / Mac / Android / iPad): status and the LINE calls behind it; Chrome 3.7.1 → 3.7.2 request shapes; Mac per-call evidence |
| [docs/MCP.md](docs/MCP.md) | MCP setup, tools, behaviour, pacing / cache settings, `LINE_PLATFORM` |
| [docs/CHROME.md](docs/CHROME.md) | Chrome platform: login, low-level client, how signing / E2EE / media / token refresh work, settings, updating to a new extension version |
| [docs/NATIVE.md](docs/NATIVE.md) | Mac platform: differences from Chrome, where each field comes from, local DB key, what is not done |
| [docs/ANDROID.md](docs/ANDROID.md) | Android tablet platform: usage, settings, what differs from Mac, what is not done |
| [SKILL.md](SKILL.md) | short guide for agents using the MCP tools |

## Removed code

Old code that is no longer in the tree. To look at it, check out the commit or show a file from it,
e.g. `git show aa75160:src/client.py` or `git checkout aa75160 -- <path>`.

| What | Where to find it |
|---|---|
| Old pre-gateway client (`src/client.py`, `config.py`, `chat/`, `transport/`, `auth/token.py`, `auth/qr_chrome.py`, `e2ee/crypto.py`; ChromeOS 3.0.3 over Thrift to `*.line.naver.jp`) and `examples/basic.py` | `aa75160` |
| Old client's QR / email login (`src/auth/qr.py`, `src/auth/email.py`) | `8c45ca9^` (removed in `8c45ca9`) |
| HMAC / WASM research scripts (`examples/extract_hmac.py`, `bruteforce_kdf_v2.py`, `run_wasm*.js`, `test_hmac*.js`), superseded by `src/chrome/hmac/signer.js` | `aa75160` |
| `scripts/qr_login_server.py` (QR login writing a PNG), superseded by `qr_login_standalone.py` and the MCP login page | `aa75160` |
| Development scripts in the repo root (`search*.py`, `test_get_*.py`, `inspect_members.py`, `login.py`, `login_thrift.py`) | `aa75160` |
| `lstm.wat` (text dump of `lstm.wasm`; regenerate with `wasm2wat`) | `aa75160` |
| `README_LEGACY.md` (README before the 3.7.2 update, extension 3.7.1) | `aa75160`, or the README itself at `1fd8758` |
| `SECURITY_AUDIT.md` (2026-02 audit of the old client) | `aa75160` |
| `src/native/account.py` (`NativeAccount`), replaced by `src/account` + `src/native/backend.py` | `aa75160` (without the DB-key addition, which now lives in `NativeBackend.get_db_key`) |
