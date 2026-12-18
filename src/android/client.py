"""
AndroidClient — the account as LINE for Android 26.19.0 in tablet mode (ANDROIDSECONDARY) sees it.

Same wire format as LINE for Mac (Thrift Compact over HTTP/2 to legy, Letter Sealing done
locally), so it extends NativeClient and only changes what the Android app does differently.
Rule: only what the APK shows (AUDIT.md / AUDIT_UNKNOWNS.md); anything else is switched off.

  syncReason   per call, as the app's callers pass it (jm8.nh: UNKNOWN 1, INITIALIZATION 2,
               OPERATION 3, FULL_SYNC 4, AUTO_REPAIR 5, MANUAL_REPAIR 6, USER_INITIATED 8):
                 getProfile              2   after login only (hg5.g). getProfile 1 (dw3.b.f has no
                                              USER_ACTION; vi8.a / bb8.e0 / impl.d are background /
                                              settings tasks) has no user action: not sent, the
                                              own profile is the stored one (AndroidBackend.profile)
                 getMessageReadRange     1   (z68.t UNSURE on the chat's message list; ij8.e.b() ≤ 10
                                              chat ids per call), once per chat (ij8.e.a(): only
                                              while lj8.a has no sync time), stored
                 getContactsV3           8   (chat screen: re8.b → J0(set, USER_ACTION, false)) — we
                                              have no chat screen (history off): not sent;
                                         1   (group member list: xm3.d.m() UNSURE), ≤ 100 per call,
                                              only for mids not in the local store
                 getChats                8   (GroupDataManager.syncGroup, zm3.d.i: one chat mid,
                                              withMembers / withInvitees true) — its USER_ACTION
                                              callers are group actions we do not have: not sent
                 getAllChatMids          4   FULL_SYNC only, two calls (zm3.d.h / xm3.d$f)
  timeouts     src/android/transport.py: the app's shared OkHttp client (read 20 s, connect / write
               10 s, bb0.h.a()); db0.d / vk8.c set no per-call timeout.
  contacts     RelationService on /RE4 (pm3.q2): getContactsV3 (p97.t2 / u2 / r2); the app has no
               getContactsV2 / getAllContactIds. getUserFriendIds (p97.l3) only runs in the full
               contact sync, so listing all friends is off.
  chat lists   getAllChatMids, getMessageBoxes and getUserFriendIds are only called by the app's
               FULL_SYNC (server-triggered) / manual repair, never in normal use; getMessageBoxes
               on FULL_SYNC also needs the local lastOpRevision, which we do not have. They are
               not called here (the group list, chat list and friend list features are off).
  history      off. getPreviousMessagesV2WithRequest has one caller in the APK, ke8.b1, created
               only by the FULL_SYNC / manual repair / premium backup restore / upgrade task paths
               (ke8.d1, ke8.e1); opening a chat and scrolling read the local chat_history only
               (AUDIT_USER_ACTIONS §0.1, §2). The app never sends it in normal use and never with
               syncReason 8, so reading or searching chat history is switched off here.
  sendMessage  Message as kk8.e4.k(): no toType, no id, createdTime 0, deliveredTime 0,
               hasContent = (contentType == IMAGE), sessionId 0, reactions [] (always written),
               contentMetadata without empty values. Routed like LegacyTalkServiceClientImpl.S()
               (compact.py): plain text → /CA5, encrypted text / location → /ECA5 (compact
               protocol, header x-lai: <seq>), everything else → sendMessage on /S4.
  seq          two counters, both in ~/.line-client/android_counters.json per mid:
                 sendMessage / CA5 / ECA5   the local chat_history row id in the app (kk8.e4):
                                            from 1, persistent, increasing. The app's rowid also
                                            advances for received messages; we only count sends.
                 unsendMessage, sendChatChecked   wk8.n0 "reqSeq": stored + 1000 at the first
                                            use in a process, then + 1, stored at multiples of
                                            1000, back to 1 past 2147482647.
  token        qa0.p.m() per round: reportRefreshedAccessToken(current token, with retries) →
               refresh (old x-line-access) → save → reportRefreshedAccessToken(new token) once.
               Due at receipt time + durationUntilRefreshInSec (qa0.f0.i()) or when a response
               has x-line-access-refresh-required (bb0.h$b); X-Line-Next-Access is ignored (no
               dex has it). Retries per qa0.p.b()/d()/f(): backoff 1 s × 1.5 up to 60 s with
               jitter (server RetryPolicy overrides), IOException counted (> 3 aborts),
               errorCode 1000 INVALID_REQUEST: refresh → stop and drop the refresh token, report →
               give up. The app retries HTTP / Thrift errors without a limit; here every step
               stops after REFRESH_STEP_ATTEMPTS and the next round waits for the backoff.
  E2EE switch  mk8.b.a() encrypts only when lh8.c.b(): generalkv E2EE_ENABLE (getSettings field 61
               e2eeEnable, default false) and the server configuration function.e2ee == "Y"
               (getConfigurations, default false); otherwise the message goes in plain text, as the
               app sends it. Both live in android_configurations.json (settings.py).
  E2EE errors  kk8.e4.l() → lh8.k.c() for plain and encrypted sends (_handle_e2ee_error):
               82/84/86/88/90 resend renegotiating (82 with the switches off turns them on), 87 →
               E2EE_ENABLE false, 89 → function.e2ee "N", 98/100 → chat plain (h0.z), 99 → h0.b()
               once then resend (a TalkException from it is handled again, i + 1 <= 3); 83 (own key
               re-registration) and every other code fail. The app sets no limit on resends; here
               at most 3 sends per message, same seq. 98 / 122 delete the chat's media flow row
               (kk8.e4.l()); media + 122 fails.
  after login  post_login_sync(): getProfile(2) → bulkGetSetting (/US4) → getConfigurations →
               getSettings(2) → note group home (/CH4 + REST GET) → Square events (feature ALL
               only) → sticker / sticon sync (/TSHOP4, /SC4) → notifyRegistrationComplete, as
               gg5.m and y95.q (Device.post_login, called by the QR login). A failed
               notifyRegistrationComplete is resent at the next start (startup()).
  logout       a TalkException 1 / 7 / 8 on /S4 or the compact paths wipes the account's local
               state (cg5.e.b → clearApplicationUserData on a secondary device).
  events       not available: the app has no getLastOpRevision and no /SYNC4; it receives
               operations on its HTTP/2 push stream (/PUSH/1/subs?m=932, sync as a SignOn to
               service 8, answers in LINE's 0x92 protocol). The frame / sync / 0x92 codecs are in
               push_codec.py; the stream stays off because a client without a revision gets a
               fullSyncResponse and the app's full sync (sh2.e.d, 18 categories) is not traced.
  media        images and files (src/native/media.py). Flow per x41.a.a() (media_message_flow): V1
               (POST /r/talk/m/reqseq, the server creates the message) unless the configuration
               flag function.media.message.flow.v2.<type> is "Y" and determineMediaMessageFlow says
               V2 (encrypted upload to /r/talk/emi|emf/…, then an E2EE sendMessage whose seq is the
               same local id); reqseq / name = next_local_message_id(). Files ask the VIDEO flow
               (kk8.h0.b()) and are sent in flow V2 only.

Other TalkService calls used here (unsendMessage, sendChatChecked, E2EE key calls,
determineMediaMessageFlow, acquireEncryptedAccessToken) have the same argument ids as the Mac app
(jm8.* in classes14.dex).
"""

from __future__ import annotations

import contextlib
import random
import re
import threading
import time

import httpx

from ..common import token_store
from ..common.filelock import lock_exclusive, unlock
from ..native import structs as ST
from ..native.client import I32_MAX, E2EEPolicy, NativeClient
from ..native.media import java_hash_order, java_hashmap_order, java_list_hash
from ..native.transport import NativeError, NativeTransport, _s
from . import compact as CP
from . import config
from .e2ee import AndroidE2EE, OwnKeyMissing
from .local_store import AndroidLocalStore, local_file
from .settings import FLOW_FIELDS, FLOW_KEYS, AndroidAccountState, AndroidDeviceState, device_file, state_file
from .transport import AndroidTransport

# jm8.se (jd13 jm8/se.java:6-12) mapped by ke8.i3.a (jd13 ke8/i3.java:57-76) from on3.f$b$a dbValue
PREDEFINED_REACTION_CODES = {"nice": 2, "love": 3, "fun": 4, "amazing": 5, "sad": 6, "omg": 7}
# jm8.rd (jd11 jm8/rd.java:6-10) and jm8.tg (jd11 jm8/tg.java:6-9)
MESSAGE_RELATION_FORWARD = 0
MESSAGE_RELATION_REPLY = 3
SERVICE_CODE_TALK = 1
SERVICE_CODE_SQUARE = 2
# jm8.s6 (jd5 jm8/s6.java:6-10), jm8.r6 (jd13 jm8/r6.java:6-10), ge8.a.c (jd13 ge8/a.java:31)
ANNOUNCEMENT_TYPES = {0: "message", 1: "note", 2: "channel"}
ANNOUNCEMENT_DELETE_PERMS = {0: "anyone", 1: "creator_only", 2: "no_one"}
ANNOUNCEMENT_EMPTY_CODES = (0, 5, 9, 10)  # ILLEGAL_ARGUMENT, NOT_FOUND, INVALID_MID, NOT_A_MEMBER

# jm8.nh
SYNC_REASON_UNKNOWN = 1                      # UNSURE
SYNC_REASON_INITIALIZATION = 2               # REGISTRATION (ew3.l.d, rh5.n.g, settings.d.d)
SYNC_REASON_FULL_SYNC = 4
SYNC_REASON_USER_INITIATED = 8               # USER_ACTION
CONTENT_TYPE_IMAGE = 1
BOX_COUNT = 100
PREVIOUS_COUNT = 100
READ_RANGE_BULK = 10                         # ij8.e.b(): readRangeSyncBulkSize default 10
CONTACTS_BULK = 100                          # nh5.c1 LimitConfiguration contactSyncBulkSize default
CHATS_BULK = 100                             # groupSyncBulkSize (zm3.n, full sync only; syncGroup sends 1)
LONG_MAX = 2 ** 63 - 1                       # ke8.z.v(null): endMessageId (MAX, MAX)
REQ_SEQ_MAX = 2147482647                     # wk8.n0: past this the counter restarts at 1
# Token refresh (qa0.p; defaults of the "retry*" prefs, qa0.p.java:157)
REFRESH_INITIAL_MS, REFRESH_MAX_MS, REFRESH_MULTIPLIER, REFRESH_JITTER = 1000, 60000, 1.5, 0.1
REFRESH_IO_LIMIT = 3                         # qa0.p.b()/d(): IOException count > 3 → throw
REFRESH_STEP_ATTEMPTS = 4                    # ours: the app has no limit for HTTP / Thrift errors
REFRESH_INVALID_REQUEST = 1000               # k75.g INVALID_REQUEST (RETRY_REQUIRED 1001)
# lh8.c / lh8.k.c(): d = {82, 84, 86, 88, 90} → refetch keys and resend; 87, 89, 98, 100 → plaintext;
# 99 → register the group key again; 83 and every other code → the send fails (see
# AndroidClient._handle_e2ee_error, which is what send_message uses; this object is only the summary
# and the per-message limit). max_attempts 3 is ours: the app sets no limit (kk8.e4.l passes i = 0).
ANDROID_E2EE_POLICY = E2EEPolicy(plain={87, 89, 98, 100}, renegotiate={82, 84, 86, 88, 90}, regroup={99},
                                 max_attempts=3)

# lh8.k / l41.a: codes that change the account-wide E2EE switches before the resend
E2EE_RETRY_ENCRYPT = 82                      # !lh8.c.b() → E2EE_ENABLE true, setEnableE2EE(true)
E2EE_SENDER_DISABLED = 87                    # E2EE_ENABLE false
E2EE_SENDER_NOT_ALLOWED = 89                 # setEnableE2EE(false): function.e2ee "N"
E2EE_RETRY_PLAIN = 98
E2EE_RECREATE_GROUP_KEY = 99
E2EE_GROUP_TOO_MANY_MEMBERS = 100
REFRESH_MEDIA_FLOW = 122                     # kk8.e4.l(): 98 / 122 delete the chat's media flow row
MEDIA_CONTENT_TYPES = {1, 2, 3, 14}

# UserSettingService bulkGetSetting after login (hg5.a FetchUserSettingsTask → vl2.i.c → xl2.i.c):
# the vl2.a key names of the three vl2.c providers xl2.i.a loads, in provider order — rh8.a (17
# keys, in its list order), cl5.a (premium.appicon), premiumfont.data.repository.c
# (premium.appfont.fontid: ra0.c.getPhase() is RELEASE, not RC, so not ".staging").
BULK_SETTING_KEYS = (
    "sticker.preview",                                   # ce7.a.a
    "googleassistant.sync.address.book",                 # xt0.d.a
    "googleassistant.recommendation.sync.shown",         # xt0.d.b
    "theme.currentid",                                   # ud8.p.i
    "chat.effect.enabled",                               # g52.f.a
    "chat.swipetoreply.enabled",                         # z68.w.a
    "chat.autobackup.frequency",                         # wa8.a.a
    "chat.silentmessage",                                # kb8.t0.r
    "account.login.emailpassword.allowed",               # xa8.b.a
    "account.login.channel.twofactor.forced",            # xa8.b.b
    "chat.scrollpreview.enabled",                        # kb8.v.r
    "sticker.keyboard.order",                            # yd7.c.a
    "sticon.keyboard.order",                             # yd7.c.b
    "hometab.effect.enabled",                            # pq2.q.a
    "chat.ai.talk.suggestions.communication.agreement",  # c31.g.b
    "chat.calendarhyperlink.enabled",                    # jv0.a.a
    "calendar.scheduling.agent.enabled",                 # jv0.a.b
    "premium.appicon",                                   # cl5.a.a
    "premium.appfont.fontid",                            # premiumfont a.C0173a.d
)
BULK_SETTING_CHUNK = 32                      # xl2.i.a(): mm8.d0.Q(keys, 32), one call per chunk
SETTING_VALUE_FIELDS = set(range(1, 14))     # a95.p union: booleanValue 1 … i32ListValue 13


