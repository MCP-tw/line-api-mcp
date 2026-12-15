# Native client (LINE for Mac, DESKTOPMAC)

`src/native/` talks to LINE the way the **LINE for Mac** app (26.5.0, build 3975) does. It is
separate from the Chrome-extension client ([CHROME.md](CHROME.md)): no shared files or state; both
use only the shared helpers in `src/common/`. The native client keeps its own files in
`~/.line-client/`: `native_tokens.json`, `native_sqr_cert`, `native_e2ee_keys.json`,
`native_db_keys.json`, `native_counters.json` (reqSeq and E2EE nonce counters) and
`native_local.json` (per account, 0600: the stored E2EE records — negotiation result, peer public
keys, unwrapped group keys — as the app's ChatE2EEKey table; deleted for the account on logout).

> **One desktop slot.** LINE allows one PC login per account, and Mac and Windows share it.
> Logging in here will most likely sign out the LINE desktop app on any computer, and logging
> in there signs this client out. The Chrome extension and iPad / Android tablet use separate slots.
>
> The same code also acts as LINE for Android in tablet mode (`src/android`, [ANDROID.md](ANDROID.md)):
> what differs per app (headers, paths, login values, response handling, seq rules, state files)
> is in `src/native/device.py`.

**Status: not run live with the current code.** Only `createSession` / `createQrCodeForSecure`
(and `checkQrCodeVerified` after a scan) ever reached LINE, on 2026-11-27, before the header and
login fixes. Everything else is checked against the app binary and offline tests only. Per-method
status, every request detail and the evidence: [API_STATUS.md](API_STATUS.md) (Mac column,
"Mac and Android: transport and session", Appendix B, Mac live test checklist).

Rule of the code: only what the app binary shows is sent. Where the app's behaviour is not known,
the feature is switched off instead of copying the Chrome extension.

## How it differs from the Chrome client

| | Chrome client | Native client (Mac) |
|---|---|---|
| Host | `line-chrome-gw.line-apps.com` (JSON gateway) | `legy.line-apps.com`, HTTP/2 (no failover to `legy-backup`) |
| Encoding | JSON positional arrays | Thrift Compact (`application/x-thrift`), `POST`, TMessage seqid 0 |
| Signing | `X-Hmac` (WASM) + `lct` cookie | none; `X-Line-Access` only |
| Identity | Chrome 157 browser headers | `X-Line-Application: DESKTOPMAC\t26.5.0.3975\tMAC\t<os>`, `User-Agent: DESKTOP:MAC:<os>(26.5.0.3975)` (`<os>` e.g. `15.7.3-UNKNOWN`), `x-lal` (e.g. `zh-Hant_TW`), `accept-encoding: gzip, deflate`; no Accept / Accept-Language |
| Paths | gateway paths ([CHROME.md](CHROME.md)) | TalkService `/S4` only, ProfileService `/PFS4` (getProfile), sync `/SYNC4`, logout `/api/v4p/rs`, token `/EXT/auth/tokenrefresh/v1`, QR `/acct/lgn/sq/v1` + `/acct/lp/lgn/sq/v1` |
| QR login | `createQrCode` / `qrCodeLoginV2` | `createQrCodeForSecure` / `qrCodeLoginV2ForSecure` (nonce, systemName = host name, modelName = `hw.model`, no autoLoginIsRequired) |
| E2EE | LTSM WASM; mids are gateway tokens | pure Python; real mids (`u…` / `c…`) in the V2 AAD |
| Live events | SSE `/api/operation/receive` | `TalkService.sync`: once on `/S4` (40 s), then the long poll on `/SYNC4` (36000 s; PollingSession delays, retries and stops, AUDIT_MAC_E2EE §24; client level) |
| Token refresh | `/api/auth/tokenRefresh` (JSON) | `AccessTokenRefreshService.refresh` on `/EXT/auth/tokenrefresh/v1`; `X-Line-Next-Access` replaces the token |

## Behaviour in short

- **Login** (`scripts/native_qr_login.py`, `start_login("mac")`): `createSession` →
  `createQrCodeForSecure` → `checkQrCodeVerified` (timeout `max(interval, 120)` s, only HTTP 408
  re-sends on the same session, no `x-lst`) → `verifyCertificate(saved certificate or "")` → PIN
  only on code 2, any other error ends the login → `qrCodeLoginV2ForSecure` → key chain →
  `getEncryptedIdentity` (DB key) → `getServerTime`. No 5xx retry, no new QR code inside a login.
- **Reads** use the app's argument values: full-sync calls (`getAllContactIds`, `getContactsV2`,
  `getAllChatMids`, `getChats`, `getMessageBoxes`) with syncReason 4, `getMessageReadRange` 8,
  `getPreviousMessagesV2WithRequest` 7 with lastOpRevision, `getRecentMessagesV2` without one.
  The first call that needs lastOpRevision (chat list, scrolling back, read receipt) sends the
  PollingSession's initialising `sync` on `/S4` once.
