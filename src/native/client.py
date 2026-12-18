"""
NativeClient — the account as a native LINE app sees it (LINE for Mac by default; the
Android tablet client in src/android subclasses it). Paths / identity come from device.py.

Thrift Compact over HTTP/2 to legy with X-Line-Access; Letter Sealing done locally
(src/native/e2ee.py); events by TalkService.sync as LINE for Mac's PollingSession does it: one
initialising sync on /S4 (40 s, count 200), then the sync long poll on /SYNC4 (count 200); see
listen(). Android disables that.

Argument field ids of every call below were read from the app binary (the *_pargs write()).
Response structs are mapped in structs.py.

Rule for this file: only what the app is known to do (binary / APK evidence, see the comments).
Where the app's behaviour is not known the feature is switched off (NotImplementedError) or the
value is marked "待確認" in a comment, instead of copying the Chrome extension.
"""

from __future__ import annotations

import json
import os
import random
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Iterator

import httpx

from ..common.pacing import Pacer
from . import structs as ST
from .device import MAC, Device
from .e2ee import NativeE2EE
from .mac_e2ee import MacE2EE
from .transport import NativeError, NativeTransport, _s

MAX_MENTIONS = 20
I32_MAX = 2 ** 31 - 1

# LINE for Mac SyncReason (values 0x105eeecf8, names 0x105eeed20): 0 UNSPECIFIED, 1 UNKNOWN,
# 2 INITIALIZATION, 3 OPERATION, 4 FULL_SYNC, 5 AUTO_REPAIR, 6 MANUAL_REPAIR, 7 INTERNAL,
# 8 USER_INITIATED, 9 PREMIUM_BACKUP_RESTORE.
SYNC_REASON_FULL_SYNC = 4
SYNC_REASON_INTERNAL = 7
SYNC_REASON_USER_INITIATED = 8
# LINE for Mac PollingSession (AUDIT_MAC_UNKNOWNS2 §3): count 200 (PollingSession::login sets
# +0x134 = 200, 0x1014b7948; written as "count" at 0x1014ba348); the initialising sync goes to /S4
# (0x1014b9b30) with a 40 s timeout (0x1014b9b08 `mov w1,#0x28`). The /SYNC4 long poll's timeout
# is 36000 s (0x1014b9740 `mov w1,#0x8ca0` → HttpClient vt+0x80 = 0x10120c808, which stores the
# send / recv timeout in seconds at +0x500: read as "sendTimeout" / "recvTimeout" 0x10120b78c /
# 0x10120b7ec; the init sync's 40 goes through the same slot). AUDIT_MAC_E2EE §24.
MAC_SYNC_COUNT = 200
MAC_INIT_SYNC_TIMEOUT_S = 40
LONG_POLL_TIMEOUT_S = 36000
# PollingSession::performFailureAction (0x1014bc950), AUDIT_MAC_E2EE §24: a retryable failure adds 1
# to +0xf0 (0x1014bcf4c); while it is ≤ 2 polling restarts after max(5, min(30, 2·n)) s
# (0x1014bcf98–0x1014bcfe4: std::min 0x101260dcc, std::max 0x101261104), i.e. 5 s; the 3rd reports
# closeType 4 to SessionManager::onPollingSessionFailed (0x1014bcf78). A successful answer zeroes it
# (performSuccessAction 0x1014bc7ec).
MAC_POLL_MAX_RETRIES = 2
MAC_POLL_RETRY_MIN_S, MAC_POLL_RETRY_MAX_S = 5, 30
# startPollingPrivate caps any delay at 35 s (0x1014b8e2c) and runs the timer in ms (×1000).
MAC_POLL_DELAY_CAP_S = 35
# An answer that changed none of lastRevision / lastIndividualRevision / lastGlobalRevision adds 1 to
# the overlap count (+0xd8) and delays the next poll min(10, 2·count) s; any other answer lowers it
# by 1 (min 0) with no delay (0x1014be688–0x1014be758).
MAC_POLL_OVERLAP_MAX_S = 10
# TalkException codes that end polling for good (closeType in SessionManager's non-recoverable
# table 0x1057f3e9c): 1 → 22, 7/17/22/23 → 11, 8 → 10/5/13/19/21/41/25 by reason (0x101505bfc),
# 14 → 10, 50 → 30 (0x1014bcbe8–0x1014bcd80). 119 refreshes the token (call()).
MAC_POLL_FATAL_CODES = {1: 22, 7: 11, 8: 25, 14: 10, 17: 11, 22: 11, 23: 11, 50: 30}
# LINE for Mac requestMarkAsRead (0x101d14e7c–0x101d14e88): sendChatChecked(seq 538, …, sessionId 0);
# 0x102c14464 has no other caller.
MAC_CHAT_CHECKED_SEQ = 538
# LINE for Mac fetchPrevMessages: messagesCount = min(100, n) (0x101d31bd4); getRecentMessagesV2:
# min(n, 101) (0x101d18c08).
MAC_PREVIOUS_MAX = 100
MAC_RECENT_MAX = 101
# LINE for Mac token refresh (AUDIT_MAC_UNKNOWNS §6): checked with a 60 s margin (0x10150b0d8),
# request timeout 35 s (0x101450dfc), command retry count 3 (0x101450de8), backoff only on
# _exType 5 (declared exception) with _exCode 1001 (0x10145d578 / 0x10145d5c4).
MAC_REFRESH_MARGIN_S = 60
MAC_REFRESH_TIMEOUT_S = 35
MAC_REFRESH_RETRIES = 3
MAC_REFRESH_BACKOFF_CODE = 1001

# LINE for Mac unsendMessage reqSeq: a process-wide in-memory atomic (0x105f56c30 in __bss, initial
# 0), fetch_add(1) then read (0x101d801d4–0x101d80214): 1, 2, 3, … per process, never stored and
# not shared with sendMessage.
_unsend_seq_lock = threading.Lock()
_unsend_seq = 0


def _next_unsend_seq() -> int:
    global _unsend_seq
    with _unsend_seq_lock:
        _unsend_seq += 1
        return _unsend_seq


class E2EEPolicy:
    """What the app does when sendMessage of an encrypted message fails with a TalkException code.

    plain        disable E2EE for the chat and send the message in plaintext
    renegotiate  fetch the peer's key again (negotiateE2EEPublicKey / group key) and resend
    regroup      register a new group shared key and resend (groups only)
    anything else: the send fails (no retry).
    max_attempts sendMessage calls per message, the first one included."""

    def __init__(self, plain, renegotiate, regroup, max_attempts):
        self.plain, self.renegotiate = frozenset(plain), frozenset(renegotiate)
        self.regroup, self.max_attempts = frozenset(regroup), max_attempts


# LINE for Mac 26.5.0 handleE2EEErrorCodeInternal (0x101d64080), switch 0x101d644e4–0x101d64598:
#   82 / 84 / 86 → requestNegotiateE2EEPublicKeyForEncrypt; 99 → recreateGroupKey;
#   87 / 88 / 89 / 90 / 98 / 100 → e2eeEnabled = 0 for the chat, plaintext (0x101d65960);
#   83 → returns 1, nothing else; 122 → other handler (not implemented here); 97 → no case.
#   Per-reqSeq error counter, handling stops at 5 (0x101d640f8).
MAC_E2EE_POLICY = E2EEPolicy(plain={87, 88, 89, 90, 98, 100}, renegotiate={82, 84, 86}, regroup={99},
                             max_attempts=5)


