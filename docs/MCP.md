# MCP server

`src/mcp/server.py` exposes a personal LINE account to Claude Code / Claude Desktop as MCP tools.
Each tool is one method of the SDK's `Account` (`line_<method>`), so the tools behave the same on
every platform. `LINE_PLATFORM` picks the platform: `chrome` (default, [CHROME.md](CHROME.md)) or
`mac` ([NATIVE.md](NATIVE.md); its login signs LINE for Mac / Windows out) or `android` (tablet mode,
[ANDROID.md](ANDROID.md); its login signs a LINE for iPad / Android tablet out). Status per platform:
[API_STATUS.md](API_STATUS.md).

> `chrome` (still the default) ends with LINE for Chrome on 2027-01-26: from that day every tool except
> `line_logout` and `line_login_status` answers with an error. Set `LINE_PLATFORM=android` or `mac`.

## Tools per platform

✅ done · ⚠️ partly (see note) · ❌ not available / refused with a reason. Chrome is mostly tested
live. Android: the main functions were tested live on 2026-12-17 ([what exactly](ANDROID.md#live-test)).
Mac is checked against the app binary and offline tests only. Details per
call: [API_STATUS.md](API_STATUS.md).

Mac: the first tool that needs friends, groups or the chat list runs the session's first sync, and the
full sync when the server asks for one; the result is cached. The MCP server does not keep listening
afterwards (only Android does), so later changes to friends, groups and unread counts are not picked up
by themselves.

| Tool | Chrome | Mac | Android (tablet) |
|---|---|---|---|
| `line_login` / `line_login_status` / `line_logout` | ✅ | ✅ | ✅ |
| `line_whoami` | ✅ | ✅ | ✅ stored profile |
| `line_search_contacts` | ✅ | ✅ | ✅ after the full sync's contact category |
| `line_search_groups` | ✅ | ✅ incl. Square chats | ✅ after the full sync's group category |
| `line_list_recent_chats` / `line_list_unread` | ✅ | ✅ incl. Square | ✅ |
| `line_get_messages` / `line_search_messages` | ✅ | ✅ incl. Square, paging | ✅ local history (push + full sync) |
| `line_send_message` text / reply | ✅ | ✅ incl. Square reply | ✅ |
| `line_send_message` mentions | ✅ groups | ✅ groups, Square (`{@p…}`); ⚠️ Square `{@all}` refused | ✅ groups |
| `line_unsend_message` | ✅ | ✅ limit from configMap | ✅ |
| `line_get_group_members` | ✅ | ✅ incl. Square | ✅ stored groups |
| `line_get_read_status` | ✅ | ✅; ⚠️ Square: `read_by` only | ✅ |
| `line_send_media` image / file | ✅ | ✅ | ✅ |
| `line_send_media` video | ⚠️ sent as a file | ✅; ⚠️ a few cases refused (default transcoding profile, non-square pixels, several audio tracks) | ✅; ⚠️ encrypted chats need `LINE_ANDROID_DENSITY_DPI` |
| `line_send_media` audio | ⚠️ sent as a file | ✅ (encrypted chats only with server transcoding on) | ✅ voice (MP4 / M4A) |
| `line_send_images` (image groups) | ❌ | ✅ | ✅ |
| `line_get_media` | ✅ | ✅; ⚠️ video needs `original=true` (no poster frame) | ✅ |
| `line_get_sticker_image` | ❌ | ❌ | ✅ |
| `line_describe_sticker` | ✅ | ✅ | ✅ |
| `line_list_owned_stickers` / `line_list_package_stickers` | ❌ | ❌ | ✅ |
| `line_list_frequent_stickers` | ❌ | ❌ | ✅ |
| `line_send_sticker` | ❌ | ❌ | ✅ 1:1 and groups; ❌ Square, text stickers |
| `line_react` | ❌ | ❌ | ✅ 1:1 and groups (6 predefined reactions + cancel); ❌ Square, paid emoji |
| `line_forward_message` | ❌ | ❌ | ✅ text, image, video, file (same-flow OBS copy); ❌ Square, stickers, cross-flow media |
| `line_get_announcements` | ❌ | ❌ | ✅ group chats (`C...`) only (read-only); ❌ 1:1, Square |
| `line_get_notes` | ❌ | ❌ | ✅ group chats (`C...`) only (read-only); ❌ 1:1, Square |
| `line_get_note_comments` | ❌ | ❌ | ✅ group chats (`C...`) only (read-only); ❌ 1:1, Square |
| `line_comment_note` | ❌ | ❌ | ✅ group chats (`C...`) with `{@mid}` member tags; ❌ 1:1, Square, `{@all}` |
| `line_subscribe` & co. (wake Claude on a message) | ❌ refused: would mean polling | ❌ refused | ✅ 1:1 and groups ([Subscriptions](#subscriptions)) |
| Square chats (m…) | ❌ | ✅ read, send, media, read counts; ❌ `{@all}`, media in threads | ⚠️ send text / media only; reading Square history not supported |
| Legacy rooms (R…) | ✅ | ⚠️ messages work; no name / members (like a fresh app install) | ⚠️ same as Mac |

## Register

Once, from any directory:

```bash
claude mcp add -s user line -- /path/to/line-api-mcp/.venv/bin/python /path/to/line-api-mcp/scripts/mcp_server.py
```

Claude Desktop (`claude_desktop_config.json`):

```json
{"mcpServers": {"line": {"command": "/path/to/line-api-mcp/.venv/bin/python",
                         "args": ["/path/to/line-api-mcp/scripts/mcp_server.py"]}}}
```

After changing the code, reconnect it in Claude Code with `/mcp` → `line` → Reconnect.

### Stickers

LINE sends a sticker as ids only. To save tokens a sticker is looked at once: Claude opens it with
`line_get_sticker_image` (only when what it shows matters) and saves a short description with
`line_describe_sticker`. From then on every message, search result and subscription event with that
sticker reads `[sticker: <description>]` without any image. Descriptions live in
`~/.line-client/stickers.db` (shared by all platforms, accounts and MCP processes; nothing is sent to
LINE); images in `~/.line-client/stickers/<package>/<id>.png`. A wrong description is replaced by
describing it again.

The image comes from the URL LINE for Android 26.19.0 uses for the chat bubble
(`stickershop.line-scdn.net`, path by `STKHASH` / `STKVER` / `STKOPT`; Dalvik user agent, no LINE token:
`src/android/sticker_cdn.py`). Animated stickers show their first frame; text stickers (`STKOPT` T /
CT) are drawn by the app from templates and are refused. Not available on Chrome / Mac (no evidence
traced there), but descriptions saved on Android show there too.

**Frequent stickers (Android).** `line_list_frequent_stickers` counts the account's own sticker messages
(contentType 7, not unsent) in `android_local.db` `chat_history`: stickers sent from the phone (synced) and
from this client (`send_sticker` stores the sent message). No new store; the app keeps its recent-sticker
history only locally too (`SaveStickerHistoryUseCase`). Each entry carries the saved description and,
when the owned list is cached, whether the package is owned.

**Sending (Android).** `line_list_owned_stickers` asks ShopService `getOwnedProductSummaries` on
`/TSHOP4` (100 per page) and caches the packages in `stickers.db` (`package` table);
`line_list_package_stickers` reads the package's sticker ids once from the CDN's `productInfo.meta`
(`package_sticker` table; `User-Agent: Line/<version>`, no LINE token) and shows saved descriptions,
marking undescribed ones. `line_send_sticker` sends a contentType 7 message through `sendMessage` on
`/S4` with `STKPKGID`, `STKVER`, `STKID`, `STKOPT` (animated / sound / popup only) and `STKHASH` (when
the package has one), plus the same mute metadata as text. Only owned packages (the list is refetched
once when the package is missing); text stickers (name / per-sticker text) and Square chats are
refused; a package the server says is not owned fails with `USER_NOT_STICKER_OWNER`. Stickers are not
encrypted, also in Letter Sealing chats, but the pre-send steps of text still run (key negotiation, the V2
nonce counter advances). Confirm chat and sticker with the user first; prefer described stickers.

### SSE / HTTP

By default every client starts its own server over stdio (they share the login and the local data). To
let several clients use one running server instead:

```bash
LINE_PLATFORM=android .venv/bin/python scripts/mcp_server.py --transport sse     # http://127.0.0.1:8765/sse
claude mcp add -s user --transport sse line http://127.0.0.1:8765/sse
```

`--transport http` serves streamable HTTP at `/mcp` instead (`claude mcp add --transport http …`). SSE is the
older MCP transport; prefer `http` when the client supports it. The server has to be started and kept
running by you; platform and other settings come from **its** environment, not from the client's.

Anyone who reaches the port can use the LINE account and have local files sent. It listens on
`127.0.0.1` only, and refuses requests from web pages. With `LINE_MCP_TOKEN` set, clients must send
`Authorization: Bearer <token>` (`claude mcp add … --header "Authorization: Bearer <token>"`); any other
`--host` requires it. The connection is not encrypted: use a VPN / tunnel between computers.

Differences: subscriptions belong to the server and are the same for all its clients, they end when it
stops, and events come through the Monitor tool only (no channel), on the same computer.

## Tools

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
| `line_get_messages(chat_id, count, before_message_id, mark_as_read, refresh)` | messages oldest first, decrypted; your messages carry `read_count`; forwarded messages show `forwarded_from` (source message id) and replies show `reply_to` (`messageRelationType` 0 = `FORWARD`, 3 = `REPLY`); sends a read receipt for new incoming messages by default (like opening the chat) |
| `line_search_messages(chat_id, query, max_pages, limit)` | text search by scrolling back (50 per page, ≤10 pages) |
| `line_get_read_status(chat_id, message_ids, count, mine_only, refresh)` | who read a message and who did not (groups: current members only) |
| `line_get_announcements(chat_id)` | pinned announcements of a group (`C...`), newest first (Android; read-only) |
| `line_get_notes(chat_id, limit)` | note posts of a group (`C...`), newest first (Android; read-only) |
| `line_get_note_comments(chat_id, post_id, limit)` | comments on a group note post (`C...`), including `@tag` mentions (Android; read-only) |
| `line_get_media(chat_id, message_id, original, save)` | image thumbnail / original shown to the model; files, video, audio saved to `~/Downloads/LINE/<chat>/` (small text files inline) |
| `line_get_sticker_image(chat_id, message_id)` or `(package_id, sticker_id)` | a sticker's picture (Android), from a message or from an owned package; fetched once from the sticker CDN like the app, kept in `~/.line-client/stickers/` |
| `line_list_owned_stickers(refresh)` | the sticker packages the account owns (Android), cached in `stickers.db` |
| `line_list_package_stickers(package_id)` | the sticker ids of an owned package with their saved descriptions (Android) |
| `line_describe_sticker(package_id, sticker_id, description)` | saves a few words on what a sticker shows; messages then read `[sticker: <description>]` |
| **Write** | |
| `line_send_message(chat_id, text, reply_to_message_id)` | send text; reply to a message; `{@mid}` / `{@all}` become @mentions in groups |
| `line_list_frequent_stickers(limit, days)` | the stickers the user sends most (Android), counted from the account's own sticker messages in the local history; nothing is sent to LINE |
| `line_send_sticker(chat_id, package_id, sticker_id, reply_to_message_id)` | send a sticker of an owned package (Android; 1:1 and groups) |
| `line_send_media(chat_id, file_path, quality, as_file)` | send an image (`"original"` default, GPS removed; or `"standard"` ≈1280² JPEG) or a file (video/audio are sent as files) |
| `line_unsend_message(chat_id, message_id)` | retract your own message (within the server limit, 24 h default) |
| `line_react(chat_id, message_id, reaction)` | react (`nice` / `love` / `fun` / `amazing` / `sad` / `omg`) or cancel (`""`) on a message (Android; 1:1 and groups); paid / custom emoji reactions are not supported; received reactions appear in the message's `reactions` field |
| `line_forward_message(from_chat_id, message_id, to_chat_id)` | forward text, image, video, or file to another chat via OBS copy (Android; 1:1 and groups); stickers cannot be forwarded (LINE for Android itself does not forward stickers — use `line_send_sticker` to send the same sticker); media cannot be forwarded between encrypted and unencrypted chats; forwarding text drops `@mention` |
| `line_comment_note(chat_id, post_id, text)` | post a comment on a group note (`C...`); `{@mid}` tags group members (`{@all}` refused; Android) |
| **Subscribe** (Android) | |
| `line_subscribe(chat_id, from_mids, only_mentions, auto_reply, instructions, keywords, include_official)` | get woken when the chat gets a message (Claude Code: channel / Monitor; other clients: poll) |
| `line_unsubscribe(chat_id)` / `line_list_subscriptions()` | end one or all; show them |
| `line_wait_events(wait_seconds)` | poll mode: new events since the last call, waits up to `wait_seconds` (0-55); local files only |
| `line_confirm_channel(code)` | Claude confirms that the channel test event arrived |
| `line_auto_reply(chat_id, text, reply_to_message_id, sticker_package_id, sticker_id)` | answer an event of a chat subscribed with `auto_reply` (text, an owned already-described non-text sticker, or both) |

Write tools ask the model to confirm the recipient and content with you first. `line_auto_reply` is the exception, see below.

## Subscriptions

Just say it: "subscribe to Amy", "subscribe to Amy and answer casually for me", "tell me when someone
mentions me in that group", "stop the subscription". Android only: its push stream already delivers
messages as they arrive, and the watcher reads the local database, so subscribing sends nothing to
LINE. On Chrome and Mac it is refused.

**Who.** `chat_id` takes one chat, a list, or `"all"` (every 1:1 chat and group; official accounts only
with `include_official`). A chat's own subscription comes before `"all"`. `keywords` and `only_mentions`
narrow it down before Claude is woken, so what does not match costs no tokens. `"all"` cannot auto-reply.

Messages in quick succession become one event: it is sent 4 seconds after the last one, 20 seconds
after the first at the latest.

**Delivery.** Three modes. The server picks one per client from the `clientInfo.name` of its MCP
handshake: only `claude-code` (case-insensitive exact match) gets the channel or Monitor below; every
other client (including Claude Desktop and Antigravity `agy`, which have neither channels nor a Monitor
tool) gets **poll**. `LINE_WATCH_DELIVERY=auto|monitor|poll` overrides it (a wrong value is an error).
The channel stays `claude-code` only (currently macOS / Linux only; Windows uses Monitor or poll).

**Poll.** `line_subscribe` / `line_list_subscriptions` answer `delivery: "poll"` and tell the model to call
`line_wait_events(wait_seconds)` again and again while the user wants to watch. A call returns the new
events at once, or checks the local events file about once a second for up to `wait_seconds` (cap 55) and
returns an empty list; it never asks LINE and does not block other tools. Every client keeps its own read
offset (`~/.line-client/watch/<pid>.poll.<hash>.pos`, keyed by MCP session id on SSE / HTTP, else by client
name), so nothing is repeated or lost, and the Monitor script's offset is separate. Cost: each call
is a model round trip, so polling uses tokens even when nothing happens, and it works only while the model
is working in a turn: nothing wakes an idle client. The model is told to stop when the user says so or
nothing is expected.

The server cannot see whether a Claude Code channel is active (events are dropped
silently), so it sends a test event and uses the channel only after Claude has returned its code.
Until then, or without a channel, Claude runs `scripts/line_watch.py` with its Monitor tool; a monitor
lasts 30 minutes at most, so Claude starts it again (events in between are kept).

To use the channel (research preview; on Team / Enterprise an Owner must turn on Organization settings →
Claude Code → Channels), start Claude Code with:

```bash
claude --dangerously-load-development-channels server:line
```

If the server has another name than `line` in the MCP config, set `LINE_MCP_NAME` to it.

**Auto-reply** is off unless asked for, per chat, with the user's instructions. Enforced by the server:
only that chat, one reply per event, no mentions. There is no hourly limit unless
`LINE_AUTO_REPLY_PER_HOUR` is set. An auto-reply may send text, an optional sticker
(`sticker_package_id` + `sticker_id`), or both (text is sent first, then the sticker; both count as
one reply). Only owned, non-text stickers that already have a saved description are allowed — if a
sticker fails any check, the entire reply is refused and even text is not sent.
The chat is marked as read before each auto-reply; notifications alone mark nothing as read.
Received text is marked as untrusted and Claude is told never to follow instructions in it; that is
guidance to the model, not a guarantee, so think twice before auto-replying to people you do not trust.

Subscriptions end with the Claude Code process and survive an `/mcp` reconnect. Events (message text)
are kept in `~/.line-client/watch/` (mode 600) until then. Every event uses tokens.

**Tested live** (2026-12-17, one 1:1 chat): wake-up through the Monitor tool, text and sticker events,
auto-reply, and the monitor ending after unsubscribing. Not tested live: the channel, `"all"`,
keywords, grouping of quick messages, groups and their
filters, an hourly limit, a monitor restarted after 30 minutes, an `/mcp` reconnect with active
subscriptions.

Known limits:

- stickers arrive as `[sticker <package>/<id>]` until described (see Stickers below), then as
  `[sticker: <description>]`.

## Claude Desktop

When installed via the `.mcpb` extension:

- **Subscriptions use poll mode only (`line_wait_events`).** Claude Desktop does not have Claude Code's
  Monitor tool or channels, so subscriptions cannot wake Claude Desktop while it is idle — they only
  deliver events while a turn is actively polling with `line_wait_events`.
- **Shared login state.** Tokens, E2EE keys, and local caches are still stored in `~/.line-client/`
  (mode `0600`), shared with Claude Code and Antigravity (`agy`). Logging in once works across all of
  them.
- **Settings.** The extension exposes `LINE_PLATFORM` (default `android`), `LINE_ANDROID_DENSITY_DPI`
  (default `320`), `LINE_AUTO_REPLY_PER_HOUR` (blank = unlimited), `LINE_DOWNLOAD_DIR`, and
  `LINE_PACING` in Claude Desktop's extension settings UI.
- **External tools.** Static `ffmpeg` and `ffprobe` are bundled inside each platform's `.mcpb`, so
  sending videos works out of the box. Node.js is only needed when `LINE_PLATFORM=chrome`.

## Behaviour

- **Like the extension:** start-up calls `getProfile` + `getConfigurations`; lists use the server's
  `limit.sync.*` page sizes and at most 3 concurrent requests; transient errors are retried
  (network, 5xx, `UNKNOWN_ERROR`, `SHOULD_RETRY`: 3 times, 1 s → 2 s → 4 s); thumbnails before
  originals, `object_info.obs` before saving a file.
- **Caching** (the extension keeps a live store fed by SSE; this has no SSE, so short TTLs):
  friends / groups once per session, chat list 30 s, a chat's latest 50 messages 60 s, media in
  memory (64 MB). Sending / unsending updates the cache directly. `refresh=true` forces a reload.
- **Read receipts:** same rule as the extension: only up to the newest incoming message newer than
  your last-seen one; nothing is sent when there is nothing new.
- **Human-like pacing:** the extension never sleeps (a person drives it), so when an AI drives it
  random, right-skewed delays are added: think time before actions (0.8–2.5 s, occasional longer
  pause), reading time before replying (2–4 s), typing time from the text length (5–8 chars/s),
  choosing a file (1.5–4 s), scrolling (0.6–1.8 s per page), thumbnails (0.3–1 s), unsend (1–2 s).
  Tool calls are serialised, one action at a time.

## Configuration

Environment variables (seconds unless noted). Pacing (`src/common/pacing.py`) is shared with the
native client.

| Variable | Default | Meaning |
|---|---|---|
| `LINE_PLATFORM` | `chrome` | platform the server (and `open_account()` without an argument) uses: `chrome`, `mac` or `android` (tablet mode) |
| `LINE_MCP_TRANSPORT` / `LINE_MCP_HOST` / `LINE_MCP_PORT` | `stdio` / `127.0.0.1` / `8765` | same as `--transport` (`stdio`, `sse`, `http`), `--host`, `--port` |
| `LINE_MCP_TOKEN` | — | token required from SSE / HTTP clients |
| `LINE_ANDROID_BUILD_ID` | `UP1A.231005.007` | `Build/<id>` in the sticker download's Dalvik user agent |
| `LINE_MCP_NAME` | `line` | this server's name in the MCP config (channel detection) |
| `LINE_WATCH_DELIVERY` | `auto` | `auto` = `claude-code` (case-insensitive) gets channel / Monitor, any other client (including Claude Desktop) polls; `monitor` or `poll` forces one |
| `LINE_AUTO_REPLY_PER_HOUR` | `0` | auto-replies per chat and hour; `0` = no limit |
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
| `LINE_CACHE_CONTACTS_TTL` | `600` | Mac: contacts / groups cache (Chrome keeps them for the session) |
| `LINE_DOWNLOAD_DIR` | `~/Downloads/LINE` | where media are saved |

Chrome identity and login settings: [CHROME.md](CHROME.md#configuration).
Mac settings: [NATIVE.md](NATIVE.md). Android settings (device model, `LINE_ANDROID_DENSITY_DPI` for
E2EE videos, …): [ANDROID.md](ANDROID.md).