- **Sending**: `sendMessage` with Message id `"l"` + UUID, reqSeq persistent from 2, encrypted
  metadata `contentType` / `e2eeVersion` / `e2eeMark`; read receipts `sendChatChecked` seq 538;
  `unsendMessage` seq per process from 1. E2EE errors follow the app's switch (82/84/86
  renegotiate, 87/88/89/90/98/100 plaintext, 99 new group key, others fail), at most 5 sends.
- **Token**: refreshed before a call once tokenIssueTime + durationUntilRefresh − 60 s has passed,
  or on 119; old token in `x-line-access`; the refresh token is never replaced.
- **`retry-after`** on any response stops every later request of the client (no automatic
  resume; restart the process). The app instead hands it to SessionRecoveryManager, which only
  checks the connection (LegyFailoverTask) and resends at once; the wait value is never used
  (AUDIT_MAC_E2EE §24), so this stop is kept on purpose.
- **Long poll** (`listen`, PollingSession): `/SYNC4` timeout 36000 s. After an answer that moved no
  revision the next poll waits min(10, 2·n) s. Retryable failures (5xx, 401, timeouts, unlisted
  TalkException codes) poll again after 5 s, at most twice. These stop listening and raise:
  - the third failure in a row;
  - TalkException 1 / 7 / 8 / 14 / 17 / 22 / 23 / 50;
  - HTTP 420;
  - HTTP 403 after more than 3 failures;
  - connection errors;
  - `retry-after`.
  The app's session recovery after these failures is not reproduced.

- **Cache updates from operations** (`src/native/ops_cache.py`, AUDIT_MAC_OPS_CACHE). Every sync
  answer's operations update the full-sync cache the way ContactMergeTask (0x101fe37d4) and
  GroupMergeTask (0x10212c2a0) do. Nothing is done while the cache holds no full sync.
  - Contact ops 4 / 6 / 8 / 49, and 7 when the contact is blocked locally, → `getContactsV3`
    `{mids, syncReason 3, false}` on `/RE4`, in batches of `limit.sync.contacts` (default 100).
  - Op 2: the own mid is ignored. Op 33: the contact is marked unregistered and removed from the
    groups locally.
  - Group ops 120 / 121 / 122, or an op for an unknown group, → `getChats([chat], members,
    invitees)` once per chat. Op 138 → every group, in batches of `limit.sync.groups` (default 10).
  - Ops 123–133 are merged locally. Unknown member mids → `getContactsV3` with syncReason 7.
  - Not done: the legacy contact path, room ops 60 / 61, and creating a chat row from group events.
