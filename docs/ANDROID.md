# LINE for Android, tablet mode

`src/android` acts as **LINE for Android 26.19.0 running on a tablet** (device type
`ANDROIDSECONDARY`): a secondary device that logs in by scanning a QR code with the phone, like
LINE for iPad. It is the native client of `src/native` (Thrift Compact over HTTP/2 to
`legy.line-apps.com`, Letter Sealing in pure Python) with the Android app's identity, calls,
argument values and response handling.

> **Login slot.** An account has one tablet slot. Logging in here signs out a LINE for iPad or
> another Android tablet on the same account (and vice versa). The phone, the desktop slot
> (LINE for Mac / Windows, `src/native`) and the Chrome extension (`src/chrome`) are separate.

**Status: built from the APK (jadx), offline tests, and a first live test on 2026-12-17 (below).**
Rule of the code: only what the APK shows is sent; anything else is switched off. Every call, its
evidence and the live test checklist: [API_STATUS.md](API_STATUS.md) (Android column, "Mac and
Android: transport and session", Appendix C).

## Live test

2026-12-17, one real account, through the MCP server. Encrypted (Letter Sealing) chats; the other
side confirmed what arrived.

| Tested live | Result |
|---|---|
| QR login, `whoami` | ✅ |
| First full sync (591 friends, 133 groups, 124 chats, 4,860 messages) | ✅ about 95 s. The server had closed the push stream by then; a closed stream now reconnects |
| Push stream: new 1:1 and group messages, read marks | ✅ stored and decrypted as they arrive |
| Text 1:1 and group, reply, `{@mid}`, `{@all}` | ✅ |
| Image (encrypted upload), group of two images (server-side `copy.obs` of the same file) | ✅ |
| File (txt), voice (M4A) | ✅ |
| Video (encrypted upload, `LINE_ANDROID_DENSITY_DPI=320`) | ✅ plays. 320 is an assumed value, not read from an SM-X710 |
| Unsend, read receipt, read status | ✅ |
| Contact / group / message search, group members, recent chats, unread, older history | ✅ |
| `get_media`: image (thumbnail, original), video (+ preview), voice, file | ✅ the file is identical to the one sent; voice has the same sound (its index is moved to the front before sending) |
| Logout, then logging in again | ✅ server accepted `logoutV2`; token, E2EE keys, local state and database removed; the push stream held by another MCP process ended too |
| Reactions (`line_react`, 2026-12-18): react `nice`, read back and see it, then cancel | ✅ |
| Forward (`line_forward_message`, 2026-12-18): text to group (E2EE), image to group (server-side `copy.obs` V2, no re-upload, opens as original); sent `messageRelationType` 0 (`FORWARD`) | ✅ |

Subscriptions (`line_subscribe`, auto-reply) were tested the same day: [MCP.md](MCP.md#subscriptions).

Not tested live: token refresh, reconnecting after sleep / network loss, a newly created
group appearing, a group of different new images, quality "standard", unencrypted (V1) uploads and downloads,
forwarding video / file, unencrypted (V1) media forwarding, Square chats.

Files are sent only when their extension is in the server's `function.file.extension.whitelist`
(no `exe`, `sh`, `py`, `js`, `html`, `apk`, `yaml`, … at the time of the test); others are refused as
in the app, which does not zip them: zip such a file first.

## Scope: only what the MCP tools use

The Android client covers exactly what `src/mcp/server.py` exposes: login / login_status / logout,
whoami, search_contacts, search_groups, get_group_members, list_recent_chats, list_unread,
get_messages, search_messages, get_read_status, send_message, send_media, send_images,
unsend_message, get_media, and the subscriptions (local reads only). For that it keeps the QR login, the core post-login calls, E2EE, the
push stream with the full sync (which fill the local tables) and the operations that keep messages,
chats, contacts, groups, the own profile and read state current, and media.

The app's other background work was **removed** from the code on 2026-12-14 (backup of the code
before: line-api-research `backup/android-before-trim-20261214-1131.tgz`; the APK evidence stays in
the research notes, `scratchpad/android/AUDIT_*.md`). Not sent any more:

- after login: note group home (`/CH4` + `grouphome/init.json`), Square user events (`/SQ1`),
  sticker / sticon / subscription sync (`/TSHOP4`, `/SC4`, sticon CDN, 30 s auto-suggest timer,
  keyboard orders), the registration post-process (LanDex notices, GeneralSettings theme / auto
  backup writes) and the WorkManager jobs (GeneralSettingsSync `bulkSetSetting`, DarkTheme, SmartCh,
  ProductTier, premium font);
- at start: the conn-info download (also before login and on `x-lcr`), the dark theme and SmartCh
  workers (the notifyRegistrationComplete retry stays);
- globalEvents / individualEvents jobs: stored with their revisions, none runs;
- operations that only feed other features: 30, 8, 82, 118, 134, 135, 53, 94–98, 163–168, and the
  notification-settings branch of 49 (no request; the revision still advances); 36 only when its
  attribute set contains E2EE_ENABLE;
- full sync categories nobody reads (extended_profile, general_storage_settings, announcement,
  chat_room_bgm, message_request_box: no request, counted as success; lyp_premium_user_status and
  multi_profile: always degraded) and the birthday calendar step of the contact category.

Modules deleted: `conninfo.py`, `gss.py`, `shop.py`, `birthday.py`, `lowdata.py`, `grpc_okhttp.py`,
`uen_remote.py`.

## Use

```bash
.venv/bin/python scripts/native_qr_login.py --android     # QR in the terminal, PIN on the phone
```

```python
from src.account import open_account, start_login

session = start_login("android")      # local login page; session.qr_text() for a terminal
acct = open_account("android")        # same Account API as Chrome / Mac
acct.send_message("u…", "hi")         # chat ids must be known: friend / group search is off
acct.list_recent_chats()              # from android_local.db (see "Local database")
```

MCP: `LINE_PLATFORM=android .venv/bin/python -m src.mcp.server`.

State: `~/.line-client/android_tokens.json`, `android_e2ee_keys.json`, `android_counters.json`
(local message id and `reqSeq` counters, E2EE nonce counters), `android_configurations.json`
(per account: the getConfigurations map, E2EE_ENABLE from getSettings, the media flow cache),
`android_local.json` (per account, 0600: what the app reads from its local databases — E2EE
negotiation state, peer public keys and unwrapped group keys, contacts, groups, read ranges, the
own profile; deleted for the account on logout), `android_local.db` (SQLite, 0600, rows per
account: op revisions, the chat list with unread counts, chat_history; this account's rows are
deleted on logout). No login certificate is kept: the app always sends
`verifyCertificate(sessionId, "")`.

## Local database (`android_local.db`)

The app's chat list, unread badges and chat screen read its local SQLite tables (`chat`,
`chat_history`), filled by the push stream and its full sync; `src/android/local_db.py` keeps the
columns we use under the same names. Unread = `message_count - read_message_count` (`dm3.y`,
`am3.b1`); a received message adds one (`ke8.z0` → `am3.s1`), SEND_CHAT_CHECKED or reading the
chat clears it (`am3.l0`). Messages sent here are written to `chat_history` (as `kk8.e4`). The push
stream (`src/android/push.py`, on) and its full sync (`fullsync.py`) fill them when `listen()` runs;
otherwise they hold only what was sent from here. Design: line-api-research `scratchpad/android/ANDROID_SQLITE_SCHEMA.md`;
evidence: `AUDIT_FULLSYNC_PUSH.md`.