# cg5.b.a: TalkException codes that make a secondary device wipe itself (AUTHENTICATION_FAILED 1,
# NOT_AVAILABLE_USER 7, NOT_AUTHORIZED_DEVICE 8; jm8.l9)
FORCE_LOGOUT_CODES = (1, 7, 8)


class MediaFlowError(RuntimeError):
    """determineMediaMessageFlow failed: the app fails the message (pk8.g), no fallback to V1."""


class EncryptionRequired(RuntimeError):
    """A message that must go encrypted (flow V2 media: its key material is in it) could not be."""


def bulk_setting_chunks(keys=BULK_SETTING_KEYS) -> list[list[str]]:
    """The keys in the order bulkGetSetting writes them: xl2.i.a puts the names into a HashSet<String>
    (its iteration order), xl2.i.a() cuts that into lists of 32 (mm8.d0.Q), and xl2.d0.a() adds one
    a95.e{keyName} per name to a new HashSet<a95.e>, written in its iteration order;
    a95.e.hashCode() = ArrayList[true, keyName, false].hashCode() (ns not set)."""
    ordered = java_hashmap_order(list(keys))
    chunks = [ordered[i:i + BULK_SETTING_CHUNK] for i in range(0, len(ordered), BULK_SETTING_CHUNK)]
    return [java_hash_order(c, lambda k: java_list_hash([True, k, False])) for c in chunks]


def bulk_setting_errors(chunk: list[str], values: dict) -> list[str]:
    """xl2.c0 + xl2.i.g(): a key fails when its a95.g union is the error (2), or its response has no
    known value type ("Unknown ValueType"); keys missing from the answer are not errors."""
    bad = []
    for key, g in (values or {}).items():
        k = _s(key)
        if not isinstance(g, dict) or 1 not in g:
            bad.append(k)
            continue
        m = (g.get(1) or {}).get(1) if isinstance(g.get(1), dict) else None
        p = m.get(1) if isinstance(m, dict) else None
        if not (isinstance(p, dict) and SETTING_VALUE_FIELDS & set(p)):
            bad.append(k)
    return bad


NO_PUSH_STREAM = ("LINE for Android receives events on its HTTP/2 push stream (/PUSH/1/subs); it has no "
                  "getLastOpRevision and no /SYNC4 long poll (its op revision is local, gk8.a); listen() "
                  "runs that stream when enabled (src/android/push.py), and a full sync is not traced.")
USER_TYPE_BOT = 2                            # p97.a7: USER 1, BOT 2
HISTORY_OFF = ("reading chat history is switched off for LINE for Android: the app never asks the "
               "server for a chat's messages when a chat is opened, scrolled or searched (it reads its "
               "local database, filled by the push stream and its server-triggered full sync, neither of "
               "which is implemented here); getPreviousMessagesV2WithRequest only runs in its full sync / "
               "repair / backup restore")
NO_FULL_SYNC = ("LINE for Android calls {api} only during a server-triggered FULL_SYNC (or a manual "
                "repair), never in normal use{extra}, so {feature} is switched off on the Android platform.")

# wk8.n0.a: the in-process value (static int a = -1), per counters file and account.
_REQ_SEQ: dict[tuple[str, str], int] = {}
_REQ_SEQ_LOCK = threading.Lock()
_STARTED: set = set()                        # mids whose start (splash) ran in this process


def contact_from_v3(entry: dict) -> dict:
    """ContactEntryV3 (p97.r2, field ids) → the normalised contact shape of account/backend.py.

    r2: 1 targetUserMid, 2 userType, 3 targetProfileDetail, 4 friendDetail, 5 blockDetail,
        6 recommendationDetail, 7 notificationSettingEntry
    targetProfileDetail (p97.o6): 1 snapshotTimeMillis, 2 profileName, 3 picturePath,
        4 statusMessage {1 content, 2 meta}, 9 pictureStatus, 10 profileId, 11 hiddenFromList
    friendDetail (p97.e2, union): 1 user / 2 bot / 3 notFriend; user (p97.z6): 1 createdTime,
        3 overriddenName, 4 favoriteTime, 6 hidden
    blockDetail (union): 1 user / 2 bot (blocked) / 3 notBlocked
    """
    profile = entry.get(3) if isinstance(entry.get(3), dict) else {}
    status = profile.get(4)
    status = _s(status.get(1)) if isinstance(status, dict) else _s(status)
    friend = entry.get(4) if isinstance(entry.get(4), dict) else {}
    detail = friend.get(1) or friend.get(2)
    detail = detail if isinstance(detail, dict) else {}
    block = entry.get(5) if isinstance(entry.get(5), dict) else {}
    user_type = entry.get(2)
    out = {
        "mid": _s(entry.get(1)),
        "displayName": _s(profile.get(2)),
        "displayNameOverridden": _s(detail.get(3)) or None,
        "statusMessage": status or None,
        "picturePath": _s(profile.get(3)),
        "pictureStatus": _s(profile.get(9)),
        "userType": user_type,
        "capableBuddy": user_type == USER_TYPE_BOT,
        "isFriend": bool(friend) and 3 not in friend,
        "isBlocked": bool(block) and 3 not in block,
        "favoriteTime": detail.get(4),
        "hidden": detail.get(6),
        "contactStatus": contact_status(entry),
    }
    return {k: v for k, v in out.items() if v is not None}


def contact_status(entry: dict) -> str:
    """pn3.e.d from a ContactEntryV3 (contact/w.java:227, w.c): blockDetail user / bot →
    DELETED_BLOCKED when its deletedFromBlockList (3) is set, else BLOCKED (friend) or
    BLOCKED_RECOMMENDED; not blocked → FRIEND, RECOMMENDED (recommendationDetail field 1) or
    UNSPECIFIED. (UNREGISTERED is a mid missing from the response, see local "unregistered".)"""
    friend = entry.get(4) if isinstance(entry.get(4), dict) else {}
    block = entry.get(5) if isinstance(entry.get(5), dict) else {}
    rec = entry.get(6) if isinstance(entry.get(6), dict) else {}
    is_friend = 1 in friend or 2 in friend
    blocked = block.get(1) if 1 in block else block.get(2) if 2 in block else None
    if blocked is not None:
        if isinstance(blocked, dict) and blocked.get(3):
            return "DELETED_BLOCKED"
        return "BLOCKED" if is_friend else "BLOCKED_RECOMMENDED"
    if is_friend:
        return "FRIEND"
    if 1 in rec:
        return "RECOMMENDED"
    return "UNSPECIFIED"


class RefreshBusy(NativeError):
    """Another process is refreshing the shared login's token."""


# d26.b.d (jd13 d26/b.java:10): LINE's own emoji / sticon characters (private-use planes, not Unicode
# emoji). A note comment containing one is sent with contentsList [{"categoryId": "emoji"}] instead of
# "text" (jd8 zz3/a.java:153-157, 171-176).
_LINE_EMOJI = re.compile("[\U000FE000-\U000FE004\U000FE006\U000FE007\U000FE02A\U000FE4F2"
                         "\U00100000-\U001000FF]|[\U00100100-\U0010FFFE]{2}.*?\U0010FFFF")