- **Square / OpenChat** (`src/native/square.py`, AUDIT_MAC_SQUARE): m… chats go to SquareService on
  `/SQ1` (the built-in legy protocol is http2 → session mode 5, 0x10146b214).
  - Chat list: `getJoinedSquareChats {2 continuationToken (only when set), 3 limit 50}`, paged.
    It is sent once per session the first time Square chats are needed (chat list, unread list,
    group search, opening an m… chat: own squareMemberMid before messages are read), and again
    only for `refresh=True`; its trigger in the app was not found (0x10240aff4, direct callers only
    itself and the next-page call 0x1025fb354).
  - Reading: `fetchSquareChatEvents` to open a chat
    `{1 0, 2 chat, 3 "", 4 200, 6 inclusive 1, 7 ""}`, and older messages
    `{2, 3 syncToken, 4, 5 direction 2}`. The syncToken comes from fetched events; an anchor without
    one (from the chat list or a send) opens the chat once to find it, otherwise it is refused
    like the app (0x101d317d8).
  - Media: downloads use svc `g2` (`/r/g2/m/{id}`, preview `/preview.267x339`): the media info's svc
    is 0x10033b694(chatId) = isSquareChat ? "g2" : "talk". Sending (AUDIT_MAC_SQUARE §11): always
    flow 1 (checkMediaMessageFlow 0x101d730e8 answers 1, no request), the Talk flow-1 upload with
    svc `g2` (uploadContent 0x101d29f5c): `POST /r/g2/m/reqseq`, same params (tomid = squareChatMid)
    and headers; a grouped image's meta goes in `X-Square-Meta` (0x10201f510 / 0x10202790c; grouping
    flag `function.square.chatroom.multiple.image.grouping`, 0x100305274); 201 + `x-obs-oid`, the
    server creates the message (no SquareService sendMessage). Video transcoding (§18) applies the
    same way. Square threads (t…) are refused.
  - Sending text: `sendMessage {1 reqSeq (shared _lrsv2), 2 chat, 3 SquareMessage{1 Message from = my
    squareMemberMid, toType 4, 3 fromType 4}}`. Replies: relatedMessageId, messageRelationType 3,
    relatedMessageServiceCode 2 (0x101d2a84c; code = chat id startsWith('m') ? 2 : 1, 0x1005f0804).
    Mentions: `{@p…}` (squareMemberMid), labelled with the member's Square displayName
    (getSquareChatMembers); the MENTION JSON is the Talk one (M, S, E; composer 0x10095df30 has no
    Square branch; BaseChatPanel::insertMention's Square path looks the member up by that mid and
    inserts it, 0x10097ce88 → 0x1009f50d8). `{@all}` and LINE mids are refused in Square chats
    (@All, 0x100963638: configMap `function.square.chatroom.allmention.enabled` == "Y" — the
    stored getConfigurations answer has it — plus SquareUtil checkAuthority(chat, 12) 0x100500680:
    joined, and my SquareMember role <= the Square's `authority.sendAllMention`; SquareAuthority is
    not in any Square response we fetch; AUDIT_MAC_SQUARE §14).
  - Unsend: `unsendMessage {2, 3}`, after the app's local time check (ChatMessageView 0x1008d15a0: server time − createdTime > configMap `function.chatroom.message.unsend.timelimit`, Square chats `function.square.chatroom.message.unsend.timelimit`, default 86400000 ms → refused; AUDIT_MAC_UNKNOWNS2 §11). Read receipt: `markAsRead {2, 4}`, only for a message newer than
    the chat's markedAsReadMessageId (getJoinedSquareChats status, updated after each mark).
    Members: `getSquareChatMembers {1, 2 "", 3 200}`.
  - Read counts (`get_read_status`, `read_count` in `get_messages`): there is no Square
    getMessageReadRange. The app fills its read counter from the `notifiedMarkAsRead` events
    (payload 7 `{1 squareChatMid, 2 sMemberMid, 4 messageId}`) that fetchSquareChatEvents returns:
    SquareMergeTask turns each into a Talk operation 55 for ChatMergeTask → ChatReadCounter
    updateHistoryByRead (a member's read position only moves forward); a member read a message
    when `0 <= id <= last read id` (getReadCount 0x101cea9e4). Same here, from the events already
    fetched (a chat not opened this session is opened once with that same request); the own
    member is left out; no member list, so no `not_read_by` (AUDIT_MAC_SQUARE §12).
  - No E2EE or threads.

## Switched off

| Feature | Why |
|---|---|
| `send_media` / `send_images`: flow-2 audio without transcoding, Square threads, "standard" | images, files, video and audio (flow 1: params type video / audio + audlen / duration) and image groups (flow 1: X-Talk-Meta GID / GSEQ / GTOTAL, first GID "0", then the first answer's `x-line-message-gid`) go out as the app sends them; flow-2 images, files and video (encrypted upload + E2EE sendMessage) too. Flow-2 video (AUDIT_MAC_MEDIA §15.1–§15.2): thumbnail = the key frame nearest 1.0 s (0 s when the video is 1 s or shorter), ≤ 500×500 per QSize::scaled + AVFoundation floor (1280×720 → 499×281), JPEG with ImageIO's tables / header layout (ffmpeg + Pillow); uploads main (`<name>_<UUID>_encrypted`, kind 1, hashed) → `{OID}__ud-preview` (kind 3) → `{OID}__ud-hash` on sid `emv`; metadata e2eeVersion / SID / DURATION / FILE_SIZE / OID, E2EE body `{"keyMaterial"}`; the original container is encrypted as is. Flow-2 audio (§17.1, only with `function.video.transcoding` Y): a `.m4a` (case-sensitive) ≤ 16 kbit/s and ≤ 16 kHz goes as is, anything else is re-encoded with ffmpeg to the app's export settings (M4A, AAC, 1 channel, min(16000, source) Hz, source bit rate if under 16000 else 14000) named `l<UUID>.m4a`; one upload on `ema` (`<baseName>_<UUID>_encrypted`, no preview / hash), metadata e2eeVersion / SID ema / DURATION / FILE_SIZE (of the sent file) / OID, E2EE body `{"keyMaterial"}`. Flow-2 groups (§17.2): metadata GID / GSEQ / GTOTAL, first GID "0", the rest the `GID` of the first sendMessage response's contentMetadata (SendMessageTask::onSendMessage); none → stop after the first image. Containers: MP4 / MOV / M4A in pure Python; others via ffprobe (§15.4): MP3 / MP2 / ADTS AAC / AC3 / EAC3 / AIFF / AU / CAF / FLAC / AMR / WAV / Ogg Vorbis-Opus / MPEG-PS / MPEG-TS = video / audio (duration = summed packet durations; FLAC / Ogg / MPEG-PS / TS differ from AVFoundation by tens of ms), AVI / FLV / MKV / WebM / WMV / WMA and duration ≤ 0 = FILE. ffmpeg / ffprobe missing → those containers and flow-2 video refused. Transcoded video (§18, `function.video.transcoding` Y, flow 1 and 2): policy `function.video.transcoding.policy` `k=v,…` (split on `,` / `=`, no trimming, later keys win, non-numbers 0; width 960, height 540, bitrate 1.8, audio_bitrate 96, profile baseline; box ≥ 640×480); kept as is when `.mp4` (case-sensitive) + avc + rates + profile + coded size fit, else ffmpeg re-encodes to `l<UUID>.mp4` (upright, QSize::scaled KeepAspectRatio into the box, SAR 1, 30 fps, base 3.1 / main 4.1 / high 4.0, bit rate source or limit − 100000, AAC source channels / rate, audio bit rate source or limit − 8000, ≥ 66000; odd sides padded to even); flow 1 uploads it with the original's duration, flow 2 thumbnails the original and sends the output's DURATION / FILE_SIZE (main / hash `l<UUID>_…`). Refused: a needed transcode with profile @"" (the default "baseline" — the app's AVAssetWriterInput throws), non-square pixels, several audio tracks, no ffmpeg. Refused: a failed thumbnail (the app would fall back to FILE), flow-2 audio while `function.video.transcoding` is not Y (no encryptContent → the app's message has no OID, §15.3), Square threads (Square m… chats are sent: flow 1 on `/r/g2/m/reqseq`, `X-Square-Meta` for groups, AUDIT_MAC_SQUARE §11), the "standard" photo setting (re-encode not traced; the app's default is original) |
| `get_media` previews of video / files | the app never downloads them: its only chat thumbnail downloader (0x100271dc4) asks for content type 1, and only image download items get a URL kind (AUDIT_MAC_MEDIA §14; `line_get_media` with `original=false` on a video is refused); no `object_info.obs` check before saving a file (§16); images (original + thumbnail), video, audio, files and `DOWNLOAD_URL` / `PREVIEW_URL` are downloaded (§1, §4) |
| Legacy rooms (R…): names, `search_groups`, `get_group_members` | the app keeps rooms in a local `room` table; its full sync sends `getRoomsV2` only for room ids already in that table (requestSyncRoomList 0x1023a3a94 → GetRoomsV2Command 0x101fc3e1c), and how RoomMergeTask (ops 20–24) fills it was not traced, so this client has no room data: names are empty, rooms are not listed, members are refused (AUDIT_MAC_FULLSYNC §8) |
| HTTP/2 push (`LegyH2PushService`), automatic resume after `retry-after` / session recovery | push not traced; recovery traced (AUDIT_MAC_E2EE §24) and left off: it resends right after a connection check, ignoring the retry-after value |

Details and what would reopen each: [API_STATUS.md → Switched off features](API_STATUS.md#switched-off-features)
and [Still unconfirmed](API_STATUS.md#still-unconfirmed).

## E2EE

Cross-checked both ways against the extension's WASM (`tests/test_native_e2ee_offline.py`) and
against the Mac binary (AUDIT_E2EE_MEDIA):

| | Algorithm |
|---|---|
| shared secret | X25519 |
| V1 | `SHA256(shared‖salt‖"Key"/"IV")`, AES-CBC/PKCS7, MAC = AES-ECB(fold(SHA256(ct))) |
| V2 | key `SHA256(shared‖salt‖"Key")`, AES-GCM, nonce = per-chat persistent counter (from 1) BE8‖rand4, AAD = `to‖from‖senderKeyId‖receiverKeyId‖2‖contentType` |
| group key | AES-CBC wrap of the 32-byte private key |
| login key chain | TCompact `E2EEKeyChain` under AES-CBC; `hashKeyChain` checked when present |

Key and negotiation bookkeeping (`mac_e2ee.py`, research AUDIT_MAC_E2EE.md):

| | LINE for Mac 26.5.0 |
|---|---|
| encrypt at all | `isE2EEAvailable` = two in-memory flags of ChatSecurity: functionE2EE (configMap `function.e2ee` ≠ `"N"`, missing → on) and e2eeEnable (Settings field 61, missing → off). Loaded from the stored settings / configuration when the client is created (fresh install: off → plain until the start's `getSettings(2)` answer); the stored values persist across starts (the app: DB setting row `lineSettings`). Changed only by a getSettings answer that reaches onGetSettings (start 2, operation `UPDATE_SETTINGS` 3, `NOTIFIED_FORCE_SYNC` 3, send error 7; it re-reads the stored settings) and by every getConfigurations answer (onLogin, full sync step 7, `NOTIFIED_FORCE_SYNC`, send error). The full sync's `getSettings(4)` answer is stored but changes the switch only from the next of those (AUDIT_MAC_UNREAD_SWITCH §B) |
| per chat | stored ChatE2EEKey: a key → encrypt without a request; negotiated before without a key → plain; never → `negotiateE2EEPublicKey` / `getLastE2EEGroupSharedKey` |
| failed 1:1 negotiation | stored "not encrypted" record (updateDummyE2EEPublicKey); this message is not sent (cancelAll drops it), later ones go plain |
| negotiation ok without key | same record; this message is sent plain |
| group: getLastE2EEGroupSharedKey error other than NOT_FOUND | nothing stored, this message is not sent |
| 88 / 90 / 100, register 98 / 100 | chat disabled in memory only (back after a restart); a key fetch with data enables it again |
| keys from decrypting | stored and used for sending without negotiating (a 1:1 key from `getE2EEPublicKey` gives spec V1); latest key = largest keyId; text always allowed |
| group key | unwrapped only with our key of `receiverKeyId`; on failure the previous group key stays, else the send fails; no `getLastE2EEPublicKeys` after unwrapping |
| recreateGroupKey | NOT_FOUND or 99 → `getLastE2EEPublicKeys` → `registerE2EEGroupKey`, ≤ 4 per chat per process; own key differing on the server → chat disabled, send fails |
| failed key fetch | peer public key: again only when needed, ≥ 3 s apart, ≤ 4 requests per process (the app's retry timer); group key: not again in this process (the app has no retry for it) |
| start | once per process and account, each step after the previous answer: `getEncryptedIdentity` (every start; the DB key is saved again) → `getServerTime` → ProfileService `getProfiles(syncReason 2)` on `/PFS4` → `getSettings(2)` (SettingService::initialize; answer stored) → `getE2EEPublicKeys()` when the settings stored before had E2EE available (onStorageInitialized) → onLogin `getConfigurations(revision, "", Profile.regionCode, <locale country>, "", 0)`, `getChatEffectMetaList({0, 1})` (every start: this client has no effect metadata on disk; the app's 24 h repeat is not kept; resources not downloaded) and `notifyUpdated(lastRev = stored local revision, DeviceInfo {systemName "MAC", systemVersion "<version>.<build>"}, "", "")` once per account and version (saved right after sending) → `getE2EEPublicKeys()` for the getSettings answer and again for the getConfigurations answer, each when E2EE is available at that point (AUDIT_MAC_E2EE §23). A stored-token start sends no login request. After a QR login in the same process the first two steps were part of the login. A failure in the first three steps ends the sequence (the app's session never becomes ready). After the `getConfigurations(…, 0)` reply: the premium calls the local cache needs (`getDataRetention` on `/EXT/line-premium/common/thrift/status`; with configMap `function.premium.common.service` = `Y` also `getPremiumStatus` (regionCode JP, `…/status`) or `getLinePremiumStatus` (`…/line-premium-status`) and `getProductTiersForClient` (`…/product-definition`); each pargs `{1: {}}`; one at a time, the first failure ends the update; a call is repeated on a later start only after it failed), then `ShopService.getSubscriptionStatus` on `/TSHOP4` (pargs `{2: {}}`) once per start (`src/native/premium.py`, AUDIT_MAC_E2EE §17–§22). Without a getConfigurations answer nothing after it is sent. The full sync's SyncType 9 sends the premium calls forced (forceFlags 7) (the app's operation 47 `line-premium` → forceFlags 3 trigger is not kept: MCP scope only) |
| region strings | `getConfigurations`' usim / telephone / locale / carrier are set only by onLogin, which runs on every start (stored token and QR; LoginMethod 1 / 2 / 3 all reach it, AUDIT_MAC_E2EE §16); full sync and switch refresh reuse them |
| switch refresh | 87 / 89: `getConfigurations(revision, <region strings>, 0)` then `getSettings(7)`, always; 82 / 99 with the switch off: the call for the flag that is off, skipped while the same call is unanswered from < 60 s ago (the app's in-flight markers +0x740 / +0x748, cleared by the answer); with both in flight the first answer is ignored by ChatSecurity. Answers stored in the cache; each answer that updates a flag is followed by `getE2EEPublicKeys` when E2EE is available |
| switch operations | `UPDATE_SETTINGS` (36) with param1 or param3 → `getSettings(3)`; `NOTIFIED_FORCE_SYNC` (42) with param1 `1` and param3 `0` → `getConfigurations(…, 0)` then `getSettings(3)` (SettingServiceImpl::onSessionOperationsReceived 0x1023c4720); E2EE operations (`NOTIFIED_E2EE_*`) do not touch the switch |
| mentions | `{"MENTIONEES":[{"M"/"A", "S", "E"}]}`, keys in the order they are added, no spaces: Variant::toString 0x10121e22c → map serializer 0x1012a3634 keeps the DataSet's insertion order (AUDIT_MAC_E2EE §25); names trimmed |
| not done | registerE2EEPublicKey (the app has no caller); the order of the start requests against getEncryptedIdentity / getServerTime (not traced); the auto-repair timer's settings / configuration requests and the global-event path that calls getConfigurations (event type not traced). The full sync's getSettings answer notifies nothing; its getConfigurations answer does (RegistrationService::onSynced → SettingService 0x1023c69c0 → onGetConfigurations), so `getE2EEPublicKeys` follows it when E2EE is available |

## Unread counts

LINE for Mac never asks the server for unread counts (its full sync's `getMessageBoxes` sends
withUnreadCount false, and the answer's count is written only when it was asked for). It keeps a
counter per chat in its local chat table and changes it from received operations
(ChatServiceImpl ChatMergeTask, AUDIT_MAC_UNREAD_SWITCH §A). `list_unread` / `list_recent_chats`
use the same counters (cache file section `unread`), with no request of their own:

| | |
|---|---|
| `RECEIVE_MESSAGE` (26) | +1 unless not counted (my message, `UNSENT`, contentType 18, a call message whose `GC_EVT_TYPE` is `E` or, without it, `RESULT` `NORMAL`), old (revision ≤ the chat's last received revision, earlier createdTime, id ≤ the last message id) or already counted |
| `SEND_CHAT_CHECKED` (40) | 0 (an id older than the last checked one is ignored) |
| `DESTROY_MESSAGE` / `NOTIFIED_DESTROY_MESSAGE` (64 / 65) | −1 for a known message newer than the checked id |
| `SEND_CHAT_REMOVED` (41), `LEAVE_ROOM` (23), `NOTIFIED_CANCEL_CHAT_INVITATION` (126), `DELETE_SELF_FROM_CHAT` (127), `REJECT_CHAT_INVITATION` (131) | 0 |
| full sync, SyncType 8 | every chat whose midType is not 3 / 4 / 5 / 7 (u / r / c / v; groups only when joined): one `getMessageReadRange([chat], 4)` each, all at once; when all are answered, every chat's whole history with `getPreviousMessagesV2WithRequest({chat, end {createdTime, id}, 100, lastOpRevision}, 4)`, starting at INT64_MAX and continuing from the oldest message until a page brings nothing older (chats in parallel, pages in order). The counter becomes the number of counted messages newer than the box's lastSeenMessageId (none → 0); the messages are only counted, not stored |
| fallback | a chat that step 8 could not count keeps the chat-list seed (newest message ≤ lastSeenMessageId → 0; a counted newer one → at least 1, `unread_is_minimum`) |

Counters follow only the sync answers this client reads (the initialising sync, `listen()`).
The app's internal "type" / "syncType" checks never exclude an operation's message (type is 1
for every Thrift message; syncType is set only on step-8 messages). Reading a chat
(sendChatChecked) is reflected when the server's `SEND_CHAT_CHECKED` operation comes back (no
local update on the reply was found). SyncType 10 sends nothing unless the account has several
profiles with the premium switch on (that call is not confirmed and stays off). Step 8 skips
only chats hidden on this device (a local `chatOption` flag no server field sets), so a new
device like this client fetches every chat, as the app would. Global / individual events: their lastRevision (> 0) replaces
`lastGlobalRevision` / `lastIndividualRevision`, which the next sync sends; a global event of
type 11 ("configuration") schedules `getConfigurations(…, 0)` after its delay (0 with
maxDelayHardLimit, else min + rand % (max − min + 1) minutes), one waiting job at a time
(AUDIT_MAC_UNREAD_SWITCH §P). Not done: the auto-repair `getRepairElements` at every polling
start (request fields and count masks known; how the app classifies a contact into those
categories, the response rules, re-fetches and timer are not, §Q, §S).

## Use

```bash
.venv/bin/python scripts/native_qr_login.py           # QR + PIN in the terminal
```

```python
from src.account import open_account
acct = open_account("mac")                 # same Account API as Chrome (pacing on; LINE_PLATFORM=mac also works)
acct.whoami()
acct.get_messages("u…", mark_as_read=False)   # decrypted
acct.send_message("c…", "嗨 {@u…}", reply_to_message_id="1234")
acct.get_read_status("c…")
acct.b.c.get_server_time()                 # cheap token check
acct.b.get_db_key()                        # Mac only: local .edb key (getEncryptedIdentity)
acct.b.c.listen(print)                     # sync: /S4 once, then /SYNC4 (blocking; acct.b.c.stop())
```

`.venv/bin/python scripts/native_qr_login.py --db-key [--refresh]` fetches the DB key for an
existing native login without scanning a QR again. The MCP server runs on this client with
`LINE_PLATFORM=mac`.

Settings: `LINE_NATIVE_VERSION` (26.5.0), `LINE_NATIVE_BUILD` (3975), `LINE_NATIVE_OS` (this
machine's macOS), `LINE_NATIVE_HOST`, `LINE_NATIVE_APP` / `LINE_NATIVE_UA` (full overrides),
`LINE_LOCALE` (`zh_TW` → `x-lal: zh-Hant_TW`).

Low level: `src/native/device.py` (per-app values), `config.py` (Mac identity), `transport.py`,
`client.py` (`NativeClient`), `qr_login.py`, `e2ee.py`, `media.py`, `backend.py`
(`NativeBackend`, `NativePlatform`).

## Local database

The app's local databases (`~/Library/Containers/jp.naver.line.mac/…/db/*.edb`) use wxSQLite3
(AES-128-CBC) keyed by the string returned from `TalkService.getEncryptedIdentity()` (saved to
`~/.line-client/native_db_keys.json` at login). Confirmed 2026-11-27: SQLite3 Multiple Ciphers
(`apsw-sqlite3mc`) opens them with `pragma cipher='aes128cbc'` and `pragma key='<that string>'`;
the key belongs to the account, so a key fetched by this client opens the LINE for Mac app's own
databases (main db: `_message`, `_chat`, `_contact`, `_groupChat`, `_message_fts`,
`_myE2EEKeyChain`, … 34 tables). A reader in this repo is not implemented yet.
