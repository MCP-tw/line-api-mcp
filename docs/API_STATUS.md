# API status

What the SDK can do on each platform, which LINE calls it uses there, and how far each one is
verified. One `Account` API (`src/account`) runs on every platform; the MCP tools are the same
methods (`line_<method>`).

**Marks** — ✅ tested live against LINE's servers with a real account · 🔺 not live yet, but the
request (and where noted the response) was checked against the platform's own code (extension
bundle / Mac app binary / Android APK) and offline tests · ⚠️ partly · ❌ neither · — not implemented
or switched off.

**Live results.** Android: main functions on 2026-12-17, see [ANDROID.md → Live test](ANDROID.md#live-test);
✅ in an Android cell covers what is listed there. Mac, with the current code (a fresh test account, 2026-11-27):
login (18:06, after one earlier attempt that ended when the QR was not scanned within the poll
window) and `getProfile` on `/PFS4` 29 s later (18:06:52) worked; at 18:24:15 (1073 s after login) `getServerTime` still answered and `logoutV2` on
`/api/v4p/rs` succeeded — see the ✅ rows in
[Appendix B](#appendix-b-mac-per-call). Everything else on Mac is at most 🔺. Earlier the same day,
**before** the header / login fixes, the old code reached `qrCodeLoginV2ForSecure` on another
account, was signed out about 20 s later, and that account was then locked for too many failed
verifications.

Evidence: Mac = LINE.app 26.5.0 build 3975, arm64 slice (addresses are virtual addresses in that
slice); Android = `jp.naver.line.android` 26.19.0 (versionCode 261900178), jadx class names
(`classesN` = dex file). Both were read statically only.

## Platforms

| | Chrome | Mac | Android | iPad |
|---|---|---|---|---|
| Acts as | LINE Chrome extension 3.7.2 | LINE for Mac 26.5.0 (build 3975) | LINE for Android 26.19.0, tablet mode | LINE for iPad |
| Code | `src/chrome` | `src/native` | `src/android` (on `src/native`) | — |
| `open_account(...)` | `"chrome"` (default) | `"mac"` | `"android"` | `"ipad"` (planned) |
| Login slot | Chrome extension's own | desktop (shared with LINE for Mac / Windows) | tablet (`ANDROIDSECONDARY`, shared with LINE for iPad) | tablet |
| Host | `line-chrome-gw.line-apps.com` | `legy.line-apps.com` (HTTP/2); OBS `obs.line-apps.com` (HTTP/1.1). `legy-backup` is never used (no failover) | same as Mac | — |
| Encoding | JSON positional arrays | Thrift Compact, `POST`, TMessage seqid 0 | Thrift Compact, `POST`, seqid 1; plain / encrypted text in LINE's compact message format on `/CA5` / `/ECA5` | — |
| Request signing | `X-Hmac` (extension WASM) + `lct` cookie | none (`X-Line-Access` only); identity headers: [Transport and session](#mac-and-android-transport-and-session) | none (`X-Line-Access` only); identity headers: [Transport and session](#mac-and-android-transport-and-session) | — |
| E2EE | extension WASM via Node signer | pure Python | pure Python (same code as Mac; metadata and error policy differ) | — |
| Live events | SSE `/api/operation/receive` | client level only: `sync` once on `/S4`, then the `sync` long poll on `/SYNC4` (LINE for Mac's PollingSession) | ✅ `sync` inside the HTTP/2 stream `POST /PUSH/1/subs` (`src/android/push.py`), run in the background by the MCP server (`events.py`) | — |
| Token refresh | `/api/auth/tokenRefresh` | `AccessTokenRefreshService.refresh` on `/EXT/auth/tokenrefresh/v1`; `X-Line-Next-Access` honoured | `refresh` + `reportRefreshedAccessToken` on `/EXT/auth/tokenrefresh/v1`; `X-Line-Next-Access` ignored | — |
| QR login | `createQrCode` / `qrCodeLoginV2` | `createQrCodeForSecure` / `qrCodeLoginV2ForSecure` | `createQrCodeForSecure` / `qrCodeLoginV2ForSecure` (key chain only with `hashKeyChain`) | — |
| Contacts | `getAllContactIds`, `getContactsV2` | local cache of the server-triggered full sync only: RelationService id lists + `getContactsV3` on `/RE4` ([Mac full sync](#mac-full-sync)) | RelationService `getContactsV3` on `/RE4` (by mid only; the friend list is off) | — |
| State files (`~/.line-client/`) | `tokens.json`, `e2ee_keys.json`, `sqr_cert` | `native_tokens.json`, `native_sqr_cert`, `native_e2ee_keys.json`, `native_db_keys.json`, `native_counters.json` | `android_tokens.json`, `android_e2ee_keys.json`, `android_counters.json`, `android_configurations.json` (getConfigurations, E2EE_ENABLE, media flow cache; no certificate is kept) | — |
| Human-like pacing | `Account` layer (`src/common/pacing.py`, `LINE_PACING=0` disables) | same | same | — |
| Terminal login | `line_login` terminal mode | `scripts/native_qr_login.py` | `scripts/native_qr_login.py --android` | — |
| Platform doc | [CHROME.md](CHROME.md) | [NATIVE.md](NATIVE.md) | [ANDROID.md](ANDROID.md) | — |

## SDK methods

Each cell: mark, then the LINE calls behind it (path, key arguments), or why it is off. Chrome
live results are from 2026-11-20 and the read-only run of every MCP read tool on 2026-11-27.
Numbers after a call name are syncReason values (`4` FULL_SYNC, `7` INTERNAL, `8`
USER_INITIATED, `1` UNKNOWN). TalkService calls go to `/S4` unless another path is given.

| `Account` method / MCP tool | Chrome | Mac | Android | iPad |
|---|---|---|---|---|
| `start_login` · `line_login` | ✅ `createSession`, `createQrCode`, `checkQrCodeVerified`, `createPinCode`, `qrCodeLoginV2`; key chain → E2EE keys | ✅ (2026-11-27, PIN path) `createSession`, `createQrCodeForSecure`, `checkQrCodeVerified` (long poll), `verifyCertificate(saved certificate or "")`, PIN only on code 2 (`createPinCode`, `checkPinCodeVerified`), `qrCodeLoginV2ForSecure` (fields 1, 2, 3, 5; no autoLoginIsRequired), key chain, then `getEncryptedIdentity` and `getServerTime`. See [QR login](#qr-login) | ✅ same calls; `verifyCertificate` always `""`; `qrCodeLoginV2ForSecure` with autoLoginIsRequired = true, systemName = modelName = `LINE_ANDROID_MODEL`; key chain only when `hashKeyChain` matches; then the app's post-login sync (gg5.m): `getProfile(2)` → UserSettingService `bulkGetSetting` on `/US4` (19 keys, Java HashSet order) → `getConfigurations(0, "", "", <locale country>, "", 2)` (only while no configuration is stored) → `getSettings(2)` → note group home, Square events, sticker sync → `notifyRegistrationComplete`; PIN poll exactly 120 s; a failed bulkGetSetting / getConfigurations / getSettings ends it as Failure (later calls not sent, login kept); a failed getProfile is ignored as in the app. See [Android after login](#android-after-login) | — |
| `logout` · `line_logout` | ✅ `logoutV2` + local cleanup | ✅ `AuthService.logoutV2` on `/api/v4p/rs` only (2026-11-27) | 🔺 `logoutV2` on `/RS4` only | — |
| `whoami` · `line_whoami` | ✅ `getProfile` | ✅ ProfileService `getProfile({})` on `/PFS4` → `{1: Profile}` (2026-11-27) | ✅ the profile stored by the post-login `getProfile(2)` (`android_local.json`), no request; `{}` when none. `getProfile(1)` is only sent by the app's background / settings tasks (`vi8.a`, `bb8.e0`), not for a user action | — |
| `search_contacts` · `line_search_contacts` | ✅ `getAllContactIds`, `getContactsV2` | 🔺 read from the full-sync cache (`native_cache_<mid>.json`): friends = `getUserFriendIds` + `getBotFriendIds`, names from `getContactsV3`. No request of its own: with an empty cache the initialising `sync` on `/S4` is sent once, and only a `fullSyncResponse` in its answer fills the cache (otherwise an error "the server did not ask for a full sync"). `refresh` does not fetch again | ✅ local only, no request: friends = contacts with status FRIEND in `android_local.json`, filled by the full sync's contact category and contact operations; refused until that category has completed in `listen()` (AUDIT_FULLSYNC_PUSH §27) | — |
| `search_groups` · `line_search_groups` | ✅ `getAllChatMids`, `getChats` | 🔺 from the full-sync cache (`getAllChatMids` + `getChats` of the full sync); same rules as `search_contacts`. Legacy rooms (R…) not listed: the app's `room` table is filled only by `getRoomsV2` for room ids already in it (requestSyncRoomList 0x1023a3a94), so names stay empty (AUDIT_MAC_FULLSYNC §8) | ✅ local only, no request: the group table (full sync group category + group operations 120–133 / 138); refused until that category has completed | — |
| `get_group_members` · `line_get_group_members` | ✅ `getChats`, `getContactsV2` | 🔺 group and names from the full-sync cache, no request; members who are not in the friend / block / recommendation lists have no name; legacy rooms (R…) refused (no room data, see `search_groups`) | ✅ the local group table (full sync + group operations); before the group category has completed, a group that is not stored is refused. Member names local first, else `getContactsV3(…, 1, strict false)` on `/RE4` (`xm3.d.m()` UNSURE), ≤ 100 per call | — |
| `list_recent_chats` · `line_list_recent_chats` | ✅ `getMessageBoxes` | 🔺 the full sync's chat list (`getMessageBoxes({1 minChatId only when paging, 3 / 5 false, 6 = 1, 8 lastOpRevision}, 4)`, paged by hasNext); unread counts and newer last messages from the local counters kept from operations (see `list_unread`); last messages decrypted when read | ✅ no request: the local `chat` table of `android_local.db` (as the app's chat list, `gm3.d`), newest first, archived left out; unread = `message_count − read_message_count`. Filled by the push stream (implemented, **off**) and by messages sent here, so normally only chats written to from here. `getMessageBoxes` (full sync only) is not sent | — |
| `list_unread` · `line_list_unread` | ✅ `getMessageBoxes`, `getContactsV2` | 🔺 no request: the app's local per-chat counters (ChatMergeTask) kept from the operations this client reads (`RECEIVE_MESSAGE` +1 with the app's filters, `SEND_CHAT_CHECKED` / `SEND_CHAT_REMOVED` / leave ops → 0, destroyed unread message −1), recounted exactly by the full sync's SyncType 8 (every chat's history via `getPreviousMessagesV2WithRequest`, messages newer than lastSeenMessageId; chats it fails keep a lower-bound seed, `unread_is_minimum`) — [NATIVE.md → Unread counts](NATIVE.md#unread-counts) | ✅ no request: local counters (`am3.s1` +1 per received message, `am3.l0` cleared by SEND_CHAT_CHECKED / reading the chat), up to 5 latest local messages per chat; empty while the push stream is off | — |
| `get_messages` · `line_get_messages` | ✅ `getRecentMessagesV2` (decrypted 1:1 + group), `sendChatChecked`, `getMessageReadRange`; 🔺 `getPreviousMessagesV2WithRequest` (scrolling back) | 🔺 `getRecentMessagesV2(chat, 50)` (no syncReason); older: `getPreviousMessagesV2WithRequest({1, 2 (deliveredTime, id − 1), 3 ≤ 100, 6 lastOpRevision}, 7)`; read counts `getMessageReadRange([chat], 8)`; read receipt `sendChatChecked(538, chat, id, 0)` (lastSeenMessageId from the cached chat list) | ✅ local `chat_history` only (the app's chat screen reads its local database; `getPreviousMessagesV2WithRequest` only in its full sync / repair / backup restore, `ke8.b1`), no history request; with `mark_as_read` and unread messages one `sendChatChecked` (the app sends it while a chat with new messages is shown) and the local count is cleared (`am3.l0`) | — |
| `search_messages` · `line_search_messages` | ✅ first page; 🔺 scrolling back | 🔺 first page as `get_messages`; older pages `getPreviousMessagesV2WithRequest(…, 7)` | ✅ local `chat_history` only (as `get_messages`) | — |
| `get_read_status` · `line_get_read_status` | ✅ `getMessageReadRange` | 🔺 `getMessageReadRange([chat], 8)`; groups / names from the full-sync cache; Square m… chats: from the `notifiedMarkAsRead` events fetchSquareChatEvents returns (no Square getMessageReadRange; op 55 → ChatReadCounter, AUDIT_MAC_SQUARE §12), own member left out, no `not_read_by` | ✅ messages in the local `chat_history`; `getMessageReadRange(≤ 10, 1)` once per chat, then the stored snapshot (`refresh` ignored, ij8.e.a()); names from `android_local.json` only (the app's read status comes from its local tables; `getContactsV3(8)` belongs to the chat screen, `re8.b`); groups only when stored (else refused before any request) | — |
| `send_message` · `line_send_message` | ✅ `sendMessage` 1:1 / group / reply (E2EE V2); 🔺 @mentions | 🔺 `sendMessage(seq, Message)`: id `"l"` + UUID, toType, createdTime = now, no hasContent / sessionId; E2EE metadata `contentType`, `e2eeVersion`, `e2eeMark`, `text` dropped; reqSeq persistent from 2; E2EE errors per [policy](#e2ee-error-policy), ≤ 5 sends; Square m… chats on `/SQ1` with replies and `{@p…}` mentions (see Square below) | ✅ plain text → `/CA5`, encrypted text / location → `/ECA5` (compact format, header `x-lai: <seq>`); replies, mentions, plain location, other types → `sendMessage` on `/S4`; Message without toType / id, createdTime 0, deliveredTime 0, sessionId 0, reactions `[]`; seq = local message id counter; errors per `lh8.k.c()` for plain and encrypted sends, ≤ 3 sends; Square m… chats → `sendMessage` on `/SQ1` (see Square below); mention label `@` + the stored contact's server name (own mid: profile displayName; no stored contact: the app's string 0x7f154978, `不明` in zh_TW; `@All`), no request. Encrypted only when the app would (`lh8.c.b()`: getSettings `e2eeEnable` and `function.e2ee == "Y"`, both default false), otherwise plain text as the app sends it | — |
| `unsend_message` · `line_unsend_message` | ✅ `unsendMessage` | 🔺 `unsendMessage(seq, id)`, seq per process from 1 (not stored); local time check first like ChatMessageView (0x1008d15a0): stored configMap `function.chatroom.message.unsend.timelimit` (Square: `function.square.chatroom.message.unsend.timelimit`), default 86400000 ms, parsed like 0x1013a9890 | ✅ `unsendMessage(seq, id)`, seq by the app's `wk8.n0` rule | — |
| `send_media` · `line_send_media` | ✅ image (V2); 🔺 file, V1 | ⚠️ static evidence + offline tests (AUDIT_MAC_MEDIA §5, §7, §9–§13): MediaCheck classification (image check; video magic table → AVFoundation; suffix set → file; else AVFoundation, reproduced for MP4 / MOV / M4A), then the flow per content type (`function.media.message.flow.v2.*`, cached flowMap / `determineMediaMessageFlow`). Flow 1: one multipart `POST obs…/r/talk/m/reqseq` (files `{"type":"file",…}`; images `{"type":"image",…,"cat":"original"}` as `<UUID>.<suffix>`; video / audio `{"type":"video"|"audio",…,"audlen","duration"}` with the original file), 201 → `x-obs-oid`, no `sendMessage`; video > 5 min / audio > 30 min or > 30 MB go as files. Flow 2: images (main + preview to `/r/talk/emi/…`) and files (`/r/talk/emf/reqid-<UUID>`), then E2EE `sendMessage` (body `{"keyMaterial","fileName"}`). Image groups (`line_send_images`): configMap `function.chatroom.multiple.image.grouping` Y → 2..10 consecutive still images, flow 1 X-Talk-Meta `Message.contentMetadata` {GID, GSEQ, GTOTAL} (first GID "0", then the first answer's `x-line-message-gid`). Flow-2 video / audio / groups (AUDIT_MAC_MEDIA §15, §17): audio only with `function.video.transcoding` Y (small `.m4a` as is, else ffmpeg M4A AAC mono ≤ 16 kHz / ≤ 16 kbit/s, one `ema` upload); groups take the first sendMessage response's `GID`. Transcoded video (§18, `function.video.transcoding` Y): policy `k=v,…`, kept when it fits, else ffmpeg `l<UUID>.mp4` (base / main / high only). Square m… chats (AUDIT_MAC_SQUARE §11): always flow 1, the same upload on `/r/g2/m/reqseq` (tomid = squareChatMid), group meta in `X-Square-Meta` with `function.square.chatroom.multiple.image.grouping`; threads (t…) refused. Off: flow-2 audio without transcoding (no OID), a needed video transcode with the default profile (app's export throws), "standard" photos, other AV containers without ffmpeg | ✅ encrypted image, image group, file, voice, video; 🔺 V1, Square: on per content type (static evidence + offline tests, AUDIT_MEDIA_SEND §1–§7): images V1 (`/r/{talk\|g2}/m/reqseq`) / V2 (`/r/talk/emi/reqid-<uuid>` + `__ud-preview` + E2EE `sendMessage` seq = local id, `NOTIFICATION_DISABLED:"null"` …); image groups (`send_images`: V1 X-Talk-Meta GID/GTOTAL/GSEQ, V2 metadata); files V1 (MimeTypeMap content-type, Android 14 AOSP table) / V2 (`emf`), flow from the **video** flag; voice messages from MP4/M4A (MediaPlayer duration, qt-faststart, V1 `type AUDIO`+`duration` / V2 `ema`); Square V1 (`/r/g2`); re-sending an image already uploaded = server-side `copy.obs` on legy `/oa` (local `qk8.c` cache hit; V1 `/r/{talk\|g2}/m/reqseq/copy.obs`, V2 `/r/talk/emi/reqid-<uuid>/copy.obs` + cached key material; non-200/401 → upload instead; AUDIT_MEDIA_SEND §8–§10); `line_send_images` (MCP, Android and Mac); video V1 (AUDIT_MEDIA_SEND §12): re-encoded with ffmpeg to the app's transcoding targets (`function.video.transcoding.policy`, default 960×540 / 1.2 Mbps / 30 fps / H.264 baseline 3.1 / key frame 1 s, AAC ≤ 96 kbps / 48 kHz / 2 ch; `f87.l.g` size and rotation rules; qt-faststart; > 200 MB refused), `<UUID>.mp4` `type VIDEO` + `duration` to `/r/{talk\|g2}/m/reqseq`, `copy.obs` first on a cache hit of the original; no duration limit (none found). video V2 (AUDIT_MEDIA_SEND §13): same transcode, `emv` main (chunk-hash HMAC) + `__ud-preview` (240dp thumbnail in px at `LINE_ANDROID_DENSITY_DPI`, JPEG 80) + `__ud-hash`, E2EE `sendMessage` DURATION / mute / ENC_KM / OID / SID emv / FILE_SIZE, `copy.obs` (emv) first. Off with a reason: video in V2 without `LINE_ANDROID_DENSITY_DPI` (preview size depends on the device density, which the client never declares), video without ffmpeg | — |
| `get_media` · `line_get_media` | ✅ image (V2); 🔺 file, preview, V1 | ✅ images (original + thumbnail), video, audio, files, E2EE and plain (static evidence only, AUDIT_MAC_MEDIA §1): `acquireEncryptedAccessToken(2)`, never a query; flow 2 (e2eeVersion / e2eeMark 2) `GET /r/talk/{SID}/{OID}`, image thumbnail `/r/talk/{SID}/{OID}__ud-preview`, with `X-Talk-Meta`; flow 1 `GET /r/talk/m/{id}` (`/original` for an image whose content info says category original), image thumbnail `/r/talk/m/{id}/preview.267x339`; Square (m…) chats use svc `g2` in place of `talk` (0x10033b694); `DOWNLOAD_URL` / `PREVIEW_URL` used as the URL when present (X-Line-Access only for the OBS host); video / audio / file previews: the app never requests them (AUDIT_MAC_MEDIA §14), so a video with `original=false` is refused; no `object_info.obs` before saving a file (the app's only `object_info.obs` URL, 0x1021114e8, is not in the chat download path, §1 / §16) | ✅ received image; 🔺 the rest: messages sent in this session only (no history); `acquireEncryptedAccessToken(2)`; non-E2EE `GET /r/talk/m/{id}` (no `?p=` for the image viewer and files; video / audio `?p=OBS_POP` when set), image thumbnail `/r/talk/m/{id}/preview.500x500?q=70` (`&p=` only with OBS_POP); E2EE `GET /r/talk/{SID}/{OID}`, image preview `/r/talk/{SID}/{OID}/ud-preview`, with `X-Talk-Meta`; video previews the same way as images (`ne8.g$v` → `p80.f0.a`); audio / file previews refused (the app requests none) | — |
| Events (client level, not in `Account` yet) | ✅ SSE connects; 🔺 operations | 🔺 `sync` on `/S4` once (count 200, 40 s), then `sync` on `/SYNC4` (count 200, 36000 s; no-change answers delay the next poll min(10, 2n) s; retryable failures retried after 5 s twice, the rest stop, AUDIT_MAC_E2EE §24); a `fullSyncResponse` sets the revision to nextRevision and runs the [Mac full sync](#mac-full-sync) (polling waits for it); a partial full sync stops; `getLastOpRevision` only inside the full sync | — off (`listen`, `sync_once`, `get_last_op_revision`, `iter_messages` raise) | — |
| Token refresh (automatic) | ⚠️ failure path live; success 🔺 | 🔺 checked before each call: due at tokenIssueTimeEpochSec + durationUntilRefreshInSec − 60 s; `refresh` with the old `x-line-access`, 35 s; refresh token kept; 119 forces one; see [Token refresh](#token-refresh) | 🔺 due at receipt time + durationUntilRefreshInSec, on `x-line-access-refresh-required` or on 119: `reportRefreshedAccessToken(current)` → `refresh` → save → `reportRefreshedAccessToken(new)` | — |
| Platform-only | — | 🔺 `get_db_key` → `getEncryptedIdentity` (local `.edb` key; also called right after login) | — (the app has only `getEncryptedIdentityV3`) | — |

## Mac and Android: transport and session

What `src/native` / `src/android` put on the wire, per app. Mac values come from
`src/native/device.py` + `config.py` (`MacDevice`), Android values from `src/android/config.py`
(`AndroidTabletDevice`) + `client.py`.

| | Mac (LINE for Mac 26.5.0) | Android (LINE for Android 26.19.0, tablet) |
|---|---|---|
| `X-Line-Application` | `DESKTOPMAC\t26.5.0.3975\tMAC\t<os>` (0x1004df4fc); `<os>` = `<major>.<minor>.<patch>-<codename>`, codename BIG_SUR / MONTEREY / VENTURA / SONOMA for 11–14, otherwise `UNKNOWN` (macOS 15 → `15.7.3-UNKNOWN`) | `ANDROIDSECONDARY\t26.19.0\tAndroid OS\t<LINE_ANDROID_OS>` (`mj8.d.i`, `m63.a.j()`), no suffix (release builds have no `tracking-id`) |
| `User-Agent` | `DESKTOP:MAC:<os>(26.5.0.3975)`, e.g. `DESKTOP:MAC:15.7.3-UNKNOWN(26.5.0.3975)` (global header 0x1004d85e4, value 0x1004df7ac) | `Line/26.19.0` (`mj8.d.l`) |
| `x-lal` | app language → ja-JP / ko-KR / zh-CN / zh-TW / es-ES / else en-US, `-` → `_`, then zh_TW → `zh-Hant_TW`, zh_CN → `zh-Hans_CN`, es_ES → `es-es_ES` (0x1000d48ac, 0x1000e384c); input = `LINE_LOCALE` (default `zh_TW` → `zh-Hant_TW`) | `language_COUNTRY`, Chinese as `zh-Hant` / `zh-Hans`, `in` → `id` (`mj8.d.b`); `LINE_LOCALE` default → `zh-Hant_TW` |
| `x-lpv` | not sent | `1` |
| Other headers | `accept-encoding: gzip, deflate`, `content-type: application/x-thrift`. No `Accept`, `Accept-Language`, `Connection` (httpx defaults removed) | `accept-encoding: gzip`, `content-type: application/x-thrift`; no `Accept` / `Connection`. `/CA5`, `/ECA5` add `x-lai: <seq>` |
| `X-Line-Access` | access token on every legy call; QR long polls carry the auth session id; the other login calls carry none | same |
| Paths | TalkService `/S4` only (no probing of `/S5`, `/S3`); ProfileService `/PFS4` (getProfile, getProfiles); at start premium `/EXT/line-premium/common/thrift/{status, line-premium-status, product-definition}` and ShopService `/TSHOP4` (getSubscriptionStatus); full sync only: RelationService `/RE4`, SettingsService `/US4`, BuddyService `/BUDDY4`; sync long poll `/SYNC4`; AuthService `/api/v4p/rs` (logout); token `/EXT/auth/tokenrefresh/v1`; QR `/acct/lgn/sq/v1`, long poll `/acct/lp/lgn/sq/v1` | TalkService `/S4`; RelationService `/RE4`; UserSettingService `/US4` (bulkGetSetting after login only); AuthService `/RS4`; compact messages `/CA5` (plain), `/ECA5` (E2EE); token `/EXT/auth/tokenrefresh/v1`; QR as Mac. Never `/SYNC4`, `/PFS4`, `/api/v4p/rs` |
| `X-Line-Next-Access` (response) | the new token replaces the old one for every later call and is saved to `native_tokens.json` (0x10146d6dc, 0x1014ba130) | ignored (no dex has the string) |
| `retry-after` (response) | any response carrying it stops **every** later legy request of that client (all paths, refresh and long poll included); calls then fail locally, unsent. No automatic resume: a new client / process is needed (closeType 31 → `startRecovering` stops all sessions; the app's wait time is not confirmed) | only HTTP 503 with retry-after > 0: that path is refused locally for that many seconds, nothing retried (`bb0.h$b`, `bb0.d`) |
| `x-lc` | ignored | on a 200, replaces the status code |
| `x-line-access-refresh-required` | ignored | schedules a refresh when the request carried the current token |
| seq | `sendMessage`: persistent counter shared by all chats, first value 2, wraps to 1 (`_lrsv2`, ChatServiceImpl 0x101d75118); `unsendMessage`: per process from 1, not stored (0x101d801d4); `sendChatChecked`: always 538 (0x101d14e7c) | `sendMessage`, `/CA5`, `/ECA5` (and `x-lai`): local message id counter from 1, persistent (the app's `chat_history` row id, `kk8.e4`); `unsendMessage`, `sendChatChecked`: `wk8.n0` — stored + 1000 at the first use in a process, then + 1, stored at multiples of 1000, back to 1 past 2147482647 |
| E2EE V2 nonce counter | per chat, persistent, first value 1 (0x101d58fe8, `chatCounter`) | per chat, persistent (`mk8.b.a()`) |
| syncReason | full-sync calls 4 (`getProfiles`, `getSettings`, `getAllChatMids`, `getChats`, `getContactsV3`, `getMessageBoxes`), `getConfigurations` 3; `getMessageReadRange` 8; `getPreviousMessagesV2WithRequest` 7; `getRecentMessagesV2` has none | `getProfile` 1 (2 once after login); `getConfigurations` 2 and `getSettings` 2 (after login); `getMessageReadRange` 1; `getContactsV3` 8 (group member list 1); `getChats` 8; `getPreviousMessagesV2WithRequest` not sent (full sync only); `getAllChatMids` 4 (full sync only, not reachable) |
| Counters / state | `native_counters.json` (`<mid>:reqSeq`, `<mid>:e2eeSeq:<chat>`) | `android_counters.json` (`<mid>:chatHistoryId`, `<mid>:reqSeq`, `<mid>:e2eeSeq:<chat>`) |

### QR login

| | Mac | Android |
|---|---|---|
| Calls | `createSession` → `createQrCodeForSecure` → `checkQrCodeVerified` → `verifyCertificate` → [`createPinCode` → `checkPinCodeVerified`] → `qrCodeLoginV2ForSecure` | same |
| QR URL | `callbackUrl?secret=<Curve25519 public key, Base64>&e2eeVersion=1` | same |
| `verifyCertificate` | the certificate saved at the last login (`native_sqr_cert`, trimmed), `""` when none (field 2 always sent; SQSessionManager::login(cert) 0x1014f43f8 → 0x1014f5534) | always `""` (`eg5.q0.w7`); no certificate is saved |
| After `verifyCertificate` | success → no PIN; declared error code 2 → PIN; any other error ends the login (0x1014ff2e4). A rejected saved certificate is deleted | success → no PIN; code 2 (VERIFICATION_FAILED) → PIN; other errors end the login (`gg5.f.h`) |
| QR long poll | HTTP timeout `max(longPollingIntervalSec, 120)` s (+ 10 s local read margin), at most `max(longPollingMaxCount, 1)` requests; only an HTTP 408 answer re-sends on the same session (0x1014f8af0); a local timeout ends the login | each request held `longPollingIntervalSec` (+ 10 s); a local read timeout re-sends on the same session, at most `longPollingMaxCount` requests (`gg5.f.b` → `fg5.o.K`) |
| PIN long poll | one request, timeout fixed 120 s (0x1014f5cc8), never re-sent | one request, timeout fixed 120 s (`gg5.f.a` → `fg5.o.J`, `fg5.o.h`); a timeout ends the login |
| Long-poll headers | `X-Line-Access: <authSessionId>` + identity headers; **no `x-lst`** (the binary only removes X-LST) | same (no dex has `x-lst`) |
| Errors | no 5xx retry, no new session / QR code; a new QR code needs a new login | same |
| `qrCodeLoginV2ForSecure` | 1 authSessionId, 2 systemName = host name cut at its last `.` (QHostInfo::localHostName, 0x1005ef4c4), 3 modelName = `sysctl hw.model` (else `macOS`), 5 nonce; field 4 never sent | 1, 2 = 3 = `LINE_ANDROID_MODEL` (default `SM-X710`), 4 autoLoginIsRequired = true, 5 nonce |
| Key chain | decrypted; `hashKeyChain` checked when present | rejected without `hashKeyChain` or on bad PKCS7 padding (`eg5.z0`); the login still completes without E2EE keys |
| After login | `getEncryptedIdentity` (DB key saved) → on success `getServerTime`; nothing else (0x10150d76c, 0x10150e0b4) | `getProfile(2)` → `bulkGetSetting` → `getConfigurations` (fresh state only) → `getSettings(2)` → `/CH4` + note group home GET → [Square] → `/TSHOP4` / `/SC4` sticker sync → `notifyRegistrationComplete` (see [Android after login](#android-after-login)) |

### Token refresh

| | Mac | Android |
|---|---|---|
| When | checked before each API call (the app: a 60 s repeating timer): due at tokenIssueTimeEpochSec + durationUntilRefreshInSec − 60 s (0x10150b0d8); no timer refresh without tokenIssueTimeEpochSec; 119 MUST_REFRESH_V3_TOKEN forces one, then the call is repeated once; HTTP 401 never triggers a refresh | due at the local receipt time + durationUntilRefreshInSec (`qa0.f0.i()`; the request still goes out with the old token, the round runs right after it); on `x-line-access-refresh-required`; 119 refreshes and repeats once (`m63.c`); 401 never |
| Request | `refresh({1 refreshToken})` on `/EXT/auth/tokenrefresh/v1`, `x-line-access` = old token, 35 s timeout; only connection failures re-sent (≤ 3) | `reportRefreshedAccessToken(current)` (with retries) → `refresh` (old `x-line-access`) → save → `reportRefreshedAccessToken(new)` once (`qa0.p.m()`) |
| Success | only accessToken, durationUntilRefreshInSec, tokenIssueTimeEpochSec, retryPolicy are taken; the refresh token is kept even when the response has one (0x10145d918–0x10145da28) | refreshToken replaced only when the response has one; next due time = now + duration; RetryPolicy stored |
| Failure | declared exception code 1001 → retry after the retryPolicy backoff (0x10145daf0); any other failure stops timer refreshes for that client (119 can still force one) | errorCode 1000 → refresh token dropped (log in again); other errors back off 1 s × 1.5 up to 60 s with jitter (server RetryPolicy overrides), at most 4 attempts per step; > 3 I/O errors abort the round |

Mac never calls `reportRefreshedAccessToken` (no such string in the binary).

### E2EE error policy

What `sendMessage` (or a compact send) does when an encrypted message fails with a TalkException
code. Every resend keeps the same seq. `register_group_key` is bounded the same way.

| Code | Mac (`MAC_E2EE_POLICY`, ≤ 5 sends per message; handleE2EEErrorCodeInternal 0x101d64080) | Android (`AndroidClient._handle_e2ee_error` = `kk8.e4.l()` → `lh8.k.c()`, for plain and encrypted sends; ≤ 3 sends, the app has no limit) |
|---|---|---|
| 82, 84, 86 | renegotiate the key, resend (82 while the account switch is off: refresh the setting that is off — not again while unanswered for < 60 s — then negotiate and resend encrypted if it is on) | renegotiate, resend (82 with the switches off turns both on; 82 without our key: the app re-registers its key → fail) |
| 88, 90 | E2EE off for the chat (memory only), resend in plaintext | renegotiate, resend |
| 87, 89, 98, 100 | plaintext (87 / 89 first refresh `getConfigurations(…, 0)` then `getSettings(7)`, every time; each answer that updates the switch → `getE2EEPublicKeys` when E2EE is available) | 87 → E2EE_ENABLE false, 89 → `function.e2ee` "N", 98 / 100 → chat plain (`h0.z`); resent (plain) |
| 99 | recreateGroupKey (≤ 4 per chat per process; registerE2EEGroupKey 98 / 100 / others → plaintext), resend (groups) | `h0.b()` once (any chat id, as the app), resend; a TalkException from it handled again (`i + 1 <= 3`); `nh8.a` (own key) or another error → fail |
| 83 | fail (the app does nothing else) | fail (the app re-registers its own key; not implemented) |
| 97, 122, others | fail (97: no case in the app; 122: separate handler, not implemented) | fail |

Encrypted messages: Mac writes `contentType` + `e2eeVersion` before encrypting and `e2eeMark` after
(0x101d579a8, 0x101d58dc8); Android writes `e2eeVersion` only (`mk8.a.B()`). `text` (and `location`)
are removed, not sent empty. Mac puts `fileName` in the encrypted body whenever key material is
present, Android only for files.

### Media (OBS)

| | Mac | Android |
|---|---|---|
| HTTP | HTTP/1.1 to `obs.line-apps.com`, no httpx default headers | same |
| Token | `acquireEncryptedAccessToken(2)`; token = everything after the first `\x1e`; cached per featureType until the number before `\x1e` (epoch s, local clock) passes, else until a 401; a failed acquire is not repeated for min(5, failures) s | `acquireEncryptedAccessToken(2)`; cached ttl − clamp(ttl / 20, 30, 600) s |
| Download | no query on any chat media download (the item's `?r=` field is never set, 0x1002a238c / 0x102023704). Flow 2 (e2eeVersion or e2eeMark 2, 0x101cf2f18): `GET /r/talk/{SID}/{OID}`, image thumbnail `/r/talk/{SID}/{OID}__ud-preview`; flow 1: `GET /r/talk/m/{id}`, `/original` only for images with content info category original (0x101d21368), image thumbnail `/r/talk/m/{id}/preview.267x339` (kind 50); video / file previews off. Headers: `X-Talk-Meta` (E2EE SIDs only; TBinary Message with id only), `connection: Keep-Alive`, `x-line-access` (OBS token), User-Agent, X-Line-Application, `x-lal`. Decrypt with ENC_KM; chunk-hash HMAC only for an `emv` original | non-E2EE `GET /r/talk/m/{id}`, `?p=<OBS_POP>` only for video / audio when set (never for the image viewer, p80.y, or files), image thumbnail `/r/talk/m/{id}/preview.500x500?q=70` (`&p=<OBS_POP>` only when set); E2EE `GET /r/talk/{SID}/{OID}`, image preview `/r/talk/{SID}/{OID}/ud-preview`; headers User-Agent, X-Line-Application, `x-line-access`, E2EE `X-Talk-Meta` (id + fields 5/6/14/19/27) |
| Off | video / audio / file previews (the app requests none, AUDIT_MAC_MEDIA §14) | audio / file previews (the app requests none) |
| Retries | none; a 401 drops the token and fails | none; a 401 drops the token and fails |
| Upload | files, images, video, audio, flow 1: `POST /r/talk/m/reqseq` (grouped images add `X-Talk-Meta` before `X-Line-Mid`), headers `X-Line-Mid` (empty), `x-line-access`, `connection: Keep-Alive`, `content-type: multipart/form-data; boundary=------b122508--`, User-Agent, X-Line-Application, `x-lal`, `accept-encoding: gzip, deflate`; body params JSON + file part; 201 + `x-obs-oid`. Flow 2 images (`emi` + `__ud-preview`), files (`emf`) and video (`emv` main + `__ud-preview` + `__ud-hash`) + E2EE sendMessage; flow-2 audio (`ema`, only with transcoding Y) and flow-2 groups (GID from the sendMessage response). flow 1 / 2 video with transcoding Y (§18, ffmpeg `l<UUID>.mp4`). Off: flow-2 audio without transcoding, a video transcode with the default profile @"", standard photos | off at the `Account` level. 🔺 images: flow V1 `POST /r/talk/m/reqseq` (x-obs-params ver 1.0, content-type `image/jpeg`, the server creates the message) or flow V2 (E2EE OBS): `POST /r/talk/emi/reqid-<uuid>` then `/r/talk/emi/<OID>__ud-preview`, x-obs-params `{"ver":"2.0","name","type":"FILE","range"}` in HashMap order (the reports listed three keys; `n44.i.b()` adds `range` to every upload), `content-type:` empty, body = AES-CTR ciphertext + HMAC, both retried once after a 401 with a new token; no `x-obs-oid` → stop; then `sendMessage` IMAGE with `MEDIA_CONTENT_INFO` (original) / `OID` / `SID emi` / `FILE_SIZE` / `e2eeVersion`, E2EE body `{"keyMaterial"}`. V2 only when it can go encrypted (else stopped: the app would send ENC_KM in plain text). Flow choice: `function.media.message.flow.v2.image` "Y" → `determineMediaMessageFlow` (cached cacheTtlMillis; failure fails the send, no V1 fallback; sendMessage 98 / 122 drop the row) |
| Known differences from the reports | CommLib adds `Accept-Encoding: gzip, deflate` unless its file path's MIME type is zip / image (0x10120ec10); that path is not traced for downloads, so it is not sent; wire header order not confirmed | none known for the download paths (thumbnail `.500x500?q=70`, no `?p=` on files: fixed). Upload: OBS copy (resending the same image: `copy.obs`) and multi-image groups done; `NOTIFICATION_DISABLED:"null"` sent as jk8.m1.a puts it |

### Android after login

🔺 Not live. `AndroidClient.post_login_sync` (called from the QR login through
`Device.post_login`); evidence: classes10 `gg5.m` / `gg5.n`, AUDIT_MEDIA_V2 §1, handoff `android.md`.

**Scope (2026-12-14): the Android client covers only what the MCP tools use.** The app's tasks 6–8
(`hg5.f` note group home, `hg5.h` Square user events, `hg5.i` sticker / sticon / subscription sync
with the sticon CDN, the 30 s auto-suggest and keyboard orders), the `y95.q` steps after
notifyRegistrationComplete (LanDex notices, GeneralSettings writes) and the WorkManager jobs
(GeneralSettingsSync, DarkTheme, SmartCh, ProductTier, premium font) were removed from the code; so
were the conn-info download, the globalEvents / individualEvents job runners (the events are still
stored and their revisions advanced) and the operations / full-sync categories that only feed other
features (see [ANDROID.md → Scope](ANDROID.md#scope-only-what-the-mcp-tools-use)). Backup of the
removed code: line-api-research `backup/android-before-trim-20261214-1131.tgz`; the APK evidence
stays in the research notes. What a login sends now, in order:

| Step | Request | On failure |
|---|---|---|
| 1 `hg5.g` | TalkService `getProfile({1: 2})` on `/S4` | ignored (the app's `fw3.a.l()` returns it as a value) |
| 2 `hg5.d` | none (the key chain is saved locally) | — |
| 3 `hg5.a` | UserSettingService `bulkGetSetting` on `/US4` (TCompact, seqid 1): 19 keys in `java.util.HashSet<a95.e>` order (checked against OpenJDK) | call error, or any key answered with the error union / an unknown value type → Failure, stop |
| 4 `hg5.b` | `getConfigurations({2: revision, 3: "", 4: "", 5: <LINE_LOCALE country>, 6: "", 7: 2})` only while no configuration is stored for the account | Failure, stop |
| 5 `hg5.e` | `getSettings({1: 2})`; field 61 `e2eeEnable` → local E2EE_ENABLE | Failure |
| 6–8, `y95.q`, WorkManager | not sent (removed: no MCP tool uses them) | — |
| then | `notifyRegistrationComplete({2: MD5 hex of ANDROID_ID, 3: X-Line-Application})` on `/S4` (`y95.q` coroutine, before the push reconnect). ANDROID_ID: 16 random lower-case hex digits kept in `android_device.json` | sets `RETRY_NOTIFY_REGISTRATION_COMPLETE`; resent at the next start (splash), once per process |

regionOfTelephone is `""`: the app sends the regionCode only when the local profile has a phone
number, and its getProfile mapping (`ew3.l$a.a`) never stores one. regionOfUsim / carrier are `""`
(a tablet without SIM). Any Failure stops the list and notifyRegistrationComplete is not sent
(the app calls it only after the last task). Evidence: AUDIT_API_COVERAGE §7. The configuration is stored per account in
`~/.line-client/android_configurations.json` (merged key by key; in memory the last answer
replaces it), the revision is not read back after a restart (the app's
`containsValue(REVISION_KEY)`), and nothing re-fetches it later: the app does so in the
CONFIGURATION globalEvent job, which this client stores but does not run.

### Mac full sync

🔺 Not live. `src/native/fullsync.py` + `sync_cache.py`; evidence AUDIT_MAC_FULLSYNC / AUDIT_MAC_UNKNOWNS2
and the binary checks listed in the code comments.

- **Trigger**: only a `sync` answer with `fullSyncResponse` (initialising `/S4` sync or `/SYNC4`):
  revision = nextRevision, then the full sync (reason 4). Never started at login or on our own.
  An empty cache makes the session's initialising `/S4` sync once; nothing else is sent.
- **Order**, one SyncType after the other, `lastRequestedSyncType` stored before each:
  2 `getLastOpRevision` → 5 `getProfiles` → 0 `getSettings` → 6 `getSetting` × 6 → 7
  `getConfigurations` → 1 contacts / groups → 4 chat list. 9, 10, 8 are not sent (unconfirmed).
- **Parallel** as the app sends them: the 5 id lists + `getAllChatMids`; all `getContactsV3`
  batches; all `getChats` batches; all `getBuddyDetail`; the 6 `getSetting`. Page tokens and
  `getMessageBoxes` pages are sequential.
- **Contacts**: V3 unless `function.client_internal.use_getcontacts_v3` is `"N"` (then the step
  fails without a request: the legacy arguments are not confirmed). `deleteFilter` = 2 (thrift
  constructor default, 0x1029e0224 / 0x1029e05c0), recommendation `blockStatus` = 0.
  `getBuddyDetail` for contacts with a profile snapshot and userType 2 (0x1000e61e4).
- **getConfigurations**: regionOfUsim / carrier `""`; regionOfTelephone = own profile regionCode
  (⚠️ the app takes it from its login data); regionOfLocale = the default country of the system
  language, `QLocale(QLocale::system().language()).name().right(2)` (zh → `"CN"`, from
  `LINE_LOCALE`; `LINE_MAC_REGION_OF_LOCALE` overrides); revision = stored, else 0. These strings
  are set only by onLogin, which runs on every session start (stored token and QR alike); they are
  `""` only if the start sequence stopped before it (AUDIT_MAC_E2EE §14, §16).
- **Failures**: no retry (the app's back-off is unknown); the SyncType is marked failed, the next
  one runs, the full sync is not restarted. A group failure does not fail SyncType 1.
- **Cache**: profiles, settings, configurations, id lists, contacts, buddy details, groups, chat
  list, per-step status, `lastLineContactsSyncDateV2` (local time). Removed on logout. Not updated
  by operations (how the app merges them was not traced).

## Switched off features

| Feature | Mac | Android | Needed to switch it on |
|---|---|---|---|
| `list_unread` | on: local counters kept from operations (no request), recounted by the full sync's SyncType 8 (AUDIT_MAC_UNREAD_SWITCH §A, §E) | on, local only: counters of the `chat` table in `android_local.db` (`am3.s1` / `am3.l0`); empty until the push stream fills it | Mac: —. Android: the push stream (below) |
| `list_recent_chats` | on (full-sync cache) | on, local only (`chat` table); `getMessageBoxes` stays FULL_SYNC only (`am3.b.e()`, `th2.l`) | Android: the push stream + the app's full sync to fill it |
| `search_contacts` | on (full-sync calls outside a full sync, syncReason 4) | 🔺 local only: the contact table (status FRIEND), filled by the full sync's contact category and contact operations (4, 6, 7, 8, 49, 2, 33); refused until that category has completed in `listen()` | Android: run `listen()` once |
| `search_groups` | on (as above) | 🔺 local only: the group table, filled by the full sync's group category and group operations (120–133, 138); refused until that category has completed | Android: run `listen()` once |
| Read receipt in `get_messages` | on (`sendChatChecked`, seq 538) | on: one `sendChatChecked` when a locally stored chat has unread messages, then the local count is cleared (`am3.l0`) | Android: — |
| `send_media` (flow-2 audio without transcoding, Square threads, "standard" photos) | images, files, video, audio and image groups are sent (AUDIT_MAC_MEDIA §5, §7, §9–§12, §15), flow-2 video included (ffmpeg thumbnail: nearest key frame to 1.0 s / 0 s, ≤ 500×500, ImageIO JPEG layout; uploads main → `__ud-preview` → `__ud-hash` on `emv`); containers outside MP4 / MOV / M4A via ffprobe (AVFoundation-opened ones = video / audio, AVI / FLV / MKV / WebM / WMV / WMA = FILE); video with `function.video.transcoding` Y now sent (§18: kept or ffmpeg-transcoded); still refused: a needed transcode whose policy profile maps to @"" (default "baseline"; AVAssetWriterInput throws), a failed flow-2 thumbnail (the app falls back to FILE, 0x100d02eac), flow-2 audio while `function.video.transcoding` is not Y (no encryptContent → no OID, 0x100c9ae1c; with Y it is sent, §17.1), Square threads (Square m… chats now sent as flow 1 on `/r/g2/m/reqseq`, AUDIT_MAC_SQUARE §11); flow-2 groups now sent (GID from the sendMessage response, §17.2), `chat_image_quality` ≠ 0 (0x10028913c flags 0x1a0), non-MP4 containers and flow-2 video when ffmpeg / ffprobe are missing |
| `get_media` previews of video / files | Mac: the app requests none (0x100271dc4 content type 1 only, AUDIT_MAC_MEDIA §14) | images and videos (+ preview), audio, files on; audio / file previews refused (the app requests none) | — |
| Events (`listen`) | client level only; operations update the cached contacts / groups / members as ContactMergeTask / GroupMergeTask do (getContactsV3 syncReason 3 / 7, getChats; `src/native/ops_cache.py`, AUDIT_MAC_OPS_CACHE); the full sync on a `fullSyncResponse` runs SyncTypes 2, 5, 0, 6, 7, 1, 4, 9, 10, 8 (10 sends nothing for a single-profile account; 8 = every chat's history for the unread counters; PremiumStatus: the premium calls forced, `getDataRetention` always, status / product tiers with the premium switch; ); operation 47 `line-premium` is ignored (the app's premium refresh is not kept); operations 36 / 42 refresh the settings / configuration (E2EE switch); operations update the unread counters, not the friend / group / chat-list tables; a `partialFullSyncResponse` stops listening | on (`push.ENABLED = True`, client level: `listen()` / `iter_messages()`): push stream on the shared HTTP/2 connection, sync loop, the operations that keep the MCP data current as the app's `jk8.s` handlers (unsend 64/65, chat removed 41, remove all 46, read counts 55/60 with the first `getMessageReadRange(3)`, hide 137, edit 158/159, groups 120–133 + 138 via `getChats(3)`, rooms 20–24/80/100/101 via `getRoomsV2`, contacts 4/6/7/49/2/33/59 via `getContactsV3(3)` / `getFriendDetails` / `getTargetProfiles` + ContactSyncRetryWorker, profile 1/3, 36 `getSettingsAttributes2` only for E2EE_ENABLE, 142, 54, 153, 72, 45); reactions 139/140 and the message's field 27 into the `reactions` table; removed (no MCP tool reads them, no request): 30, 8, 82, 118, 134, 135, 53, 94–98, 163–168, 49's getNotificationSettings branch; globalEvents / individualEvents stored with their revisions, no job runs; not done: 42; full sync: profile, settings, contact (without the birthday calendar), group, message, read_count as the app, the other categories send nothing (`src/android/push.py`, `fullsync.py`, `h2pool.py`; AUDIT_FULLSYNC_PUSH §14–18, §23–27); not live-tested | Mac: partial full sync, SyncType 10 with several profiles, the legacy contact sync, the app's retry back-off, how operations update the local tables. Android: open the push stream + the full sync |
| Automatic resume after `retry-after` / session recovery | none: the app resends right after a connection check and never reads the wait value (AUDIT_MAC_E2EE §24) | per path, as the app | — (kept off on purpose to avoid lockout) |
| Login certificate (skip the PIN) | on | off: the app always sends `""` | — |
| Local database key | on (`get_db_key`) | none in the app | — |
| E2EE codes 83 / 122 | fail | fail (83: re-register own key not implemented) | implement the app's handlers |
| Post-login start-up calls | only `getEncryptedIdentity`, `getServerTime` | 🔺 getProfile(2) → bulkGetSetting → getConfigurations (fresh state) → getSettings(2) → notifyRegistrationComplete (retried at the next start); the app's later tasks, y95.q steps and WorkManager jobs are removed ([Android after login](#android-after-login)) | — |
| TalkException 1 / 7 / 8 | — | 🔺 on `/S4`, `/CA5`, `/ECA5` the account's local state is deleted (`cg5.e.b` → `clearApplicationUserData()` on a secondary device); the app's racing auth re-check `getProfile(1)` is not sent | — |
| Square chats, LINE for Mac HTTP/2 push (`LegyH2PushService`) | Square: 🔺 m… chats on `/SQ1`: getJoinedSquareChats (once per session on first need, else refresh; app trigger not found, 0x10240aff4), fetchSquareChatEvents (paging from fetched syncTokens only), sendMessage (from = my squareMemberMid, fromType 4), unsendMessage, markAsRead (only for a newer message than markedAsReadMessageId), getSquareChatMembers, media download `/r/g2/m/{id}` (svc 0x10033b694), replies (relatedMessageServiceCode 2, messageRelationType 3; 0x101d2a84c), mentions `{@p…}` by squareMemberMid with the Square displayName (`{@all}` refused: needs the Square's authority.sendAllMention vs my role, AUDIT_MAC_SQUARE §14; LINE mids refused) (`src/native/square.py`, AUDIT_MAC_SQUARE §9–§10); media send (flow 1 on `/r/g2/m/reqseq`, `X-Square-Meta` for groups, no sendMessage; AUDIT_MAC_SQUARE §11); read counts from fetched `notifiedMarkAsRead` events (AUDIT_MAC_SQUARE §12); threads, E2EE off. Push: not implemented | 🔺 Square text in m… chats: `sendMessage` on `/SQ1` (reqSeq = local id, SquareMessage fromType 3, revision 0, state SENT 1; `from` = my member mid, from the local row or `getSquareChat` as `t76.m.h`), no E2EE; threads (t…): local thread row or `getSquareThread`, then `sendSquareThreadMessage` (no row → refused like the app, code 14); replies with relatedMessageServiceCode SQUARE 2 | — |

## Still unconfirmed

What the reports could not settle, and what the code does meanwhile.

| Item | Platform | Current behaviour |
|---|---|---|
| Session recovery after a failure (settled, left off): RecoveryManager+0x54 (retryAfter) is only compared; LegyFailoverTask (0x10152e354) only checks the connection, 10 ms after the failure, then commands and polling resume (AUDIT_MAC_E2EE §24) | Mac | `retry-after` refuses every later request of the client locally; a polling failure the app would recover from stops `listen` and raises |
| PollingSession `+0xd0` condition for `getLastOpRevision` | Mac | lastGlobalRevision / lastIndividualRevision follow the events (§P); `getLastOpRevision` never called; no revision after the initialising sync → stop |
| `requestLegacySync` (only caller: the Settings → Advanced "request repair" UI button); the auto-repair `getRepairElements` on polling activation (`function.repair.auto` ≠ N); the global events | Mac | legacy sync not sent (UI only); repair not sent (count definitions, response rules, re-fetches, timer not traced); global events handled (type 11 → `getConfigurations(…, 0)` after the event's delay; revisions sent back in sync) |
| The full sync (requestSync order 2,5,0,6,7,1,4,9,10,8) | Mac | not run; full-sync calls are made on demand with syncReason 4 |
| Source of the app language behind `x-lal` (system locale or in-app choice) | Mac | `LINE_LOCALE` |
| OBS `Accept-Encoding` on downloads (depends on the HttpClient file path's MIME type); wire header order | Mac | not sent / dict order |
| Flow-2 audio without transcoding (app bug: no OID), Square thread media, `chat_image_quality` ≠ 0 re-encode; ICC profile choice (SD / HD) of the flow-2 video thumbnail taken from local AVFoundation samples; durations of FLAC / Ogg / MPEG-PS / TS via ffprobe differ from AVFoundation by tens of ms | Mac | those parts of `send_media` / `send_images` off; thumbnail / duration as described |
| Persisted key of a refreshed token / `X-Line-Next-Access` token | Mac | saved to `native_tokens.json` |
| E2EE: meaning of the two per-reqSeq counters (5 and 1 at 0x101d640f8 / 0x101d641cc) | Mac | up to 5 sends per message |
| `X-Talk-Meta` field 27 / outer encoding details | Mac | id only, as `Message::write` writes set fields |
| Server clock vs local clock (refresh due time, OBS token expiry) | Mac | local clock |
| `Connection: Keep-Alive` on HTTP/2 | Mac | not sent |
| Meaning of the discarded i32 in the `/CA5` / `/ECA5` reply | Android | read and ignored |
| Whether `chat_history` ids are AUTOINCREMENT; the app's id also advances for received messages | Android | only sends advance the counter |
| Operation 54 after the send's answer was handled (the app's in-flight entry is a WeakReference, gone at GC) | Android | ignored once the attempt ended |
| What the app does with a post-login Failure (eg5.b.a) | Android | Failure is reported, the login is kept |
| Push stream: server hold time, Square / LiveTalk / OA services, HTTP/2 SETTINGS vs OkHttp | Android | stream off |
| OBS download HTTP version, image download User-Agent (Glide may send `Dalvik/…`), file size limit | Android | HTTP/1.1, `Line/26.19.0`, no limit |
| Content-type of OBS uploads: Android `MimeTypeMap` (r44.g.a()) is platform data; the device's Android version / vendor table may differ | Android | AOSP android14-release table (`src/android/mimemap.py`) |
| `x-lal` for Chinese outside TW / CN (resource fallback) | Android | `zh_<COUNTRY>` |
| `sa0.c.d()` wait condition before refresh retries | Android | none |

## Appendix A: Chrome 3.7.1 → 3.7.2 request shapes

What changed in each gateway call when the extension went from 3.7.1 to 3.7.2, whether the new
shape was checked against the 3.7.2 bundle (`compiled/main.js`), and whether it was tested live.
**Before** = the client at commit `1fd8758` (`git show 1fd8758:README.md`); **After** = current
code. **JS** ✅ = request body compared with the extension's own call site (`SD("talk/thrift/…")`
wrapper + `kF(...).mutate([...])` / direct call), done twice (by hand and by an independent
review); ➖ = the 3.7.2 bundle never calls it. Live tests were read-only except the sends listed.

### Global changes (affect every call)

| | Before | After | JS | Live |
|---|---|---|---|---|
| Extension version | `3.7.1` | `3.7.2` (`X-Line-Chrome-Version`, HMAC key = `deriveKey(sha256("3.7.2"), sha256(token))`) | ✅ | ✅ |
| `lstmSandbox.js` | 3.7.1 build | 3.7.2 build (`lstm.wasm` byte-identical) | ✅ | ✅ |
| Error handling | `raise_for_status()` before parsing → TalkExceptions surfaced as `HTTPError` | JSON parsed first (errors come as HTTP 400 + `{"code":10051,"data":{"code":…}}`) → `APIError` | ✅ | ✅ |
| Retries | none | network / 5xx / `UNKNOWN_ERROR` 99999 / `SHOULD_RETRY` 115: 3×, 1 s → 2 s → 4 s | ✅ | 🔺 (no transient error happened) |
| Trailing `syncReason` on reads | not sent | sent (1, or 2 at start-up) | ✅ | ✅ |
| Start-up | `getProfile` | `getProfile(2)` + `getConfigurations(…, 2)` | ✅ | ✅ |
| Token refresh | none | `/api/auth/tokenRefresh`, on expiry or `MUST_REFRESH_V3_TOKEN` 119 | ✅ | ⚠️ failure path only (10201 with a dead token); success path not yet |
| Browser headers | `user-agent` Chrome 145, `x-lal` en_US, no cookie / `sec-*` / `accept-language` | identical to a Chrome 157 capture incl. `lct` cookie (= access token), `accept-encoding: gzip, deflate, br, zstd` | — | ✅ compared with real Chrome requests and sent live (getProfile, getConfigurations, getServerTime, SSE) |
| `sendMessage` message object | `createdTime` int, no `sessionId` | `createdTime` string, `sessionId: 0` | ✅ | ✅ |

### TalkService

| API | Before (body) | After (body) | JS | Live |
|---|---|---|---|---|
| `getProfile` | `[]` | `[syncReason]` | ✅ | ✅ |
| `getConfigurations` | `[]` | `["","","",region,"",syncReason]` → `{configMap}` | ✅ | ✅ |
| `getSettings` | `[]` | `[syncReason]` | ✅ | 🔺 |
| `getSettingsAttributes2` | `[bitset]` | `[[attrs…]]` | ✅ | 🔺 |
| `updateSettingsAttributes2` | `[seq, bitset, settings]` | `[seq, [attrs…], settings]` | ✅ | 🔺 |
| `updateProfileAttributes` | `[seq, {profileAttributes}]` | unchanged | ✅ | 🔺 |
| `getRSAKeyInfo` | `[0]` | `[1]` (IdentityProvider.LINE) | ✅ | 🔺 |
| `getServerTime` | `[]` | unchanged | ✅ | 🔺 |
| **Contacts** |  |  |  |  |
| `getContact` | `[mid]` | **removed** → `getContactsV2` | ➖ | — |
| `getContacts` | `[[mids]]` | **removed** → `getContactsV2` | ➖ | — |
| `getContactsV2` | — | `[{targetUserMids, neededContactCalendarEvents:[]}, syncReason]` → `{contacts:{mid:{contact}}}`; batched by `limit.sync.contacts`, 3 concurrent | ✅ | ✅ |
| `getAllContactIds` | `[]` | `[syncReason]` | ✅ | ✅ |
| `getBlockedContactIds` / `getRecommendationIds` / `getBlockedRecommendationIds` | `[]` | `[syncReason]` | ✅ | 🔺 |
| `getFavoriteMids` | `[]` | unchanged | ✅ | 🔺 |
| `findContactByUserid` | `[userid]` | unchanged | ✅ | 🔺 |
| `findContactsByPhone` | `[[phones]]` | unchanged | ✅ | 🔺 |
| `findAndAddContactsByMid` | `[seq, mid, 0, ""]` | **not used by 3.7.2** → `addFriendByMid` | ➖ | — |
| `blockContact` / `blockRecommendation` | `[seq, mid]` | unchanged | ✅ | 🔺 |
| `unblockContact` | `[seq, mid]` | `[seq, mid, ""]` | ✅ | 🔺 |
| `updateContactSetting` | `[seq, mid, flag, value]` | unchanged | ✅ | 🔺 |
| **Messages** |  |  |  |  |
| `sendMessage` (text) | `[seq, message]` | unchanged shape; E2EE V1/V2 `chunks`, mentions (`MENTION` metadata), reply (`relatedMessageId`, `messageRelationType:3`, `relatedMessageServiceCode:1`) | ✅ | ✅ 1:1 (V2) · ✅ group (V2) · ✅ group reply · 🔺 @mentions not yet |
| `sendMessage` (image / file) | — | V1: plain then OBS upload; V2: OBS upload then encrypted (`SID`, `OID`, `FILE_SIZE`, `MEDIA_THUMB_INFO`; key + name inside the E2EE body) | ✅ | ✅ image (V2) · 🔺 file not yet · 🔺 V1 (plain) not yet |
| `unsendMessage` | `[seq, id]` | unchanged (+ own-message / 24 h checks like the extension) | ✅ | ✅ |
| `getRecentMessagesV2` | `[chatId, count]` | `[chatId, min(50, limit.sync.messages, count)]` | ✅ | ✅ 1:1 + group, decrypted |
| `getPreviousMessagesV2WithRequest` | `[{chatId, endSeq, limit, withReadCount}]` | `[{messageBoxId, endMessageId:{deliveredTime, messageId}, messagesCount}, syncReason]` | ✅ | 🔺 |
| `getMessagesByIds` | `[[ids]]` | unchanged; **not used by 3.7.2** | ➖ | ❌ |
| `getMessageBoxes` | `["", count, 0]` | `[{minChatId?, activeOnly, unreadOnly:false, messageBoxCountLimit, withUnreadCount, lastMessagesPerMessageBoxCount:5}, syncReason]` → `{messageBoxes, hasNext}` | ✅ | ✅ |
| `getMessageBoxesByIds` | `[[ids]]` | `[{messageBoxIds, withUnreadCount, lastMessagesCount:1}, syncReason]` → `{messageBoxesByIds}` | ✅ | ✅ |
| `getMessageReadRange` | `[[ids]]` | `[[ids], syncReason]` → `[{chatId, ranges:{mid:[{startMessageId,endMessageId,…}]}}]` | ✅ | ✅ |
| `sendChatChecked` | `[seq, chat, msgId]` | `[seq, chat, msgId, 0]` (sent only for new incoming messages) | ✅ | ✅ |
| `sendChatRemoved` | `[seq, chat, msgId]` | `[seq, chat, msgId, 0]` | ✅ | 🔺 |
| `sendPostback` | `[seq, to, data]` | `[{messageId, url, chatMID, originMID}]` | ✅ | 🔺 |
| `react` | `[seq, {messageId:int, reactionType:{type}}]` | `[{reqSeq, messageId:str, reactionType:{predefinedReactionType}}]` | ✅ | 🔺 |
| `cancelReaction` | `[seq, {messageId, reactionType:{type:0}}]` | `[{reqSeq, messageId}]` | ✅ | 🔺 |
| `reportAbuseEx` | `[seq, {reportee, category, reason}]` | `[{abuseReportEntry:{message}}]` | ✅ | 🔺 |
| SSE `/api/operation/receive` | — | `GET ?version&localRev&lastPartialFullSyncs&language`, auth = `lct` cookie only (EventSource); ping / connInfoRevision / reconnect / talkException / fullSync / partialFullSync | ✅ | ✅ cookie-only 200, pings every ~15–20 s; 🔺 operations (no message arrived during the test) |
| `fetchOps` | `[rev, count, 0, 0]`, op types 26/27 | unchanged; op types fixed to 25 SEND / 26 RECEIVE; **not used by 3.7.2** (SSE `/api/operation/receive`) | ➖ | ❌ |
| `getLastOpRevision` | `[]` | unchanged | ✅ | 🔺 |
| **Chats & groups** |  |  |  |  |
| `getChats` | `[{chatMids, withMembers, withInvitees}]` | `[…, syncReason]` → `{chats}`; batched by `limit.sync.groups`, 3 concurrent | ✅ | ✅ |
| `getAllChatMids` | `[{withMemberChats, withInvitedChats}, 0]` | `[…, syncReason]` → `{memberChatMids, invitedChatMids}` | ✅ | 🔺 |
| `createChat` | `[seq, {type, name, targetUserMids}]` | `[{reqSeq, type, name, targetUserMids}]` | ✅ | 🔺 |
| `updateChat` | `[seq, {chatMid, …updates}, 0]` | `[{reqSeq, chat:<full chat>, updatedAttribute}]` | ✅ | 🔺 |
| `inviteIntoChat` / `cancelChatInvitation` / `deleteOtherFromChat` | `[seq, chatId, {targetUserMids}]` | `[{reqSeq, chatMid, targetUserMids}]` | ✅ | 🔺 |
| `acceptChatInvitation` / `rejectChatInvitation` / `deleteSelfFromChat` | `[seq, chatId]` | `[{reqSeq, chatMid}]` | ✅ | 🔺 |
| `setChatHiddenStatus` | `[seq, chatId, hidden]` | `[{reqSeq, chatMid, lastMessageId, hidden}]` | ✅ | 🔺 |
| `getRoomsV2` / `inviteIntoRoom` / `leaveRoom` | `[[ids]]` / `[seq, id, mids]` / `[seq, id]` | unchanged | ✅ | 🔺 |
| **E2EE** (new) |  |  |  |  |
| `getE2EEPublicKeysEx` | — | `[false, syncReason]` (own keys up to date?) | ✅ | ✅ |
| `negotiateE2EEPublicKey` | — | `[mid]` | ✅ | ✅ |
| `getE2EEPublicKey` | — | `[mid, 1, keyId]` | ✅ | ✅ |
| `getLastE2EEPublicKeys` | — | `[chatMid]` | ✅ | 🔺 only when (re)creating a group key (recreateGroupKey / `h0.b()`), no longer after unwrapping one |
| `getE2EEPublicKeys` | — | `[]` (own keys; Mac: once per start when E2EE is available) | — | 🔺 |
| `getLastE2EEGroupSharedKey` | — | `[1, chatMid]` | ✅ | ✅ |
| `getE2EEGroupSharedKey` | — | `[1, chatMid, groupKeyId]` | ✅ | ✅ |
| `registerE2EEGroupKey` | — | `[1, chatMid, mids, keyIds, wrappedKeys]` | ✅ | 🔺 (groups already had keys) |
| `determineMediaMessageFlow` | — | `[{chatMid}]` → `{flowMap, cacheTtlMillis}` | ✅ | ✅ (returned V2 for images) |
| `acquireEncryptedAccessToken` | — | `[2]` → `"…\x1eTOKEN\x1f…"` (OBS token) | ✅ | ✅ |

### Other services

| API | Before | After | JS | Live |
|---|---|---|---|---|
| `RelationService/addFriendByMid` | `/Talk/RelationService/…`, `[seq, mid]` | `/Relation/RelationService/…`, `[{reqSeq, userMid, tracking:{reference:"", trackingMetaV2}}]` | ✅ | 🔺 |
| `ChannelService/issueChannelToken` | `[channelId]` | unchanged | ✅ | 🔺 |
| `BuddyService/getBuddyDetail` | `[mid]` | unchanged | ✅ | 🔺 |
| `AuthService/logoutV2` | `[]` | unchanged (+ local token / E2EE key cleanup) | ✅ | ✅ |
| `/api/auth/tokenRefresh` | — | `{refreshToken}` | ✅ | ⚠️ (see above) |

### QR login (`SecondaryQrCodeLoginService`)

| Step | Before | After | JS | Live |
|---|---|---|---|---|
| `createSession` / `createQrCode` | `[{}]` / `[{authSessionId}]` | unchanged; long-poll interval/count from the response | ✅ | ✅ |
| QR URL | `secret=<nacl pubkey>` (key discarded) | `secret=<Curve25519 pubkey from the WASM>&e2eeVersion=1`, set like `URL.searchParams` | ✅ | ✅ |
| `checkQrCodeVerified` / `verifyCertificate` / `createPinCode` / `checkPinCodeVerified` | cert `"dummy"` when missing | cert `""` when missing | ✅ | ✅ (PIN path) |
| `qrCodeLoginV2` | token saved, `metaData` ignored, cookies dropped | full `tokenV3IssueResult` saved; `metaData.encryptedKeyChain` unwrapped → E2EE keys; `errorCode` `"SUCCESS"` | ✅ | ✅ (25 keys) |
| Login page (`line_login` web) | — | local page | — | ✅ |
| Terminal QR (`line_login` terminal / CLI) | — | QR as text | — | ⚠️ QR matrix verified offline; not scanned live |

### Media (OBS, `obs.line-apps.com`)

| Operation | After | JS | Live |
|---|---|---|---|
| Download V2 (`/r/talk/{SID}/{OID}`, `X-Talk-Meta`, AES-CTR + HMAC) | image received from a friend; image we sent, re-downloaded byte-identical | ✅ | ✅ |
| Download preview (`…__ud-preview`, `/r/talk/m/{id}/preview`) |  | ✅ | 🔺 |
| Download V1 / plain (`/r/talk/m/{id}`) |  | ✅ | 🔺 |
| `object_info.obs` before saving a file |  | ✅ | 🔺 |
| Upload V2 (`POST /r/talk/emi/reqid-…` → `x-obs-oid`, `__ud-preview`) |  | ✅ | ✅ (image) |
| Upload V1 (`POST /r/talk/m/{messageId}`) |  | ✅ | 🔺 |
| Files / video / audio send |  | ✅ | 🔺 |

### MCP tools

| Tool | Live |
|---|---|
| `line_login` (web), `line_login_status`, `line_logout`, `line_whoami` | ✅ |
| `line_search_contacts`, `line_list_unread`, `line_get_messages`, `line_get_media` (image) | ✅ |
| `line_send_message` (1:1, group reply), `line_send_media` (image), `line_unsend_message` | ✅ |
| `line_get_read_status` | ⚠️ logic run live via script; tool itself only offline |
| `line_search_groups`, `line_get_group_members`, `line_list_recent_chats`, `line_search_messages` | 🔺 (offline tests only) |
| `line_login` terminal mode, mentions, file send / receive | 🔺 |

Offline coverage: `tests/test_e2ee_offline.py`, `tests/test_media_offline.py`,
`tests/test_token_refresh_offline.py`, plus ad-hoc fake-server runs for every tool.

## Appendix B: Mac, per call

Read from LINE.app 26.5.0 build 3975 (arm64 slice). Request field ids come from each call's Thrift
`write()`; response field ids / types were checked against the `*_presult::read()` → struct
`read()` chain and match `src/native/structs.py` (`set` fields are decoded like lists). No row
has run live with the current code, except the ✅ rows (2026-11-27).

| Area | Calls / values sent | App binary | Live |
|---|---|---|---|
| Identity | `X-Line-Application`, `User-Agent: DESKTOP:MAC:<os>(26.5.0.3975)`, `x-lal`, `accept-encoding: gzip, deflate`, `content-type`; no Accept / Accept-Language | 0x1004df4fc, 0x1004d85e4 / 0x1004df7ac, 0x1004d8604 / 0x1000e384c, 0x10120ecd0; "Accept-Language" only in a JSON command base (0x1013d4068) | ✅ accepted by the server on every call of the 2026-11-27 run |
| HTTP method / framing | `POST`, TCompact, TMessage seqid 0 | ✅ method 1 = POST; seqid 0x102ac7ccc | ❌ |
| TalkService path | `/S4` only | ✅ default path table 0x10146b014; no reference to `/S5`, `/S3` | ❌ |
| QR login: session + QR | `createSession`, `createQrCodeForSecure` | ✅ ids from `write()`; QR poll values `max(…, 120)` / `max(…, 1)` (0x1014fd508–0x1014fd580) | ✅ 2026-11-27 with the current headers (HTTP/2 200, callback URL + nonce, poll values 2 × 150 s) |
| QR login: scan / certificate / PIN | `checkQrCodeVerified` (408 → same session), `verifyCertificate(saved or "")`, code 2 → `createPinCode`, `checkPinCodeVerified` (120 s, once) | ✅ 0x1014f8af0 (408 = code 40, 0x101506084); 0x1014f43f8 → 0x1014f5534 (certificate, key `qacf`); 0x1014ff2e4 (`_exCode == 2`); 0x1014f5cc8 (120 s); X-LST only removed (0x1014a0930 …) | ✅ 2026-11-27: scan → `checkQrCodeVerified` returned; `verifyCertificate("")` → code 2 → `createPinCode` → PIN entered → `checkPinCodeVerified` returned. A first attempt where the QR was not scanned ended after the 150 s (+10 s local) poll without a resend, as designed |
| QR login: token | `qrCodeLoginV2ForSecure` 1 / 2 systemName / 3 modelName / 5 nonce | ✅ setters 0x102dc4dec–e88 (no field 4); modelName 0x10122043c → `hw.model`; systemName 0x1005ef4c4 | ✅ 2026-11-27: token, mid and certificate returned; `native_sqr_cert` written |
| Key chain → E2EE keys | metaData `encryptedKeyChain`, `hashKeyChain` | ✅ derivation and hash (0x101d54770, 0x101d546d0); decryption checked against the extension's WASM | ✅ 2026-11-27: key chain decrypted, 2 E2EE keys saved |
| After login | `getEncryptedIdentity`, then `getServerTime` | ✅ 0x10150d76c, 0x10150e0b4 (GetServerTimeCommand service 0 / cmdId 10108) | ✅ 2026-11-27: both answered (DB key saved); `getServerTime` answered again 1073 s after login (token still valid, no sign-out) |
| Profile | ProfileService `getProfile({})` on `/PFS4` → `{1: Profile}` | ✅ GetProfileCommand service 140000 | ✅ 2026-11-27, 29 s after login: profile returned (fields 31, 32, 36, 38, 40–42 present but not yet mapped in `structs.py`) |
| Full sync | only on `fullSyncResponse`: `getLastOpRevision`; `getProfiles({1: 4})` `/PFS4`; `getSettings(4)`; 6 × `getSetting({1 keyName})` `/US4`; `getConfigurations(revision, <region strings: all "" after a QR login in the same process, else "", regionCode, locale country, "">, 3)`; V3 contacts on `/RE4` (5 id lists, blockStatus 0 / deleteFilter 2, page tokens) ∥ `getAllChatMids({true, true}, 4)` → `getContactsV3` batches of `limit.sync.contacts` (100) ∥ `getChats` batches of `limit.sync.groups` (10) → `getBuddyDetail({4: mid})` `/BUDDY4`; `getMessageBoxes` paged. Details: [Mac full sync](#mac-full-sync) | ✅ args from `write()`, responses from `read()`, order 0x10585365c, triggers 0x10239c088 / 0x1014bf330; regionOfTelephone ⚠️, regionOfLocale ✅ QLocale(language).name().right(2) (AUDIT_MAC_E2EE §12); retry back-off ❌ (not retried) | ❌ |
| Chat list | `getMessageBoxes` only in the full sync (3 / 5 false, 6 = 1, 8 lastOpRevision, syncReason 4, minChatId when paging) | ✅ ChatListSyncRequest 0x1023a4114, +0x24 false (0x1023a7304), paging 0x1023a5e80–0x1023a5f30 | ❌ |
| History | `getRecentMessagesV2(chat, ≤ 101)`; `getPreviousMessagesV2WithRequest` (id − 1, ≤ 100, lastOpRevision, syncReason 7) | ✅ 0x101d18c08; 0x101d31b80, 0x101d31bd4, 0x101d31c6c, 0x101d31c8c | ❌ |
| Send / reply / mention / unsend | `sendMessage` (id `"l"`+UUID, toType, no hasContent / sessionId; text removed when encrypted; no relatedMessageId without a reply), `unsendMessage` | ✅ 0x101d2bc20, 0x102e3fe08 / 0x102e3ff48 callers, erase("text") 0x101fbf56c, seq 0x101d75118 / 0x101d801d4; mention JSON `{"MENTIONEES":[{"M"/"A","S","E"}]}` in insertion order (Variant::toString 0x10121e22c → 0x1012a3634, AUDIT_MAC_E2EE §25) | ❌ |
| E2EE keys | `negotiateE2EEPublicKey`, `getE2EEPublicKey`, `getLastE2EEPublicKeys`, `getLastE2EEGroupSharedKey`, `getE2EEGroupSharedKey`, `registerE2EEGroupKey`, `getE2EEPublicKeys` (start) | ✅ args + responses; error switch 0x101d644e4–0x101d64598; metadata 0x101d579a8 / 0x101d58dc8; nonce counter 0x101d58fe8 | ❌ |
| E2EE state | stored ChatE2EEKey per chat (negotiate only when never negotiated); dummy record on failed 1:1 negotiation; 88/90/100 disable in memory; decrypt-fetched keys used for sending; recreateGroupKey ≤ 4; `isE2EEAvailable` = e2eeEnable && function.e2ee ≠ N | ✅ ChatSecurityServiceImpl 0x101d50000–0x101d6e000 (AUDIT_MAC_E2EE §1–§6, §11) | ❌ |
| Read receipts / read status | `sendChatChecked(538, chat, id, 0)`, `getMessageReadRange(…, 8)` | ✅ 0x101d14e7c, 0x102cbab60; 0x101d794dc | ❌ |
| Events | `sync` on `/S4` (40 s, count 200), then on `/SYNC4` (count 200) | ✅ PollingSession 0x1014b9b30 / 0x1014b9b08, 0x1014b995c, count 0x1014b7948; `/SYNC4` timeout 36000 s (0x1014b9740 → 0x10120c808); overlap delay min(10, 2n) s (0x1014be688), cap 35 s (0x1014b8e2c); performFailureAction 0x1014bc950: 5 s retry ×2, fatal codes 1/7/8/14/17/22/23/50, 420, 403 > 3 (AUDIT_MAC_E2EE §24) | ❌ |
| Token refresh | `refresh` on `/EXT/auth/tokenrefresh/v1`, old token, 35 s; `X-Line-Next-Access` | ✅ 0x101450be0 / 0x101450db4 / 0x101450dfc; check 0x10150af60; backoff 0x10145daf0; 0x10146d6dc | ❌ |
| `retry-after` | stop every request of the client | ✅ closeType 31 (0x10147946c) → startRecovering (0x10150f168); wait time ❌ | ❌ |
| Logout | `logoutV2` on `/api/v4p/rs`, no args | ✅ menu path: QAction `triggered()` → `TrayManager::onLogout` (connect 0x1004d0384, metacall index 40 → 0x1004d650c) → `AuthenticationManager::logout(1)` (0x10041d09c → 0x10041b0b0) → 0x101c008f0 → `SessionManager::logout(1)` (vtable +0x30, 0x101508768) → `AuthManager::logout(1)` (0x101453118): only type 1 sends LogoutV2Command (0x1014535c8, path 0x1014531e0, timeout 5 s at 0x101453214; we wait 30 s locally); type 34 (PIN window timeout) does not; no `/RS4` in the binary | ✅ 2026-11-27 18:24:15: succeeded; the phone no longer lists the desktop login |
| OBS download | `acquireEncryptedAccessToken(2)`, `GET /r/talk/{sid}/{oid}[suffix]` (no query), X-Talk-Meta for E2EE | ✅ 0x102023704, 0x1020111bc, 0x10202fe8c (kind table), 0x101cf2f18, 0x100271dc4, 0x10200a214, 0x101d0065c (AUDIT_MAC_MEDIA §1) | ❌ |
| OBS upload | off | params / multipart / headers ✅ (0x10202970c, 0x10121c358, 0x102026d70); task dispatch ✅ (0x101fc0fa0, 0x10201f230, 0x100d01100); flow check / message fields / E2EE steps ❌ | — |
| HTTP/2 push (`/PUSH/1/subs`, LegyH2PushService) | not implemented (the app's PollingSession is used) | — | — |

## Appendix C: Android tablet, per call

Read from LINE for Android 26.19.0 (`jp.naver.line.android`, versionCode 261900178), decompiled
with jadx. Class names are the app's obfuscated ones, for finding the code again.

| Area | What the app does (and the client sends) | Where | Live |
|---|---|---|---|
| Identity | `X-Line-Application: ANDROIDSECONDARY\t26.19.0\tAndroid OS\t<release>`; `User-Agent: Line/26.19.0`; `x-lal` (`zh-Hant_TW` style); `x-lpv: 1`; `x-line-access`; `accept-encoding: gzip`; no Accept | `bb0.h$b` interceptor, `mj8.d.i` / `.l` / `.b`, `m63.a.j()` | ❌ |
| Transport | OkHttp, TCompact (`vs8.c`), seqid 1 (`org.apache.thrift.m.c`), `legy.line-apps.com` over HTTP/2; timeouts of the shared client: read 20 s, connect / write 10 s, no per-call timeout (`db0.d.F()` = -1; the long polls set none and use a coroutine timeout) | `db0.d`, `vk8.c`, `bb0.h.a()`, `fg5.o`, `assets/default-connection-info/default.json` | ❌ |
| Response headers | 503 + retry-after → path refused N s; `x-lc` on 200; `x-line-access-refresh-required` → refresh; `X-Line-Next-Access` not read | `bb0.h$b`, `bb0.d` | ❌ |
| Paths | TalkService `/S4`, AuthService `/RS4`, RelationService `/RE4`, compact `/CA5` / `/ECA5`, token `/EXT/auth/tokenrefresh/v1`, QR `/acct/lgn/sq/v1` + `/acct/lp/lgn/sq/v1` | `ua0.a`, `wk8.d0`, `pm3.q2`, `qa0.e`, `eg5.q0` | ❌ |
| QR login | `createSession`, `createQrCodeForSecure`, `checkQrCodeVerified` (≤ longPollingMaxCount), `verifyCertificate(sid, "")`, code 2 → `createPinCode` / `checkPinCodeVerified`, `qrCodeLoginV2ForSecure(1, 2 = 3 = Build.MODEL, 4 true, 5 nonce)` | `x85.*`, `fg5.c0`, `fg5.o`, `gg5.f`, `eg5.q0.w7` | ❌ |
| Key chain | X25519 → SHA256(…"Key") / folded SHA256(…"IV") → AES-CBC/PKCS7, only after `hashKeyChain` = AES-ECB(key, fold(SHA256(encryptedKeyChain))) | `eg5.z0`, `lh8.d` | ❌ (offline tests) |
| Profile | `getProfile(2)` once after login, then the stored profile (TalkService `getProfile(1)` only in background tasks: not sent) (failure ignored: `fw3.a.l` returns it, `hg5.g` drops it) | `impl.w2`, `ew3.l.d`, `ew3.i` (`r0.d()` = `/S4`) | ❌ |
| After login | `bulkGetSetting` (`/US4`, `z85.b {2: a95.a {1: set<a95.e {1 keyName}>}}`, 19 keys of `rh8.a` / `cl5.a` / premiumfont `c`, HashSet order, ≤ 32 per call; any error key → Failure) → `getConfigurations(revision 0, "", "", locale country, "", 2)` while nothing is stored (`nh5.o2.a`) → `getSettings(2)` (E2EE_ENABLE = field 61). Stored in `android_configurations.json`; revision 0 after a restart (`containsValue(REVISION_KEY)`); an empty configMap changes nothing | `gg5.m` / `gg5.n`, `hg5.a/b/e/g`, `xl2.i` / `xl2.d0` / `xl2.a0` / `ev2.f1`, `settings.d`, `rh5.n` / `rh5.q` | ❌ (offline tests) |
| Contacts | `getContactsV3({1 [{1 mid}], 2, 3 false})` on `/RE4`, ≤ 100, only for mids not stored locally: syncReason 8 from the chat screen (`re8.b`, not implemented: not sent), 1 from a stored group's member list (`xm3.d.m()`); `getUserFriendIds` only in the full contact sync (off). No `getAllContactIds` / `getContactsV2` in the app | `p97.t2` / `u2` / `r2`, `pm3.p0`, `re8.b`, `xm3.d.m()`, `mainchatdata.contact.c.k()` | ❌ |
| Groups | local table only (getGroupData `xm3.r`); `getChats(withMembers true, withInvitees true, 8)`, one chat per call, only from `syncGroup` after group actions (`xm3.g` / `h` / `k0` / `e1`): not sent; `getAllChatMids` only for FULL_SYNC / repair (off) | `zm3.d.i`, `zm3.n`, `yl3.f.M()`, `xm3.r` | ❌ |
| History | local `chat_history` only, no request: `getPreviousMessagesV2WithRequest` has one caller, `ke8.b1`, created only by full sync (4) / manual repair (6) / backup restore (9) / an upgrade task (1); opening or scrolling a chat reads `chat_history`. No `getRecentMessagesV2` in the app | `ke8.b1`, `ke8.d1`, `ke8.e1`, `am3.b.m()` (AUDIT_USER_ACTIONS §0.1, §2) | — |
| Chat list / unread | local `chat` table (`gm3.d`): unread = `message_count − read_message_count` (`dm3.y`, `am3.b1`), +1 per received message (`ke8.z0` → `am3.s1`), cleared by SEND_CHAT_CHECKED / reading (`am3.l0`); `getMessageBoxes({1 minChatId, 3 true, 4 100, 5 false, 6 0, 8 lastOpRevision}, 4)` only in the full sync's message category (not run) | `gm3.d`, `am3.b.e()` / `am3.i`, `am3.s1`, `am3.l0` | ❌ (offline tests) |
| Read status | `getMessageReadRange(≤ 10, 1)`, once per chat (local sync time lj8.a ≤ 0), then local | `ij8.e.a()` / `b()`, `z68.t` | ❌ |
| E2EE state | negotiation stored per chat, negotiated only while never checked (`h0.B()`) or forced by 82/84/86/88/90; group enabled but stored key missing → not encrypted, checked (`h0.z`); a TalkException while negotiating is not caught (`h0.s` / `h0.l`): nothing stored; NOT_FOUND → `h0.b()` once (98 / 100 → not encrypted, checked); negative caches lh8.t (85/5/9) and lh8.r (in memory); no `getLastE2EEPublicKeys` except when registering a group key (`h0.b()`) | `lh8.h0`, `mk8.b.a()`, `lh8.t`, `lh8.r` | ❌ |
| Send | `/CA5` (plain text), `/ECA5` (E2EE text / location), else `sendMessage` on `/S4`; Message as `kk8.e4.k()`; seq = local message id | `yk8.a.c()`, `LegacyTalkServiceClientImpl.S()/L2()/K2()`, `f3` case 8, `kk8.e4` | ❌ (offline byte tests) |
| Unsend / read receipt | `unsendMessage(n0 seq, id)`; `sendChatChecked(n0 seq, chat, id, 0)` from `get_messages` when a stored chat has unread messages | `kh1.i`, `tn3.e.d()`, `wk8.n0` | ❌ |
| E2EE | same key calls as Mac; encrypted only when `lh8.c.b()` (E2EE_ENABLE from getSettings and `function.e2ee == "Y"`); errors per `lh8.k.c()` for plain and encrypted sends (≤ 3 here, no limit in the app): 82/84/86/88/90 renegotiate (82 with E2EE off turns both switches on), 87 → E2EE_ENABLE false, 89 → `function.e2ee` "N", 98 / 100 → chat plain, 99 → `h0.b()` once; 83 fails | `jm8.*`, `lh8.c`, `lh8.k`, `mk8.b`, `rh5.n` | ❌ |
| Token refresh | report(current) → refresh(old token) → save → report(new) | `qa0.p.m()` / `b()` / `d()` / `f()`, `qa0.f0.i()` | ❌ |
| Logout | `logoutV2` on `/RS4` | `wk8.v`, `wk8.d0` | ❌ |
| OBS | download paths / headers above (thumbnail `xi8.g.b()`, files `jq5.e.d()`); image upload flow V1 / V2 (not reachable from `Account`): `x41.a.a()` flow choice, V2 `h51.m.b()/c()`, `n44.i.b()`, `w44.a.a()`, `s41.g.g()` thumbnail, `jk8.p1.m()` MEDIA_CONTENT_INFO, `kk8.e4.k()/l()`, `mk8.a` | `cj8.b.i()`, `xi8.g`, `p80.y`, `v44.r`, `t44.d`, `h51.u`, `h51.m` | ❌ |
| Events | `sync` inside the HTTP/2 push stream `/PUSH/1/subs?m=932`, replies in the 0x92 protocol; session, sync loop (revisions, fields 5 / 6), operations 26 / 25 / 40 into `android_local.db`; a (partial) fullSyncResponse is stored and stops it. Implemented, **off** (`push.ENABLED = False`): the full sync (`sh2.e`, 18 categories) is not traced | `streaming.h$e`, `gk8.g`, `jk8.u1`, `kk8.c3` / `e4` / `n3`, `sh2.e`, `xk8.d` | ❌ (offline tests) |
| Not in the app | `getRecentMessagesV2`, `getLastOpRevision`, `/SYNC4`, `getAllContactIds`, `getContactsV2`, `getEncryptedIdentity` (only V3), `getE2EEPublicKeys`, `x-lst` (`getServerTime` exists, `impl.k2`, but no caller was traced: not sent) | raw dex search | — |

### Live test checklist (Android tablet)

Nothing on Android has run live yet. Only switched-on features are listed. Chat ids must be known
beforehand (from the phone or another platform): search is off, and the chat list only shows chats
stored locally (the push stream is off).
Run in order (read-only first) and update the marks above: ✅ when it worked as described, ⚠️ with
a note when only part worked. Stop at the first unexpected error; do not retry in a loop.

| # | Step | What to look at | Rows to update |
|---|---|---|---|
| 1 | `scripts/native_qr_login.py --android`: QR shown | `createSession` / `createQrCodeForSecure` answer (HTTP 200, callback URL, nonce): the server accepts the `ANDROIDSECONDARY` headers | `start_login` |
| 2 | scan with the phone | `checkQrCodeVerified` returns; `verifyCertificate("")` answers code 2 (or succeeds); with code 2 a PIN is shown | `start_login`, Appendix C QR login |
| 3 | enter the PIN | phone lists the device as `LINE_ANDROID_MODEL`; `qrCodeLoginV2ForSecure` returns a token; "E2EE keys saved" (`hashKeyChain` matched); `android_tokens.json` written; "post-login sync: Success" (getProfile(2), bulkGetSetting, getConfigurations, getSettings each answered; note any key answered with an error) and `android_configurations.json` with `function.e2ee` / flow flags / `e2eeEnable` | `start_login`, Appendix C key chain / After login |
| 4 | `whoami` | the profile stored by the post-login `getProfile(2)` (`android_local.json`), no request | `whoami` |
| 5 | `get_messages` / `search_messages` | refused with the "history is off" reason, no request | `get_messages`, `search_messages` |
| 6 | `get_group_members(<group>)` | refused with the "group data is not available" reason, no request | `get_group_members` |
| 7 | `send_message` in a test chat: plain 1:1 / E2EE 1:1 (`/ECA5`), a reply (`/S4`); a mention of a mid without a stored contact is labelled with the app's string (`@不明` in zh_TW) | arrives on the phone and decrypts; the compact reply parses (id, createdTime); the chat is negotiated once and the state stored (a second process sends without negotiating) | `send_message`, Appendix C Send / E2EE state |
| 8 | `get_read_status(<that chat>)` | `getMessageReadRange(…, 1)` once; a second call (even `refresh=True`) sends nothing | `get_read_status` |
| 9 | `send_media` to a test chat: a photo ("standard" and "original"); a file with `as_file=True` (an extension in the server whitelist, or none) | the photo arrives (V1: server-created message; V2: decrypts, preview shown); the file arrives with its name (V2 only; a V1 answer is refused with the MimeTypeMap reason, nothing uploaded); note whether the server complains about `NOTIFICATION_DISABLED:"null"` | `send_media` |
| 10 | `get_media` on the messages of step 9 | image / preview / file bytes match | `get_media` |
| 11 | `unsend_message` on the message from step 7 | gone on the phone | `unsend_message` |
| 12 | wait until the refresh is due (or a 119) | `reportRefreshedAccessToken` → `refresh` → `reportRefreshedAccessToken`; new token in `android_tokens.json` | Token refresh |
| 13 | `line_logout` | `logoutV2` on `/RS4` succeeds, device gone from the phone | `logout` |

### Live test checklist (Mac)

Done so far (2026-11-27, test account): steps 1–5 and 18 (step 4 at 1073 s instead of 5 min; step 18 run as a direct `logoutV2`, not via `line_logout`). Only switched-on features are listed. Logging
in signs LINE for Mac / Windows out on every computer of the account. Run in order, stop at the
first unexpected error, and update the marks above.

| # | Step | What to look at | Rows to update |
|---|---|---|---|
| 1 ✅ | `scripts/native_qr_login.py`: QR shown | `createSession` / `createQrCodeForSecure` answer HTTP/2 200 with the new headers (`DESKTOP:MAC:…` UA, `x-lal`) | `start_login`, Appendix B Identity |
| 2 ✅ | scan, enter the PIN | `checkQrCodeVerified` returns; `verifyCertificate("")` answers code 2 → PIN; `qrCodeLoginV2ForSecure` returns a token; E2EE keys and DB key saved; `getServerTime` answered; `native_sqr_cert` written | `start_login`, Appendix B QR login / After login |
| 3 ✅ | wait 5 minutes, send nothing | the phone still lists the desktop login; no forced sign-out | — |
| 4 ✅ | `open_account("mac").b.c.get_server_time()` | answers (no 401 / 119 / `retry-after`): the token is still valid | Appendix B After login |
| 5 ✅ (29 s after login, before steps 3–4) | `whoami` | `getProfile` on `/PFS4` returns the profile | `whoami`, Appendix B Profile |
| 6 | `get_messages(<1:1 chat>, mark_as_read=False)`, then a group | `getRecentMessagesV2` decrypted; group key fetched; read counts from `getMessageReadRange(…, 8)`; names from the full-sync cache | `get_messages` |
| 7 | `get_read_status(<chat with own messages>)` | ranges returned | `get_read_status` |
| 8 | `get_messages(..., before_message_id=<oldest>)` / `search_messages` | the first one sends the initialising `sync` on `/S4` (revision > 0), then `getPreviousMessagesV2WithRequest(…, 7)` | `get_messages`, `search_messages`, Events |
| 9 | `list_recent_chats` on a fresh login | the initialising `sync` on `/S4`; if it carries `fullSyncResponse`: the full sync (order 2, 5, 0, 6, 7, 1, 4) and `native_cache_<mid>.json`; otherwise the error "the server did not ask for a full sync" and no other request | `list_recent_chats`, Appendix B Full sync |
| 10 | `get_messages(<chat with a new incoming message>)` (default `mark_as_read=True`) | `sendChatChecked(538, …)`; the phone shows it as read | `get_messages` |
| 11 | `search_contacts`, `search_groups`, `get_group_members` | no request (cache); counts match the phone | `search_contacts`, `search_groups`, `get_group_members` |
| 12 | `get_media` on an E2EE voice message, then an E2EE image (thumbnail, then `original=True`) and a plain file | `GET /r/talk/ema/{OID}` decrypts; `GET /r/talk/emi/{OID}__ud-preview` then `/r/talk/emi/{OID}` decrypt; the file is `GET /r/talk/m/{id}`; no query on any of them | `get_media` |
| 13 | `send_message` in a test chat (1:1, reply, group mention) | arrives and decrypts on the phone; metadata has `contentType`, `e2eeVersion`, `e2eeMark` | `send_message` |
| 14 | `unsend_message` on that message | gone on the phone | `unsend_message` |
| 15 | `acct.b.c.listen(print)` for a few minutes, send a message from the phone | `sync` on `/S4` once, then `/SYNC4` long polls; the operation arrives decrypted | Events |
| 16 | keep using it past tokenIssueTimeEpochSec + durationUntilRefreshInSec − 60 s | `refresh` with the old token; new token in `native_tokens.json`, refresh token unchanged | Token refresh |
| 17 | log in again (step 1–2) | the saved certificate skips the PIN | `start_login` |
| 18 ✅ | `line_logout` | `logoutV2` on `/api/v4p/rs` succeeds, device gone from the phone | `logout` |