Push operations (`push.OperationProcessor.HANDLERS`) change these tables as the app's
handlers do: unsend marks the message `UNSENT*` and fixes the chat's last message / count (64, 65),
SEND_CHAT_REMOVED / REMOVE_ALL_MESSAGES delete history (41, 46), SEND_CHAT_HIDDEN archives (137),
edits replace the text (158, 159), NOTIFIED_READ_MESSAGE / JOIN extend the read ranges (55, 60;
the chat's first one asks `getMessageReadRange` with syncReason 3), group and room operations
re-fetch the chat (`getChats` / `getRoomsV2`, syncReason 3) or update members locally (120–133,
20–24, 80, 138, 100 / 101), contact / profile operations re-fetch what changed (4, 6, 7, 49, 1, 2,
3, 59; a failed contact fetch is retried by the app's ContactSyncRetryWorker); 36 re-reads
E2EE_ENABLE (`getSettingsAttributes2`) when its attribute set contains it; 142 turns another
device's failed delivery of our own message into a FAILED copy (date 2999-12-31,
FAILED_MESSAGE_* parameters); 54 decides a send still in flight (E2EE codes → resend as the app's
lh8.k.c, else failed); 153 sends `validateLifetimeKeyBackup` on `/LKBS4` (metadataList = one
`{1 {1 keyId}}` per own E2EE key, masterKeyTimestamp -1; retries 1, 2, 4 s); 72 wipes the local
data (forced logout); 45 stores the video thumbnail revision. Reactions 139 / 140 and every stored
message's field 27 go to the `reactions` table (`get_messages` shows them). Operations that only
feed features no MCP tool reads are not handled (see "Scope"). globalEvents / individualEvents are
stored in `uen_job` with their revisions (so the sync request carries them); no job runs.

## In the MCP server

The first tool call after login (e.g. `line_whoami`) starts the push stream and its full sync in the
background (`src/android/events.py`); `line_login_status` shows the progress in `sync`. One process
per computer holds the stream (`~/.line-client/android_push.lock`), the other MCP servers read the
same `android_local.db` and take over when it ends. It stops on logout or when the saved login
changes.

During the first full sync after a login (1–2 minutes) every tool that needs the local data, sending
included, answers that it must wait; nothing is sent. `line_whoami`, `line_login_status` and
`line_logout` work. This ends after 10 minutes at the latest, or when the stream has failed. Later syncs
block nothing: messages can be sent while they run.

The login is shared the same way: one process refreshes the token
(`~/.line-client/android_refresh.lock`), the others take the new one from `android_tokens.json` before
their next call. A process left with an older login is refused by LINE but no longer deletes the shared
one; its next tool call opens the saved login. 

`line_subscribe` (`src/mcp/watch.py`) reads new rows of `android_local.db` about once a second and wakes
Claude; it makes no LINE request of its own. While there are subscriptions it also keeps the stream
running, and after a failure waits 1, 2, 4 … up to 10 minutes between attempts.

## Settings (environment)

| Variable | Default | |
|---|---|---|
| `LINE_ANDROID_VERSION` | `26.19.0` | app version in `X-Line-Application` / `User-Agent` |
| `LINE_ANDROID_OS` | `14` | Android release in `X-Line-Application` |
| `LINE_ANDROID_MODEL` | `SM-X710` | `Build.MODEL`: sent as systemName and modelName at login, shown in the phone's device list |
| `LINE_ANDROID_HOST` | `https://legy.line-apps.com` | |
| `LINE_ANDROID_APP` / `LINE_ANDROID_UA` | — | full header overrides |
| `LINE_ANDROID_DENSITY_DPI` | — (unset) | `DisplayMetrics.densityDpi` of the presented device; only used for the flow-V2 video preview size (240dp in px). Never sent to LINE. Unset → flow-V2 videos are refused |
| `LINE_LOCALE` | `zh_TW` | `x-lal` (`zh-Hant_TW`); its country is getConfigurations' regionOfLocale (`TW`) |

## What differs from LINE for Mac

| | Mac (`src/native`) | Android tablet (`src/android`) |
|---|---|---|
| Headers | `DESKTOPMAC\t26.5.0.3975\tMAC\t<os>`, `DESKTOP:MAC:<os>(26.5.0.3975)`, `x-lal`, `accept-encoding: gzip, deflate` | `ANDROIDSECONDARY\t26.19.0\tAndroid OS\t14`, `Line/26.19.0`, `x-lal`, `x-lpv: 1`, `accept-encoding: gzip` |
| Thrift seqid | 0 | 1 |
| Paths | `/S4`, `/PFS4`, `/SYNC4`, `/api/v4p/rs` | `/S4`, `/RE4`, `/US4` (after login), `/SQ1` (Square sends), `/LKBS4` (op 153), `/RS4`, `/CA5`, `/ECA5` |
| Response headers | `X-Line-Next-Access` replaces the token; any `retry-after` stops the whole client | `X-Line-Next-Access` ignored; 503 + `retry-after` refuses that path for N s; `x-lc`; `x-line-access-refresh-required` → refresh |
| Login | `verifyCertificate(saved certificate)`; QR poll `max(interval, 120)` s, re-sent only on HTTP 408; no autoLoginIsRequired; systemName = host name, modelName = `hw.model`; then `getEncryptedIdentity`, `getServerTime` | `verifyCertificate("")`; a local read timeout re-sends on the same session (≤ longPollingMaxCount); autoLoginIsRequired = true; systemName = modelName = `Build.MODEL`; key chain only with `hashKeyChain`; PIN poll a fixed 120 s, sent once (`gg5.f.a` → `fg5.o.J`); then 🔺 `getProfile(2)` → `bulkGetSetting` (`/US4`) → `getConfigurations` → `getSettings(2)` |
| Profile | ProfileService `getProfile` on `/PFS4` | the one stored by the post-login `getProfile(2)`; `getProfile(1)` is only sent by the app's background tasks, so never here |
| Contacts | `getAllContactIds`, `getContactsV2` (syncReason 4) | from `android_local.json` only; `getContactsV3` on `/RE4` (syncReason 1) only for a stored group's member list, mids not stored (`xm3.d.m`). Syncreason 8 belongs to the app's chat screen (`re8.b`), which we do not have |
| History | `getRecentMessagesV2`, older `getPreviousMessagesV2WithRequest(…, 7)` | local `chat_history` only, no request: the app only calls `getPreviousMessagesV2WithRequest` in its full sync / repair / backup restore (`ke8.b1`); opening and scrolling a chat read the local database |
| Read status | `getMessageReadRange(…, 8)` | `getMessageReadRange(≤ 10 chats, 1)` once per chat (`ij8.e.a()`, the chat's message list `z68.t`), then the stored snapshot; groups only when the group is stored |
| Groups | full-sync cache | from `android_local.json` only, else an error: the app sends `getChats(8)` (`syncGroup`, one chat per call) only after group actions (accept invitation, invite, favourite) |
| E2EE state | in memory, per process | stored (`lh8.h0`): a chat is negotiated once (or on 82/84/86/88/90); a TalkException during negotiation is not stored (`h0.s` / `h0.l` do not catch it); NOT_FOUND → one group key registration (`h0.b()`); negative caches for unresolvable keys (in memory, as the app); no `getLastE2EEPublicKeys` after unwrapping a group key |
| Sending text | `sendMessage` on `/S4` | plain text `/CA5`, encrypted text / location `/ECA5` (compact format, `x-lai: <seq>`); replies, mentions, other types `sendMessage` on `/S4` |
| seq | sendMessage persistent from 2; unsend per process; sendChatChecked 538 | sendMessage / CA5 / ECA5: local message id; unsend / sendChatChecked: `wk8.n0` (+ 1000 per process) |
| When to encrypt | always (E2EE chat) | (✅ encrypted chats; 🔺 the plain-text case) only when getSettings `e2eeEnable` and getConfigurations `function.e2ee == "Y"` (`lh8.c.b()`, both default false); otherwise plain text, as the app |
| E2EE errors | ≤ 5 sends; 88 / 90 → plaintext | `lh8.k.c` for plain and encrypted sends: 82/84/86/88/90 → renegotiate (82 with E2EE off turns it on); 87 / 89 switch E2EE off for the account; 98 / 100 → chat plain; 99 → one group key registration (its TalkException handled again); resent each time, ≤ 3 sends (the app has no limit); 83 and others fail |
| Own E2EE key | — | a tablet never registers a new own key (`h0.c()` is null on SECONDARY): 83, 82 without our key and 99 with our key not current drop the current key for the process (no resend, later sends plain); a REGISTER_E2EE_PUBLICKEY operation wipes the local data (forced logout, AUDIT_FULLSYNC_PUSH §22) |
| Encrypted metadata | `contentType`, `e2eeVersion`, `e2eeMark` | `e2eeVersion` only |
| Token refresh | due at issue time + duration − 60 s; `refresh` only | due at receipt time + duration; `reportRefreshedAccessToken` → `refresh` → `reportRefreshedAccessToken` |
| Logout | `/api/v4p/rs` | `/RS4` |
| Local DB key | `getEncryptedIdentity` | none |
| HTTP timeouts | — | the app's OkHttp client: read 20 s, connect / write 10 s (`bb0.h.a()`, no per-call timeout); long polls keep their own |
| Not on Android | | `getE2EEPublicKeys` (no such method in the APK), `getServerTime` (no caller traced) raise |

E2EE key calls, `getChats` (not sent on Android), `unsendMessage`, `determineMediaMessageFlow`,
`acquireEncryptedAccessToken` use the same argument ids on both (checked against the app's
generated Thrift classes, `jm8.*`).

## Switched off on Android

| Feature | Why |
|---|---|
| `search_contacts` | from the local contact table (status FRIEND) once the full sync's contact category has completed in `listen()`; refused before (no request either way) |
| `search_groups` | from the local group table once the full sync's group category has completed; refused before |
| `whoami` | the stored profile only (no `getProfile(1)`) |
| `get_group_members`, group `get_read_status` | local group table only (full sync + group operations); before the group category has completed, a group that is not stored is refused |
| Text metadata | text sent with `sendMessage` on `/S4` (mention, reply, …) carries `MENTION`/`REPLACE`/`STICON_OWNERSHIP`, then `NOTIFICATION_DISABLED:"null"` (premium: `PREMIUM_MUTE_MESSAGE:"false"` first) as `jk8.m1.a()` puts it; compact `/CA5` / `/ECA5` bodies carry no metadata |
| Mentions | label = the stored contact's serverName (else name); a mid with no stored contact gets the app's string resource 0x7f154978 ("Unknown", zh_TW "不明"); own mid → profile displayName; no request (`gi8.e`, AUDIT_API_COVERAGE §7) |
| `send_media` | on; live-tested parts: [Live test](#live-test). **Images**: flow V1 (`POST obs…/r/{talk\|g2}/m/reqseq`, the server creates the message) or V2 (encrypted `/r/talk/emi/reqid-…`, preview `…/<OID>__ud-preview`, E2EE `sendMessage` seq = local id, metadata `NOTIFICATION_DISABLED:"null"` [+ `PREMIUM_MUTE_MESSAGE:"false"`], `MEDIA_CONTENT_INFO` (original), `OID`, `SID`, `FILE_SIZE`). **Image groups** (`Account.send_images`): V1 with `X-Talk-Meta` {GID, GTOTAL, GSEQ}, V2 with GID/GSEQ/GTOTAL metadata. **Files** (`as_file=True`, extension in `function.file.extension.whitelist`, flow from the **video** flag / `flowMap[VIDEO]`): V1 (original name, content-type from Android 14's MimeTypeMap, `src/android/mimemap.py` from AOSP) or V2 (`/r/talk/emf/…`, E2EE `{"keyMaterial","fileName"}`). **Voice** (an MP4/M4A audio file, as an audio share to LINE): duration as MediaPlayer computes it, qt-faststart like `lr8.a`, V1 (`type AUDIO`, `duration`) or V2 (`ema`). Square chats (m…/t…): V1 only on `/r/g2/m/reqseq`. **Re-sending an image** this account already uploaded: the app's local cache (`qk8.c`, Room tables `message_content_obs_id_cache` / `message_content_encryption_cache`, key = sampled hash + full hash of the stored file, no expiry) hit → server-side copy instead of an upload: `POST https://legy.line-apps.com/oa/r/…/copy.obs` on the legy HTTP/2 connection (V1 `/r/{talk\|g2}/m/reqseq/copy.obs`, V2 `/r/talk/emi/reqid-<uuid>/copy.obs` + `X-Talk-Meta`), JSON `{src, dst, options}` with `commonHeaders:["x-real-ip"]`; 200 → new OID (`x-obs-oid`), V2 `sendMessage` with the cached key material; 401 → token dropped, once more; other status → normal upload; network error → fails (as `h51.d.c`). **Video** (MP4/MOV, AUDIT_MEDIA_SEND §12–§13): the app always re-encodes (`h51.f0.a` → `f87.l.g`); here ffmpeg/ffprobe (required; refused when missing) stand in for MediaCodec with the app's targets: `function.video.transcoding.policy` (`k=v,…`, at least 2 items or ignored; `bitrate` in Mbps, `profile` base/main/high) with defaults 960×540, 1.2 Mbps, 30 fps, key frame every 1 s; H.264 baseline level 3.1 (device-dependent in the app); bitrate / fps = min(source, policy), frames dropped, not added; AAC ≤ 96 kbps / 48 kHz / 2 ch, no audio track when the source has none; size per `f87.l.g` (portrait caps 540 wide × 960 high, scaled by ratio, rounded, odd + 1, rotation 90/270 → swapped, written without rotation); `qt_faststart`; result > 209715200 bytes → refused (the app fails the message). Upload `POST /r/{talk\|g2}/m/reqseq`, name `<UUID>.mp4`, `type VIDEO`, `duration` (original, ms), content-type `video/mp4`, no preview. A cache hit on the **original** file's hash → `copy.obs` first (dst params `reqseq, oid, tomid, type video, duration`), same fallback rules as images. **Video flow V2** (only when `LINE_ANDROID_DENSITY_DPI` is set): the same transcode, then `/r/talk/emv/reqid-<uuid>` (`<UUID>.mp4`, HMAC over the 128 KiB ciphertext chunk hashes), `<OID>__ud-preview` (the `<localId>.thumb` made by `s41.g.g` from the **original**: embedded cover or the sync frame at duration/2, fitted to px×px with px = `getDimensionPixelSize(240dp)` = (int)(240×dpi/160+0.5), white background, JPEG 80; uploaded unchanged, same key), `<OID>__ud-hash` (the chunk hashes, plain, name `hash`), E2EE `sendMessage` VIDEO with metadata `DURATION`, mute entries, `ENC_KM`, `OID`, `SID emv`, `FILE_SIZE` (transcoded size); a V2 cache hit on the original (`qk8.c.a(file,"emv")`) → `copy.obs` (sid emv) first. The client sends no density to LINE anywhere, so it is not guessed. No duration limit is applied: none was found in the APK (the 200 MB check is the only limit on `h51.f0`). Refused with the reason: video in flow V2 without `LINE_ANDROID_DENSITY_DPI`, chats that would not encrypt in V2 |
| Events (`listen`, `iter_messages`) | **on** (`push.ENABLED = True`; opens only when called): HTTP/2 `/PUSH/1/subs?m=932` on the transport's shared OkHttp-style connection (`h2pool.py`), sync loop, operations as the app's `jk8.s` handlers for the data the MCP tools read (messages, unsend, read counts, hide, edit, groups, rooms, contacts, profile; AUDIT_FULLSYNC_PUSH §23–§25), globalEvents stored but not run, the full sync of a fresh client (`fullsync.py`). Not live-tested |
| Full sync | the categories that fill the MCP data (profile, settings, contact, group, message, read_count) as the app; the others send nothing (see "Scope"); executor as the app (AUDIT_FULLSYNC_PUSH §14, §16, §21: per-category retry limit `function.sync.category_sync_max_retry_count` default 10, LIMIT / max_size shrink-and-resend): note that the message category downloads every chat's whole history (100 per page until empty, 2 chats at a time) and E2EE keys, like the app |
| Media previews | images and **videos** (`get_media(preview=True)`): V1 `/r/talk/m/<id>/preview.500x500?q=70`, V2 `…/<OID>__ud-preview` (video: `ne8.g$v` → `p80.f0.a`, same as images). Audio and files: the app requests no thumbnail → refused |
| Square text (m… / t… chats) | `sendMessage` on `/SQ1` (`{1 reqSeq = local id, 2 squareChatMid, 3 SquareMessage{1 message, 3 fromType 3, 4 revision 0, 5 state SENT 1}}`), `from` = my member mid of the chat (local row, else `getSquareChat` as `t76.m.h`: fetched again while the row lacks messageVisibility / messageSearchableState), no E2EE. Threads (t…): the local thread row, else `getSquareThread {1 {1 threadMid, 2 true}}` (GetThreadChatTask), then `sendSquareThreadMessage {1 {1 reqSeq, 2 baseChatId, 3 threadMid, 4 SquareMessage}}` with `from` = my member mid of the base chat; no thread row (NOT_FOUND / DELETED) → refused like the app (code 14). Replies: relatedMessageServiceCode SQUARE 2, REPLY 3. Refused: chats where you are not / no longer a member |
| `line_send_images` (MCP) | image groups as above; other platforms answer an error (no request) |

`get_media` needs a message in `chat_history` (sent from here, or received through the push stream / full sync). Paths as the app: image thumbnail `/preview.500x500?q=70`, image viewer and files without
`?p=`, see [API_STATUS.md → Media](API_STATUS.md#media-obs).

After login (🔺, [API_STATUS.md → Android after login](API_STATUS.md#android-after-login)), in
order: getProfile(2) on `/S4` (a failure is ignored) → bulkGetSetting on `/US4` (19 keys; any error
→ Failure; the values are not used) → getConfigurations (fresh state only) → getSettings(2) →
`notifyRegistrationComplete(MD5(ANDROID_ID), X-Line-Application)` on `/S4`. A Failure ends the list
(login kept, notifyRegistrationComplete not sent). A failed notifyRegistrationComplete is resent at
the next start (`android_device.json` holds ANDROID_ID and the retry flag); nothing else is sent at
start. The app's later tasks (note group home, Square events, sticker sync, registration
post-process, WorkManager jobs) are not sent (see "Scope"). The configuration is not re-fetched
later (the app does it in the CONFIGURATION globalEvent job, which is not run).

A TalkException 1 / 7 / 8 (authentication failed, not available user, not authorized device) on
`/S4`, `/CA5` or `/ECA5` deletes the account's local state, as the app clears its data on a
secondary device. Mentions are labelled as the app does: `@` + the stored contact's server name,
the profile name for yourself, the app's "Unknown" string (`不明` in zh_TW) without a stored contact.
The PIN poll waits exactly 120 s.

Not done either: E2EE code
83 and 82 / 99 without our current key (re-register own key, `h0.a()` / `x()`), E2EE negotiation
when a chat is opened.