class AndroidClient(NativeClient):
    platform = "android"
    # No single syncReason: every read passes the app's value for that call (module doc). The base
    # class reads that would use this attribute are all overridden below.
    sync_reason = None
    e2ee_policy = ANDROID_E2EE_POLICY
    e2ee_cls = AndroidE2EE                        # persistent negotiation / keys (lh8.h0)
    proactive_refresh = True
    refresh_on_401 = False
    refresh_sends_access_token = True
    report_refreshed_token = True

    def __init__(self, access_token: str, mid: str | None = None, *, transport: NativeTransport | None = None,
                 **kw):
        if not mid:
            # NativeClient would ask getProfile for it; the app keeps its own mid locally and has no
            # user action behind such a call (getProfile UNSURE only runs in background tasks).
            raise ValueError("LINE for Android needs the account's mid (saved at login); log in again")
        t = transport or AndroidTransport(device=config.ANDROID_TABLET)
        self._refreshing = threading.RLock()          # qa0.p.j(): one refresh job at a time
        self._refresh_requested_for: str | None = None
        self._refresh_backoff_ms = 0                  # last backoff between rounds (qa0.p.f)
        self._sleep = time.sleep
        t.on_refresh_required = self._on_refresh_required
        v3 = kw.get("token_v3") or {}
        rt = kw.get("refresh_token") or v3.get("refreshToken")
        if rt and v3.get("refreshInvalidFor") == rt:  # errorCode 1000 earlier: V3 credential dropped
            kw["refresh_token"] = None
            kw["token_v3"] = {k: v for k, v in v3.items() if k != "refreshToken"}
        super().__init__(access_token, mid, transport=t, **kw)
        # ours: several MCP servers (one per Claude session) share the saved login
        rec = token_store.load(self.device.tokens_file)
        self._shared = bool(access_token) and rec.get("auth_token") == access_token
        self._login_at = rec.get("login_at")
        self._tokens_stat = None

    # ── saved login shared by several processes (the app is one process) ──

    def saved_state(self) -> str:
        """The saved login against this client's: "same", "refreshed" (same login, newer token), or
        "other" (logged out, or logged in again)."""
        if not self._shared:
            return "same"
        rec = token_store.load(self.device.tokens_file)
        if rec.get("auth_token") == self.access_token:
            return "same"
        if rec.get("auth_token") and rec.get("mid") == self.mid and rec.get("login_at") == self._login_at:
            return "refreshed"
        return "other"

    def adopt_saved_token(self) -> bool:
        """Take over a token that another process has refreshed; True when it did."""
        if not self._shared:
            return False
        try:
            st = self.device.tokens_file.stat()
        except OSError:
            return False
        if (st.st_mtime_ns, st.st_ino) == self._tokens_stat:
            return False
        state = self.saved_state()
        self._tokens_stat = (st.st_mtime_ns, st.st_ino)
        if state != "refreshed":
            return False
        rec = token_store.load(self.device.tokens_file)
        self.access_token = rec["auth_token"]
        self.refresh_token = rec.get("refresh_token") or self.refresh_token
        self.token_v3 = dict(rec.get("token_v3") or {})
        self.token_saved_at = rec.get("saved_at") or self.token_saved_at
        self._refresh_backoff_ms, self._refresh_retry_at, self._refresh_requested_for = 0, 0.0, None
        return True

    @contextlib.contextmanager
    def _refresh_lock(self, wait_s: float):
        """One process refreshes at a time; RefreshBusy when another one still does after wait_s."""
        if not self._shared:
            yield
            return
        with open(self.device.tokens_file.with_name("android_refresh.lock"), "a", encoding="utf-8") as f:
            end = time.monotonic() + wait_s
            while True:
                try:
                    lock_exclusive(f, blocking=False)
                    break
                except OSError:
                    if time.monotonic() >= end:
                        raise RefreshBusy("refresh", message="another process is refreshing the token") from None
                    time.sleep(0.2)
            try:
                yield
            finally:
                unlock(f)

    # ── seq ──

    def _seq_key(self, name: str) -> str:
        return f"{getattr(self, 'mid', None) or '-'}:{name}"

    def _next_seq(self) -> int:
        """sendMessage / CA5 / ECA5 seq (and x-lai): the app passes its local chat_history row id
        (kk8.e4 constructor `super((int) iVar.a.longValue(), …)`; me8.a.d() insertWithOnConflict
        → rowid): from 1 on a fresh install, persistent, increasing. Difference: the app's rowid
        also advances for every received message (so its seqs have gaps); we only count sends.
        A value of the earlier shared counter ("reqSeq" before wk8.n0 was used) is continued so
        no seq is reused."""
        key, old, flag = self._seq_key("chatHistoryId"), self._seq_key("reqSeq"), self._seq_key("reqSeqN0")

        def step(data: dict) -> int:
            last = data.get(key)
            if last is None:
                prev = None if data.get(flag) else data.get(old)
                n = int(prev) + 1 if prev is not None else 1
            else:
                n = int(last) + 1
            if n > I32_MAX:                       # (int) cast of a rowid; never reached in practice
                n = 1
            data[key] = n
            return n
        return self.counters.update(step)

    def _send_message_seq(self) -> int:
        return self._next_seq()

    def next_local_message_id(self) -> int:
        """The same chat_history id counter, for callers that need the local message id (the OBS
        V1 upload's reqseq / name, h51.u: it is the message's local id, not wk8.n0)."""
        return self._next_seq()

    def _req_seq(self) -> int:
        """wk8.n0.a(): unsendMessage (kh1.i → X0) and sendChatChecked (tn3.e.d() → L0) seq."""
        key, flag = self._seq_key("reqSeq"), self._seq_key("reqSeqN0")
        mem = (str(self.counters.path), key)

        def step(data: dict) -> int:
            a = _REQ_SEQ.get(mem, -1)
            if a <= 0:                            # first use in this process
                a = int(data.get(key, 1)) + 1000
                data[key] = a
                data[flag] = True
            else:
                a += 1
                if a % 1000 == 0:
                    data[key] = a
            if a > REQ_SEQ_MAX:
                data[key] = 1
                a = 1
            _REQ_SEQ[mem] = a
            return a
        with _REQ_SEQ_LOCK:
            return self.counters.update(step)

    def _unsend_seq(self) -> int:
        return self._req_seq()

    def _chat_checked_seq(self) -> int:
        return self._req_seq()

    # ── calls / token refresh ──

    def _on_refresh_required(self, sent_token: str | None) -> None:
        """x-line-access-refresh-required → e0.l(token) → qa0.p.j(str): only when the request used
        the current token."""
        if sent_token and sent_token == self.access_token:
            self._refresh_requested_for = sent_token

    def _after_request(self, due: bool) -> None:
        requested = self._refresh_requested_for
        self._refresh_requested_for = None
        if due or (requested and requested == self.access_token and self.refresh_token
                   and time.time() >= self._refresh_retry_at):
            self._scheduled_refresh()

    def call(self, method: str, params: list | None = None, *, path: str | None = None, timeout: float = 30,
             _retried: bool = False):
        """TalkService call (or `path`). Past the refresh time the request still goes out with the
        current token and the refresh round runs right after it (qa0.f0.i()); 119 refreshes and
        retries once (m63.c)."""
        self.adopt_saved_token()
        due = not _retried and self._refresh_due()
        try:
            res = self.t.call(path or self.talk_path, method, params, headers=self._headers(), timeout=timeout)
        except NativeError as e:
            if not _retried and self._token_expired(e) and self._may_refresh():
                self._forced_refresh()
                return self.call(method, params, path=path, timeout=timeout, _retried=True)
            self._after_request(False)
            if (path or self.talk_path) == self.talk_path:
                self._maybe_force_logout(e)
            raise
        self._after_request(due)
        return res

    def _maybe_force_logout(self, e: NativeError) -> None:
        """A TalkException 1 / 7 / 8 on any legy call wipes a secondary device: the legacy clients'
        handleTalkException / handleTException (impl.d → maybeForceLogoutSecondaryDevice) and the
        db0.d clients' handler (m63.c.a: cg5.d.b(uh)) call cg5.e.b(uh), which on a SECONDARY device
        (qa0.e0.h()) launches cg5.a → cg5.b.a(): ActivityManager.clearApplicationUserData() — all
        local data, the process is killed. Here: this account's local state is deleted
        (AndroidPlatform.wipe_local) and the error is raised; the next start is "not logged in".
        The legacy clients also send getProfile(syncReason 1) right after launching the wipe
        (impl.d.retryAuthCheckByGetProfile, at most once per 60 s): that request races the wipe
        that kills the process, so it is not sent here (AUDIT_API_COVERAGE §8). Only TalkService
        answers (/S4 and the compact /CA5, /ECA5) are checked: the handlers test for jm8.uh
        (TalkException); Square, Shop, Channel and Relation errors are other exception types whose
        codes mean something else."""
        if self.saved_state() != "same":          # an old token of this process: the saved login is not at fault
            return
        if e.code in FORCE_LOGOUT_CODES and not getattr(self, "_wiped", False):
            self._wiped = True
            from .backend import AndroidPlatform
            try:
                AndroidPlatform.wipe_local(self.mid)
            except Exception:
                pass

    def _refresh_due(self) -> bool:
        """qa0.f0.i(): due at the local time the token was received + durationUntilRefreshInSec
        (gg5.f.g() at login, qa0.p.k() after a refresh); tokenIssueTimeEpochSec is not used."""
        if not self.refresh_token or time.time() < self._refresh_retry_at:
            return False
        v3 = self.token_v3
        due = v3.get("tokenRefreshTimeEpochSec")
        if due is None:
            dur = v3.get("durationUntilRefreshInSec")
            due = int(self.token_saved_at) + int(dur) if dur and self.token_saved_at else None
        return due is not None and time.time() >= int(due)

    def _retry_policy(self) -> tuple[float, float, float, float]:
        """RetryPolicy (k75.l / x85 refreshApiRetryPolicy) from the server, else the app's defaults."""
        p = self.token_v3.get("refreshApiRetryPolicy") or {}
        def num(k, default):
            v = p.get(k)
            return float(v) if isinstance(v, (int, float)) and v > 0 else default
        return (num("initialDelayInMillis", REFRESH_INITIAL_MS), num("maxDelayInMillis", REFRESH_MAX_MS),
                num("multiplier", REFRESH_MULTIPLIER),
                float(p["jitterRate"]) if isinstance(p.get("jitterRate"), (int, float)) and 0 <= p["jitterRate"] < 1
                else REFRESH_JITTER)

    def _backoff_ms(self, prev_ms: float) -> float:
        """qa0.p.f(h, prev): clamp((long)(prev × multiplier), initialDelay, maxDelay)."""
        initial, maximum, mult, _ = self._retry_policy()
        return float(min(max(int(prev_ms * mult), initial), maximum))

    def _jittered_s(self, ms: float) -> float:
        jitter = self._retry_policy()[3]
        return ms * random.uniform(1 - jitter, 1 + jitter) / 1000

    def _with_retry(self, fn, report: bool):
        """callRefreshApiWithRetry / callReportRefreshedTokenApiWithRetry (qa0.p.b() / d()):
        AccessTokenRefreshException 1000 → refresh: stop, report: give up (None); other
        TalkException / Thrift / HTTP status errors → back off and retry (not counted);
        IOException → counted, the 4th aborts. Unlike the app, at most REFRESH_STEP_ATTEMPTS."""
        prev, io = 0.0, 0
        for attempt in range(1, REFRESH_STEP_ATTEMPTS + 1):
            try:
                return fn()
            except NativeError as e:
                if getattr(e, "declared", e.status is None) and e.code == REFRESH_INVALID_REQUEST:
                    if report:
                        return None
                    self._drop_refresh_token()
                    raise
                if getattr(e, "local", False):   # refused locally (retry-after): bb0.e, an IOException
                    io += 1
                    if io > REFRESH_IO_LIMIT:
                        raise
                err = e
            except httpx.HTTPError as e:
                io += 1
                if io > REFRESH_IO_LIMIT:
                    raise
                err = e
            if attempt >= REFRESH_STEP_ATTEMPTS:
                raise err
            prev = self._backoff_ms(prev)
            self._sleep(self._jittered_s(prev))
        raise AssertionError("unreachable")

    def _drop_refresh_token(self) -> None:
        """abortRefreshByException with INVALID_REQUEST: the V3 credential is cleared (the app falls
        back to V1 tokens, which we do not have). Saved as refreshInvalidFor so a restart does not
        use it again; a new login brings a new refresh token."""
        bad = self.refresh_token
        self.refresh_token = None
        self.token_v3["refreshInvalidFor"] = bad
        if self.on_token_refresh:
            self.on_token_refresh({"refreshInvalidFor": bad})

    def _report_token(self, token: str):
        return self.t.call(self.device.token_refresh_path, "reportRefreshedAccessToken",
                           [[12, 1, [[11, 1, token]]]], headers={"x-line-access": token}, timeout=30)

    def renew_token(self, wait_s: float = 60) -> dict:
        """One refresh round, qa0.p.m():
             d(current)  reportRefreshedAccessToken(current token), with retries
             b(current)  refresh(refreshToken), x-line-access = the current (old) token, with retries
             o()         save (receipt time + durationUntilRefreshInSec, refreshToken kept when the
                         response has none, RetryPolicy stored)
             r() → c()   reportRefreshedAccessToken(new token) once, errors ignored
           Ours: nothing is sent when another process has refreshed meanwhile (its token is taken)."""
        if not self.refresh_token:
            raise NativeError("refresh", message="no usable refresh token; log in again")
        with self._refreshing, self._refresh_lock(wait_s):
            if self.adopt_saved_token():
                return dict(self.token_v3)
            if self.saved_state() == "other":
                raise NativeError("refresh", message="logged out or logged in again by another process")
            old = self.access_token
            self._with_retry(lambda: self._report_token(old), report=True)
            res = self._with_retry(lambda: self.t.call(
                self.device.token_refresh_path, "refresh", [[12, 1, [[11, 1, self.refresh_token]]]],
                headers={"x-line-access": old}, timeout=30), report=False)
            r = ST.struct(res, "RefreshAccessTokenResponse")
            if not r or not r.get("accessToken"):
                raise NativeError("refresh", message="no accessToken in refresh response")
            self.access_token = r["accessToken"]
            if r.get("refreshToken"):
                self.refresh_token = r["refreshToken"]
            dur = r.get("durationUntilRefreshInSec")
            update = {"accessToken": self.access_token, "refreshToken": self.refresh_token,
                      "durationUntilRefreshInSec": dur,
                      "tokenIssueTimeEpochSec": r.get("tokenIssueTimeEpochSec"),
                      "tokenRefreshTimeEpochSec": int(time.time()) + int(dur) if dur else None}
            policy = r.get("retryPolicy")
            if isinstance(policy, dict) and policy:
                update["refreshApiRetryPolicy"] = {"initialDelayInMillis": policy.get(1),
                                                   "maxDelayInMillis": policy.get(2),
                                                   "multiplier": policy.get(3), "jitterRate": policy.get(4)}
            self.token_v3.update(update)
            if self.on_token_refresh:
                self.on_token_refresh(dict(self.token_v3))
            try:
                self._report_token(self.access_token)
            except (NativeError, httpx.HTTPError):
                pass
            return r

    def _may_refresh(self) -> bool:
        return bool(self.refresh_token) and time.time() >= self._refresh_retry_at

    def _forced_refresh(self) -> None:
        """119 MUST_REFRESH_V3_TOKEN (m63.c: refresh, then the call once more). A failed round
        sets the same backoff as a scheduled one, so a token that keeps failing is not refreshed
        again on every call."""
        self._refresh_requested_for = None
        try:
            self.renew_token()
        except (NativeError, httpx.HTTPError):
            self._refresh_backoff_ms = self._backoff_ms(self._refresh_backoff_ms)
            self._refresh_retry_at = time.time() + self._jittered_s(self._refresh_backoff_ms)
            raise
        self._refresh_backoff_ms, self._refresh_retry_at = 0, 0.0

    def _scheduled_refresh(self) -> None:
        """A due / requested refresh after a request. A failed round keeps the credential
        (abortRefreshByException) and the next round waits for the next backoff step, so there is
        never more than one round per backoff interval."""
        if not self._refreshing.acquire(blocking=False):
            return
        try:
            self.renew_token(wait_s=0)
        except RefreshBusy:
            pass                                  # the next call takes its token
        except (NativeError, httpx.HTTPError):
            self._refresh_backoff_ms = self._backoff_ms(self._refresh_backoff_ms)
            self._refresh_retry_at = time.time() + self._jittered_s(self._refresh_backoff_ms)
        else:
            self._refresh_backoff_ms, self._refresh_retry_at = 0, 0.0
        finally:
            self._refreshing.release()

    # ── ShopService (/TSHOP4) ──

    OWNED_PAGE = 100

    def shop_region_code(self) -> str:
        """The `country` of the shop locale: the account's own profile regionCode (x97/a.java:67-69,
        l2(r0.a(null), getProfile().d); gw3/a.java:108 names d "regionCode"), from the local profile
        the app reads, else the getProfile answer of this run. The APK does not say what the app
        sends while no profile is stored; "" here."""
        prof = self.local.profile() or {}
        return str(prof.get("regionCode") or self.profile_region_code or "")

    def get_owned_product_summaries(self, product_type: str = "stickershop") -> list[dict]:
        """ShopService getOwnedProductSummaries.

        Settled from LINE for Android 26.19.0 (paths under the jadx dirs jd1..jd14):
        - Path and protocol: /TSHOP4 (jd13 ua0/a.java:18 UNIFIED_SHOP, vk8/k.java:61-64 SHOP) with
          TCompact (vk8/i0.java:181-183 builds y97.q on createTCompactProtocol), the protocol
          self.call() already uses: no change needed.
        - Arguments are flat, not wrapped in a request struct: jd8 y97/j0.java:18-21, 96-105 write
          {2 shopId string, 3 offset i32, 4 limit i32, 5 locale struct}; y97/q.java:12-21.
          shopId is the product type string ("stickershop", yb7/b.java:297 via x06/f.java:1438-1466).
        - Locale l2 {1 language string, 2 country string} (jd13 im8/l2.java:14-15); x97/a.java:67-69:
          language = jp.naver.line.android.util.r0.a(null) (r0.java: country TW → zh_TW, CN → zh_CN,
          zh+HK → zh_HK, pt and es_ES → Locale.toString(), else the bare language; see
          config.shop_language), country = getProfile().regionCode (shop_region_code).
        - Limit 100 (jd10 yb7/b.java:303 uy5.d(size, 100)); the next offset is the number of items
          received so far (yb7/b.java:303-308 `size += arrayList3.size()`), not the answered offset.
        - Another page while totalSize - answer.offset > limit (x06/f.java:1459-1465: i3 = a3.b
          offset, i2 = a3.c totalSize, b2 = limit; yb7/b.java:309 z5 = bVarG.d).
        - Answer a3 (im8/a3.java:17-19): {1 list<ProductSummary>, 2 i32 offset, 3 i32 totalSize};
          the call result is field 0 (y97/k0).
        - ProductSummary y2 (im8/y2.java:36-48): 1 string id, 11 string name, 21 i64 latestVersion,
          32 bool grantedByDefault, 93 struct productTypeSummary (union, im8/c3.java:16: 1 =
          stickerSummary), 94 i64 validUntil, 97 i32 availability; stickerSummary q4
          (im8/q4.java:22-30): 3 string stickerHash, 5 i32 stickerResourceType, 9 i32 stickerSize.
        Not settled by the APK: what the app sends as country while no profile is stored, and
        any guard against a server that never advances (the loop here stops on an empty page or
        after 100 pages).
        Returns package_id / name / version / hash / resource_type / granted_by_default / valid_until /
        availability, in the server's order."""
        out: list[dict] = []
        offset = 0
        language, region = config.shop_language(), self.shop_region_code()
        for _ in range(100):
            res = self.call("getOwnedProductSummaries",
                            [[11, 2, product_type], [8, 3, offset], [8, 4, self.OWNED_PAGE],
                             [12, 5, [[11, 1, language], [11, 2, region]]]], path=config.SHOP_PATH) or {}
            items = res.get(1) or []
            for it in items:
                if not isinstance(it, dict) or not _s(it.get(1)):
                    continue
                summary = it.get(93)
                st = (summary.get(1) if isinstance(summary, dict) else None) or {}
                out.append({"package_id": _s(it.get(1)), "name": _s(it.get(11)), "version": it.get(21),
                            "hash": _s(st.get(3)) or "", "resource_type": st.get(5),
                            "granted_by_default": bool(it.get(32)), "valid_until": it.get(94),
                            "availability": it.get(97)})
            answered, total = res.get(2) or 0, res.get(3) or 0
            if not items or total - answered <= self.OWNED_PAGE:
                break
            offset += len(items)
        return out

    # ── RelationService (/RE4) ──

    def relation(self, method: str, request: list):
        return self.call(method, [[12, 1, request]], path=config.RELATION_PATH)

    def get_user_friend_ids(self, max_pages: int = 100, *, full_sync: bool = False) -> list[str]:
        """getUserFriendIds as pm3.t0: first page an empty request, then {1: pageToken}; blockStatus
        is never set. Only the app's full contact sync calls it (contact.c$f$e → wn3.h.d), so it
        refuses unless full_sync=True."""
        if not full_sync:
            raise NotImplementedError(NO_FULL_SYNC.format(api="getUserFriendIds", extra="",
                                                          feature="listing all friends"))
        mids: list[str] = []
        token = None
        for _ in range(max_pages):
            res = self.relation("getUserFriendIds", [[11, 1, token]] if token else []) or {}
            mids += [_s(m) for m in res.get(1) or []]
            token = _s(res.get(2))
            if not token:
                break
        return list(dict.fromkeys(mids))

    def get_all_contact_ids(self) -> list[str]:
        raise NotImplementedError(NO_FULL_SYNC.format(api="getUserFriendIds (it has no getAllContactIds)",
                                                      extra="", feature="listing all friends"))

    def get_contacts_v3(self, mids: list[str], check_user_status_strictly: bool = False,
                        sync_reason: int = SYNC_REASON_USER_INITIATED) -> dict[str, dict]:
        """mid → raw ContactEntryV3 (field ids). getContactsV3 as the chat screen asks for it
        (re8.b → J0(set, USER_ACTION, false)): syncReason 8; the group member list passes 1
        (xm3.d.m(): jn3.a.UNSURE). checkUserStatusStrictly false (only AUTO_REPAIR /
        MANUAL_REPAIR / INITIALIZATION set it), at most 100 per call. Field 3 is always written
        (p97.t2). check_user_status_strictly is ignored."""
        out: dict[str, dict] = {}
        mids = list(dict.fromkeys(m for m in mids if m))
        for i in range(0, len(mids), CONTACTS_BULK):
            chunk = mids[i:i + CONTACTS_BULK]
            req = [[15, 1, [12, [[[11, 1, m]] for m in chunk]]], [8, 2, int(sync_reason)],
                   [2, 3, False]]
            res = self.relation("getContactsV3", req) or {}
            out.update({_s(e.get(1)): e for e in res.get(1) or [] if isinstance(e, dict) and e.get(1)})
        return out

    def get_contacts(self, mids: list[str], sync_reason: int = SYNC_REASON_USER_INITIATED) -> dict[str, dict]:
        return {mid: contact_from_v3(e) for mid, e in self.get_contacts_v3(mids, sync_reason=sync_reason).items()}

    # ── TalkService reads ──

    def get_profile(self, sync_reason: int = SYNC_REASON_UNKNOWN) -> dict:
        """TalkService getProfile (/S4, impl.w2; ew3.i uses r0.d(), the NORMAL client) with syncReason
        1: dw3.b.f has no USER_ACTION, the background / settings callers (vi8.a, bb8.e0, sb8.g,
        impl.d) send UNKNOWN. The post-login sync passes 2 (hg5.g: REGISTRATION → INITIALIZATION)."""
        return ST.struct(self.call("getProfile", [[8, 1, int(sync_reason)]]), "Profile")

    # ── after login (UserDataRepository.saveUserCredentialsAndSynchronizeUserData, gg5.m) ──

    @property
    def local(self) -> AndroidLocalStore:
        """android_local.json for this account (local_store.py)."""
        if getattr(self, "_local", None) is None or self._local.mid != self.mid:
            self._local = AndroidLocalStore(local_file(self.device.tokens_file), self.mid)
        return self._local

    @property
    def state(self) -> AndroidAccountState:
        """android_configurations.json for this account (settings.py)."""
        if getattr(self, "_state", None) is None or self._state.mid != self.mid:
            self._state = AndroidAccountState(state_file(self.device.tokens_file), self.mid)
        return self._state

    def bulk_get_settings(self) -> dict:
        """UserSettingService bulkGetSetting on /US4 (xl2.a0 → ev2.f1: `c("bulkGetSetting", z85.b)`):
        args z85.b {2: a95.a {1: set<a95.e {1: keyName}>}} per chunk (bulk_setting_chunks); answer
        z85.c {0: a95.b {1: map<keyName, a95.g>}}. A failed call stops the remaining chunks
        (xl2.i.a() returns at the first eb0.a.b / eb0.a.d); any key answered with an error makes the
        whole task fail ("Failed to download settings", hg5.a rethrows it). Returns keyName → a95.g."""
        out: dict = {}
        for chunk in bulk_setting_chunks():
            req = [[14, 1, [12, [[[11, 1, k]] for k in chunk]]]]
            res = self.call("bulkGetSetting", [[12, 2, req]], path=config.USER_SETTING_PATH) or {}
            values = res.get(1) if isinstance(res, dict) else None
            values = values if isinstance(values, dict) else {}
            bad = bulk_setting_errors(chunk, values)
            if bad:
                raise NativeError("bulkGetSetting", message=f"Failed to download settings: {', '.join(sorted(bad))}")
            out.update({_s(k): v for k, v in values.items()})
        return out

    def get_configurations(self, sync_reason: int = SYNC_REASON_INITIALIZATION) -> dict:
        """TalkService getConfigurations (/S4: settings.d.loadInitialConfigurations → r0.d().k2(…);
        jm8.vj: 2 i64 revision, 3 regionOfUsim, 4 regionOfTelephone, 5 regionOfLocale, 6 carrier,
        7 i32 syncReason, all written). Values as settings.d.getRegions() / mj8.d.j() give them on a
        tablet without SIM:
          revision            the in-memory revision: 0 in a new process (init() never reads it back)
          regionOfUsim        getSimCountryIso() → "" (no SIM)
          regionOfTelephone   gw3.a.a() ? regionCode : "" — the local profile's phone number. The
                              getProfile mapping (ew3.l$a.a) stores REGION_CODE but no PHONE_NUMBER,
                              so on a tablet login the phone is empty → ""
          regionOfLocale      the system locale's country, upper case: from LINE_LOCALE
                              (config.locale_country: zh_TW → "TW")
          carrier             getSimOperator() → "" (no SIM)
        A non-empty configMap replaces the in-memory configuration and is stored key by key; an
        empty one changes nothing (settings.py)."""
        res = self.call("getConfigurations", [[10, 2, int(self.state.revision)], [11, 3, ""], [11, 4, ""],
                                              [11, 5, config.locale_country()], [11, 6, ""],
                                              [8, 7, int(sync_reason)]])
        conf = ST.struct(res, "Configurations") or {}
        cmap = {_s(k): _s(v) for k, v in (conf.get("configMap") or {}).items()}
        self.state.apply_configurations(conf.get("revision"), cmap)
        return {"revision": conf.get("revision"), "configMap": cmap}

    def get_settings(self, sync_reason: int = SYNC_REASON_INITIALIZATION) -> dict:
        """TalkService getSettings (/S4: rh5.n.a = r0.d(); rh5.q → B2(n.g(e)), impl.b3, jm8.zl
        {1: i32 syncReason}); REGISTRATION → INITIALIZATION 2 (rh5.n$i.b). rh5.n.j() then applies
        every attribute; E2EE_ENABLE (case 23) takes Settings.e2eeEnable (field 61, false when not
        set). Returns the raw Settings (field ids)."""
        res = self.call("getSettings", [[8, 1, int(sync_reason)]])
        res = res if isinstance(res, dict) else {}
        self.state.set_e2ee_enable(bool(res.get(61)))
        return res

    @property
    def device_state(self) -> AndroidDeviceState:
        """android_device.json (settings.py): ANDROID_ID and the notifyRegistrationComplete retry flag."""
        if getattr(self, "_device_state", None) is None:
            self._device_state = AndroidDeviceState(device_file(self.device.tokens_file))
        return self._device_state

    def notify_registration_complete(self) -> bool:
        """TalkService notifyRegistrationComplete on /S4 (r0.d() = NORMAL; LegacyTalkServiceClientImpl
        .r2() → jm8.vh.H: args jm8.pm {2 udidHash, 3 applicationTypeWithExtensions}, both strings,
        written when not null):
          udidHash                       mj8.d.e(ctx) = MD5 hex of ANDROID_ID (settings.py)
          applicationTypeWithExtensions  mj8.d.i(ctx) = the X-Line-Application value (deviceType \t
                                         version \t "Android OS" \t release + mj8.d.g(), which is ""
                                         without a "tracking-id" resource — none in this APK)
        Asynchronous in the app (f3.a.recv_notifyRegistrationComplete with callback pl8.c): a
        failure sets RETRY_NOTIFY_REGISTRATION_COMPLETE and changes nothing else, a success
        removes it. Returns True on success; never raises."""
        try:
            self.call("notifyRegistrationComplete", [[11, 2, self.device_state.udid_hash()],
                                                     [11, 3, self.device.app_name()]])
        except (NativeError, httpx.HTTPError, OSError):
            self.device_state.set_retry_notify_registration_complete(True)
            return False
        self.device_state.set_retry_notify_registration_complete(False)
        return True

    def startup(self) -> dict:
        """What the app sends on a start with a saved login before anything else: the splash task
        (com.linecorp.line.splash.d, logged in: sd8.a.e() && d.f()) resends notifyRegistrationComplete
        while RETRY_NOTIFY_REGISTRATION_COMPLETE is set (and notifyInstalled while
        RETRY_NOTIFY_INSTALLED is set, which only the primary registration sets: never here).
        The app's other start-up work (conn-info download, dark theme / SmartCh workers) is not
        reproduced: this client covers only what the MCP tools use."""
        out: dict = {}
        if self.mid in _STARTED:                       # once per process, as the splash screen
            return out
        _STARTED.add(self.mid)
        if self.device_state.retry_notify_registration_complete:
            out["notifyRegistrationComplete"] = "ok" if self.notify_registration_complete() else "failed (retry kept)"
        return out

    def post_login_sync(self) -> dict:
        """The tasks of gg5.m (jd10 gg5/m.java:113) in order, then y95.q's first request:
          1 hg5.g  getProfile(2). fw3.a.l() returns a failure as dw3.b.e.a and hg5.g ignores it, so a
                   failed getProfile does not stop the flow.
          2 hg5.d  saves the key chain: local only (done by the QR login).
          3 hg5.a  bulkGetSetting (/US4).                     any failure → Failure, stop
          4 hg5.b  getConfigurations(revision 0, …, 2), only while no configuration was ever loaded
                   (nh5.o2.a, true until settings.d has a map: a fresh install).  failure → Failure, stop
          5 hg5.e  getSettings(2).                            failure → Failure
          6–8      hg5.f (note group home), hg5.h (Square user events), hg5.i (sticker / sticon /
                   subscription) and y95.q's later steps (LAN, theme, auto backup, WorkManager jobs)
                   are not sent: this client covers only what the MCP tools use.
        gg5.n turns any exception into eg5.b.a ("Failure") and nothing after it runs. After the
        last task cVar.g() / cVar.f() → y95.q.b(ctx, SecondaryDeviceLogin), whose coroutine starts
        with notifyRegistrationComplete (notify_registration_complete; then the push stream is
        reconnected, cb0.k, which listen() does here when it is called)."""
        out: dict = {"result": "Success", "steps": []}

        def fail(step, e):
            out.update({"result": "Failure", "failed_at": step, "error": str(e)})
            out["steps"].append((step, "failed"))
            return out
        try:
            prof = self.get_profile(SYNC_REASON_INITIALIZATION) or {}
            self.profile_region_code = prof.get("regionCode")
            if prof.get("mid"):
                self.local.save_profile(prof)          # ew3.l$a.a: the local profile the app reads
            out["steps"].append(("getProfile", "ok"))
        except (NativeError, httpx.HTTPError) as e:
            out["steps"].append(("getProfile", f"failed, ignored like hg5.g: {e}"))
        try:
            self.bulk_get_settings()                    # values unused here: only the errors count
            out["steps"].append(("bulkGetSetting", "ok"))
        except (NativeError, httpx.HTTPError) as e:
            return fail("bulkGetSetting", e)
        if not self.state.loaded:
            try:
                self.get_configurations(SYNC_REASON_INITIALIZATION)
                out["steps"].append(("getConfigurations", "ok"))
            except (NativeError, httpx.HTTPError) as e:
                return fail("getConfigurations", e)
        else:
            out["steps"].append(("getConfigurations", "skipped: a configuration is already loaded (o2.a false)"))
        try:
            self.get_settings(SYNC_REASON_INITIALIZATION)
            out["steps"].append(("getSettings", "ok"))
        except (NativeError, httpx.HTTPError) as e:
            return fail("getSettings", e)
        # all tasks done: cVar.g() / cVar.f() → y95.q.b(ctx, SecondaryDeviceLogin) → its coroutine
        # starts with notifyRegistrationComplete (asynchronous; a failure only sets the retry flag)
        _STARTED.add(self.mid)
        ok = self.notify_registration_complete()
        out["steps"].append(("notifyRegistrationComplete", "ok" if ok else "failed (retried at the next start)"))
        return out

    # ── E2EE switch / media flow (lh8.c.b(), x41.a.a()) ──

    def e2ee_send_enabled(self) -> bool:
        """lh8.c.b(): generalkv E2EE_ENABLE and function.e2ee == "Y" (both default false), and
        our E2EE keys are loaded."""
        return (bool(self.e2ee) and not getattr(self.e2ee, "own_key_dropped", False)
                and self.state.e2ee_send_enabled())

    def media_message_flow(self, chat_mid: str, content_type: int = 1) -> int:
        """x41.a.a(type, chatMid): V1 (1) unless function.media.message.flow.v2.<type> is "Y" and the
        chat is not a Square chat; then the cached row if it has not expired, else
        determineMediaMessageFlow({1 chatMid}) on /S4, stored with expiresAt = now +
        cacheTtlMillis. flowMap keys are ContentType (IMAGE 1, VIDEO 2, AUDIO 3, FILE 14), values
        V1 1 / V2 2; a missing or unknown value is V1 (y41.b.a.a()). A failed query deletes the row
        and fails the message (MediaFlowError): no fallback to V1."""
        if not self.state.flag(FLOW_KEYS[content_type]) or chat_mid[:1] not in ("u", "c", "r"):
            return 1
        now_ms = int(time.time() * 1000)
        row = self.state.media_flow(chat_mid, now_ms)
        if row is not None:
            return int(row.get(FLOW_FIELDS[content_type]) or 1)
        try:
            res = self.determine_media_message_flow(chat_mid)
        except (NativeError, httpx.HTTPError) as e:
            self.state.delete_media_flow(chat_mid)
            raise MediaFlowError(f"determineMediaMessageFlow failed ({e}); the app fails the message here") from None
        if not isinstance(res, dict):
            self.state.delete_media_flow(chat_mid)
            raise MediaFlowError("determineMediaMessageFlow returned nothing; the app fails the message here")
        fmap = res.get("flowMap") or {}
        flows = {name: (fmap.get(ct) if fmap.get(ct) in (1, 2) else 1) for ct, name in FLOW_FIELDS.items()}
        self.state.save_media_flow(chat_mid, flows, now_ms + int(res.get("cacheTtlMillis") or 0))
        return flows[FLOW_FIELDS[content_type]]

    def send_mute_metadata(self) -> dict:
        """jk8.m1.a(bVar, ne8.f.NONE) for a message sent normally (not "send silently"):
          xv1.e.a()  PREMIUM when function.premium.common.service and function.premium.common.
                     mute_message are both "Y" (nh5.l1: k1.c0() / k1.W()); LAB when
                     function.lab.silent_message is "Y" (nh5.y0.l()); NONE otherwise
          PREMIUM    PREMIUM_MUTE_MESSAGE String.valueOf(false), then NOTIFICATION_DISABLED
                     String.valueOf(NONE.toMetaDataValue() = null) = "null"
          LAB / NONE NOTIFICATION_DISABLED "null"
        kk8.e4.k() drops only null / "" values, so "null" goes out in contentMetadata."""
        meta = {}
        if self.state.flag("function.premium.common.service") and self.state.flag("function.premium.common.mute_message"):
            meta["PREMIUM_MUTE_MESSAGE"] = "false"
        meta["NOTIFICATION_DISABLED"] = "null"
        return meta

    def file_extension_whitelist(self) -> str:
        """function.file.extension.whitelist of the in-memory configuration (nh5.p2.a(): default "")."""
        return self.state.current.get("function.file.extension.whitelist", "") or ""

    def video_transcoding_policy(self) -> str | None:
        """function.video.transcoding.policy of the in-memory configuration (settings.d:206 →
        v97.b.a(); a missing key gives the empty map, i.e. l97.a's defaults)."""
        return self.state.current.get("function.video.transcoding.policy")

    def v2_media_refusal(self, chat_mid: str, content_type: int = 1) -> str | None:
        """Why a flow V2 media message could not go encrypted, as far as known before uploading
        (None = go on; the negotiation itself is checked again when the message is encrypted)."""
        if not self.e2ee:
            return "no E2EE keys are loaded for this account"
        if not self.state.e2ee_send_enabled():
            return ("E2EE is off for this account (lh8.c.b(): getSettings e2eeEnable and the server "
                    "configuration function.e2ee == \"Y\" are both needed)")
        cache = getattr(self.e2ee, "_negotiation", {})
        if chat_mid in cache:
            info = cache[chat_mid]
            if not info:
                return "the chat negotiated as not encrypted"
            if content_type not in (info.get("allowedTypes") or []):
                return f"the chat's E2EE negotiation does not allow content type {content_type}"
        return None

    def get_all_chat_mids(self, with_member=True, with_invited=True, *, full_sync: bool = False) -> dict:
        """zm3.d.h(Set, jn3.a) as SyncAllGroupsItem (xm3.d$f) calls it: two calls, {1 true, 2 false}
        then {1 false, 2 true}, syncReason FULL_SYNC 4 (yl3.f.M() only runs for FULL_SYNC /
        MANUAL_REPAIR). Refused unless full_sync=True; the arguments are ignored."""
        if not full_sync:
            raise NotImplementedError(NO_FULL_SYNC.format(api="getAllChatMids", extra="",
                                                          feature="listing all groups"))
        member = self.call("getAllChatMids", [[12, 1, [[2, 1, True], [2, 2, False]]],
                                              [8, 2, SYNC_REASON_FULL_SYNC]])
        invited = self.call("getAllChatMids", [[12, 1, [[2, 1, False], [2, 2, True]]],
                                               [8, 2, SYNC_REASON_FULL_SYNC]])
        a = ST.struct(member, "GetAllChatMidsResponse") or {}
        b = ST.struct(invited, "GetAllChatMidsResponse") or {}
        return {"memberChatMids": a.get("memberChatMids") or [], "invitedChatMids": b.get("invitedChatMids") or []}

    def get_chats(self, chat_mids: list[str], with_members=True, with_invitees=True) -> list[dict]:
        """getChats as GroupDataManager.syncGroup (zm3.d.i, zm3/d.java:597-625): one chat mid per
        call (`new la(u.i(str))`), withMembers true, withInvitees true, syncReason 8 (USER_ACTION).
        The app's USER_ACTION callers of syncGroup are group actions (acceptGroupInvitation,
        acceptGroupInvitationByTicket, inviteIntoGroup, updateFavoriteFlag: xm3.g / h / k0 / e1),
        none of which is implemented, so nothing here calls this on Android (AndroidBackend.groups
        reads the local store only). The arguments are ignored."""
        chats: list[dict] = []
        for mid in dict.fromkeys(m for m in chat_mids if m):
            res = self.call("getChats", [[12, 1, [[15, 1, [11, [mid]]], [2, 2, True], [2, 3, True]]],
                                         [8, 2, SYNC_REASON_USER_INITIATED]])
            chats += (ST.struct(res, "GetChatsResponse") or {}).get("chats") or []
        return chats

    def get_message_read_range(self, chat_mids: list[str]) -> list[dict]:
        """ij8.e.b(): at most readRangeSyncBulkSize (10) chat ids per call; opening a chat (z68.t)
        uses UNSURE → syncReason 1 (the app never sends 8 here)."""
        out: list[dict] = []
        mids = list(dict.fromkeys(m for m in chat_mids if m))
        for i in range(0, len(mids), READ_RANGE_BULK):
            res = self.call("getMessageReadRange", [[15, 2, [11, mids[i:i + READ_RANGE_BULK]]],
                                                    [8, 3, SYNC_REASON_UNKNOWN]])
            out += [ST.struct(r, "TMessageReadRange") for r in res or []]
        return out

    def get_message_boxes(self, count=None, unread_only=None, last_messages=None) -> list[dict]:
        """am3.b.e() is only reached from FULL_SYNC (th2.l, which also sends the local
        lastOpRevision we do not have), MANUAL_REPAIR, PREMIUM_BACKUP_RESTORE and an upgrade task
        (another request shape); there is no USER_ACTION caller. Not called."""
        raise NotImplementedError(NO_FULL_SYNC.format(
            api="getMessageBoxes", extra=" (on FULL_SYNC it also sends the local lastOpRevision, "
            "which we do not have)", feature="the chat list"))

    def get_previous_messages(self, chat_mid: str, end_delivered_time: int, end_message_id: int,
                              count: int = PREVIOUS_COUNT, with_read_count: bool = False) -> list[dict]:
        """Not called: the app's only caller of getPreviousMessagesV2WithRequest is ke8.b1, used by
        FULL_SYNC (4, with the local lastOpRevision we do not have), manual repair (6), premium
        backup restore (9) and an upgrade task (1); opening a chat or scrolling reads the local
        chat_history (AUDIT_USER_ACTIONS §0.1 / §2)."""
        raise NotImplementedError(HISTORY_OFF)

    def get_recent_messages(self, chat_mid: str, count: int = PREVIOUS_COUNT) -> list[dict]:
        raise NotImplementedError(HISTORY_OFF)

    @staticmethod
    def previous_anchor(message: dict) -> tuple[int, int]:
        """ke8.z.v(nd): (deliveredTime, id - 1) of the oldest message shown."""
        return int(message.get("deliveredTime") or 0), int(message["id"]) - 1

    # ── send ──

    def _build_message(self, to, text, content_type, metadata, reply_to, *,
                       forward_from: str | None = None) -> dict:
        """kk8.e4.k() (jd13 kk8/e4.java:1100-1182): new nd(from, to, toType null, id null, createdTime 0,
        deliveredTime 0, text, location, hasContent = IMAGE, contentType, metadata without empty values,
        …, sessionId 0, chunks null, reactions = empty list); reply (da1.b.f) or forward (jk8/o.java:149,
        jk8/p1.java:357): relatedMessageServiceCode (24, jm8.tg.TALK=1) / messageRelationType (22,
        jm8.rd.REPLY=3 or jm8.rd.FORWARD=0) / relatedMessageId (21). nd$a writes 5, 6, 14, 19 always,
        18 and 27 when not null."""
        meta = {k: v for k, v in (metadata or {}).items() if v not in (None, "")}
        if content_type == 7:
            # eh8.b.v(): STKPKGID, STKVER, STKID, [STKOPT], [STKHASH] in the caller's order, then the same
            # jk8.m1.a() as text
            meta = {**meta, **self.send_mute_metadata()}
        if content_type == 0:
            # jk8.p1 j1.t (text): eh8.b puts MENTION (L), REPLACE (V), STICON_OWNERSHIP (W), then
            # jk8.m1.a(): [PREMIUM_MUTE_MESSAGE "false"], NOTIFICATION_DISABLED "null". Only /S4
            # sendMessage carries metadata; the compact bodies (/CA5, /ECA5) have none.
            first = {k: meta.pop(k) for k in ("MENTION", "REPLACE", "STICON_OWNERSHIP") if k in meta}
            meta = {**first, **self.send_mute_metadata(), **meta}
            if text is not None:
                # kk8.e4.k(): EMTVER = le7.a.C0391a.e(text) version or null (null is dropped); the
                # compact /CA5 body carries it as F(emoticon version) (yk8.a.d())
                v = CP.text_emoticon_version(text)
                if v is None:
                    meta.pop("EMTVER", None)
                else:
                    meta["EMTVER"] = str(v)
        msg = {"from": self.mid, "to": to, "createdTime": 0, "deliveredTime": 0, "text": text,
               "hasContent": content_type == CONTENT_TYPE_IMAGE, "contentType": content_type,
               "contentMetadata": meta, "sessionId": 0, "reactions": []}
        if forward_from:
            # jd13 jk8/o.java:149, jd13 kk8/e4.java:1177-1181, jd11 jm8/rd.java:7, jd11 jm8/tg.java:8
            msg.update({"relatedMessageId": str(forward_from), "messageRelationType": MESSAGE_RELATION_FORWARD,
                        "relatedMessageServiceCode": SERVICE_CODE_TALK})
        elif reply_to:
            msg.update({"relatedMessageId": reply_to, "messageRelationType": MESSAGE_RELATION_REPLY,
                        "relatedMessageServiceCode": SERVICE_CODE_TALK})
        return msg

    def send_message(self, to: str, text: str | None = None, *, content_type: int = 0,
                     metadata: dict | None = None, reply_to: str | None = None, _plain: bool = False,
                     require_encrypted: bool = False, seq: int | None = None,
                     forward_from: str | None = None) -> dict:
        """kk8.e4 → LegacyTalkServiceClientImpl.S(seq, message): /CA5, /ECA5 or sendMessage on /S4
        (compact.classify, re-run for every attempt). Every attempt decides plain / encrypted as
        mk8.b.a() does (lh8.c.b() and the chat's stored state; `force` after 82/84/86/88/90). A
        failed send is handled by kk8.e4.l() → lh8.k.c() (_handle_e2ee_error), for plain and
        encrypted sends alike; each resend is a new kk8.e4 with the same local message (same seq,
        no query, lh8.k.f()). The app sets no limit on these resends (kk8.e4.l passes i = 0 every
        time); here a message is sent at most ANDROID_E2EE_POLICY.max_attempts (3) times.
        `seq`: the local message id already taken for this message (a V2 media message: kk8.e4 uses
        (int) iVar.a, the id its upload was named after); a new one otherwise.
        `forward_from`: source server message id for a forwarded message (sets relatedMessageId 21,
        messageRelationType 22 = FORWARD 0, relatedMessageServiceCode 24 = TALK 1; compact.classify
        routes any messageRelationType != None to /S4 sendMessage)."""
        if to[:1] in ("m", "t"):
            # kk8.e4: `if (!SquareChatUtils.b(to))` → LegacyTalkService; else u() → SquareService
            return self.send_square_message(to, text, content_type=content_type, metadata=metadata,
                                            reply_to=reply_to, seq=seq)
        msg = self._build_message(to, text, content_type, metadata, reply_to, forward_from=forward_from)
        policy = self.e2ee_policy
        seq = self._next_seq() if seq is None else int(seq)
        force, last_error = False, None
        for attempt in range(1, policy.max_attempts + 1):
            # mk8.b.a(): encrypted only when lh8.c.b() (E2EE_ENABLE and function.e2ee == "Y")
            if _plain or not self.e2ee_send_enabled():
                out = msg
            else:
                if force:
                    self.e2ee.negotiate(to, force=True)          # h0.s / h0.l
                out = self.e2ee.encrypt_message(msg)
            if require_encrypted and out is msg:
                if last_error is not None:
                    raise last_error                                   # the app would resend it plain
                raise EncryptionRequired("this message carries media key material and could not be encrypted "
                                         "(E2EE off, or the chat does not allow this content type); not sent")
            from .push import INFLIGHT_SENDS                 # kk8.p4: this attempt's entry (op 54)
            entry = INFLIGHT_SENDS.register(self.mid, seq, to)
            try:
                sent = self._send_routed(seq, out)
            except NativeError as e:
                INFLIGHT_SENDS.drop(self.mid, seq, entry)
                code = e.code
                if code in (E2EE_RETRY_PLAIN, REFRESH_MEDIA_FLOW):       # kk8.e4.l(), every message
                    self.state.delete_media_flow(to)
                if code == REFRESH_MEDIA_FLOW and content_type in MEDIA_CONTENT_TYPES:
                    raise                                              # media + 122: cache only, fails
                if attempt >= policy.max_attempts or _plain:
                    raise
                handled = self._handle_e2ee_error(code, to)
                if handled is None:
                    raise
                force, last_error = handled, e
                continue
            # kk8.e4.y(…, true): an op 54 (kk8.x) that claimed this entry first decides the outcome
            decision = INFLIGHT_SENDS.respond(self.mid, seq, entry)
            if decision is not None:
                kind, value, code = decision
                if kind == "resend" and attempt < policy.max_attempts and not _plain:
                    force, last_error = value, NativeError("sendMessage", code, "FAILED_SEND_MESSAGE (op 54)")
                    continue
                raise NativeError("sendMessage", code, "FAILED_SEND_MESSAGE (op 54): the server failed this "
                                  "message; the app marks it FAILED", declared=True)
            res = {**msg, **sent}
            # the compact reply has only id / createdTime: keep what this attempt really sent
            version = (out.get("contentMetadata") or {}).get("e2eeVersion") if out is not msg else None
            if version:
                res["contentMetadata"] = {**(res.get("contentMetadata") or {}), "e2eeVersion": version}
            return res
        raise AssertionError("unreachable")

    # ── Square chats (m… base chat, t… thread): SquareService on /SQ1 ──

    def square_my_member_mid(self, chat_mid: str) -> str:
        """nd.from of a Square message: jk8.p1.a() → SquareChatTableAdapterImpl.c(chatMid), the local
        square_chat.my_member_mid (SquareChatSchema.l). That column is yb6.a.myMemberId, written by
        u76.e5.f(SquareChatMember) = its squareMemberMid (field 1); for a chat that is not in the
        local table the app fetches it with GetRemoteSquareChatTask (t76.m.h → u76.v0 →
        SquareRemoteDataSourceImpl.getChat): getSquareChat {1 squareChatMid} on /SQ1, answer
        {1 squareChat, 2 squareChatMember, 3 squareChatStatus}; membershipState LEFT (2) deletes
        the chat (e5.f). The value is kept per chat (squareChats.myMemberMid).
        When to fetch (t76.m.h, bytecode via jadx -m fallback, classes11.dex): the local row
        (r0.a(chat)) is used as is only when it exists and both yb6.a.I (messageVisibility) and
        yb6.a.J (messageSearchableState) are non-null; otherwise getSquareChat runs, e5.a(squareChat),
        e5.e(member) if present, e5.g(status), and the row is read again. Those two columns come
        from SquareChat field 10 messageVisibility / 11 ableToSearchMessage, so the row here keeps
        whether the answer carried them."""
        row = dict(self.local.section("squareChats").get(chat_mid) or {})
        if row.get("myMemberMid") and row.get("hasVisibility") and row.get("hasSearchable"):
            return row["myMemberMid"]
        res = self.call("getSquareChat", [[12, 1, [[11, 1, chat_mid]]]], path=config.SQUARE_PATH) or {}
        chat = res.get(1) if isinstance(res, dict) else None
        chat = chat if isinstance(chat, dict) else {}
        member = res.get(2) if isinstance(res, dict) else None
        member = member if isinstance(member, dict) else {}
        mid, state = member.get(1), member.get(4)
        if not mid or state == 2:
            raise NativeError("getSquareChat", message="not a member of this Square chat (no SquareChatMember, "
                              "or membershipState LEFT): LINE for Android has no my_member_mid to send from")
        row.update({"myMemberMid": _s(mid), "hasVisibility": chat.get(10) is not None,
                    "hasSearchable": chat.get(11) is not None})
        self.local.put("squareChats", chat_mid, row)
        return row["myMemberMid"]

    def send_square_message(self, to: str, text: str | None = None, *, content_type: int = 0,
                            metadata: dict | None = None, reply_to: str | None = None,
                            seq: int | None = None) -> dict:
        """kk8.e4.u() → ObsoleteSquareChatMessageDomainBo.d (BASE chat, m…) → q66.g.e (t76.q0) →
        SendSquareMessageTask (u76.c4) → SquareRemoteDataSourceImpl.sendMessage: SquareService
        sendMessage on /SQ1 (TCompact, db0.d), args {1 request SendMessageRequest {1 reqSeq i32 =
        kk8.e4.f, the local message id; 2 squareChatMid; 3 SquareMessage {1 message, 3 fromType
        SQUARE (3), 4 squareMessageRevision 0}}}. The message is e4.k()'s nd (the same metadata as
        a talk text: MENTION, [PREMIUM_MUTE_MESSAGE], NOTIFICATION_DISABLED, EMTVER) rebuilt by
        toThriftMessage (from, to, text, hasContent, contentType, contentMetadata, sessionId, empty
        reactions); no E2EE (mk8.b is skipped for Square), no /CA5. Answer {1 createdSquareMessage
        {1 message}}; a SquareException fails the send (FailedSendSquareMessageEvent), no resend.
        SquareMessage is written by its StandardScheme (jd12 …/common/SquareMessage.java:72-97):
        1 message, 3 fromType, 4 squareMessageRevision (always), 5 state when set — every
        constructor runs SquareMessage(), which sets state = SENT (1) (:309-313).

        Thread chats (t…): ObsoleteSquareChatMessageDomainBo.e → u76.d4 (SendSquareMessageTask
        .sendThreadChatMessage): the local square_thread_chat row (wa6.a.select(threadChatId));
        none → m76.b(14) "Can't send a message due to no local thread chat."; else
        sendThreadMessage(params, row.baseChatId) → SquareService sendSquareThreadMessage
        {1 request {1 reqSeq, 2 chatMid = baseChatId, 3 threadMid, 4 threadMessage SquareMessage
        (no-arg constructor + message + fromType SQUARE: 1, 3, 4 = 0, 5 SENT)}}, answer
        {1 createdThreadMessage}. The message's from (jk8.p1.a → jk8.r1 → w86.j.e, fallback): the
        thread row → u76.r0.a(baseChatId), the LOCAL base chat row's myMemberId (no request);
        null when either is missing. The thread row comes from square_thread() (GetThreadChatTask,
        run when the thread screen opens).

        Replies: TextMessageSender (jd6 zy1/x.java:60) relation nh1.a(SquareChatUtils.b(chat) ?
        SQUARE (2) : TALK (1), the replied server id, REPLY (3)) (da1.b.f, jd13 da1/b.java:368)
        → e4.k nd 24 / 22 / 21 → ObsoleteSquareChatMessageDomainBo.a (fallback) r66.a → toThriftMessage
        U / S / T (relatedMessageServiceCode, messageRelationType, relatedMessageId)."""
        thread = None
        if to[:1] == "t":
            thread = self.square_thread(to)
            if thread is None:
                raise NativeError("sendSquareThreadMessage", 14, "Can't send a message due to no local "
                                  "thread chat.")
            base = thread["baseChatId"]
            # the base chat is open before one of its threads is (a thread opens from its root
            # message there); t76.m.h has run for it (square_my_member_mid)
            sender = self.square_my_member_mid(base)
        else:
            sender = self.square_my_member_mid(to)
        msg = self._build_message(to, text, content_type, metadata, reply_to)
        if reply_to:
            msg["relatedMessageServiceCode"] = 2        # jm8.tg.SQUARE
        msg["from"] = sender
        seq = self._next_seq() if seq is None else int(seq)
        square_message = [[12, 1, self._message_fields(msg)], [8, 3, 3], [10, 4, 0], [8, 5, 1]]
        if thread is not None:
            req = [[8, 1, seq], [11, 2, thread["baseChatId"]], [11, 3, to], [12, 4, square_message]]
            res = self.call("sendSquareThreadMessage", [[12, 1, req]], path=config.SQUARE_PATH) or {}
        else:
            req = [[8, 1, seq], [11, 2, to], [12, 3, square_message]]
            res = self.call("sendMessage", [[12, 1, req]], path=config.SQUARE_PATH) or {}
        created = res.get(1) if isinstance(res, dict) else None
        sent = ST.struct((created or {}).get(1) if isinstance(created, dict) else None, "Message") or {}
        return {**msg, **{k: v for k, v in sent.items() if k in ("id", "createdTime")}, "seq": seq}

    def square_thread(self, thread_mid: str) -> dict | None:
        """GetThreadChatTask.a (x86.w, fallback): the local square_thread_chat row is used when
        mc6.b.a() (threadChatRevision > 0 and membershipRevision > 0); otherwise c() =
        saveThreadChatFromRemote: SquareService getSquareThread {1 request {1 threadMid,
        2 includeRootMessage true}} on /SQ1 (x86.v; SquareRemoteDataSourceImpl.getSquareThread),
        answer {1 squareThread {1 threadMid, 2 chatMid, 3 squareMid, 4 messageId, 5 state, 6
        expiresAt, 7 readOnlyAt, 8 revision}, 2 myThreadMember {1 squareMemberMid, 2 threadMid, 3
        chatMid, 4 revision, 5 membershipState}, 3 rootMessage}. NOT_FOUND (404) → null, nothing
        saved; state DELETED (2) → nothing saved; otherwise x86.t: no row → insert (wa6.a.j); a row
        → update unless its threadChatRevision > the answer's revision; the member → wa6.a.h unless
        the row's membershipRevision > the member's revision. Then the row is read again (null when
        none). Other errors propagate."""
        rows = self.local.section("squareThreads")
        row = rows.get(thread_mid)
        row = dict(row) if isinstance(row, dict) else None
        if row and int(row.get("threadChatRevision") or 0) > 0 and int(row.get("membershipRevision") or 0) > 0:
            return row
        try:
            res = self.call("getSquareThread", [[12, 1, [[11, 1, thread_mid], [2, 2, True]]]],
                            path=config.SQUARE_PATH) or {}
        except NativeError as e:
            if getattr(e, "declared", False) and e.code == 404:          # ka6.a.NOT_FOUND → null
                return row
            raise
        th = res.get(1) if isinstance(res, dict) else None
        th = th if isinstance(th, dict) else {}
        if int(th.get(5) or 0) != 2:                                      # x96.d.DELETED
            new = dict(row or {})
            if row is None or not int(row.get("threadChatRevision") or 0) > int(th.get(8) or 0):
                new.update({"threadChatId": _s(th.get(1)), "baseChatId": _s(th.get(2)),
                            "groupId": _s(th.get(3)), "rootMessageServerId": _s(th.get(4)),
                            "state": th.get(5), "expireAt": th.get(6), "readOnlyAt": th.get(7),
                            "threadChatRevision": int(th.get(8) or 0)})
            member = res.get(2) if isinstance(res, dict) else None
            if isinstance(member, dict) and not (
                    row is not None and int(row.get("membershipRevision") or 0) > int(member.get(4) or 0)):
                new.update({"membershipState": member.get(5), "membershipRevision": int(member.get(4) or 0)})
            if new.get("threadChatId"):
                self.local.put("squareThreads", thread_mid, new)
        row = self.local.section("squareThreads").get(thread_mid)          # x86.n: read again
        return dict(row) if isinstance(row, dict) else None

    def _handle_e2ee_error(self, code, to: str, depth: int = 0) -> bool | None:
        """lh8.k.c(code, msg, i, …) (lh8/k.java:83-147). Returns the resend's `force` flag, or
        None when the app does not resend (the send fails).

          handled  lh8.c.c(code) && !lh8.c.e(code): 82, 84, 86, 88, 90 (c.d), 87, 89, 83, 98,
                   100 (c.a), 99; everything else (81, 85, 91, 97, 122, …) is not handled.
          i <= 3   i is 0 from kk8.e4.l(); it only grows in the 99 branch below.
          82..90   force: the resend renegotiates (h0.s / h0.l). 82 with lh8.c.b() false first turns
                   E2EE_ENABLE and function.e2ee on; 82 without our key (h0.h == null) makes the app
                   register its own key (x()), which is not implemented → fail.
          87       E2EE_ENABLE false; resend (plain, c.b() is false then).
          89       setEnableE2EE(false): function.e2ee "N"; resend (plain).
          98, 100  h0.z(chat): "not encrypted, checked"; resend (plain).
          99       h0.b(chat) once (any chat id, as the app), then resend; b() throwing nh8.a
                   (our key is not the one the server lists) → a() + w(): on a tablet w() / x() do
                   nothing (h0.c() is null on SECONDARY), so: own key dropped, no resend; another
                   exception → fail; a TalkException → handled again with i + 1.
          83       a() + x(): own key dropped; x() does nothing on a tablet and its Completable never
                   ends, so the message is not resent (fail). Later sends of this process go out
                   plain (mk8.b.a with h0.h null). 82 without our key: same no-op → fail."""
        if depth > 3:
            return None
        if code in (82, 84, 86, 88, 90):
            if code == E2EE_RETRY_ENCRYPT:
                if not self.state.e2ee_send_enabled():
                    if not self.state.e2ee_enable:
                        self.state.set_e2ee_enable(True)
                    if not self.state.flag("function.e2ee"):
                        self.state.set_enable_e2ee(True)
                if not self.e2ee or getattr(self.e2ee, "own_key_dropped", False):
                    return None                          # h0.h null → x(): no-op on a tablet
            return True
        if code == 83:                                   # E2EE_UPDATE_SENDER_KEY
            if self.e2ee:
                self.e2ee.drop_own_key()
            return None
        if code == E2EE_SENDER_DISABLED:
            self.state.set_e2ee_enable(False)
            return False
        if code == E2EE_SENDER_NOT_ALLOWED:
            self.state.set_enable_e2ee(False)
            return False
        if code in (E2EE_RETRY_PLAIN, E2EE_GROUP_TOO_MANY_MEMBERS):
            if self.e2ee:
                self.e2ee.mark_plain(to)
            return False
        if code == E2EE_RECREATE_GROUP_KEY:
            if not self.e2ee:
                return None
            try:
                self.e2ee.register_group_key(to)
            except OwnKeyMissing:                        # nh8.a → a() + w(): no-op on a tablet
                self.e2ee.drop_own_key()
                return None
            except NativeError as e:
                if e.code is None:
                    return None
                return self._handle_e2ee_error(e.code, to, depth + 1)
            except Exception:
                return None
            return False
        return None

    def _send_routed(self, seq: int, out: dict) -> dict:
        kind = CP.classify(out)
        meta = out.get("contentMetadata")
        if kind == CP.TEXT_V2:
            return self._send_compact(CP.PATH_PLAIN, CP.text_v2_body(seq, out["to"], out.get("text"), meta), seq)
        if kind in (CP.E2EE_TEXT_V1, CP.E2EE_LOCATION_V1):
            body = CP.e2ee_body(kind, seq, out["to"], meta, out.get("chunks") or [])
            return self._send_compact(CP.PATH_E2EE, body, seq)
        res = self.call("sendMessage", [[8, 1, seq], [12, 2, self._message_fields(out)]])
        sent = ST.struct(res, "Message") or {}
        out_ = {k: v for k, v in sent.items() if k in ("id", "createdTime")}
        if sent.get("contentMetadata"):
            # the answered Message (l4.d → e4.x): pk8.o reads the server group id (GID) from it
            out_["responseContentMetadata"] = {_s(k): _s(v) for k, v in sent["contentMetadata"].items()}
        return out_

    def _send_compact(self, path: str, body: bytes, seq: int, _retried: bool = False) -> dict:
        """One compact send: extra header x-lai: <seq>, no query; reply per f3 case 8. A failure
        code is raised as NativeError(code) like a TalkException; 119 refreshes and retries once."""
        due = not _retried and self._refresh_due()
        try:
            data = self.t.call_raw(path, body, method="sendMessage",
                                   headers={**self._headers(), "x-lai": str(seq)}, timeout=30)
        except NativeError:
            self._after_request(False)
            raise
        rep = CP.parse_reply(data)
        if not rep["ok"]:
            if rep["code"] == 119 and not _retried and self._may_refresh():
                self._forced_refresh()
                return self._send_compact(path, body, seq, _retried=True)
            self._after_request(False)
            err = NativeError("sendMessage", rep["code"], "sendMessage(compact protocol) failed.", declared=True)
            self._maybe_force_logout(err)
            raise err
        self._after_request(due)
        return {"id": rep["id"], "createdTime": rep["createdTime"]}

    def unsend_message(self, message_id: str) -> None:
        self.call("unsendMessage", [[8, 1, self._req_seq()], [11, 2, message_id]])

    def send_chat_checked(self, chat_mid: str, last_message_id: str) -> None:
        """LegacyTalkServiceClientImpl$e.b(): {1 seq (wk8.n0), 2 chatMid, 3 lastMessageId, 4 sessionId 0}."""
        self.call("sendChatChecked", [[8, 1, self._req_seq()], [11, 2, chat_mid], [11, 3, last_message_id],
                                      [3, 4, 0]])

    def react(self, message_id: str | int, reaction: str | None) -> None:
        """TalkService react / cancelReaction on /S4 (TalkServiceClientImpl i0.TYPE_TALK,
        jd1 jp/naver/line/android/thrift/client/impl/TalkServiceClientImpl.java:47-48, 166-170, 208-212;
        caller MessageDataManager$updateMessageReaction$2, jd13 ke8/m1.java:48-108).

        - Pre-check: server message id != -1 and != 0 (ne8.b$a.a, jd13 ne8/b$a.java:5-7).
        - React (reaction is one of nice / love / fun / amazing / sad / omg):
            method "react" (jd14 jp/naver/line/android/thrift/client/impl/l2.java:21-35)
            args jm8.tm (jd14 jm8/tm.java:18, 75-86):
              1 struct reactRequest jm8.ff (jd14 jm8/ff.java:17-48):
                1 i32 reqSeq        wk8.n0.a(ctx) (jd13 ke8/z.java:118 → jadx_base ie4/g.java:31-32)
                2 i64 messageId     server message id
                3 struct reactionType jm8.hf (jd14 jm8/hf.java:16-44):
                  1 i32 predefinedReactionType jm8.se (jd13 jm8/se.java:6-12, jd13 ke8/i3.java:57-76):
                    nice=2, love=3, fun=4, amazing=5, sad=6, omg=7
            Paid reactions (jm8.hf field 2 jm8.je, jd14 jm8/je.java:16-54) are not exposed because
            this client does not sync owned sticon/emoji packages.
        - Cancel (reaction is None or ""):
            method "cancelReaction" (jd14 jp/naver/line/android/thrift/client/impl/i2.java:17-30)
            args jm8.ei (jd14 jm8/ei.java:18, 75-86):
              1 struct cancelReactionRequest jm8.s4 (jd14 jm8/s4.java:17-40):
                1 i32 reqSeq        wk8.n0.a(ctx)
                2 i64 messageId     server message id
        """
        try:
            mid_int = int(message_id)
        except (TypeError, ValueError):
            raise ValueError(f"invalid server message id: {message_id!r}") from None
        if mid_int in (-1, 0):
            raise ValueError(f"invalid server message id: {message_id!r}")
        if reaction:
            code = PREDEFINED_REACTION_CODES.get(reaction)
            if code is None:
                raise ValueError(f"unsupported reaction {reaction!r}; must be one of "
                                 f"{', '.join(PREDEFINED_REACTION_CODES)} or empty to cancel")
            req = [[8, 1, self._req_seq()], [10, 2, mid_int], [12, 3, [[8, 1, code]]]]
            self.call("react", [[12, 1, req]])
        else:
            req = [[8, 1, self._req_seq()], [10, 2, mid_int]]
            self.call("cancelReaction", [[12, 1, req]])

    # ── announcements (/S4) & group notes (/CH4 + /ext/note/nt) ──

    def get_chat_room_announcements(self, chat_mid: str) -> list[dict]:
        """TalkService getChatRoomAnnouncements on /S4 (LegacyTalkServiceClientImpl.z0,
        jd1 jp/naver/line/android/thrift/client/impl/LegacyTalkServiceClientImpl.java:810-813 →
        o0.a, jd14 jp/naver/line/android/thrift/client/impl/o0.java:24-42; caller ge8.a.a,
        jd13 ge8/a.java:31, 44-63).

        Args jm8.pj (structs14.json:11510-11521):
          2 string chatRoomMid
        Result jm8.qj (structs14.json:9446-9463):
          0 list<ChatRoomAnnouncement jm8.o6> (jd14 jm8/o6.java:16-66):
            1 i64 announcementSeq
            2 i32 type (jm8.s6, jd5 jm8/s6.java:6-10: MESSAGE=0, NOTE=1, CHANNEL=2)
            3 struct contents (jm8.q6, jd14 jm8/q6.java:16-62):
                1 i32 displayFields, 2 string text, 3 string link, 4 string thumbnail,
                5 struct contentMetadata (jm8.p6, structs14.json:7082-7104)
            4 string creatorMid
            5 i64 createdTime
            6 i32 deletePermission (jm8.r6, jd13 jm8/r6.java:6-10)
        TalkException ILLEGAL_ARGUMENT(0) / NOT_FOUND(5) / INVALID_MID(9) / NOT_A_MEMBER(10) → []
        (jd13 ge8/a.java:31, 57-60). Ordered by announcementSeq DESC, max 5 (jd13 he8/a.java:104)."""
        try:
            res = self.call("getChatRoomAnnouncements", [[11, 2, chat_mid]])
        except NativeError as e:
            if e.code in ANNOUNCEMENT_EMPTY_CODES:
                return []
            raise
        items = []
        for raw in (res or []):
            if not isinstance(raw, dict):
                continue
            contents = raw.get(3) if isinstance(raw.get(3), dict) else {}
            item = {
                "seq": int(raw.get(1) or 0),
                "type": ANNOUNCEMENT_TYPES.get(int(raw.get(2) or 0), str(raw.get(2))),
                "text": _s(contents.get(2)) or "",
                "link": _s(contents.get(3)) or None,
                "thumbnail": _s(contents.get(4)) or None,
                "creator_mid": _s(raw.get(4)) or "",
                "created_time": int(raw.get(5) or 0),
                "delete_permission": ANNOUNCEMENT_DELETE_PERMS.get(int(raw.get(6) or 0), str(raw.get(6))),
            }
            items.append(item)
        items.sort(key=lambda x: x["seq"], reverse=True)
        return items[:5]

    def issue_channel_token(self, channel_id: str) -> dict:
        """ChannelService issueChannelToken on /CH4 (ua0.a.CHANNEL, jd14 jm8/f5.java:87-101;
        args jm8.y5 {1 string channelId}, structs14.json:11190-11201).
        Response h6: {1 token, 2 obsToken, 3 expiration (i64 ms), 4 refreshToken, 5 channelAccessToken}."""
        res = self.call("issueChannelToken", [[11, 1, channel_id]], path=config.CHANNEL_PATH) or {}
        if not isinstance(res, dict):
            return {}
        return {
            "token": _s(res.get(1)) or "",
            "obs_token": _s(res.get(2)) or "",
            "expiration": int(res.get(3) or 0),
            "refresh_token": _s(res.get(4)) or "",
            "channel_access_token": _s(res.get(5)) or "",
        }

    def get_channel_info(self, channel_id: str) -> dict:
        """ChannelService getChannelInfo on /CH4 (od8.i, jd13 od8/i.java:670-693;
        args jm8.k5 {2 string channelId, 3 string locale}, structs14.json:6319-6334)."""
        res = self.call("getChannelInfo", [[11, 2, channel_id], [11, 3, config.LOCALE]],
                        path=config.CHANNEL_PATH) or {}
        return res if isinstance(res, dict) else {}

    def _note_channel_token(self, channel_id: str) -> str:
        """od8.m.c(channelId) (jd13 od8/m.java:34-38, od8/i.java:670-693): reuse cached
        channelAccessToken while expiration >= now, else /CH4 issueChannelToken (and /CH4
        getChannelInfo on first cache miss). Stored in android_local.json channelTokens."""
        now_ms = int(time.time() * 1000)
        stored = self.local.section("channelTokens")
        hit = stored.get(channel_id)
        if isinstance(hit, dict) and hit.get("channel_access_token") and int(hit.get("expiration") or 0) >= now_ms:
            return str(hit["channel_access_token"])
        tok = self.issue_channel_token(channel_id)
        if channel_id not in stored:
            try:
                self.get_channel_info(channel_id)
            except (NativeError, httpx.HTTPError):
                pass
        if tok.get("channel_access_token"):
            self.local.put("channelTokens", channel_id, tok)
        return tok.get("channel_access_token") or ""

    def _note_headers(self, ctoken: str) -> list[tuple[str, str]]:
        """Headers of jm6.a (jd11 jm6/a.java:263) + bb0.h$b (jd4 bb0/h.java:88-150):
        X-Line-Mid, User-Agent (lm6.a.b, jd8 lm6/a.java:48), X-Line-ChannelToken, x-lsr
        (profile.regionCode), Content-Type: application/json; charset=UTF-8, Accept-Encoding: gzip,
        X-Line-BDBTemplateVersion: v1, x-line-access, x-line-application, x-lal, x-lpv: 1."""
        prof = self.local.profile() or {}
        lsr = str(prof.get("regionCode") or self.profile_region_code or "")
        return [
            ("x-line-mid", self.mid or ""),
            ("user-agent", config.note_user_agent()),
            ("x-line-channeltoken", ctoken),
            ("x-lsr", lsr),
            ("content-type", "application/json; charset=UTF-8"),
            ("accept-encoding", "gzip"),
            ("x-line-bdbtemplateversion", "v1"),
            ("x-line-access", self.access_token or ""),
            ("x-line-application", self.device.app_name()),
            ("x-lal", config.lal()),
            ("x-lpv", "1"),
        ]

    def _note_request(self, op_name: str, path_and_query: str, body: dict | None = None) -> dict:
        """Send a NOTE API request on legy HTTP/2 (bb0.j, jd4 bb0/j.java:61-63, 79-116):
        GET when body is None, POST with UTF-8 JSON (Content-Type: application/json; charset=UTF-8,
        jd11 jm6/a.java:122, 307) when body is set. Parses yy3.a (jd8 yy3/a.java:21-40, 78-95)
        JSON envelope {code: 0, message, result}."""
        import json
        ctoken = self._note_channel_token(config.NOTE_CHANNEL_ID)
        url = self.t.host.rstrip("/") + config.NOTE_PREFIX + path_and_query
        headers = self._note_headers(ctoken)
        h2c = getattr(self.t, "client", None)
        if body is None:
            getter = getattr(h2c, "get", None)
            if getter is None:
                raise NotImplementedError("this transport does not support legy HTTP/2 GET for group notes")
            resp = getter(url, headers, timeout=20.0)
        else:
            poster = getattr(h2c, "post_exact", None)
            if poster is None:
                raise NotImplementedError("this transport does not support legy HTTP/2 POST for group notes")
            raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            headers = [*headers, ("content-length", str(len(raw)))]
            resp = poster(url, raw, headers, timeout=20.0)
        if not (200 <= resp.status_code < 300):
            raise NativeError(op_name, resp.status_code, f"note API answered HTTP {resp.status_code}")
        content = resp.content
        if content[:2] == b"\x1f\x8b":            # accept-encoding: gzip (OkHttp decodes it transparently)
            import gzip
            content = gzip.decompress(content)
        data = json.loads(content.decode("utf-8"))
        code = int(data.get("code", -1))
        if code != 0:
            raise NativeError(op_name, code, str(data.get("message") or f"note API error {code}"))
        return data.get("result") if isinstance(data.get("result"), dict) else {}

    def _remember_note_actor(self, chat_mid: str, post_id: str, actor_mid: str) -> None:
        if post_id and actor_mid:
            cache = getattr(self, "_note_post_actors", None)
            if cache is None:
                cache = self._note_post_actors = {}
            cache[(chat_mid, str(post_id))] = str(actor_mid)

    @staticmethod
    def _parse_note_comment(raw: dict) -> dict:
        """a04.g.n (jd8 a04/g.java:751-845) & a04.g.u/w (jd8 a04/g.java:204-260):
        commentId, postId, userInfo (writerMid/actorId/userMid/mid, nickname/displayName),
        createdTime, commentText, likeCount, recallInfos[{start, end, mid/user.actorId, displayText}]."""
        uinfo = raw.get("userInfo") if isinstance(raw.get("userInfo"), dict) else {}
        author_mid = (uinfo.get("writerMid") or uinfo.get("actorId")
                      or uinfo.get("userMid") or uinfo.get("mid") or "")
        author_name = uinfo.get("nickname") or uinfo.get("displayName") or ""
        mentions = []
        for ri in raw.get("recallInfos") or []:
            if not isinstance(ri, dict):
                continue
            ruser = ri.get("user") if isinstance(ri.get("user"), dict) else {}
            rmid = (ri.get("mid") or ruser.get("writerMid") or ruser.get("actorId")
                    or ruser.get("userMid") or ruser.get("mid") or "")
            rname = (ri.get("displayText") or ruser.get("nickname") or ruser.get("displayName") or "")
            mentions.append({
                "start": int(ri.get("start", -1)),
                "end": int(ri.get("end", -1)),
                "mid": str(rmid),
                "display_text": str(rname),
            })
        return {
            "comment_id": str(raw.get("commentId") or ""),
            "post_id": str(raw.get("postId") or ""),
            "author_mid": str(author_mid),
            "author_name": str(author_name),
            "text": str(raw.get("commentText") or ""),
            "created_time": int(raw.get("createdTime") or 0),
            "like_count": int(raw.get("likeCount") or 0),
            "mentions": mentions,
        }

    def get_group_notes(self, chat_mid: str, limit: int = 10) -> dict:
        """Group note post list: zz3.j.e → zz3.j.i (jd8 zz3/j.java:369-384, 502-517) via jm6.a
        (jd11 jm6/a.java:132-146, 229-297) on legy HTTP/2 (bb0.j, jd4 bb0/j.java:19-116).

        Call order:
          1. _note_channel_token("1655599932") (NOTE channel, jd13 od8/n.java:41-43, ue8/a.java:39):
             /CH4 issueChannelToken (+ /CH4 getChannelInfo once) if not cached / expired.
          2. GET https://legy.line-apps.com/ext/note/nt/api/v57/post/list.json
             ?homeId=<chat_mid>&postLimit=<limit>&likeLimit=0&commentLimit=0&sourceType=GROUPHOME
             (prefix jm6.g.NOTE = "/ext/note/nt", jd11 jm6/g.java:12; sourceType =
             NoteSourceType.GROUPHOME, jd8 zx3/o.java:19).
        Response: yy3.a (jd8 yy3/a.java:21-40, 78-95) JSON {code: 0, message, result};
        result parsed by a04.j (jd8 a04/j.java:16-29) & a04.g.i/d/w (jd8 a04/g.java:239-260,
        334-390, 566-572, 702-716): feeds[].post.{userInfo, postInfo, contents}."""
        from urllib.parse import urlencode
        limit = max(1, min(int(limit), 50))
        query = urlencode([
            ("homeId", chat_mid),
            ("postLimit", str(limit)),
            ("likeLimit", "0"),
            ("commentLimit", "0"),
            ("sourceType", "GROUPHOME"),
        ])
        result = self._note_request("getGroupNotes", "/api/v57/post/list.json?" + query)
        posts = []
        for feed in result.get("feeds") or []:
            post = (feed or {}).get("post") if isinstance(feed, dict) else None
            if not isinstance(post, dict):
                continue
            uinfo = post.get("userInfo") if isinstance(post.get("userInfo"), dict) else {}
            pinfo = post.get("postInfo") if isinstance(post.get("postInfo"), dict) else {}
            contents = post.get("contents") if isinstance(post.get("contents"), dict) else {}
            author_mid = (uinfo.get("writerMid") or uinfo.get("actorId")
                          or uinfo.get("userMid") or uinfo.get("mid") or "")
            author_name = uinfo.get("nickname") or uinfo.get("displayName") or ""
            pid = str(pinfo.get("postId") or "")
            self._remember_note_actor(chat_mid, pid, str(author_mid))
            posts.append({
                "post_id": pid,
                "author_mid": str(author_mid),
                "author_name": str(author_name),
                "text": str(contents.get("text") or ""),
                "created_time": int(pinfo.get("createdTime") or 0),
                "updated_time": int(pinfo.get("updatedTime") or 0),
                "like_count": int(pinfo.get("likeCount") or 0),
                "comment_count": int(pinfo.get("commentCount") or 0),
                "has_media": bool(contents.get("media")),
            })
        return {
            "posts": posts,
            "has_next": bool(result.get("nextScrollId")) or len(posts) >= limit,
        }

    def get_group_note_post(self, chat_mid: str, post_id: str) -> dict:
        """Single group note post: zz3.j.c (jd8 zz3/j.java:334-360):
        GET /ext/note/nt/api/v57/post/get.json?homeId=<chat_mid>&postId=<post_id>&sourceType=GROUPHOME
        (likeLimit=-1 and commentLimit=-1 are omitted by jm6.f.c, jd11 jm6/f.java:33-37).
        Response parsed by a04.i (jd8 a04/i.java:17-22): result.feed.post."""
        from urllib.parse import urlencode
        query = urlencode([
            ("homeId", chat_mid),
            ("postId", str(post_id)),
            ("sourceType", "GROUPHOME"),
        ])
        result = self._note_request("getGroupNotePost", "/api/v57/post/get.json?" + query)
        feed = result.get("feed") if isinstance(result.get("feed"), dict) else {}
        post = feed.get("post") if isinstance(feed.get("post"), dict) else {}
        uinfo = post.get("userInfo") if isinstance(post.get("userInfo"), dict) else {}
        author_mid = (uinfo.get("writerMid") or uinfo.get("actorId")
                      or uinfo.get("userMid") or uinfo.get("mid") or "")
        if author_mid:
            self._remember_note_actor(chat_mid, str(post_id), str(author_mid))
        return {"post": post, "author_mid": str(author_mid)}

    def _note_actor_id(self, chat_mid: str, post_id: str) -> str:
        """Resolve the post author's mid (actorId, required by both comment/getList.json and
        comment/create.json: jd8 zz3/a.java:42-49, 114; jd8 sx3/r0.java:40): cached from
        get_group_notes / get_group_note_post, else fetched via post/get.json (zz3.j.c)."""
        cache = getattr(self, "_note_post_actors", None) or {}
        hit = cache.get((chat_mid, str(post_id)))
        if hit:
            return hit
        got = self.get_group_note_post(chat_mid, str(post_id))
        if not got.get("author_mid"):
            raise NativeError("getGroupNotePost", -1, f"could not determine author (actorId) for post {post_id}")
        return got["author_mid"]

    def get_group_note_comments(self, chat_mid: str, post_id: str, limit: int = 20) -> dict:
        """Read comments on a group note post: zz3.a.a (jd8 zz3/a.java:40-65) via jm6.a
        (jd11 jm6/a.java:229-297) and bb0.j GET (jd4 bb0/j.java:61-63).

        Call order:
          1. _note_actor_id(chat_mid, post_id): uses cached post author mid from get_group_notes,
             else GET /ext/note/nt/api/v57/post/get.json (zz3.j.c, jd8 zz3/j.java:334-360).
          2. _note_channel_token("1655599932") (NOTE channel, /CH4 issueChannelToken if needed).
          3. GET https://legy.line-apps.com/ext/note/nt/api/v57/comment/getList.json
             ?homeId=<chat_mid>&contentId=<post_id>&actorId=<post_writer_mid>
             (zz3/a.java:46-51: fVar.c(-1, "limit") omits "limit" per jm6.f.c, jd11 jm6/f.java:33-37;
             client slices the returned list to `limit`).
        Response: yy3.a + a04.b (jd8 a04/b.java:16-20) {commentList, commentCount, nextScrollId, existNext},
        each comment parsed by a04.g.n (jd8 a04/g.java:751-845)."""
        from urllib.parse import urlencode
        limit = max(1, min(int(limit), 100))
        actor_id = self._note_actor_id(chat_mid, str(post_id))
        query = urlencode([
            ("homeId", chat_mid),
            ("contentId", str(post_id)),
            ("actorId", actor_id),
        ])
        result = self._note_request("getGroupNoteComments", "/api/v57/comment/getList.json?" + query)
        comments = [self._parse_note_comment(c) for c in (result.get("commentList") or []) if isinstance(c, dict)]
        has_next = bool(result.get("existNext")) or len(comments) > limit
        return {
            "comments": comments[:limit],
            "comment_count": int(result.get("commentCount") or len(comments)),
            "has_next": has_next,
        }

    def comment_group_note(self, chat_mid: str, post_id: str, text: str,
                           recall_infos: list[dict] | None = None) -> dict:
        """Create a comment on a group note post: zz3.a.b (jd8 zz3/a.java:81-208) called from
        NoteWriteCommentTask$writeComment$1 (jd8 sx3/r0.java:38-46) via jm6.a.d + bb0.j POST
        (jd4 bb0/j.java:61-63, jd11 jm6/a.java:122, 263, 307).

        Call order:
          1. _note_actor_id(chat_mid, post_id): post author's mid (sx3/r0.java:40: notePost.user.a()).
          2. _note_channel_token("1655599932") (NOTE channel, /CH4 issueChannelToken if needed).
          3. POST https://legy.line-apps.com/ext/note/nt/api/v57/comment/create.json
             ?homeId=<chat_mid>&sourceType=GROUPHOME&ruid=<ms>_<hash>
             (zz3/a.java:110-113; ruid from lm6.a.a, jd8 lm6/a.java:15-29; sourceType GROUPHOME,
             jd8 zx3/o.java:19).
             Body JSON (zz3/a.java:114-205):
               contentId     post_id
               actorId       post author's mid
               contentsList  [{"categoryId": "text"}] (zz3/a.java:171-176)
               commentText   comment text (with "@<displayName>" for mentions)
               recallInfos   omitted when empty; else list in reverse order (zz3/a.java:182-204)
                             of {"start": int, "end": int, "user": {"actorId": mid}}
        Response: yy3.a + a04.c (jd8 a04/c.java:16-23) → a04.g.n (jd8 a04/g.java:751-845)."""
        from urllib.parse import urlencode
        actor_id = self._note_actor_id(chat_mid, str(post_id))
        ruid = f"{int(time.time() * 1000)}_{abs(hash((chat_mid, str(post_id), text))) & 0x7fffffff}"
        query = urlencode([
            ("homeId", chat_mid),
            ("sourceType", "GROUPHOME"),
            ("ruid", ruid),
        ])
        body: dict = {
            "contentId": str(post_id),
            "actorId": actor_id,
            "contentsList": [{"categoryId": "emoji" if _LINE_EMOJI.search(text) else "text"}],
            "commentText": text,
        }
        if recall_infos:
            # jd8 zz3/a.java:182-204 iterates listC from size-1 down to 0
            body["recallInfos"] = [
                {"start": int(ri["start"]), "end": int(ri["end"]),
                 "user": {"actorId": str(ri["mid"])}}
                for ri in reversed(recall_infos)
            ]
        result = self._note_request("commentGroupNote", "/api/v57/comment/create.json?" + query, body=body)
        return self._parse_note_comment(result)

    # ── events: the push stream (push.py; the MCP server runs it through events.py) ──

    @property
    def local_db(self):
        """android_local.db for this account (local_db.py): revisions, chat list, chat_history."""
        from .local_db import AndroidLocalDB, db_file
        if getattr(self, "_local_db", None) is None or self._local_db.mid != self.mid:
            self._local_db = AndroidLocalDB(db_file(self.device.tokens_file), self.mid)
        return self._local_db

    def get_last_op_revision(self) -> int:
        """No such call in the APK; the app's op revision is local (gk8.a), see local_db."""
        raise NotImplementedError(NO_PUSH_STREAM)

    def sync_once(self, *a, **kw) -> dict:
        raise NotImplementedError(NO_PUSH_STREAM)

    def listen(self, callback=None, *, connect=None, max_reconnects: int = 3, **kw) -> None:
        """The app's push stream and Talk sync loop (push.PushListener); every event (a stored
        message, a read mark) goes to callback. Raises NotImplementedError while push.ENABLED is
        False; FullSyncRequired when the server asks for a full sync."""
        from . import push
        if not push.ENABLED:
            raise NotImplementedError(push.OFF_REASON)
        listener = push.PushListener(self, self.local_db, connect, **kw)
        try:
            listener.run(callback or (lambda ev: None), max_reconnects=max_reconnects)
        except push.ForcedLogout:
            from .backend import AndroidPlatform
            AndroidPlatform.wipe_local(self.mid)
            raise

    def iter_messages(self, **kw):
        """Messages stored by the push stream as they arrive (a thread runs listen())."""
        from . import push
        if not push.ENABLED:
            raise NotImplementedError(push.OFF_REASON)
        return self._iter_messages(kw)

    def _iter_messages(self, kw):
        import queue
        q: queue.Queue = queue.Queue()
        done = object()

        def run():
            try:
                self.listen(lambda ev: q.put(ev) if ev.get("type") == "message" else None, **kw)
            except BaseException as e:            # handed to the consumer
                q.put(e)
            q.put(done)
        threading.Thread(target=run, daemon=True).start()
        while True:
            item = q.get()
            if item is done:
                return
            if isinstance(item, BaseException):
                raise item
            yield item["message"]

    def get_encrypted_identity(self) -> str:
        raise NotImplementedError("LINE for Android has no local database key call (getEncryptedIdentity)")

    def get_e2ee_public_keys(self):
        raise NotImplementedError("LINE for Android has no getE2EEPublicKeys (no dex contains the method "
                                  "name; it is a LINE for Mac start-up call)")

    def get_server_time(self) -> int:
        raise NotImplementedError("LINE for Android: no caller of getServerTime (impl.k2) was traced for the "
                                  "tablet's login or normal use, so it is not sent")
