# Native client (LINE for Mac, DESKTOPMAC)

`src/native/` talks to LINE the way the **LINE for Mac** app (26.5.0) does. It is separate
from the Chrome-extension client (`src/chrome_client.py`): no shared files or state. The
native client keeps its own files: `~/.line-client/native_tokens.json`, `native_sqr_cert` and
`native_e2ee_keys.json`.

> **One desktop slot.** LINE allows one PC login per account, and Mac and Windows share it.
> Logging in here will most likely sign out the LINE desktop app on any computer, and logging
> in there signs this client out. The Chrome extension and iPad use separate slots.

## How it differs from the Chrome client

| | Chrome client | Native client |
|---|---|---|
| Host | `line-chrome-gw.line-apps.com` (JSON gateway) | `legy.line-apps.com` (backup `legy-backup`), HTTP/2 |
| Encoding | JSON positional arrays | Thrift Compact (`application/x-thrift`) |
| Signing | `X-Hmac` (WASM) + `lct` cookie | none; `X-Line-Access` only |
| Identity | Chrome 157 browser headers | `X-Line-Application: DESKTOPMAC\t26.5.0\tMAC\t<macOS>`, `User-Agent: DESKTOP:MAC:<macOS>(26.5.0)`, `Accept-Language` |
| QR login | `createQrCode` / `qrCodeLoginV2` | `createQrCodeForSecure` / `qrCodeLoginV2ForSecure` (+ nonce, modelName) |
| E2EE | LTSM WASM; mids are gateway tokens | pure Python; real mids (`u…` / `c…`) in the V2 AAD |
| Live events | SSE `/api/operation/receive` | `TalkService.sync` long polling on `/SYNC4` (the app's fallback; its HTTP/2 push channel is not implemented) |
| Token refresh | `/api/auth/tokenRefresh` (JSON) | `AccessTokenRefreshService.refresh` on `/EXT/auth/tokenrefresh/v1` |

## Where the details come from

- **Request field ids** come from the app binary, from each struct's or `*_pargs`' Thrift
  `write()` (names, types, ids). This covers every call the client makes, plus `Message`,
  `Profile`, `Chat`, `E2EEPublicKey`, `SyncRequest`, `MessageBoxListRequest`,
  `GetPreviousMessagesV2Request` and the QR login requests.
- **Response structs** the app only reads, such as `Operation`, `E2EEGroupSharedKey`,
  `MessageBox`, `TMessageReadRange` and `SyncResponse`, have no names in the binary. Their ids
  are the long-known LINE IDL ids, collected in `src/native/structs.py`. Fix them there if a
  live response shows otherwise. Unknown fields are kept as `_<id>`.
- **E2EE** is cross-checked both ways against the extension's WASM; see
  `tests/test_native_e2ee_offline.py`:

  | | Algorithm |
  |---|---|
  | shared secret | X25519 |
  | V1 | `SHA256(shared‖salt‖"Key"/"IV")`, AES-CBC/PKCS7, MAC = AES-ECB(fold(SHA256(ct))) |
  | V2 | key `SHA256(shared‖salt‖"Key")`, AES-GCM, nonce = seq BE8‖rand4, AAD = `to‖from‖senderKeyId‖receiverKeyId‖2‖contentType` |
  | group key | AES-CBC wrap of the 32-byte private key |
  | login key chain | TCompact `E2EEKeyChain` under AES-CBC |

  The V2 AAD was recovered from the WASM's GCM tags. GHASH is linear once the key is known.

## Use

```bash
.venv/bin/python scripts/native_qr_login.py           # QR + PIN in the terminal
```

```python
from src.native.account import NativeAccount
acct = NativeAccount.from_saved()          # human pacing on (LINE_PACING=0 disables)
acct.search_contacts("維尼")
acct.unread()                              # never marks read
acct.get_messages("u…")                    # decrypted; read receipt like the app (mark_as_read=False to skip)
acct.send_message("c…", "嗨 {@u…}", reply_to="1234")
acct.read_status("c…")                     # who read / did not read
acct.send_media("u…", "~/Downloads/a.jpg")
acct.save_media("u…", "<message id>")      # → ~/Downloads/LINE/<chat>/
acct.c.listen(print)                       # sync long polling (blocking; acct.c.stop())
acct.logout()
```

Low level: `src/native/client.py` (`NativeClient`), `src/native/e2ee.py`, `src/native/media.py`.

## Status

The marks follow `docs/API_STATUS.md`. ✅ means tested live. 🔺 means not live yet but
checked against the app binary or offline tests. ❌ means neither.

| Area | Calls | App binary | Live |
|---|---|---|---|
| QR login: session + QR | `createSession`, `createQrCodeForSecure` | ✅ ids from `write()` | ✅ HTTP/2 200, nonce returned (2026-11-27) |
| QR login: scan / PIN / token | `checkQrCodeVerified`, `verifyCertificate`, `createPinCode`, `checkPinCodeVerified`, `qrCodeLoginV2ForSecure` | ✅ | 🔺 |
| Login key chain → E2EE keys | metaData `encryptedKeyChain` | ✅ checked against WASM | 🔺 |
| TalkService path | `/S4` (checked on the first call; falls back to `/S5`, `/S3`) | ❌ no literal in the app | 🔺 |
| Profile / contacts / groups | `getProfile`, `getAllContactIds`, `getContactsV2`, `getAllChatMids`, `getChats` | ✅ args · 🔺 response ids | 🔺 |
| Chat list / unread | `getMessageBoxes` | ✅ args · 🔺 response ids | 🔺 |
| History | `getRecentMessagesV2`, `getPreviousMessagesV2WithRequest` | ✅ | 🔺 |
| Send / reply / mention / unsend | `sendMessage`, `unsendMessage` | ✅ `Message` ids | 🔺 |
| E2EE negotiation / keys | `negotiateE2EEPublicKey`, `getE2EEPublicKey`, `getLastE2EEPublicKeys`, `getLastE2EEGroupSharedKey`, `getE2EEGroupSharedKey`, `registerE2EEGroupKey` | ✅ args · 🔺 response ids | 🔺 |
| Read receipts / read status | `sendChatChecked`, `getMessageReadRange` | ✅ | 🔺 |
| Live events | `sync` on `/SYNC4` | ✅ `SyncRequest` · 🔺 `SyncResponse` | 🔺 |
| Media | OBS `/r/talk/{sid}/{oid}`, `acquireEncryptedAccessToken`, `determineMediaMessageFlow` | ✅ paths / crypto · ❌ upload-params header name | 🔺 |
| Token refresh | `AccessTokenRefreshService.refresh` | ✅ `RefreshAccessTokenRequest` | 🔺 |
| Logout | `AuthService.logoutV2` (`/RS4`, then `/api/v4p/rs`) | ✅ no args · ❌ path | 🔺 |
| HTTP/2 push (`/PUSH/1/subs`) | the app's primary event channel | — | ❌ not implemented |

## Not done

- **HTTP/2 push.** The app's main event channel is `LegyH2PushService`: `/PUSH/1/subs`,
  sign-on / ping / push frames. It is a binary framing with no public specification, so it
  would have to be reverse-engineered from the app. Events use the app's own fallback instead:
  long polling on `/SYNC4`.
- **MCP tools.** The MCP server still serves the Chrome client.
- **Local database.** The app's local databases (`~/Library/Containers/jp.naver.line.mac/…/db/*.edb`)
  are fully encrypted with a LINE-specific page format. They are not read.