class SeqStore:
    """Persistent, monotonically increasing counters ({key: last value} as JSON), shared by every
    process of the platform (file lock). The first value of a key is `start`."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def next(self, key: str, start: int = 1, max_value: int = I32_MAX, wrap_to: int | None = None) -> int:
        """last + 1 (`start` for a new key); past `max_value` it becomes `wrap_to` (default start)."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock = open(self.path.with_name(self.path.name + ".lock"), "a+", encoding="utf-8")
            try:
                from ..common.filelock import atomic_replace, lock_exclusive, unlock
                lock_exclusive(lock, blocking=True)
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
                except ValueError:
                    data = {}
                last = data.get(key)
                n = start if last is None else int(last) + 1
                if n > max_value:
                    n = start if wrap_to is None else wrap_to
                data[key] = n
                tmp = self.path.with_name(self.path.name + ".tmp")
                tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
                os.chmod(tmp, 0o600)
                atomic_replace(tmp, self.path)
                return n
            finally:
                unlock(lock)
                lock.close()

    def update(self, fn: Callable[[dict], object]) -> object:
        """Run fn(data) under the same locks on the whole {key: value} dict; the dict is saved
        afterwards only if fn changed it. Returns fn's result. (Used by the Android counters.)"""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock = open(self.path.with_name(self.path.name + ".lock"), "a+", encoding="utf-8")
            try:
                from ..common.filelock import atomic_replace, lock_exclusive, unlock
                lock_exclusive(lock, blocking=True)
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
                except ValueError:
                    data = {}
                before = json.dumps(data, sort_keys=True)
                out = fn(data)
                if json.dumps(data, sort_keys=True) != before:
                    tmp = self.path.with_name(self.path.name + ".tmp")
                    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
                    os.chmod(tmp, 0o600)
                    atomic_replace(tmp, self.path)
                return out
            finally:
                unlock(lock)
                lock.close()


def counters_file(device: Device) -> Path:
    """<state dir>/<platform>_counters.json, next to the platform's tokens file."""
    tokens = Path(device.tokens_file)
    return tokens.with_name(tokens.name.replace("tokens", "counters"))


