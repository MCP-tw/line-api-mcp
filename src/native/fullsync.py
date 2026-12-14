"""
LINE for Mac 26.5.0 (build 3975) full sync, as RegistrationService / SyncManager run it, plus the
local cache it fills (sync_cache.py). Evidence: line-api-research scratchpad/re
AUDIT_MAC_FULLSYNC.md, AUDIT_MAC_UNKNOWNS2.md and handoff/mac_fullsync.md; argument field ids
from the *_pargs write() functions (batch.py), response field ids from the read() functions.

Trigger (AUDIT_MAC_FULLSYNC §1, §4): only a sync answer with fullSyncResponse. PollingSession
processSyncCmdResponseForFullSync (0x1014bf330) sets lastRevision = nextRevision and calls
RegistrationService::onSessionFullSyncResponseReceived (0x10239c088) → requestSync(syncAll=true)
(0x10239c0a8–0x10239c0b4), reason 4 (0x102399fd4). Nothing else starts it here (no full sync of
our own at login / start; the app has none either: no requestSync caller among the
RegistrationService users, onAuthManagerLoginResult 0x10150d224 does not call it).

Order (generateSyncSequence 0x10239a164, table 0x10585365c): 2, 5, 0, 6, 7, 1, 4, 9, 10, 8.
SyncManager::consumeQueue (0x1023a23cc) runs one SyncType at a time and stores
lastRequestedSyncType before each (0x1023a2538–0x1023a259c). 10 SubProfile sends nothing unless
the account has several profiles (then its call is not confirmed and it stays off); 8 Message
fetches every chat's messages (AUDIT_MAC_UNREAD_SWITCH §E).

Failures: the app retries each command up to function.sync.category_sync_max_retry_count
(default 10, 0x1023a7634) with a back-off that is not confirmed, so nothing is retried here: a
failed step is recorded, the next SyncType runs (onSyncFailed 0x10239b7f4 does not stop the
queue), and the full sync is never restarted on its own.

Requests the app sends without waiting for an answer (same loop, no callback in between) are
sent in parallel here too (decided by the user): the six id requests of SyncType 1
(0x1023a8d7c–0x1023a8e24), every getContactsV3 batch (loop 0x1023ace6c), every getChats batch
(0x1023aa2c0 / 0x1023aa400), every getBuddyDetail (loop 0x1023ad8d4–0x1023ada88) and the six
/US4 getSetting (loop 0x1023b5940–0x1023b5b54). Each batch is its own request with the app's
arguments.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import config
from . import structs as ST
from . import sync_cache
from .transport import _s

# SyncType (RegistrationService factory 0x1023a77d8)
SETTINGS, LINE_CONTACTS, LAST_REVISION, CHAT_LIST = 0, 1, 2, 4
PROFILE, USER_SETTINGS, CONFIGURATION, MESSAGE, PREMIUM, SUB_PROFILE = 5, 6, 7, 8, 9, 10
SYNC_TYPE_NAMES = {0: "SETTINGS", 1: "LINE_CONTACTS", 2: "LAST_REVISION", 4: "CHAT_LIST", 5: "PROFILE",
                   6: "USER_SETTINGS", 7: "CONFIGURATION", 8: "MESSAGE", 9: "PREMIUM_STATUS",
                   10: "SUB_PROFILE"}
SYNC_ORDER = (2, 5, 0, 6, 7, 1, 4, 9, 10, 8)            # 0x10585365c
NOT_SENT: dict = {}

SYNC_REASON_FULL_SYNC = 4                      # every SyncRequest (base constructor 0x1023a72bc)
CONFIGURATION_SYNC_REASON = 3                  # ConfigurationSyncRequest 0x1023a6df8 `mov w6,#3`
INT64_MAX = 0x7FFFFFFFFFFFFFFF
MESSAGES_PER_PAGE = 100                        # 0x1023b3fa8 `mov w1,#0x64`

# Paths (service id → path, 0x10146aa00): 120000 RelationService /RE4 (0x10146af7c),
# 1 BuddyService /BUDDY4 (0x10146ac78); SettingsService /US4 set by UserSettingsSyncRequest
# (0x1023b5a08); ProfileService /PFS4 = device.profile_path (0x10146afdc).
RELATION_PATH = "/RE4"
BUDDY_PATH = "/BUDDY4"
USER_SETTINGS_PATH = "/US4"

# UserSettingsSyncRequest run (0x1023b5790): one getSetting per key, in this order.
USER_SETTING_KEYS = ("chat.keywordhighlight", "chat.keywordhighlight.enc", "chat.folder",
                     "chat.autosuggest.customtags", "sticker.keyboard.order", "sticon.keyboard.order")

# Server configuration keys and the app's defaults.
CFG_USE_CONTACTS_V3 = "function.client_internal.use_getcontacts_v3"   # "N" → legacy (0x101fd4138)
CFG_CONTACTS_BATCH = "limit.sync.contacts"                            # 0x101fd7b04, default 100
CFG_GROUPS_BATCH = "limit.sync.groups"                                # 0x10203a65c, default 10
DEFAULT_CONTACTS_BATCH = 100
DEFAULT_GROUPS_BATCH = 10

# Relation id requests (SyncType 1, V3). Argument struct (write() of each Request, batch.py):
#   GetUserFriendIdsRequest 0x1027ec2e8 / GetBotFriendIdsRequest:  1 userPageToken|botPageToken
#       (optional), 2 i32 blockStatus — the app sets 0 (0x1023a92c8, 0x1023a95c4)
#   GetUserBlockIdsRequest 0x1027ecf78 / GetBotBlockIdsRequest 0x1027ed3a8: 1 token (optional),
#       2 i32 deleteFilter — not set by the app, written unconditionally; the value is the thrift
#       constructor's: 2 (0x1029e0224 / 0x1029e05c0 `mov w9,#0x2; str w9,[x8,#0x20]`); the
#       DataSet → struct copy (0x102a5f1d0) only overwrites it when the key is present
#   GetUserRecommendIdsRequest 0x1027ecb48: 1 userPageToken (optional), 2 i32 blockStatus — not
#       set by the app; constructor value 0 (0x1029dfe90 `str wzr,[x8,#0x20]`)
# pargs: {1: request} (0x102adfb98, 0x102adffb0, 0x102ae07e0, 0x102ae0bf8, 0x102ae03c8).
# Response (read() 0x1027ec418 / 0x1027ec848 / 0x1027ed0a8 / 0x1027ed4d8 / 0x1027ecc78):
#   1 set<string> mids, 2 string next page token → structs "RelationIdsResponse".
# The token is sent again until the response has none (callback 0x1023aba04 → 0x1023abbc8).
ID_REQUESTS = (
    # (cache key, method, field 2 value)
    ("userFriend", "getUserFriendIds", 0),
    ("botFriend", "getBotFriendIds", 0),
    ("userBlock", "getUserBlockIds", 2),
    ("botBlock", "getBotBlockIds", 2),
    ("userRecommend", "getUserRecommendIds", 0),
)
FRIEND_KEYS = ("userFriend", "botFriend")

# getContactsV3 response element: ContactEntryV3, read() 0x1027e5614 + DataSet keys (0x102a59648):
#   1 targetUserMid, 2 i32 userType, 3 targetProfileDetail, 4 friendDetail, 5 blockDetail,
#   6 recommendationDetail, 7 notificationSettingEntry
# targetProfileDetail (0x1027e1368 / 0x102a55f64): 1 snapshotTimeMillis, 2 profileName,
#   3 picturePath, 4 statusMessage {1 content, 2 meta}, 9 pictureStatus, 10 profileId,
#   11 hiddenFromList
# friendDetail (0x1027e2b48): union 1 user {1 createdTime, 3 overriddenName, 4 favoriteTime,
#   6 hidden} / 2 bot {1 createdTime, 4 favoriteTime, 6 hidden} / 3 notFriend
# blockDetail (0x1027e3360): union 1 user / 2 bot / 3 notBlocked
USER_TYPE_BOT = 2      # the getBuddyDetail filter compares userType with 2 (0x1000e6208)


def contact_from_v3(entry: dict) -> dict:
    """ContactEntryV3 (field ids, see above) → the contact shape of src/account/backend.py."""
    prof = entry.get(3) if isinstance(entry.get(3), dict) else {}
    status = prof.get(4)
    status = _s(status.get(1)) if isinstance(status, dict) else None
    friend = entry.get(4) if isinstance(entry.get(4), dict) else {}
    detail = friend.get(1) if isinstance(friend.get(1), dict) else friend.get(2)
    detail = detail if isinstance(detail, dict) else {}
    block = entry.get(5) if isinstance(entry.get(5), dict) else {}
    user_type = entry.get(2)
    out = {
        "mid": _s(entry.get(1)),
        "displayName": _s(prof.get(2)),
        "displayNameOverridden": _s(detail.get(3)) or None,
        "statusMessage": status or None,
        "picturePath": _s(prof.get(3)),
        "pictureStatus": _s(prof.get(9)),
        "snapshotTimeMillis": prof.get(1),
        "userType": user_type,
        "capableBuddy": user_type == USER_TYPE_BOT,
        "isFriend": bool(friend) and 3 not in friend,
        "isBlocked": bool(block) and 3 not in block,
        "favoriteTime": detail.get(4),
        "hidden": detail.get(6),
    }
    return {k: v for k, v in out.items() if v is not None}


def is_buddy(entry: dict) -> bool:
    """onGetContacts (0x1023acf70) collects mids for getBuddyDetail with 0x1000e61e4 on the contact
    built from the ContactEntryV3 (0x101fe886c copies mid, userType, targetProfileDetail,
    friendDetail, blockDetail, recommendationOrNot, notificationSettingEntry):
      targetProfileDetail.snapshotTimeMillis >= 1  →  userType == 2
      otherwise                                    →  bit 5 of "attributes"
    The contact built from a V3 entry has no "attributes" key (none of the copied keys), so the
    second branch reads 0 → not a buddy (a missing DataSet key read as 0: 部分確認)."""
    prof = entry.get(3) if isinstance(entry.get(3), dict) else {}
    snap = prof.get(1) or 0
    return int(snap) >= 1 and entry.get(2) == USER_TYPE_BOT


class StepFailed(Exception):
    pass


def _int_config(cfg: dict, key: str, default: int) -> int:
    """toInt(value, default) (0x1013a9684). A value that is not a positive integer uses the default
    (≤ 0 would make the batching loop never end; the app's guard for that was not traced)."""
    try:
        n = int(str(cfg.get(key, "")).strip())
    except ValueError:
        return default
    return n if n > 0 else default


class MacFullSync:
    """One full sync (syncAll=true, reason 4). run() returns the cache dict it wrote."""

    def __init__(self, client, path=None, *, max_workers: int = 32, log=None):
        self.c = client
        self.path = path or sync_cache.cache_file(client.device, client.mid)
        self.max_workers = max_workers
        self.log = log or (lambda msg: None)
        old = sync_cache.load(self.path)
        # Kept from before: the configuration (its revision is sent back, 0x102e4831c), the stored
        # Settings (the app's lineSettings row stays until a new answer replaces it: a failed
        # step 0 must not switch E2EE off) and the per-chat unread counters (the chat table)
        self.data: dict = {"mid": client.mid, "configurations": old.get("configurations") or {}}
        for key in ("settings", "unread"):
            if old.get(key):
                self.data[key] = old[key]
        self._data_lock = threading.Lock()

    # ── helpers ──

    def _save(self) -> None:
        sync_cache.save(self.path, self.data)

    def _call(self, method, params, path=None):
        return self.c.call(method, params, path=path)

    def _parallel(self, fns: list):
        """Run every fn at once (one thread each, at most max_workers at a time); returns the
        results in order, or raises the first exception after all have finished."""
        if not fns:
            return []
        with ThreadPoolExecutor(max_workers=max(1, min(self.max_workers, len(fns)))) as ex:
            futs = [ex.submit(f) for f in fns]
            results, err = [], None
            for f in futs:
                try:
                    results.append(f.result())
                except Exception as e:                  # noqa: BLE001 — reported by the step
                    results.append(None)
                    err = err or e
        if err:
            raise err
        return results

    @property
    def configurations(self) -> dict:
        return (self.data.get("configurations") or {}).get("configMap") or {}

    # ── run ──

    def run(self) -> dict:
        steps: dict = {}
        self.data["steps"] = steps
        self.data["startedAt"] = int(time.time() * 1000)
        for st in SYNC_ORDER:
            name = SYNC_TYPE_NAMES[st]
            if st in NOT_SENT:
                steps[str(st)] = {"name": name, "status": "not_sent", "reason": NOT_SENT[st]}
                continue
            # lastRequestedSyncType before each SyncType (consumeQueue 0x1023a2538–0x1023a259c)
            self.data["lastRequestedSyncType"] = st
            self._save()
            fn = getattr(self, f"_step_{st}")
            try:
                extra = fn() or {}
                steps[str(st)] = {"name": name, "status": "ok", **extra}
            except Exception as e:                      # noqa: BLE001 — onSyncFailed: go on
                self.log(f"[FULLSYNC] {name} failed: {e}")
                steps[str(st)] = {"name": name, "status": "failed", "error": str(e)}
            steps[str(st)]["at"] = int(time.time() * 1000)
            self._save()
        # All SyncTypes done: lastLineContactsSyncDateV2 = server time (0x10239baf8–0x10239bb30,
        # SessionManager vtable+0x170). The local clock is used here; the two extra conditions
        # the app checks before writing it (vtable+0x110 / +0x138) were not traced.
        self.data["lastLineContactsSyncDateV2"] = int(time.time() * 1000)
        self._save()
        return self.data

    # 2 LastRevisionSyncRequest (0x1023a8390): getLastOpRevision on /S4, no arguments
    # (pargs 0x102cb9d1c). The app keeps the answer in SyncManager (+0x58 / +0x60), not in the
    # PollingSession, so the polling revision is not changed here.
    def _step_2(self):
        rev = int(self._call("getLastOpRevision", []) or 0)
        self.data["lastOpRevision"] = rev
        return {"lastOpRevision": rev}

    # 5 ProfileSyncRequest (0x1023b4b44): ProfileService.getProfiles on /PFS4,
    # pargs {1: GetProfilesRequest {1 i32 syncReason = 4}} (0x102ad0140 / 0x1027db704).
    # Response read() 0x1027db7e0: {1 list<Profile> profiles}.
    def _step_5(self):
        path = getattr(self.c.device, "profile_path", None) or "/PFS4"
        res = self._call("getProfiles", [[12, 1, [[8, 1, SYNC_REASON_FULL_SYNC]]]], path=path)
        profiles = (ST.struct(res, "GetProfilesResponse") or {}).get("profiles") or []
        self.data["profiles"] = sync_cache.to_json(profiles)
        return {"profiles": len(profiles)}

    # 10 SubProfileSyncRequest (0x1023b5ea4): only when PremiumManager's check (0x1021dd0cc:
    # configMap function.premium.common.service "Y" (0x1021dc17c), the sub-profile switch and a
    # PremiumManager value) and ProfileService +0x90 (more than one own profile) both hold
    # (0x1023b5f24–0x1023b5f94); otherwise the step completes at once without a request
    # (0x1023b6130 → 0x1023b61d4(true)). With both, it sends ProfileService +0x38
    # (getUsersMappedByProfile, reason 4); the PremiumManager value and the sub-profile switch's
    # comparison are not confirmed, so that case is not sent here.
    def _step_10(self):
        from . import premium
        own = [p for p in self.data.get("profiles") or [] if isinstance(p, dict)]
        if not premium.premium_switch(self.c) or len(own) <= 1:
            return {"sent": []}
        raise StepFailed("several profiles with the premium switch on: SubProfileSyncRequest's "
                         "request (getUsersMappedByProfile) is not confirmed, so it is not sent")

    # 9 PremiumStatusSyncRequest (0x1023b5530): PremiumManager::updatePremiumInfo(7) (0x1023b5614);
    # the step completes when every premium reply (or failure) is in (src/native/premium.py, §20).
    def _step_9(self):
        from . import premium
        self._save()                                    # step 7's configMap decides the switch
        return {"sent": premium.update_premium_info(self.c, premium.FORCE_FULL_SYNC)}

    # 0 SettingsSyncRequest (0x1023b501c): getSettings(1 i32 syncReason = 4) on /S4 (pargs
    # 0x102cb3e14). The Settings struct is stored as received (field ids). The answer callback
    # (0x1023b5334) stores it (setLineSettings 0x1023bf07c + flush 0x1023b8954) and does not
    # notify the settings observers, so ChatSecurity's in-memory e2eeEnable is not changed: the
    # stored value counts from the next onGetSettings (next start's getSettings(2), an
    # UPDATE_SETTINGS operation, an E2EE send error).
    def _step_0(self):
        res = self._call("getSettings", [[8, 1, SYNC_REASON_FULL_SYNC]])
        self.data["settings"] = sync_cache.to_json(res or {})

    # 6 UserSettingsSyncRequest (0x1023b5790): SettingsService.getSetting on /US4, one per key,
    # pargs {2: GetRequest {1 keyName}} (0x102b0345c / 0x1027f2404; ns not set), sent in one loop.
    # Response read() 0x1027f25a0: {1 value}. The step fails when any key fails.
    def _step_6(self):
        def one(key):
            return lambda: self._call("getSetting", [[12, 2, [[11, 1, key]]]], path=USER_SETTINGS_PATH)
        results = self._parallel([one(k) for k in USER_SETTING_KEYS])
        self.data["userSettings"] = {k: sync_cache.to_json(ST.struct(r, "SettingsGetResponse") or {})
                                     for k, r in zip(USER_SETTING_KEYS, results)}

    # 7 ConfigurationSyncRequest (0x1023a6cd8): getConfigurations on /S4, pargs (0x102cc828c, all
    # fields written unconditionally): 2 i64 revision, 3 regionOfUsim, 4 regionOfTelephone,
    # 5 regionOfLocale, 6 carrier, 7 i32 syncReason = 3. The four strings are SettingService
    # +0x2f0..+0x338, set only in AuthenticationManager::onLogin (0x10041dca8):
    #   regionOfUsim ""  (0x10041dc84), carrier ""  (0x10041dc94)                         確認
    #   regionOfTelephone = the login DataSet's "regionCode" (0x10041dc6c): the account's profile
    #       regionCode; here this session's getProfiles(2) profile, else the cached one  部分確認
    #   regionOfLocale = QLocale(system language).name().right(2) (0x10041dbac–0x10041dc04): the
    #       language's default country (config.region_of_locale; AUDIT_MAC_E2EE §12 G2-2)
    #   revision = the stored configuration's "revision" (0x102e4831c), 0 without one
    # Response read() 0x10287eff0: {1 i64 revision, 2 map configMap}.
    def region_of_telephone(self) -> str:
        for p in self.data.get("profiles") or []:
            if isinstance(p, dict) and p.get("mid") == self.c.mid and p.get("regionCode"):
                return str(p["regionCode"])
        return str(getattr(self.c, "profile_region_code", None) or "")

    def _step_7(self):
        old = self.data.get("configurations") or {}
        rev = int(old.get("revision") or 0)
        usim, tel, loc, carrier = getattr(self.c, "config_regions", ("", "", "", ""))
        args = [[10, 2, rev], [11, 3, usim], [11, 4, tel], [11, 5, loc], [11, 6, carrier],
                [8, 7, CONFIGURATION_SYNC_REASON]]
        res = ST.struct(self._call("getConfigurations", args), "Configurations") or {}
        # How the app merges a response into its stored map was not traced; keys of the answer
        # replace stored ones (local only: nothing here changes what is sent except `revision`).
        cmap = dict(old.get("configMap") or {})
        cmap.update({str(k): _s(v) for k, v in (res.get("configMap") or {}).items()})
        self.data["configurations"] = {"revision": int(res.get("revision") or rev), "configMap": cmap}
        # RegistrationService::onSynced (0x10239b10c) notifies its observers (slot 0x20,
        # 0x10239b240) for a finished, not cancelled SyncRequest; SettingService's
        # (0x1023c69c0, thunk 0x1023c74d8) takes type 7 to onGetConfigurations (0x1023c6b7c),
        # which stores it and notifies 0x68 → ChatSecurity::onServerConfigurationUpdated →
        # checkE2EEKeyExchange(force) → getE2EEPublicKeys when E2EE is available.
        self._save()
        on_configurations_answer(self.c, cmap)
        return {"revision": self.data["configurations"]["revision"], "keys": len(cmap)}

    # 1 LineContactSyncRequest. Branch (0x1023a78c0–0x1023a78f4): strcasecmp(use_getcontacts_v3,
    # "N") != 0 → V3 (0x1023a8bf8); == "N" → legacy (0x1023ae5xx), whose arguments were not
    # traced → the step fails without a request.
    def _step_1(self):
        if str(self.configurations.get(CFG_USE_CONTACTS_V3, "")).strip().upper() == "N":
            raise StepFailed(f"{CFG_USE_CONTACTS_V3} is \"N\": the app would run its legacy contact "
                             "sync (getAllContactIds / getContactsV2 …), whose arguments are not "
                             "confirmed, so nothing is sent")
        failed = threading.Event()
        out: dict = {}

        def contacts_chain():
            try:
                out["contacts"] = self._contacts_chain(failed)
            except Exception as e:                      # noqa: BLE001
                failed.set()
                out["contacts_error"] = e

        def groups_chain():
            try:
                out["groups"] = self._groups_chain(failed)
            except Exception as e:                      # noqa: BLE001
                out["groups_error"] = e

        threads = [threading.Thread(target=contacts_chain), threading.Thread(target=groups_chain)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # getAllChatMids / getChats failing ends the request with 0x1023a69d0(true)
        # (0x1023aa560–0x1023aa568): not counted as the step's failure (推定); recorded apart.
        self.data["groupsStatus"] = ("failed: " + str(out["groups_error"])) if "groups_error" in out else "ok"
        if "contacts_error" in out:
            self.data["contactsStatus"] = "failed: " + str(out["contacts_error"])
            raise StepFailed(str(out["contacts_error"]))
        self.data["contactsStatus"] = "ok"
        return {"contacts": len(self.data.get("contacts") or {}), "groups": len(self.data.get("chats") or {}),
                "groupsStatus": self.data["groupsStatus"]}

    def _ids(self, method: str, value2: int, failed: threading.Event) -> list[str]:
        mids, token, seen = [], None, set()
        while True:
            if failed.is_set():
                raise StepFailed("stopped: another request of this SyncType failed")
            req = ([[11, 1, token]] if token else []) + [[8, 2, value2]]
            res = ST.struct(self._call(method, [[12, 1, req]], path=RELATION_PATH), "RelationIdsResponse") or {}
            mids += [m for m in res.get("mids") or [] if m]
            token = res.get("nextPageToken") or None
            if not token:
                return list(dict.fromkeys(mids))
            if token in seen:
                raise StepFailed(f"{method}: the server repeated a page token")
            seen.add(token)

    def _contacts_chain(self, failed: threading.Event) -> None:
        # the five id lists in parallel (getAllChatMids runs in the groups chain at the same time)
        def one(method, v):
            def fn():
                try:
                    return self._ids(method, v, failed)
                except Exception:
                    failed.set()
                    raise
            return fn
        lists = self._parallel([one(m, v) for _, m, v in ID_REQUESTS])
        ids = {key: lst for (key, _, _), lst in zip(ID_REQUESTS, lists)}
        with self._data_lock:
            self.data["contactIds"] = ids
        everyone = list(dict.fromkeys(m for lst in lists for m in lst))
        if not everyone:                       # requestGetContacts only when there are ids (0x1023abe50)
            with self._data_lock:
                self.data["contacts"], self.data["buddyDetails"] = {}, {}
            return
        # getContactsV3 (/RE4), batches of limit.sync.contacts, all sent in one loop (0x1023ace6c):
        # pargs {1: {1 list<{1 targetUserMid}>, 2 syncReason 4, 3 checkUserStatusStrictly}}
        # (0x102adb5f8); checkUserStatusStrictly = reason in (5, 6) → false, but set → written
        # (0x1023accd8–0x1023acd18). Response read() 0x1027e5cbc: {1 list<ContactEntryV3>}.
        n = _int_config(self.configurations, CFG_CONTACTS_BATCH, DEFAULT_CONTACTS_BATCH)
        batches = [everyone[i:i + n] for i in range(0, len(everyone), n)]

        def batch(chunk):
            def fn():
                req = [[15, 1, [12, [[[11, 1, m]] for m in chunk]]], [8, 2, SYNC_REASON_FULL_SYNC], [2, 3, False]]
                res = ST.struct(self._call("getContactsV3", [[12, 1, req]], path=RELATION_PATH),
                                "GetContactsV3Response") or {}
                return [e for e in res.get("responses") or [] if isinstance(e, dict) and e.get(1)]
            return fn
        entries = [e for lst in self._parallel([batch(c) for c in batches]) for e in lst]
        contacts = {}
        for e in entries:
            ct = contact_from_v3(e)
            ct["categories"] = [k for k, lst in ids.items() if ct["mid"] in lst]
            contacts[ct["mid"]] = ct
        with self._data_lock:
            self.data["contacts"] = contacts
        # getBuddyDetail (BuddyService /BUDDY4), pargs {4: buddyMid} (0x102c6eb68), one request
        # per official account, all in one loop (requestGetBuddyDetails 0x1023ad830), once every
        # getContactsV3 batch has answered (0x1023ad7d4–0x1023ad800). Filter: is_buddy().
        buddies = list(dict.fromkeys(_s(e.get(1)) for e in entries if is_buddy(e)))

        def buddy(mid):
            return lambda: self._call("getBuddyDetail", [[11, 4, mid]], path=BUDDY_PATH)
        details = self._parallel([buddy(m) for m in buddies])
        with self._data_lock:
            self.data["buddyDetails"] = {m: sync_cache.to_json(d) for m, d in zip(buddies, details)}

    def _groups_chain(self, failed: threading.Event) -> None:
        # getAllChatMids (/S4): pargs {1: {1 withMemberChats true, 2 withInvitedChats true},
        # 2 syncReason 4} (0x102cd0924; 0x1023a8fdc–0x1023a8ff8). Response read() 0x10288a958:
        # {1 set memberChatMids, 2 set invitedChatMids}.
        res = ST.struct(self._call("getAllChatMids", [[12, 1, [[2, 1, True], [2, 2, True]]],
                                                      [8, 2, SYNC_REASON_FULL_SYNC]]), "GetAllChatMidsResponse") or {}
        member = list(dict.fromkeys(res.get("memberChatMids") or []))
        invited = list(dict.fromkeys(res.get("invitedChatMids") or []))
        with self._data_lock:
            self.data["chatMids"] = {"member": member, "invited": invited}
        # getChats (/S4): member chats then invited chats, each cut into batches of
        # limit.sync.groups (onGetGroupIds 0x1023aa134 → 0x1023aa2c0 / 0x1023aa400), every batch
        # its own request: pargs {1: {1 chatMids, 2 withMembers true, 3 withInvitees true},
        # 2 syncReason 4} (0x102cd0c8c; 0x1023aa920 / 0x1023aa934). Response read() 0x10288ae5c:
        # {1 list<Chat> chats}.
        n = _int_config(self.configurations, CFG_GROUPS_BATCH, DEFAULT_GROUPS_BATCH)
        batches = [lst[i:i + n] for lst in (member, invited) for i in range(0, len(lst), n)]

        def batch(chunk):
            def fn():
                r = self._call("getChats", [[12, 1, [[15, 1, [11, chunk]], [2, 2, True], [2, 3, True]]],
                                            [8, 2, SYNC_REASON_FULL_SYNC]])
                return (ST.struct(r, "GetChatsResponse") or {}).get("chats") or []
            return fn
        chats = {}
        for lst in self._parallel([batch(c) for c in batches]):
            for chat in lst:
                if isinstance(chat, dict) and chat.get("chatMid"):
                    chats[chat["chatMid"]] = sync_cache.to_json(chat)
        with self._data_lock:
            self.data["chats"] = chats

    # 4 ChatListSyncRequest (0x1023a34dc → 0x1023a4114): getMessageBoxes on /S4,
    # pargs (0x102cbcfc4) {2: MessageBoxListRequest {1 minChatId (only when paging),
    # 3 activeOnly false, 5 withUnreadCount false, 6 lastMessagesPerMessageBoxCount 1,
    # 8 lastOpRevision = the local op revision}, 3 syncReason 4} (AUDIT_MAC_UNKNOWNS2 §2).
    # Next page only after the answer, while it has boxes and hasNext (0x1023a5e80–0x1023a5f30),
    # minChatId = the last box's id. Response read() 0x10287d870: {1 list<MessageBox>, 2 hasNext}.
    # Done: syncCompletedMessageWrapupList true (0x1023bc490), false on failure (0x1023a6020).
    # getRoomsV2 (requestSyncRoomList 0x1023a3a94) needs local room ids; there are none → not sent.
    def _step_4(self):
        rev = int(getattr(self.c, "_revision", None) or 0)
        boxes, min_chat, seen = [], None, set()
        self.data["syncCompletedMessageWrapupList"] = False
        while True:
            req = ([[11, 1, min_chat]] if min_chat else []) + [[2, 3, False], [2, 5, False], [8, 6, 1], [10, 8, rev]]
            res = ST.struct(self._call("getMessageBoxes", [[12, 2, req], [8, 3, SYNC_REASON_FULL_SYNC]]),
                            "MessageBoxList") or {}
            page = res.get("messageBoxes") or []
            boxes += page
            if not page or not res.get("hasNext"):
                break
            min_chat = page[-1].get("id")
            if not min_chat or min_chat in seen:
                raise StepFailed("getMessageBoxes: cannot page further (no / repeated last box id)")
            seen.add(min_chat)
        self.data["messageBoxes"] = sync_cache.to_json(boxes)
        # no unreadCount in this answer (withUnreadCount false): the counters are seeded from the
        # boxes' lastSeenMessageId / last message (sync_cache.seed_unread)
        sync_cache.seed_unread(self.data, boxes, self.c.mid)
        self.data["syncCompletedMessageWrapupList"] = True
        return {"messageBoxes": len(boxes)}


    # 8 MessageSyncRequest (run 0x1023b2ee8, AUDIT_MAC_UNREAD_SWITCH §E):
    #   chats   the chat table rows with midType not 3 / 4 / 5 / 7 (0x1023b2fb8–0x1023b30d4,
    #           operator 1 "!=" joined by AND; midType from the mid's first letter 0x101cd5d00:
    #           u 0, r 1, c 2, s 3, m 4, p 5, v 6, t 7), by lastUpdatedTime. Here: the cached
    #           boxes, a group only when it is a member chat (the chat list step skips "not
    #           joined" / unknown groups, 0x1023a55e0 / 0x1023a5520).
    #   1       per chat getMessageReadRange({2 [chatId], 3 syncReason 4}) (requestGetReadMessageOps
    #           0x101d79558), all in one loop (0x1023b35b0–0x1023b36cc); the next phase starts
    #           when every answer (or failure) is in (0x1024c1188–0x1024c1238).
    #   2       per chat not "hidden" (ChatListImpl slot 0x168 0x101d0f764 → "hidden", a local
    #           chatOption column loaded at storage init and written only by setChatHidden
    #           (slot 0x160) on this device; no server field sets it, so a new device like this
    #           client has no hidden chat): fetch
    #           pages of getPreviousMessagesV2WithRequest({1 chatId, 2 endMessageId {1 createdTime,
    #           2 id}, 3 messagesCount 100, 6 lastOpRevision}, 4) (0x1023b3ee0–0x1023b3fe0), the
    #           first with INT64_MAX / INT64_MAX (0x1023b3bb4–0x1023b3bc8), every chat started in
    #           one loop; each next page from the oldest message of the previous one (id and
    #           createdTime, 0x1024c5758–0x1024c5790, lambda 0x1024c7774). The message equal to
    #           the end id is skipped (0x1024c57d0). More pages while the answer is not empty
    #           and its oldest id differs from the end id (0x1024c5b80–0x1024c5bc8).
    #   unread  messages with id > the chat's sendChatCheckedId (= the box's lastSeenMessageId;
    #           none → INT64_MAX, 0 unread) that count (sync_cache.count_message) (0x1024c58a4–
    #           0x1024c59b4); when every page is in: setUnreadCount (ChatList slot 0xc0,
    #           0x1024c22e0). A failed chat keeps its counter.
    #   The fetched messages are stored by the app (0x101d8735c); there is no local message
    #   store here, they are only counted.
    def _step_8(self):
        boxes = sync_cache.from_json(self.data.get("messageBoxes") or [])
        members = set((self.data.get("chatMids") or {}).get("member") or [])
        chats = []
        for b in boxes:
            cid = _s(b.get("id") or "")
            if not cid or cid[:1].lower() in ("s", "m", "p", "t"):
                continue
            if cid[:1].lower() == "c" and cid not in members:
                continue
            chats.append(b)
        chats.sort(key=lambda b: max([int((m or {}).get("createdTime") or 0)
                                      for m in b.get("lastMessages") or []] or [0]), reverse=True)

        def read_range(cid):
            def fn():
                try:
                    self._call("getMessageReadRange", [[15, 2, [11, [cid]]], [8, 3, SYNC_REASON_FULL_SYNC]])
                except Exception:                     # the app goes on whatever the answer
                    pass
            return fn
        self._parallel([read_range(_s(b["id"])) for b in chats])
        rev = int(getattr(self.c, "_revision", None) or 0)
        results: dict = {}

        def fetch(b):
            cid = _s(b["id"])
            seen = b.get("lastSeenMessageId")
            last_seen = INT64_MAX if seen in (None, "") else int(seen)

            def fn():
                next_id, next_time, unread, pages = INT64_MAX, INT64_MAX, 0, 0
                while True:
                    req = [[11, 1, cid], [12, 2, [[10, 1, next_time], [10, 2, next_id]]],
                           [8, 3, MESSAGES_PER_PAGE], [10, 6, rev]]
                    try:
                        res = self._call("getPreviousMessagesV2WithRequest",
                                         [[12, 2, req], [8, 3, SYNC_REASON_FULL_SYNC]])
                    except Exception as e:
                        results[cid] = {"status": "failed", "error": str(e)}
                        return
                    msgs = [ST.struct(m, "Message") for m in res or []]
                    pages += 1
                    oldest_id, oldest_time = INT64_MAX, next_time
                    for m in msgs:
                        mid_ = int(_s(m.get("id") or "0") or 0)
                        if mid_ == next_id:
                            continue
                        if mid_ < oldest_id:
                            oldest_id, oldest_time = mid_, int(m.get("createdTime") or 0)
                        if last_seen < mid_ and sync_cache.count_message(m, self.c.mid):
                            unread += 1
                    if not msgs or oldest_id == next_id or oldest_id == INT64_MAX:
                        break
                    if oldest_id >= next_id:          # no progress: the app would ask the same again
                        break
                    next_id, next_time = oldest_id, oldest_time
                results[cid] = {"status": "ok", "unread": unread, "pages": pages}
            return fn
        self._parallel([fetch(b) for b in chats])
        unread_state = self.data.setdefault("unread", {})
        failed = 0
        for cid, r in results.items():
            if r["status"] != "ok":
                failed += 1
                continue
            st = unread_state.setdefault(cid, {})
            st.update(count=r["unread"], exact=True)
            b = next((x for x in chats if _s(x["id"]) == cid), {})
            if b.get("lastSeenMessageId") not in (None, ""):
                st["checkedId"] = str(b["lastSeenMessageId"])
        out = {"chats": len(chats), "failed": failed}
        if failed:
            raise StepFailed(f"getPreviousMessages failed for {failed} of {len(chats)} chats "
                             "(their counters are kept)") 
        return out


# ── E2EE switch (ChatSecurityServiceImpl isE2EEAvailable flags, AUDIT_MAC_UNREAD_SWITCH §B) ──
#
# Every getSettings / getConfigurations sent through SettingService is stored, and its answer
# notifies ChatSecurity (onGetSettings 0x101d65c60 / onServerConfigurationUpdated 0x101d65d90),
# which updates its flag (MacE2EE.on_get_settings / on_configurations) and, when it did,
# calls checkE2EEKeyExchange(force=1) (0x101d52f0c w1=1) → getE2EEPublicKeys when E2EE is
# available. Senders:
#   start            getSettings(2) (SettingService::initialize 0x1023b6dd8), getConfigurations(0)
#                    (onLogin 0x10041dd7c)
#   UPDATE_SETTINGS  op 36 with param1 or param3 set → getSettings(3) (processUpdateSettings
#                    0x1023c4c10 → 0x1023c4d24)
#   NOTIFIED_FORCE_SYNC  op 42 with atoi(param1) == 1 and atoi(param3) == 0 → getConfigurations(0)
#                    (main vtable +0x4e8 → 0x1023c1490, 0x1023c5254) then getSettings(3)
#                    (0x1023c5274) (processNotifiedForceSync 0x1023c50b0)
#   send errors      handleE2EEErrorCodeInternal 0x101d64080: 87 / 89 → getConfigurations(0)
#                    (0x101d64810) then getSettings(7) (0x101d6483c), always; 82 / 99 → the one
#                    whose flag is off, getConfigurations first (0x101d643f8, flag +0x788) then
#                    getSettings(7) (0x101d64494, flag +0x789), each skipped while the same one
#                    was sent less than 60 s ago and is still unanswered (+0x740 / +0x748 hold
#                    the send time and are cleared by the answer: 0x101d65dac / 0x101d65c7c)
#   full sync        step 7's answer (onSynced → onGetConfigurations, see MacFullSync._step_7);
#                    step 0's answer is stored without notifying (0x1023b5334)
# Not done here: the auto-repair timer's requests (onRepairMismatched 0x1023c74f8, reasons 5 / 6)
# and the global-event path that calls getConfigurations (0x1023c9594, event type not traced).
REFRESH_SETTINGS_SYNC_REASON = 7
REFRESH_CONFIGURATIONS_SYNC_REASON = 0
OPERATION_SETTINGS_SYNC_REASON = 3
REFRESH_INTERVAL = 60.0


def switch_flags(client) -> tuple[bool, bool]:
    """(e2eeEnable, functionE2EE) as ChatSecurity holds them (in memory)."""
    e = getattr(client, "e2ee", None)
    return (bool(getattr(e, "e2ee_enable", False)), bool(getattr(e, "function_e2ee", False)))


def key_exchange(client) -> None:
    """checkE2EEKeyExchange(force=1): getE2EEPublicKeys when E2EE is available."""
    if client.e2ee and client.e2ee_available():
        try:
            client.get_e2ee_public_keys()
        except Exception:
            pass


def on_settings_answer(client) -> bool:
    """A stored getSettings answer reaches ChatSecurity::onGetSettings: flag update, then the key
    exchange. Returns whether the flag was updated."""
    fn = getattr(getattr(client, "e2ee", None), "on_get_settings", None)
    if not callable(fn) or not fn():
        return False
    key_exchange(client)
    return True


def on_configurations_answer(client, cmap: dict) -> bool:
    """A stored getConfigurations answer reaches ChatSecurity::onServerConfigurationUpdated."""
    fn = getattr(getattr(client, "e2ee", None), "on_configurations", None)
    if not callable(fn) or not fn(cmap):
        return False
    key_exchange(client)
    return True


def store_settings(client, res) -> None:
    path = client.cache_path()
    data = sync_cache.load(path)
    data["settings"] = sync_cache.to_json(res or {})
    sync_cache.save(path, data)


def request_settings(client, sync_reason: int) -> bool:
    """SettingService requestGetSettings (0x1023c0054, updateDatabase true): getSettings(syncReason)
    on /S4, answer stored. True when answered (the caller then runs on_settings_answer)."""
    try:
        res = client.call("getSettings", [[8, 1, sync_reason]])
    except Exception:
        return False
    store_settings(client, res)
    return True


def request_configurations(client) -> dict | None:
    """SettingService getConfigurations (0x1023c14dc): (stored revision, the four region strings
    onLogin set, syncReason 0); the answer's configMap merged into the stored one. Returns the
    merged configMap, None without an answer."""
    path = client.cache_path()
    old = sync_cache.load(path).get("configurations") or {}
    rev = int(old.get("revision") or 0)
    usim, tel, loc, carrier = getattr(client, "config_regions", ("", "", "", ""))
    args = [[10, 2, rev], [11, 3, usim], [11, 4, tel], [11, 5, loc],
            [11, 6, carrier], [8, 7, REFRESH_CONFIGURATIONS_SYNC_REASON]]
    try:
        res = ST.struct(client.call("getConfigurations", args), "Configurations") or {}
    except Exception:
        return None
    cmap = dict(old.get("configMap") or {})
    cmap.update({str(k): _s(v) for k, v in (res.get("configMap") or {}).items()})
    data = sync_cache.load(path)
    data["configurations"] = {"revision": int(res.get("revision") or rev), "configMap": cmap}
    sync_cache.save(path, data)
    return cmap


def refresh_e2ee_switch(client, settings: bool, configurations: bool, in_flight: bool = False) -> list[str]:
    """The error path's refresh: getConfigurations(0) first, then getSettings(7); each answer goes
    to ChatSecurity. in_flight (82 / 99): mark each request as in flight (+0x740 / +0x748) before
    sending, skip one still in flight from less than 60 s ago; the marker stays when no answer
    comes. Returns the methods answered."""
    e = client.e2ee
    now = time.monotonic()
    send_conf, send_set = configurations, settings
    if in_flight:
        if send_conf:
            if e.config_pending_at and now - e.config_pending_at <= REFRESH_INTERVAL:
                send_conf = False
            else:
                e.config_pending_at = now
        if send_set:
            if e.settings_pending_at and now - e.settings_pending_at <= REFRESH_INTERVAL:
                send_set = False
            else:
                e.settings_pending_at = now
    done = []
    if send_conf:
        cmap = request_configurations(client)
        if cmap is not None:
            done.append("getConfigurations")
            on_configurations_answer(client, cmap)
    if send_set and request_settings(client, REFRESH_SETTINGS_SYNC_REASON):
        done.append("getSettings")
        on_settings_answer(client)
    return done


def settings_operation(client, op: dict) -> list[str]:
    """SettingServiceImpl::onSessionOperationsReceived (0x1023c4720) for the E2EE switch:
    UPDATE_SETTINGS (36) and NOTIFIED_FORCE_SYNC (42). Returns the methods answered."""
    t = int(op.get("type") or 0)
    p1, p3 = _s(op.get("param1") or ""), _s(op.get("param3") or "")
    done = []
    if t == 36:
        if not p1 and not p3:
            return done                                  # 0x1023c4d00–0x1023c4d14
        if request_settings(client, OPERATION_SETTINGS_SYNC_REASON):
            done.append("getSettings")
            on_settings_answer(client)
    elif t == 42:
        if not p1 or not p3:
            return done                                  # "NOTIFIED_FORCE_SYNC with empty param"

        def atoi(v):
            import re as _re
            m = _re.match(r"\s*[+-]?\d+", v)
            return int(m.group()) if m else 0
        if atoi(p1) != 1 or atoi(p3) != 0:
            return done                                  # 0x1023c5224–0x1023c5238
        cmap = request_configurations(client)
        if cmap is not None:
            done.append("getConfigurations")
            on_configurations_answer(client, cmap)
        if request_settings(client, OPERATION_SETTINGS_SYNC_REASON):
            done.append("getSettings")
            on_settings_answer(client)
    return done


def own_region_code(client) -> str:
    """The own Profile's regionCode: this session's profile (startup getProfiles), else the cached
    full sync's profile."""
    if getattr(client, "profile_region_code", None):
        return str(client.profile_region_code)
    for p in sync_cache.load(client.cache_path()).get("profiles") or []:
        if isinstance(p, dict) and p.get("mid") == client.mid and p.get("regionCode"):
            return str(p["regionCode"])
    return ""


# SessionManager onSessionReady (after getServerTime): ProfileService.getProfiles on /PFS4 with
# GetProfilesRequest {1 i32 syncReason = 2} (0x101c2cd80; same request struct as full-sync step 5).
# Its answer → initDatabase → onStorageInitialized (AUDIT_MAC_E2EE §16 A).
SESSION_PROFILES_SYNC_REASON = 2


def session_profiles(client) -> dict:
    """getProfiles(syncReason 2) → the own Profile ({} when the answer has none); its regionCode is
    kept as client.profile_region_code for onLogin."""
    path = getattr(client.device, "profile_path", None) or "/PFS4"
    res = client.call("getProfiles", [[12, 1, [[8, 1, SESSION_PROFILES_SYNC_REASON]]]], path=path)
    profiles = (ST.struct(res, "GetProfilesResponse") or {}).get("profiles") or []
    own = next((p for p in profiles if isinstance(p, dict) and p.get("mid") == client.mid), None)
    own = own or (profiles[0] if len(profiles) == 1 and isinstance(profiles[0], dict) else {})
    client.session_profile = own
    if own.get("regionCode"):
        client.profile_region_code = str(own["regionCode"])
    return own


# onLogin after queueing getConfigurations(…, 0) (AUDIT_MAC_E2EE §21–§22): the session sends one
# request at a time in queue order, so these go before the getConfigurations answer's own follow-ups.
CHAT_EFFECT_CATEGORIES = (0, 1)                 # ChatEffectManager flags 3 → set<i32> {0, 1}
CHAT_EFFECT_INTERVAL_MS = 86_400_000           # "chat_effect_last_sync_time" older than 24 h
NOTIFY_SYSTEM_NAME = "MAC"


def _local(client):
    from .local_store import LocalStore, local_file
    return LocalStore(local_file(client.device.tokens_file), client.mid)


def server_now_ms(client) -> int:
    """Server time as the app keeps it: local clock + the offset of the last getServerTime."""
    return int(time.time() * 1000) + int(getattr(client, "server_time_offset_ms", 0) or 0)


def get_chat_effect_meta_list(client) -> None:
    """TalkService getChatEffectMetaList(1 set<i32> categories = {0, 1}) on /S4 (1A 25 00 02 00).
    On success "chat_effect_last_sync_time" = server time (the effect resources it lists are not
    downloaded). This client never has the effect metadata on disk, which is the app's load-failure
    branch: sent at every start without the 24 h check. The app's 24 h re-sync timer is not kept
    (scope: only what the MCP tools need; the start request stays as the app sends it)."""
    client.call("getChatEffectMetaList", [[14, 1, [8, list(CHAT_EFFECT_CATEGORIES)]]])
    _local(client).put("session", "chatEffectLastSyncTime", server_now_ms(client))


def notify_updated(client) -> bool:
    """TalkService notifyUpdated(2 i64 lastRev, 3 DeviceInfo {2 systemName "MAC", 3 systemVersion
    "<version>.<build>"}, 4 udidHash "", 5 oldUdidHash "") on /S4 (onLogin 0x10041e568), only when
    "last_notify_updated_version" (per account) differs; the version is saved right after sending,
    whatever the answer. lastRev = the stored local revision ("_lrk"), 0 without one."""
    local = _local(client)
    sec = local.section("session")
    version = config.full_version()
    if sec.get("lastNotifyUpdatedVersion") == version:
        return False
    last_rev = int(sec.get("lastRevision") or 0)
    try:
        client.call("notifyUpdated", [[10, 2, last_rev],
                                      [12, 3, [[11, 2, NOTIFY_SYSTEM_NAME], [11, 3, version]]],
                                      [11, 4, ""], [11, 5, ""]])
    finally:
        local.put("session", "lastNotifyUpdatedVersion", version)
    return True


# onStorageInitialized → SettingServiceImpl::initialize (0x1023b6ce0) → getSettings(syncReason 2)
# (0x1023b6dc4–0x1023b6dd8, slot +0x3b8 → 0x1023c0054), queued before the start's getE2EEPublicKeys
# and onLogin. Its answer is stored and notifies ChatSecurity::onGetSettings → checkE2EEKeyExchange
# (force) → getE2EEPublicKeys when E2EE is available (AUDIT_MAC_E2EE §23).
SESSION_SETTINGS_SYNC_REASON = 2


def session_settings(client) -> bool:
    """getSettings(2) → stored; True when answered. The caller passes the answer on to
    ChatSecurity (session_settings_answered) when the app's answer would arrive."""
    return request_settings(client, SESSION_SETTINGS_SYNC_REASON)


def session_settings_answered(client) -> bool:
    """ChatSecurity::onGetSettings for the start's getSettings(2): flag update; True when its
    checkE2EEKeyExchange would send getE2EEPublicKeys (updated and E2EE available). The request
    itself is queued behind onLogin's (on_login(settings_e2ee=...))."""
    fn = getattr(getattr(client, "e2ee", None), "on_get_settings", None)
    return bool(callable(fn) and fn() and client.e2ee_available())


def on_login(client, settings_e2ee: bool = False) -> bool:
    """AuthenticationManager::onLogin (LoginManager::onSessionCreated → ILoginManagerEvent +0x10),
    for every LoginMethod (1 stored token / id, 2 QR, 3 phone number: all reach the region segment
    0x10041dba8, AUDIT_MAC_E2EE §16). The requests it queues, in order (§22):
      getConfigurations(revision, "", Profile.regionCode, <locale country>, "", 0) (0x10041dd7c)
      getChatEffectMetaList({0, 1})                                               (0x10041df54)
      notifyUpdated when the version changed                                      (0x10041e568)
    then the answers' follow-ups in queue order: the getSettings answer's getE2EEPublicKeys
    (settings_e2ee, decided when that answer came) and the getConfigurations answer →
    onServerConfigurationUpdated → getE2EEPublicKeys when E2EE is available (§14 M, §23). Returns whether getConfigurations was answered (its callback goes on with
    premium / shop / polling)."""
    client.config_regions = ("", own_region_code(client), config.region_of_locale(), "")
    cmap = request_configurations(client)
    ok = cmap is not None
    # onServerConfigurationUpdated when the answer comes: the flag now, its getE2EEPublicKeys is
    # queued behind the requests below
    fn = getattr(getattr(client, "e2ee", None), "on_configurations", None)
    conf_updated = bool(ok and callable(fn) and fn(cmap))
    # already queued behind getConfigurations: sent whatever its answer
    try:
        get_chat_effect_meta_list(client)
    except Exception:
        pass
    try:
        notify_updated(client)
    except Exception:
        pass
    if settings_e2ee:
        try:
            client.get_e2ee_public_keys()
        except Exception:
            pass
    if conf_updated:
        key_exchange(client)
    return ok
