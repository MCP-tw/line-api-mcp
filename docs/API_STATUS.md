# API status: 3.7.1 → 3.7.2

What changed in each gateway call when the LINE Chrome extension went from **3.7.1** to **3.7.2**,
whether the new request shape was **checked against the 3.7.2 bundle** (`compiled/main.js`),
and whether it was **tested live** against LINE's servers with a real account.

- **Before** = the client at commit `1fd8758` ([README_LEGACY.md](../README_LEGACY.md)).
- **After** = current code ([README.md](../README.md)).
- **JS** ✅ = request body compared with the extension's own call site
  (`SD("talk/thrift/…")` wrapper + `kF(...).mutate([...])` / direct call) — done twice (by hand and
  by an independent review). ➖ = the 3.7.2 bundle never calls it, so there is nothing to compare.
- **Live** ✅ = called against the real server in this work (2026-11-20) and the result was
  checked; ⚠️ = partially; 🔺 = not tested live yet, but the request was checked against the
  3.7.2 code (and/or covered by offline tests); ❌ = neither checked against the 3.7.2 code nor
  tested live (calls the extension no longer makes). When a row has several cases, each case gets its own mark
(e.g. `✅ group reply · 🔺 @mentions not yet`). Live tests were read-only except the sends listed.

## Global changes (affect every call)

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

## TalkService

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
| `getLastE2EEPublicKeys` | — | `[chatMid]` | ✅ | ⚠️ called when reading group messages, but errors there are swallowed — success not confirmed |
| `getLastE2EEGroupSharedKey` | — | `[1, chatMid]` | ✅ | ✅ |
| `getE2EEGroupSharedKey` | — | `[1, chatMid, groupKeyId]` | ✅ | ✅ |
| `registerE2EEGroupKey` | — | `[1, chatMid, mids, keyIds, wrappedKeys]` | ✅ | 🔺 (groups already had keys) |
| `determineMediaMessageFlow` | — | `[{chatMid}]` → `{flowMap, cacheTtlMillis}` | ✅ | ✅ (returned V2 for images) |
| `acquireEncryptedAccessToken` | — | `[2]` → `"…\x1eTOKEN\x1f…"` (OBS token) | ✅ | ✅ |

## Other services

| API | Before | After | JS | Live |
|---|---|---|---|---|
| `RelationService/addFriendByMid` | `/Talk/RelationService/…`, `[seq, mid]` | `/Relation/RelationService/…`, `[{reqSeq, userMid, tracking:{reference:"", trackingMetaV2}}]` | ✅ | 🔺 |
| `ChannelService/issueChannelToken` | `[channelId]` | unchanged | ✅ | 🔺 |
| `BuddyService/getBuddyDetail` | `[mid]` | unchanged | ✅ | 🔺 |
| `AuthService/logoutV2` | `[]` | unchanged (+ local token / E2EE key cleanup) | ✅ | ✅ |
| `/api/auth/tokenRefresh` | — | `{refreshToken}` | ✅ | ⚠️ (see above) |

## QR login (`SecondaryQrCodeLoginService`)

| Step | Before | After | JS | Live |
|---|---|---|---|---|
| `createSession` / `createQrCode` | `[{}]` / `[{authSessionId}]` | unchanged; long-poll interval/count from the response | ✅ | ✅ |
| QR URL | `secret=<nacl pubkey>` (key discarded) | `secret=<Curve25519 pubkey from the WASM>&e2eeVersion=1`, set like `URL.searchParams` | ✅ | ✅ |
| `checkQrCodeVerified` / `verifyCertificate` / `createPinCode` / `checkPinCodeVerified` | cert `"dummy"` when missing | cert `""` when missing | ✅ | ✅ (PIN path) |
| `qrCodeLoginV2` | token saved, `metaData` ignored, cookies dropped | full `tokenV3IssueResult` saved; `metaData.encryptedKeyChain` unwrapped → E2EE keys; `errorCode` `"SUCCESS"` | ✅ | ✅ (25 keys) |
| Login page (`line_login` web) | — | local page | — | ✅ |
| Terminal QR (`line_login` terminal / CLI) | — | QR as text | — | ⚠️ QR matrix verified offline; not scanned live |

## Media (OBS, `obs.line-apps.com`)

| Operation | After | JS | Live |
|---|---|---|---|
| Download V2 (`/r/talk/{SID}/{OID}`, `X-Talk-Meta`, AES-CTR + HMAC) | image received from a friend; image we sent, re-downloaded byte-identical | ✅ | ✅ |
| Download preview (`…__ud-preview`, `/r/talk/m/{id}/preview`) |  | ✅ | 🔺 |
| Download V1 / plain (`/r/talk/m/{id}`) |  | ✅ | 🔺 |
| `object_info.obs` before saving a file |  | ✅ | 🔺 |
| Upload V2 (`POST /r/talk/emi/reqid-…` → `x-obs-oid`, `__ud-preview`) |  | ✅ | ✅ (image) |
| Upload V1 (`POST /r/talk/m/{messageId}`) |  | ✅ | 🔺 |
| Files / video / audio send |  | ✅ | 🔺 |

## MCP tools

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