class NativeClient:
    platform = "mac"
    # syncReason (AUDIT_MAC_UNKNOWNS2 §1). LINE for Mac calls getAllContactIds, getContactsV2,
    # getAllChatMids, getChats and getMessageBoxes from its full sync, whose SyncRequests all carry
    # 4 FULL_SYNC (base constructor 0x1023a72bc writes the factory's reason; every requestSync
    # caller passes 4: 0x102399fd4, 0x10239c6a0, and onSessionFullSyncResponseReceived →
    # requestSync(true) 0x10239c0a8). getMessageReadRange when a chat is opened
    # (ChatService::verifyAndRestoreChatData → 0x101d794dc `mov w2,#8`) is 8 USER_INITIATED;
    # getPreviousMessagesV2WithRequest is 7 INTERNAL (0x101d31c8c). Subclasses (Android) override
    # every method that reads these.
    sync_reason = SYNC_REASON_FULL_SYNC
    e2ee_cls = MacE2EE                 # stored ChatE2EEKey records (mac_e2ee.py); Android: AndroidE2EE
    read_range_sync_reason = SYNC_REASON_USER_INITIATED
    e2ee_policy = MAC_E2EE_POLICY
    # Token refresh. Devices with `mac_token_refresh` (LINE for Mac) use _mac_check_refresh() /
    # _mac_refresh() below; the attributes here drive the other path (renew_token /
    # _scheduled_refresh), which subclasses (Android) configure. LINE for Mac forces a refresh
    # only on MUST_REFRESH_V3_TOKEN (Poller 0x10150af30, CommandSession 0x10150e50c), not on a
    # bare HTTP 401, so refresh_on_401 is off; it has no reportRefreshedAccessToken (no such string).
    proactive_refresh = False
    refresh_on_401 = False
    refresh_sends_access_token = False
    report_refreshed_token = False

    def __init__(self, access_token: str, mid: str | None = None, *, refresh_token: str | None = None,
                 token_v3: dict | None = None, on_token_refresh: Callable[[dict], None] | None = None,
                 transport: NativeTransport | None = None, pacer: Pacer | None = None,
                 talk_path: str | None = None, e2ee: bool = True, token_saved_at: float | None = None,
                 counters: SeqStore | None = None):
        self.access_token = access_token
        self.refresh_token = refresh_token or (token_v3 or {}).get("refreshToken")
        self.token_v3 = dict(token_v3 or {})
        self.token_saved_at = token_saved_at
        self.on_token_refresh = on_token_refresh
        self.t = transport or NativeTransport()
        self.device: Device = getattr(self.t, "device", None) or MAC
        self.pacer = pacer or Pacer(enabled=False)
        # TalkService path: the app uses only /S4 (Mac 0x10146b014, Android ua0.a.NORMAL); no probing.
        self.talk_path = talk_path or self.device.talk_path
        self._counters = counters
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._refresh_retry_at = 0.0
        self._refresh_retry_delay = 0.0
        self._mac_refresh_retry_ms: float | None = None   # retryPolicy currentRetryMillis
        self._mac_refresh_stopped = False                 # failed without a retry: no more timer refreshes
        self._revision: int | None = None                 # last known operation revision
        # PollingSession lastGlobalRevision (+0xc0) / lastIndividualRevision (+0xb0): 0 at every
        # session start (PollingSession::login 0x1014b78c0), then the events' lastRevision when > 0
        self._global_rev = 0
        self._individual_rev = 0
        self._global_event_jobs: dict = {}                # SettingService timer jobs by type
        self._session_synced = False                      # the initialising /S4 sync was answered
        self._pending_ops: list[dict] = []                # operations of that sync not delivered yet
        self._poll_failures = 0                           # PollingSession +0xf0
        self._poll_overlap = 0                            # PollingSession +0xd8
        # LINE for Mac full sync (src/native/fullsync.py): reasons of a fullSyncResponse not run yet,
        # one full sync at a time; the token refresh check is serialised for its parallel requests.
        self._full_sync_pending: list | None = None
        self._full_sync_lock = threading.Lock()
        self._unread_lock = threading.Lock()                # the cache file's "unread" section
        self._mac_refresh_lock = threading.RLock()
        self.full_sync_result: dict | None = None
        self.profile_region_code: str | None = None       # own profile regionCode when known
        self.session_profile: dict | None = None          # own Profile from the startup getProfiles(2)
        # SettingService region strings (regionOfUsim, regionOfTelephone, regionOfLocale, carrier):
        # set only by AuthenticationManager::onLogin, which runs on every session start (stored token
        # or QR); "" until the start sequence reached it (AUDIT_MAC_E2EE §14 M, §16)
        self.config_regions: tuple[str, str, str, str] = ("", "", "", "")
        # X-Line-Next-Access (LINE for Mac 0x10146d6dc / 0x1014ba130): the transport hands us the
        # server's new token; it replaces ours and is saved.
        setattr(self.t, "on_next_access", self._on_next_access)
        self.mid = mid or self.get_profile()["mid"]
        self.e2ee = self.e2ee_cls(self) if e2ee else None

    # ── transport ──

    def _headers(self) -> dict:
        return {"x-line-access": self.access_token}

    @property
    def counters(self) -> SeqStore:
        if self._counters is None:
            self._counters = SeqStore(counters_file(self.device))
        return self._counters

    def next_counter(self, key: str, start: int = 1, max_value: int = I32_MAX) -> int:
        """Persistent counter of this account (`key` is namespaced by mid)."""
        return self.counters.next(f"{getattr(self, 'mid', None) or '-'}:{key}", start, max_value)

    def _next_seq(self) -> int:
        """reqSeq of sendMessage / unsendMessage / sendChatChecked: persistent, increasing from 1.

        Android: the local message database id (kk8.e4, monotonic across restarts). LINE for Mac
        uses "reqSeqV2" (SendMessageTask 0x101fbd6b8) whose generator was not traced; the same
        persistent counter is used until it is. 待調查結果確認"""
        return self.next_counter("reqSeq")

    def _send_message_seq(self) -> int:
        """sendMessage reqSeq. LINE for Mac (ChatServiceImpl 0x101d75118): one persistent counter
        for all chats ("_lrsv2", read 0x1023bd364 / written 0x1023bd468 after every use); a fresh
        install's first value is 2 (onLoadMaxReqSeq 0x101d8b854 sets 1, then fetch_add); -1 or
        INT_MAX is restored to 1 (restoreUnexpectedReqSeq 0x101d754e4), so the largest value sent
        is INT_MAX − 1. The "duplicated reqSeq" check (0x101cf9bb4) has nothing to compare against
        here (no local message database). Other devices: _next_seq()."""
        if not getattr(self.device, "mac_req_seq", False):
            return self._next_seq()
        return self.counters.next(f"{getattr(self, 'mid', None) or '-'}:reqSeq", start=2,
                                  max_value=I32_MAX - 1, wrap_to=1)

    def _unsend_seq(self) -> int:
        """unsendMessage reqSeq. LINE for Mac: process-wide in-memory counter from 1 (see
        _next_unsend_seq). Other devices: _next_seq()."""
        if not getattr(self.device, "mac_req_seq", False):
            return self._next_seq()
        return _next_unsend_seq()

    def _chat_checked_seq(self) -> int:
        """sendChatChecked reqSeq. LINE for Mac: always 538. Other devices: _next_seq()."""
        if not getattr(self.device, "mac_req_seq", False):
            return self._next_seq()
        return MAC_CHAT_CHECKED_SEQ

    def _on_next_access(self, token: str) -> None:
        if not token or token == self.access_token:
            return
        self.access_token = token
        self.token_v3["accessToken"] = token
        if self.on_token_refresh:
            self.on_token_refresh(dict(self.token_v3))

    def call(self, method: str, params: list | None = None, *, path: str | None = None, timeout: float = 30,
             _retried: bool = False):
        """TalkService call (or another service when `path` is given), with token refresh on expiry."""
        mac = getattr(self.device, "mac_token_refresh", False)
        if mac and not _retried:
            with self._mac_refresh_lock:          # parallel full sync requests: one refresh at a time
                self._mac_check_refresh()
        due = self.proactive_refresh and not mac and not _retried and self._refresh_due()
        sent_token = self.access_token
        try:
            res = self.t.call(path or self.talk_path, method, params, headers=self._headers(), timeout=timeout)
        except NativeError as e:
            if not _retried and self._token_expired(e) and self.refresh_token:
                if mac:
                    with self._mac_refresh_lock:
                        # MUST_REFRESH_V3_TOKEN → checkRefreshToken(true); skipped when a parallel
                        # request already replaced the token this one carried
                        if self.access_token == sent_token:
                            self._mac_refresh(force=True)
                else:
                    self.renew_token()
                return self.call(method, params, path=path, timeout=timeout, _retried=True)
            raise
        if due:
            self._scheduled_refresh()
        return res

    def _token_expired(self, e: NativeError) -> bool:
        return e.code == 119 or (self.refresh_on_401 and e.status == 401)

    # ── token refresh (AccessTokenRefreshService on /EXT/auth/tokenrefresh/v1) ──

    def _refresh_due(self) -> bool:
        if not self.refresh_token or time.time() < self._refresh_retry_at:
            return False
        v3 = self.token_v3
        due = v3.get("tokenRefreshTimeEpochSec")
        if due is None:
            dur = v3.get("durationUntilRefreshInSec")
            base = v3.get("tokenIssueTimeEpochSec") or self.token_saved_at
            due = int(base) + int(dur) if dur and base else None
        return due is not None and time.time() >= int(due)

    def _scheduled_refresh(self) -> None:
        """Android qa0.f0.i(): past tokenRefreshTime the request still goes out with the old token
        and a refresh runs alongside. A failed refresh is retried later with the app's default
        retry policy (1000 ms initial, 60000 ms max, ×1.5; qa0.p), never in a tight loop."""
        try:
            self.renew_token()
            self._refresh_retry_at, self._refresh_retry_delay = 0.0, 0.0
        except (NativeError, httpx.HTTPError):
            self._refresh_retry_delay = min(60.0, self._refresh_retry_delay * 1.5) if self._refresh_retry_delay else 1.0
            self._refresh_retry_at = time.time() + self._refresh_retry_delay

    def renew_token(self) -> dict:
        headers = {"x-line-access": self.access_token} if self.refresh_sends_access_token else {}
        res = self.t.call(self.device.token_refresh_path, "refresh", [[12, 1, [[11, 1, self.refresh_token]]]],
                          headers=headers, timeout=30)
        r = ST.struct(res, "RefreshAccessTokenResponse")
        if not r or not r.get("accessToken"):
            raise NativeError("refresh", message="no accessToken in refresh response")
        self.access_token = r["accessToken"]
        if r.get("refreshToken"):
            self.refresh_token = r["refreshToken"]
        dur = r.get("durationUntilRefreshInSec")
        self.token_v3.update({"accessToken": self.access_token, "refreshToken": self.refresh_token,
                              "durationUntilRefreshInSec": dur,
                              "tokenIssueTimeEpochSec": r.get("tokenIssueTimeEpochSec"),
                              # local: when the next refresh is due (Android qa0.p.k(): now + duration)
                              "tokenRefreshTimeEpochSec": int(time.time()) + int(dur) if dur else None})
        if self.on_token_refresh:
            self.on_token_refresh(dict(self.token_v3))
        if self.report_refreshed_token:
            self._report_refreshed_token()
        return r

    def _report_refreshed_token(self) -> None:
        """Android qa0.p.r() → callReportRefreshedTokenApiWithRetry → qa0.a / qa0.e.J():
        reportRefreshedAccessToken(1: {1: accessToken}) on /EXT/auth/tokenrefresh/v1, x-line-access
        = the new token (auth mode OPTIONAL). One attempt; a failure is ignored (the app retries
        with its retry policy, we do not send more than one)."""
        try:
            self.t.call(self.device.token_refresh_path, "reportRefreshedAccessToken",
                        [[12, 1, [[11, 1, self.access_token]]]], headers=self._headers(), timeout=30)
        except (NativeError, httpx.HTTPError):
            pass

    # ── LINE for Mac token refresh (devices with mac_token_refresh; AUDIT_MAC_UNKNOWNS §6) ──
    #
    # App: SessionManager::onAuthManagerLoginResult starts a 60 s timer (0x10150d5bc–0x10150d5d8,
    # w1=60000, w2=0) whose callback runs checkRefreshToken(false) (0x10150cfb4 → 0x10150af60):
    # skip when the refresh token is empty or tokenIssueTimeEpochSec + durationUntilRefreshInSec
    # <= 0, otherwise refresh once that sum − 60 s has passed (0x10150b0d8). The timer is
    # confirmed to repeat (w2=0: line::Timer OnTimerOut 0x1005e460c restarts the QTimer unless
    # +0x2c == 1, AUDIT_MAC_UNKNOWNS2 §4). No timer is run here instead: the same check is made
    # before each API call, which sends a refresh only when one is due and never a request of
    # its own (so no request the timer would not also cause).
    # The app compares with the server clock (vtable+0x170); the local clock is used here.
    # Request (0x101450be0): /EXT/auth/tokenrefresh/v1, flags left at 3 so x-line-access is the
    # current (old) token, timeout 35 s, command retry count 3. Which failures the command layer
    # retries was not traced (CommandSession::onCommandCompleted, 0x101479a14…); only connection
    # failures (the request never reached LINE) are re-sent here, at most 3 times.
    # Failure (0x10145d428): only _exType 5 with _exCode 1001 schedules a retry, after
    #   cur = currentRetryMillis or initialDelayInMillis
    #   delay = maxDelayInMillis if cur >= maxDelayInMillis
    #           else min(cur * (1 - jitterRate + 2 * jitterRate * rand), maxDelayInMillis)
    #   currentRetryMillis = cur * multiplier                                 (0x10145daf0)
    # and only if delay > 0. Here the retry is made at the first API call after that delay.
    # Any other failure: no retry (the app reports 999); timer refreshes stop for this client,
    # a MUST_REFRESH_V3_TOKEN (119) still forces one. No reportRefreshedAccessToken on Mac.
    # Success (0x10145d918–0x10145da28): only accessToken ("authToken"), durationUntilRefreshInSec,
    # tokenIssueTimeEpochSec and retryPolicy are taken; the response's refreshToken is never read,
    # so the stored refresh token is kept even when the response carries one.

    def _mac_refresh_due(self) -> bool:
        if not self.refresh_token or self._mac_refresh_stopped or time.time() < self._refresh_retry_at:
            return False
        v3 = self.token_v3
        issued = v3.get("tokenIssueTimeEpochSec")
        try:
            due = int(issued or 0) + int(v3.get("durationUntilRefreshInSec") or 0)
        except (TypeError, ValueError):
            return False
        # Without tokenIssueTimeEpochSec the app would refresh at once (sum = duration); here no
        # timer refresh is made then (fewer requests), a 119 still forces one. 保守做法
        if due <= 0 or not issued:
            return False
        return time.time() >= due - MAC_REFRESH_MARGIN_S

    def _mac_check_refresh(self) -> None:
        if not self._mac_refresh_due():
            return
        try:
            self._mac_refresh(force=False)
        except (NativeError, httpx.HTTPError):
            pass                                # a failed timer refresh does not stop the API call

    def _mac_backoff_ms(self) -> float:
        p = self.token_v3.get("refreshApiRetryPolicy") or {}
        num = lambda k: float(p.get(k) or 0)    # noqa: E731
        init, mx, mult, jit = (num("initialDelayInMillis"), num("maxDelayInMillis"), num("multiplier"),
                               num("jitterRate"))
        cur = self._mac_refresh_retry_ms if self._mac_refresh_retry_ms is not None else init
        if cur >= mx:
            delay = mx
        else:
            delay = min(cur * (1 - jit + 2 * jit * random.random()), mx)
        self._mac_refresh_retry_ms = cur * mult
        return delay

    def _mac_refresh(self, force: bool = False) -> dict:
        headers = {"x-line-access": self.access_token}
        args = [[12, 1, [[11, 1, self.refresh_token]]]]
        res = None
        for attempt in range(MAC_REFRESH_RETRIES + 1):
            try:
                res = self.t.call(self.device.token_refresh_path, "refresh", args, headers=headers,
                                  timeout=MAC_REFRESH_TIMEOUT_S)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if attempt >= MAC_REFRESH_RETRIES:
                    raise
            except NativeError as e:
                if getattr(e, "local", False):          # not sent (retry-after stop): not a failure
                    raise
                delay = self._mac_backoff_ms() if (e.declared and e.code == MAC_REFRESH_BACKOFF_CODE) else 0
                if delay > 0:
                    self._refresh_retry_at = time.time() + delay / 1000.0
                else:
                    self._mac_refresh_stopped = True
                raise
            except httpx.HTTPError:
                self._mac_refresh_stopped = True
                raise
        r = ST.struct(res, "RefreshAccessTokenResponse")
        if not r or not r.get("accessToken"):
            self._mac_refresh_stopped = True
            raise NativeError("refresh", message="no accessToken in refresh response")
        self.access_token = r["accessToken"]
        v3 = self.token_v3                      # refreshToken: unchanged (never read by the app)
        v3["accessToken"] = self.access_token
        if r.get("durationUntilRefreshInSec") is not None:
            v3["durationUntilRefreshInSec"] = r["durationUntilRefreshInSec"]
        if r.get("tokenIssueTimeEpochSec"):
            v3["tokenIssueTimeEpochSec"] = r["tokenIssueTimeEpochSec"]
        else:
            # The old issue time with the new duration could make the next check due at once;
            # without the server's value no further timer refresh is made. 保守做法
            v3.pop("tokenIssueTimeEpochSec", None)
        pol = r.get("retryPolicy")
        if isinstance(pol, dict) and pol:
            v3["refreshApiRetryPolicy"] = {"initialDelayInMillis": pol.get(1), "maxDelayInMillis": pol.get(2),
                                           "multiplier": pol.get(3), "jitterRate": pol.get(4)}
        self._refresh_retry_at, self._mac_refresh_retry_ms = 0.0, None
        self._mac_refresh_stopped = False
        if self._mac_refresh_due():
            self._mac_refresh_stopped = True    # still due right after a refresh: never loop
        if self.on_token_refresh:
            self.on_token_refresh(dict(v3))
        return r

    # ── logout (AuthService.logoutV2, no arguments) ──

    def logout(self) -> str:
        """Sign this device out on the server; returns the AuthService path used (the device's
        first auth path only, no fallback to other paths)."""
        p = self.device.auth_paths[0]
        self.t.call(p, "logoutV2", [], headers=self._headers(), timeout=30)
        return p

    # ── profile / contacts / chats ──

    def get_all_contact_ids(self) -> list[str]:
        return [_s(m) for m in self.call("getAllContactIds", [[8, 1, self.sync_reason]]) or []]

    def get_profile(self) -> dict:
        """LINE for Mac: ProfileService.getProfile(1: GetProfileRequest {}) on the device's
        profile_path (/PFS4, GetProfileCommand service=140000) → {1: Profile}; profileId is not set.
        Devices without a profile path (Android) call TalkService getProfile(1: syncReason)."""
        path = getattr(self.device, "profile_path", None)
        if path:
            res = ST.struct(self.call("getProfile", [[12, 1, []]], path=path), "GetProfileResponse") or {}
            return res.get("profile") or {}
        return ST.struct(self.call("getProfile", [[8, 1, self.sync_reason]]), "Profile")

    def get_encrypted_identity(self) -> str:
        return _s(self.call("getEncryptedIdentity", [])) or ""

    def get_server_time(self) -> int:
        """TalkService getServerTime() on /S4 (GetServerTimeCommand service 0 / cmdId 10108; pargs
        write() 0x102cc5688 has no fields) → server time in ms."""
        return int(self.call("getServerTime", []) or 0)

    def get_all_chat_mids(self, with_member=True, with_invited=True) -> dict:
        res = self.call("getAllChatMids", [[12, 1, [[2, 1, with_member], [2, 2, with_invited]]],
                                           [8, 2, self.sync_reason]])
        return ST.struct(res, "GetAllChatMidsResponse")

    def get_chats(self, chat_mids: list[str], with_members=True, with_invitees=False) -> list[dict]:
        res = self.call("getChats", [[12, 1, [[15, 1, [11, chat_mids]], [2, 2, with_members],
                                              [2, 3, with_invitees]]], [8, 2, self.sync_reason]])
        return (ST.struct(res, "GetChatsResponse") or {}).get("chats") or []

    def get_contacts(self, mids: list[str]) -> dict[str, dict]:
        res = self.call("getContactsV2", [[12, 1, [[15, 1, [11, mids]]]], [8, 2, self.sync_reason]])
        entries = (ST.struct(res, "GetContactsV2Response") or {}).get("contacts") or {}
        return {mid: (e or {}).get("contact") or {} for mid, e in entries.items()}

    # ── messages ──

    def get_message_boxes(self, count=None, unread_only=None, last_messages=None) -> list[dict]:
        """LINE for Mac ChatListSyncRequest (0x1023a4114) → MessageBoxListRequest:
          3 activeOnly / 5 withUnreadCount   the same bool, ChatListSyncRequest+0x24 (0x1023a41a8 /
                  0x1023a41c8): false in the normal full sync (base constructor 0x1023a7304; the
                  only writer of 1 is requestLegacySync's 0x1023a831c). So no unread counts.
          6 lastMessagesPerMessageBoxCount   1 (0x1023a4198)
          8 lastOpRevision                   the local op revision (SessionManager vtable+0xe8,
                  0x1023a41e4–0x1023a41f8), here the PollingSession revision (_op_revision)
          1 minChatId only when paging; 2 maxChatId, 4 messageBoxCountLimit, 7 unreadOnly are not set.
        syncReason 4 FULL_SYNC. The app calls this only in its full sync; the arguments are ignored."""
        req = [[2, 3, False], [2, 5, False], [8, 6, 1], [10, 8, self._op_revision()]]
        return self._message_boxes(req)

    def _op_revision(self) -> int:
        """The local op revision. The app keeps it from its PollingSession, which starts with the
        initialising /S4 sync at every session start; getLastOpRevision is not called for this.
        Here the same: the revision listen() / the initialising sync has seen; when this client
        has none yet, the initialising sync is made once (_session_sync), as the app's session
        start would. No getLastOpRevision."""
        if not self._session_synced:
            self._session_sync()
        return int(self._revision or 0)

    def _message_boxes(self, req: list) -> list[dict]:
        res = self.call("getMessageBoxes", [[12, 2, req], [8, 3, self.sync_reason]])   # 4 FULL_SYNC
        boxes = (ST.struct(res, "MessageBoxList") or {}).get("messageBoxes") or []
        for b in boxes:
            b["lastMessages"] = self._decrypt(b.get("lastMessages") or [])
        return boxes

    def get_recent_messages(self, chat_mid: str, count: int = 50) -> list[dict]:
        """getRecentMessagesV2(2 messageBoxId, 3 messagesCount = min(count, 101)) (0x101d18c08);
        the request has no syncReason."""
        res = self.call("getRecentMessagesV2", [[11, 2, chat_mid], [8, 3, min(int(count), MAC_RECENT_MAX)]])
        return self._decrypt([ST.struct(m, "Message") for m in res or []])

    def get_previous_messages(self, chat_mid: str, end_delivered_time: int, end_message_id: int,
                              count: int = 50, with_read_count: bool = False) -> list[dict]:
        """Messages older than the oldest one shown (`end_delivered_time` / `end_message_id` are that
        message's). LINE for Mac fetchPrevMessages (0x101d313b0):
          1 messageBoxId, 2 endMessageId {1 deliveredTime of the oldest, 2 its id − 1}
          (0x101d31b80 `subs x8, x8, #1`), 3 min(100, count), 6 lastOpRevision (0x101d31c6c);
          4 withReadCount / 5 receivedOnly not set; syncReason 7 INTERNAL (0x101d31c8c).
        with_read_count is ignored."""
        req = [[11, 1, chat_mid],
               [12, 2, [[10, 1, int(end_delivered_time)], [10, 2, int(end_message_id) - 1]]],
               [8, 3, min(int(count), MAC_PREVIOUS_MAX)], [10, 6, self._op_revision()]]
        res = self.call("getPreviousMessagesV2WithRequest", [[12, 2, req], [8, 3, SYNC_REASON_INTERNAL]])
        return self._decrypt([ST.struct(m, "Message") for m in res or []])

    def _decrypt(self, messages: list[dict]) -> list[dict]:
        return self.e2ee.decrypt_messages(messages) if self.e2ee else messages

    @staticmethod
    def compose_mentions(parts: list, mac: bool = False) -> tuple[str, dict]:
        """Text + contentMetadata.MENTION from strings and {"mid", "name"} / {"all": True} parts
        (S/E are UTF-16 offsets as strings, M the mid, A="1" for @All)."""
        def u16(x: str) -> int:
            return len(x.encode("utf-16-le")) // 2
        text, mentionees = "", []
        for part in parts:
            if isinstance(part, str):
                text += part
                continue
            label = "@All" if part.get("all") else f"@{part.get('name') or 'Unknown'}"
            start = u16(text)
            text += label
            target = {"A": "1"} if part.get("all") else {"M": part["mid"]}
            span = {"S": str(start), "E": str(start + u16(label))}
            # Mac writes M / A, then S, then E into an insertion-ordered DataSet (0x10095df30,
            # AUDIT_MAC_E2EE §7 / §12 I2); Android's org.json puts S, E, then M (ne8.e.c())
            entry = {**target, **span} if mac else {**span, **target}
            mentionees.append(entry)
            if not text.endswith(" "):
                text += " "
        if len(mentionees) > MAX_MENTIONS:
            raise ValueError(f"at most {MAX_MENTIONS} mentions per message")
        meta = {"MENTION": json.dumps({"MENTIONEES": mentionees}, separators=(",", ":"))} if mentionees else {}
        return text, meta

    @staticmethod
    def _message_fields(m: dict) -> list:
        out = []
        for key, (ftype, fid) in ST.MESSAGE_WRITE.items():
            v = m.get(key)
            if v is None:
                continue
            if ftype == 13:
                v = [11, 11, {k: str(x) for k, x in v.items()}]
            elif ftype == 15:
                v = [ST.MESSAGE_LIST_ELEM.get(key, 11), list(v)]
            out.append([ftype, fid, v])
        return out

    def _to_type(self, to: str) -> int:
        return {"u": 0, "r": 1, "c": 2}.get(to[:1].lower(), 0)

    def _build_message(self, to: str, text: str | None, content_type: int, metadata: dict | None,
                       reply_to: str | None) -> dict:
        """The Message the app would send. LINE for Mac (0x101d2bc20): id = "l" + CFUUID string
        (upper case, with hyphens), toType / from / to set (0x101d2bc88..a8), createdTime from the
        clock (0x101d2bcec); hasContent / sessionId are never set on outgoing messages (their
        setters are only called in CChatMessage::update), so they are not sent."""
        msg = {"from": self.mid, "to": to, "toType": self._to_type(to), "id": "l" + str(uuid.uuid4()).upper(),
               "createdTime": int(time.time() * 1000), "text": text, "contentType": content_type,
               "contentMetadata": dict(metadata or {})}
        if reply_to:
            # messageRelationType REPLY(3), relatedMessageServiceCode TALK(1) (Mac 0x101d2a8a8;
            # Android jm8.rd / jm8.tg)
            msg.update({"relatedMessageId": reply_to, "messageRelationType": 3, "relatedMessageServiceCode": 1})
        return msg

    def _check_sendable(self, to: str, content_type: int, reply_to: str | None) -> None:
        """Raise when the app would not send this message with TalkService.sendMessage."""

    def send_message(self, to: str, text: str | None = None, *, content_type: int = 0,
                     metadata: dict | None = None, reply_to: str | None = None, _plain: bool = False,
                     plain_drop: tuple = ()) -> dict:
        """sendMessage(1 seq, 2 Message). E2EE when the chat negotiated it; reply via relatedMessageId.

        Encrypted sends that fail are handled as the app does (see E2EEPolicy): plaintext,
        renegotiate or a new group key, at most `e2ee_policy.max_attempts` sendMessage calls per
        message, all with the same reqSeq (the app counts errors per reqSeq); other codes fail."""
        self._check_sendable(to, content_type, reply_to)
        msg = self._build_message(to, text, content_type, metadata, reply_to)
        policy = self.e2ee_policy
        seq = self._send_message_seq()
        # SendMessageTask 0x101fbcda4: needToEncrypt = isE2EEAvailable() && !isPlainText
        plain = _plain or not self.e2ee or not self.e2ee_available()
        for attempt in range(1, policy.max_attempts + 1):
            out = msg if plain else self.e2ee.encrypt_message(msg)
            try:
                res = self.call("sendMessage", [[8, 1, seq], [12, 2, self._message_fields(out)]])
            except NativeError as e:
                switch_on = self._mac_switch_refresh(e.code)
                if out is msg and e.code == 82 and switch_on and self.e2ee and not _plain \
                        and attempt < policy.max_attempts:
                    # 82 on a plain send because the switch was off: the refreshed settings turned
                    # it on → the pending message is negotiated and encrypted (requestAll)
                    self.e2ee.negotiate(to, force=True)
                    plain = False
                    continue
                if out is msg or attempt >= policy.max_attempts:
                    raise
                if e.code in policy.plain:
                    self.e2ee.mark_plain(to)
                    plain = True
                    if plain_drop and msg.get("contentMetadata"):
                        # media resend as plain text (resendType 2) puts back only ENC_KM; keys that
                        # only exist for the encrypted payload (FILE_NAME of a flow-2 image) are dropped
                        msg = {**msg, "contentMetadata": {k: v for k, v in msg["contentMetadata"].items()
                                                          if k not in plain_drop}}
                elif e.code in policy.renegotiate:
                    self.e2ee.negotiate(to, force=True)
                elif e.code in policy.regroup and to[:1] not in ("u", "U"):
                    self.e2ee.register_group_key(to, attempts=1)
                else:
                    raise
                continue
            sent = ST.struct(res, "Message") or {}
            out = {**msg, **{k: v for k, v in sent.items() if k in ("id", "createdTime")}}
            if isinstance(sent.get("contentMetadata"), dict):
                # the response Message's own map: SendMessageTask::onSendMessage reads its "GID"
                # (0x101fbe5f8) for flow-2 image groups (AUDIT_MAC_MEDIA §17.2)
                out["responseContentMetadata"] = sent["contentMetadata"]
            return out
        raise AssertionError("unreachable")

    def _mac_switch_refresh(self, code) -> bool:
        """handleE2EEErrorCodeInternal's settings refresh (LINE for Mac only): 87 / 89 refresh both,
        82 / 99 refresh what is off, each marked in flight (60 s). Returns whether E2EE is
        available afterwards (fullsync.refresh_e2ee_switch)."""
        if self.platform != "mac" or not self.e2ee or code not in (82, 87, 89, 99):
            return False
        from . import fullsync
        enable, function = fullsync.switch_flags(self)
        if code in (87, 89):
            fullsync.refresh_e2ee_switch(self, True, True)
        elif not (enable and function):
            fullsync.refresh_e2ee_switch(self, not enable, not function, in_flight=True)
        else:
            return True
        return self.e2ee_available()

    def get_e2ee_public_keys(self):
        """TalkService getE2EEPublicKeys() on /S4, no arguments (pargs 0x102cc974c): the account's
        own registered keys. LINE for Mac sends it at every start once its database is ready
        (LoginManager::onStorageInitialized → 0x101c00c98 → checkE2EEKeyExchange(force)), when a
        session exists and isE2EEAvailable() (AUDIT_MAC_E2EE §0.1-6, §11 H)."""
        return self.call("getE2EEPublicKeys", [])

    def e2ee_available(self) -> bool:
        """Whether the account encrypts at all (Mac isE2EEAvailable, mac_e2ee.py)."""
        fn = getattr(self.e2ee, "available", None)
        return bool(self.e2ee) and (fn() if callable(fn) else True)

    def unsend_message(self, message_id: str) -> None:
        self.call("unsendMessage", [[8, 1, self._unsend_seq()], [11, 2, message_id]])

    # ── read receipts ──

    def send_chat_checked(self, chat_mid: str, last_message_id: str) -> None:
        # 4 sessionId (byte) is always written: Mac sendChatChecked_pargs 0x102cbab60 (no isset
        # check), Android LegacyTalkServiceClientImpl$e.b() sets it to 0. Mac: seq 538, sessionId 0
        # (requestMarkAsRead 0x101d14e7c).
        self.call("sendChatChecked", [[8, 1, self._chat_checked_seq()], [11, 2, chat_mid],
                                      [11, 3, last_message_id], [3, 4, 0]])

    def get_message_read_range(self, chat_mids: list[str]) -> list[dict]:
        """Read ranges of chats being opened: syncReason 8 (verifyAndRestoreChatData, 0x101d794dc)."""
        res = self.call("getMessageReadRange", [[15, 2, [11, chat_mids]], [8, 3, self.read_range_sync_reason]])
        return [ST.struct(r, "TMessageReadRange") for r in res or []]

    # ── E2EE service calls (used by NativeE2EE) ──

    def negotiate_e2ee_public_key(self, mid: str) -> dict:
        return ST.struct(self.call("negotiateE2EEPublicKey", [[11, 2, mid]]), "E2EENegotiationResult")

    def get_e2ee_public_key(self, mid: str, key_version: int, key_id: int) -> dict:
        return ST.struct(self.call("getE2EEPublicKey", [[11, 2, mid], [8, 3, key_version], [8, 4, key_id]]),
                         "E2EEPublicKey")

    def get_last_e2ee_public_keys(self, chat_mid: str) -> dict:
        res = self.call("getLastE2EEPublicKeys", [[11, 2, chat_mid]]) or {}
        return {_s(k): ST.struct(v, "E2EEPublicKey") for k, v in res.items()}

    def get_last_e2ee_group_shared_key(self, key_version: int, chat_mid: str) -> dict:
        return ST.struct(self.call("getLastE2EEGroupSharedKey", [[8, 2, key_version], [11, 3, chat_mid]]),
                         "E2EEGroupSharedKey")

    def get_e2ee_group_shared_key(self, key_version: int, chat_mid: str, group_key_id: int) -> dict:
        res = self.call("getE2EEGroupSharedKey", [[8, 2, key_version], [11, 3, chat_mid], [8, 4, group_key_id]])
        return ST.struct(res, "E2EEGroupSharedKey")

    def register_e2ee_group_key(self, key_version, chat_mid, members, key_ids, wrapped) -> dict:
        res = self.call("registerE2EEGroupKey", [[8, 2, key_version], [11, 3, chat_mid], [15, 4, [11, members]],
                                                 [15, 5, [8, key_ids]], [15, 6, [11, list(wrapped)]]])
        return ST.struct(res, "E2EEGroupSharedKey")

    def acquire_encrypted_access_token(self, feature_type: int = 2) -> str:
        return _s(self.call("acquireEncryptedAccessToken", [[8, 2, feature_type]]))

    def determine_media_message_flow(self, chat_mid: str) -> dict:
        return ST.struct(self.call("determineMediaMessageFlow", [[12, 1, [[11, 1, chat_mid]]]]),
                         "DetermineMediaMessageFlowResponse")

    # ── events: LINE for Mac PollingSession (AUDIT_MAC_UNKNOWNS2 §3) ──
    #
    # App: PollingSession::login(opRev) sets count 200 and zeroes lastRevision / lastGlobalRevision
    # / lastIndividualRevision (0x1014b78c0..0x1014b7948). startPollingPrivate (0x1014b8f5c) runs
    # performSyncCmd: first the initialising sync on /S4 (40 s), and once its answer arrived
    # (onSyncCmdInitialResponse sets opFetcher+0x81, 0x1014b80bc) the long poll on /SYNC4. The
    # SyncRequest (onHttpClientConnected 0x1014ba204): 1 lastRevision, 2 count 200,
    # 3 lastGlobalRevision, 4 lastIndividualRevision; 5 fullSyncRequestReason / 6
    # lastPartialFullSyncs only when set (0x1014ba39c / 0x1014ba410) — we never have them, so they
    # are never sent. getLastOpRevision (performGetLastOpRevCmd 0x1014b9038) is only used when the
    # session is initialised AND this+0xd0 <= 0; what +0xd0 holds is NOT confirmed, so it is never
    # called automatically: without a revision after the initialising sync, listening stops.
    # lastGlobalRevision / lastIndividualRevision: 0 after PollingSession::login, then the events'
    # lastRevision (see _mac_events, processSyncCmdResponseForUEN 0x1014bf690).
    #
    # fullSyncResponse (processSyncCmdResponseForFullSync 0x1014bf330): lastRevision = nextRevision
    # (0x1014bf3ec–0x1014bf400), then RegistrationService runs the full sync (requestSync(true)).
    # LINE for Mac (platform "mac"): the full sync of src/native/fullsync.py runs right after that
    # answer was handled (types 2,5,0,6,7,1,4,9,10,8) and fills the local cache
    # (sync_cache.py). It runs in the thread that read the answer, so polling waits for it: the
    # app calls setActivated(false) (0x1014bf3b8) and whether polling goes on meanwhile is not
    # confirmed; waiting sends fewer requests at once. reasons only change the log in the app.
    # Other platforms: only nextRevision is taken. A partialFullSyncResponse
    # (onSessionPartialFullSyncResponseReceived) is not handled: it stops listening.

    def get_last_op_revision(self) -> int:
        """TalkService getLastOpRevision (/S4). Not called by listen() / the reads (see above)."""
        rev = int(self.call("getLastOpRevision", []) or 0)
        self._revision = max(rev, self._revision or 0)
        return rev

    def sync_once(self, last_revision: int, global_rev: int = 0, individual_rev: int = 0,
                  count: int = MAC_SYNC_COUNT, timeout: float = LONG_POLL_TIMEOUT_S, *,
                  path: str | None = None) -> dict:
        """One TalkService.sync on `path` (default: the long poll path /SYNC4)."""
        req = [[10, 1, last_revision], [8, 2, count], [10, 3, global_rev], [10, 4, individual_rev]]
        res = self.call("sync", [[12, 1, req]], path=path or self.device.sync_path, timeout=timeout)
        return ST.struct(res, "SyncResponse") or {}

    def _apply_sync(self, resp: dict, *, initial: bool) -> list[dict]:
        """Operations of a sync answer; advances self._revision (op revisions, or a full sync's
        nextRevision). Raises when the answer cannot be followed the way the app would."""
        before = int(self._revision or 0)
        ops = ((resp.get("operationResponse") or {}).get("operations")) or []
        rev = before
        for op in ops:
            rev = max(rev, int(op.get("revision") or 0))
        if self.platform == "mac":
            # op 47 "line-premium" → updatePremiumInfo(3) in the app: not kept (MCP scope only)
            if ops:
                self._mac_merge_ops(ops)
            self._mac_events((resp.get("operationResponse") or {}))
        if resp.get("partialFullSyncResponse"):
            raise NativeError("sync", message="the server asked for a partial full sync, which this client "
                              "does not implement (the app's procedure is not traced); listening stopped")
        full = resp.get("fullSyncResponse")
        if full:
            nxt = int(full.get("nextRevision") or 0)
            if nxt <= 0 or (not initial and not ops and nxt <= before):
                raise NativeError("sync", message="the server asked for a full sync without a usable "
                                  "nextRevision; listening stopped (no full sync is run on it)")
            rev = nxt
            if self.platform == "mac":
                self._full_sync_pending = list(full.get("reasons") or [])
        if self.platform == "mac" and rev != before:
            try:                                         # the app's stored local revision ("_lrk")
                from .local_store import LocalStore, local_file
                LocalStore(local_file(self.device.tokens_file), self.mid).put("session", "lastRevision", rev)
            except Exception:
                pass
        self._revision = rev
        return ops

    def _mac_merge_ops(self, ops: list[dict]) -> None:
        """LINE for Mac's handling of received operations that keeps local state:
          ChatServiceImpl ChatMergeTask → the per-chat unread counters (sync_cache.apply_unread_ops)
          SettingServiceImpl::onSessionOperationsReceived (0x1023c4720) → UPDATE_SETTINGS (36) /
            NOTIFIED_FORCE_SYNC (42) refresh the stored settings / configurations and the E2EE
            switch (fullsync.settings_operation).
          ContactService → ContactMergeTask and GroupService → GroupMergeTask → the cached friends,
            groups and members, with the getContactsV3 / getChats requests the app makes for
            them (ops_cache.update_from_ops, AUDIT_MAC_OPS_CACHE.md)."""
        from . import fullsync, ops_cache, sync_cache
        try:
            path = self.cache_path()
            with self._unread_lock:
                data = sync_cache.load(path)
                if sync_cache.apply_unread_ops(data, ops, self.mid):
                    sync_cache.save(path, data)
        except Exception:
            pass
        for op in ops:
            if int(op.get("type") or 0) in (36, 42):
                try:
                    fullsync.settings_operation(self, op)
                except Exception:
                    pass
        try:
            ops_cache.update_from_ops(self, ops, lock=self._unread_lock)
        except Exception:
            pass

    # Global / individual events (PollingSession processSyncCmdResponseForUEN 0x1014bf690): when an
    # answer's events carry lastRevision > 0 it replaces lastIndividualRevision / lastGlobalRevision
    # (no comparison, 0x1014bf724 / 0x1014bf7f8) and the events go to the listeners. Global events
    # → SettingServiceImpl::onSessionGlobalEventsReceived (0x1023c66d0): per GlobalEvent a delay of
    # 0 when maxDelayHardLimit, else minDelayInMinutes + rand() % (max − min + 1) minutes
    # (0x1023c6818–0x1023c68ac); processGlobalEvent (0x1023c63ec) maps the event type to an internal
    # job (table 0x1023c6594: 11 "configuration" → 1) and adds a timer job unless one for that job
    # is waiting (0x1023b82c4 / 0x1023b7fa0 "timer job already exists"). Job 1 runs
    # getConfigurations(…, 0) (0x1023c97ec → +0x4e8 0x1023c1490). Other jobs (notices, stickers,
    # tabs, chat effects…) refresh UI resources and are not done here.
    GLOBAL_EVENT_CONFIGURATION = 11

    def _mac_events(self, op_resp: dict) -> None:
        ind = op_resp.get("individualEvents") or {}
        if int(ind.get("lastRevision") or 0) > 0:
            self._individual_rev = int(ind["lastRevision"])
        glob = op_resp.get("globalEvents") or {}
        if int(glob.get("lastRevision") or 0) > 0:
            self._global_rev = int(glob["lastRevision"])
        for ev in (glob.get("events") or {}).values():
            if not isinstance(ev, dict) or int(ev.get("type") or 0) != self.GLOBAL_EVENT_CONFIGURATION:
                continue
            if ev.get("maxDelayHardLimit"):
                minutes = 0
            else:
                import random
                lo, hi = int(ev.get("minDelayInMinutes") or 0), int(ev.get("maxDelayInMinutes") or 0)
                minutes = lo + random.randrange(max(1, hi - lo + 1))
            self._schedule_global_job(1, minutes * 60)

    def _schedule_global_job(self, job: int, delay_s: float) -> None:
        old = self._global_event_jobs.get(job)
        if old is not None and old.is_alive():
            return                                       # "timer job already exists"

        def run():
            if job == 1:
                from . import fullsync
                cmap = fullsync.request_configurations(self)
                if cmap is not None:
                    fullsync.on_configurations_answer(self, cmap)
        t = threading.Timer(delay_s, run)
        t.daemon = True
        self._global_event_jobs[job] = t
        t.start()

    def unread_state(self) -> dict:
        """{chat id: unread state} kept from operations / the full sync (LINE for Mac)."""
        from . import sync_cache
        return sync_cache.load(self.cache_path()).get("unread") or {}

    # ── LINE for Mac full sync + local cache (src/native/fullsync.py, sync_cache.py) ──

    def cache_path(self) -> Path:
        from . import sync_cache
        return sync_cache.cache_file(self.device, self.mid)

    def _run_pending_full_sync(self) -> dict | None:
        """Run the full sync a fullSyncResponse asked for (LINE for Mac only), once; failures of a
        SyncType are recorded in the result, never retried."""
        if self.platform != "mac" or self._full_sync_pending is None:
            return None
        with self._full_sync_lock:
            if self._full_sync_pending is None:
                return self.full_sync_result
            reasons, self._full_sync_pending = self._full_sync_pending, None
            from .fullsync import MacFullSync
            result = MacFullSync(self, self.cache_path()).run()
            result["fullSyncReasons"] = reasons
            from . import sync_cache
            sync_cache.save(self.cache_path(), result)
            self.full_sync_result = result
            return result

    def sync_cache(self) -> dict:
        """The cached full sync data of this account (LINE for Mac). When there is none yet and
        this client has not made its initialising /S4 sync, that sync is made now (as the app's
        PollingSession does at session start); if its answer carries fullSyncResponse the full
        sync runs and fills the cache. Nothing else is sent: without fullSyncResponse the result
        stays empty ("serverRequestedFullSync" False)."""
        from . import sync_cache
        data = sync_cache.load(self.cache_path())
        if not data.get("steps") and not self._session_synced:
            self._session_sync()
            data = sync_cache.load(self.cache_path())
        data.setdefault("serverRequestedFullSync", bool(data.get("steps")))
        return data

    def _session_sync(self) -> list[dict]:
        """The PollingSession's initialising sync on /S4 (40 s, count 200), once per client.
        lastRevision is this client's revision (0 when it has none, like a fresh session); its
        operations are kept for the next listen()."""
        resp = self.sync_once(int(self._revision or 0), self._global_rev, self._individual_rev,
                              MAC_SYNC_COUNT, MAC_INIT_SYNC_TIMEOUT_S,
                              path=self.talk_path)
        ops = self._apply_sync(resp, initial=True)
        self._session_synced = True
        self._pending_ops.extend(ops)
        if int(self._revision or 0) <= 0:
            raise NativeError("sync", message="no revision after the initialising sync; the app would "
                              "then call getLastOpRevision under a condition that is not confirmed "
                              "(PollingSession this+0xd0 <= 0), so nothing more is sent")
        self._run_pending_full_sync()
        return ops

    def _deliver(self, op: dict, on_operation: Callable[[dict], None]) -> None:
        if op.get("message"):
            op["message"] = self._decrypt([op["message"]])[0]
        on_operation(op)

    def listen(self, on_operation: Callable[[dict], None], start_revision: int | None = None) -> None:
        """Poll until stop(); calls on_operation(op) for each Operation (messages decrypted).

        Like the app's PollingSession: the initialising /S4 sync once per client (lastRevision =
        start_revision, or this client's revision, or 0), then the /SYNC4 long poll (count 200,
        36000 s timeout). After an answer that moved no revision the next poll waits min(10, 2·n)
        s (n = such answers in a row, lowered by 1 by any other answer). Failures follow
        PollingSession::performFailureAction (see _poll_failure): retryable ones restart polling
        after 5 s at most twice; the third, and every failure the app hands to the session's
        recovery / failure path, stop listening and raise (the recovery's LegyFailoverTask is not
        reproduced)."""
        self._stop.clear()
        if start_revision is not None and not self._session_synced:
            self._revision = int(start_revision)
        while not self._session_synced and not self._stop.is_set():
            try:
                self._session_sync()
            except Exception as e:
                if self._session_synced:
                    raise
                self._poll_wait(self._poll_failure(e))
        self._poll_failures = 0
        while self._pending_ops and not self._stop.is_set():
            self._deliver(self._pending_ops.pop(0), on_operation)
        while not self._stop.is_set():
            before = (int(self._revision or 0), self._individual_rev, self._global_rev)
            try:
                resp = self.sync_once(int(self._revision or 0), self._global_rev, self._individual_rev)
            except Exception as e:
                self._poll_wait(self._poll_failure(e))
                continue
            self._poll_failures = 0                      # performSuccessAction 0x1014bc7ec
            for op in self._apply_sync(resp, initial=False):
                self._deliver(op, on_operation)
            self._run_pending_full_sync()
            after = (int(self._revision or 0), self._individual_rev, self._global_rev)
            if after == before:
                self._poll_overlap += 1
                self._poll_wait(min(MAC_POLL_OVERLAP_MAX_S, 2 * self._poll_overlap))
            else:
                self._poll_overlap = max(0, self._poll_overlap - 1)

    def _poll_wait(self, seconds: float) -> None:
        """startPolling(delay): a timer of min(35, delay) s when delay > 0 (0x1014b8e18–0x1014b8eac)."""
        if seconds and seconds > 0:
            self._stop.wait(min(MAC_POLL_DELAY_CAP_S, seconds))

    def _poll_failure(self, e: Exception) -> float:
        """PollingSession::performFailureAction (0x1014bc950) for a failed sync: returns the delay
        before polling again, or raises when the app would stop polling (closeType handed to
        SessionManager::onPollingSessionFailed 0x10150bef8, whose recovery / failure path —
        SessionRecoveryManager::startRecovering 0x10152e18c with LegyFailoverTask — is not
        reproduced here).

        TalkException: codes in MAC_POLL_FATAL_CODES stop; 119 was already refreshed by call();
        others are retryable. Other failures: a connection error (commlib -2 / -8, 0x101413bec) →
        closeType 2; HTTP 420 → 10; HTTP 403 with more than 3 failures → 10; a retry-after header →
        31 (the transport has stopped every request, see transport.py); everything else (5xx /
        401 / 400 / timeouts / TApplicationException) is retryable."""
        if not isinstance(e, (NativeError, httpx.HTTPError)):
            raise e
        if getattr(e, "local", False) or getattr(self.t, "stopped_by_retry_after", None) is not None:
            raise e                                      # closeType 31 (retry-after)
        if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
            raise e                                      # closeType 2 → session recovery
        if isinstance(e, NativeError):
            if e.declared:
                if e.code in MAC_POLL_FATAL_CODES or e.code == 119:
                    raise e
            elif e.status is None and e.code is None:
                raise e                                  # our own stop (full sync / revision)
            elif e.status == 420:
                raise e
            elif e.status == 403 and self._poll_failures > 3:
                raise e
        self._poll_failures += 1
        if self._poll_failures > MAC_POLL_MAX_RETRIES:
            raise e                                      # closeType 4 → session recovery
        return max(MAC_POLL_RETRY_MIN_S, min(MAC_POLL_RETRY_MAX_S, 2 * self._poll_failures))

    def iter_messages(self) -> Iterator[dict]:
        """Convenience: yields incoming messages (RECEIVE_MESSAGE=26, SEND_MESSAGE=25) from listen()."""
        import queue
        q: "queue.Queue[dict]" = queue.Queue()
        th = threading.Thread(target=self.listen, args=(lambda op: op.get("type") in (25, 26) and q.put(op["message"]),),
                              daemon=True)
        th.start()
        while not self._stop.is_set():
            try:
                yield q.get(timeout=1)
            except queue.Empty:
                continue

    def stop(self) -> None:
        self._stop.set()

    # ── media (OBS) ──

    @property
    def media(self):
        if getattr(self, "_media", None) is None:
            from .media import NativeMedia
            self._media = NativeMedia(self)
        return self._media

    def send_media(self, to: str, data: bytes, name: str, photo_resolution: str = "original",
                   as_file: bool = False) -> dict:
        return self.media.send(to, data, name, photo_resolution, as_file)

    def download_media(self, message: dict, preview: bool = False) -> dict:
        return self.media.download(message, preview)
