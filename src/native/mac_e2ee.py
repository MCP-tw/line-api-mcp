"""
Letter Sealing bookkeeping as LINE for Mac 26.5.0 does it (ChatSecurityServiceImpl, research
AUDIT_MAC_E2EE.md). Crypto and message layout are NativeE2EE's.

  ChatE2EEKey  one record per chat (1:1: the peer mid, group: the chat mid) with e2eeEnabled,
               allowedTypes, specVersion, lastNegotiationTime and the keys, kept in the app's
               database and reused after a restart (getChatE2EEKey 0x101d56060, insertOrUpdate
               0x101add18c). Here: section "e2ee" of <state dir>/native_local.json (0600).
  send         encryptE2EEMessageInternal 0x101d57064: a stored key → encrypt, no request;
               no key but lastNegotiationTime > 0 → plain, no request; neither → negotiate
               (0x101d57188 → 0x101d584c0 → 0x101d571e0). e2eeEnabled false → plain (0x101d5746c).
  1:1          negotiateE2EEPublicKey; ok → addE2EEPublicKey (stored, lastNegotiationTime set);
               failure → updateDummyE2EEPublicKey 0x101d62ed8: {lastNegotiationTime now,
               e2eeEnabled false}, stored → plain from then on.
  group        getLastE2EEGroupSharedKey(1, chat); ok → addE2EEGroupKey; NOT_FOUND (5) →
               recreateGroupKey; other errors → nothing stored (onGetLastE2EEGroupKeyForEncrypt
               0x101d681b4), the message is not sent encrypted.
  recreate     recreateGroupKey 0x101d654fc: per chat counter, stops when the old value > 3 (at
               most 4 per process) → getLastE2EEPublicKeys → (own key in the list differs from
               ours → chat disabled, stop) → registerE2EEGroupKey. getLastE2EEPublicKeys failing →
               dummy + disabled (plain). registerE2EEGroupKey: 99 → recreate again; 98 / 100 /
               anything else → disabled, plain (0x101d6a72c–0x101d6a7cc).
               getLastE2EEPublicKeys is called nowhere else (not after unwrapping a group key).
  group key    addE2EEGroupKey 0x101d62270: unwrapped with our key of the record's receiverKeyId;
               when that fails the previous group key stays in use ("USE PREVIOUS KEY"), without
               one the encryption is cancelled. There is no fallback to another private key and no
               re-registration on this path.
  disabled     88 / 90 / 100 (and 87 / 89 / 98), registerE2EEGroupKey 98 / 100 / others, an own
               key mismatch → 0x101d65960(chat, false): e2eeEnabled false in memory only (no
               insertOrUpdate; §11 corrects §1.3). Enabled again only by addE2EEPublicKey with a
               key or addE2EEGroupKey succeeding (§11 D); a received E2EE message does not.
               Dummy records (failed 1:1 negotiation, ok without publicKey, getLastE2EEPublicKeys
               failing) are stored.
  key fetches  requestGetE2EEUserKey: one request in flight per key; any failure queues a resend on
               a 3 s timer with retryCount + 1, at most 4 requests per key (0x101d63a3c). Here: a
               failed public key is requested again only when needed again, at least 3 s after
               the last request and at most 4 times per process.
               requestGetE2EEGroupKey has no retry queue (§13 L3); here a failed group key is not
               requested again in this process (fewer requests than the app).
  decrypt keys a peer key from getE2EEPublicKey is stored in that peer's record (addE2EEPublicKey
               spec -1: e2eeEnabled 1, specVersion 1 when unset, lastNegotiationTime now,
               allowedTypes unchanged) and later sends to that 1:1 chat use it without negotiating
               (§11 A1); a group key from getE2EEGroupSharedKey likewise (§11 A3).
  latest key   getLatestPublicKey 0x101d53104: keys with data, the largest keyId (§11 A2).
  types        contentType 0 (text) is always allowed (0x101c28e70 adds it); others need
               allowedTypes.
  switch       isE2EEAvailable (0x101d54038) = this+0x788 functionE2EE && this+0x789 e2eeEnable,
               two in-memory flags (AUDIT_MAC_UNREAD_SWITCH §B). Their only writers:
               constructor 0 (0x101d50ef0), initialize from the stored values (0x101d515f4 /
               0x101d51630: stored configMap["function.e2ee"] != "N", missing → on; stored
               lineSettings.e2eeEnable, missing → off), onGetSettings (0x101d65cc4, re-reads the
               stored lineSettings) and onServerConfigurationUpdated (0x101d65dd4, the answer's
               configMap). Here: the flags of this MacE2EE, loaded from the cache file
               (sync_cache, where every answer is stored) when the client is created; a stored
               full-sync getSettings answer does not change them (SettingsSyncRequest stores
               without notifying, 0x1023b5334), on_get_settings / on_configurations do.
"""

from __future__ import annotations

import time

from .e2ee import (KEY_VERSION, NOT_FOUND, E2EE_RECREATE_GROUP_KEY, E2EEError, NativeE2EE, NotE2EEChat,
                   generate_key, public_of, shared_secret, unwrap_group_key, wrap_group_key, _b)

RECREATE_LIMIT = 4                     # recreateGroupKey: old counter value > 3 stops
USER_KEY_MAX_REQUESTS = 4              # requestGetE2EEUserKey: retryCount > 3 stops
USER_KEY_RETRY_INTERVAL = 3.0          # 0x101d5ede4 `mov w1,#0xbb8`


class MacE2EE(NativeE2EE):
    def __init__(self, client):
        super().__init__(client)
        self._chats: dict[str, dict] = {}                 # chat → ChatE2EEKey fields (no keys)
        self._failed_user: dict[tuple[str, int], tuple[int, float]] = {}   # → (requests, last at)
        self._failed_group: set[tuple[str, int]] = set()
        self._recreate_count: dict[str, int] = {}
        self._disabled: set[str] = set()                  # 0x101d65960(chat, false), memory only
        # isE2EEAvailable flags (+0x788 / +0x789) and the in-flight markers of the error-path
        # refresh (+0x740 getConfigurations / +0x748 getSettings, monotonic seconds, 0 = none)
        self.function_e2ee = False
        self.e2ee_enable = False
        self.config_pending_at = 0.0
        self.settings_pending_at = 0.0
        device = getattr(client, "device", None)
        self.local = None
        if device is not None and getattr(device, "tokens_file", None) is not None:
            from .local_store import LocalStore, local_file
            self.local = LocalStore(local_file(device.tokens_file), self.my_mid)
        self._load()
        self.load_switch()

    # ── persistence ──

    def _load(self) -> None:
        if not self.local:
            return
        sec = self.local.section("e2ee")
        self._chats = {k: dict(v) for k, v in (sec.get("chats") or {}).items() if isinstance(v, dict)}
        for mid, keys in (sec.get("publicKeys") or {}).items():
            self._public_keys[mid] = {int(k): {**v, "keyId": int(k)} for k, v in (keys or {}).items()}
        for chat, keys in (sec.get("groupKeys") or {}).items():
            self._group_keys[chat] = {int(k): v for k, v in (keys or {}).items()}

    def _save(self, part: str, key: str) -> None:
        if not self.local:
            return
        sec = self.local.section("e2ee")
        data = dict(sec.get(part) or {})
        if part == "chats":
            data[key] = self._chats.get(key)
        elif part == "publicKeys":
            data[key] = {str(k): v for k, v in self._public_keys.get(key, {}).items()}
        else:
            data[key] = {str(k): v for k, v in self._group_keys.get(key, {}).items()}
        self.local.put("e2ee", part, data)

    def _record(self, chat: str, **fields) -> dict:
        rec = {**self._chats.get(chat, {}), **fields}
        self._chats[chat] = rec
        self._save("chats", chat)
        return rec

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    # ── public keys ──

    def _add_public_key(self, mid, pk, allowed=None, spec=None):
        entry = super()._add_public_key(mid, pk, allowed, spec)
        self._save("publicKeys", mid)
        if entry.get("keyData") and mid in self._disabled:
            self._disabled.discard(mid)                   # addE2EEPublicKey with a key: enabled
            self._negotiation.pop(mid, None)
        return entry

    # ── isE2EEAvailable ──

    def _stored(self) -> dict:
        path_fn = getattr(self.client, "cache_path", None)
        if not callable(path_fn):
            return {}
        from . import sync_cache
        try:
            return sync_cache.load(path_fn())
        except Exception:
            return {}

    @staticmethod
    def function_flag(cmap: dict | None) -> bool:
        """0x101d5182c: strcasecmp(configMap["function.e2ee"], "N") != 0; a missing key → on."""
        return str((cmap or {}).get("function.e2ee", "")).strip().lower() != "n"

    @staticmethod
    def enable_flag(settings: dict | None) -> bool:
        """Settings field 61 e2eeEnable (Settings write() 0x102866e68 `mov w3,#0x3d`); a missing
        value → false (0x101217c6c)."""
        return bool((settings or {}).get("61"))

    def load_switch(self) -> None:
        """ChatSecurityServiceImpl::initialize: both flags from what is stored (a fresh install
        has neither: function.e2ee on, e2eeEnable off → isE2EEAvailable false, sends are plain)."""
        data = self._stored()
        if not data and not callable(getattr(self.client, "cache_path", None)):
            self.function_e2ee = self.e2ee_enable = True     # no local state at all (tests)
            return
        self.function_e2ee = self.function_flag((data.get("configurations") or {}).get("configMap"))
        self.e2ee_enable = self.enable_flag(data.get("settings"))

    def on_get_settings(self) -> bool:
        """ChatSecurity::onGetSettings (0x101d65c60), after SettingService stored a getSettings
        answer: clears +0x748; returns False (nothing updated, no follow-up) while a
        getConfigurations of the error path is in flight (+0x740 > 0); else e2eeEnable = the
        stored lineSettings value. The caller then runs checkE2EEKeyExchange(force=1)."""
        self.settings_pending_at = 0.0
        if self.config_pending_at > 0:
            return False
        self.e2ee_enable = self.enable_flag(self._stored().get("settings"))
        return True

    def on_configurations(self, cmap: dict | None) -> bool:
        """ChatSecurity::onServerConfigurationUpdated (0x101d65d90) for a getConfigurations answer:
        clears +0x740; returns False while a getSettings of the error path is in flight (+0x748 >
        0); else functionE2EE from the answer's configMap."""
        self.config_pending_at = 0.0
        if self.settings_pending_at > 0:
            return False
        self.function_e2ee = self.function_flag(cmap)
        return True

    def available(self) -> bool:
        """isE2EEAvailable: functionE2EE && e2eeEnable (in memory, see the module docstring)."""
        return bool(self.function_e2ee and self.e2ee_enable)

    def fetch_public_key(self, mid: str, key_id: int) -> dict:
        if mid == self.my_mid and key_id in self._my_keys:
            return super().fetch_public_key(mid, key_id)
        cached = self._public_keys.get(mid, {}).get(key_id)
        if cached:
            return cached
        tries, last = self._failed_user.get((mid, key_id), (0, 0.0))
        if tries and (tries >= USER_KEY_MAX_REQUESTS or time.monotonic() - last < USER_KEY_RETRY_INTERVAL):
            raise E2EEError(f"public key {key_id} of {mid} could not be fetched ({tries} request(s)); "
                            "not requested again yet")
        try:
            entry = super().fetch_public_key(mid, key_id)
        except Exception:
            self._failed_user[(mid, key_id)] = (tries + 1, time.monotonic())
            raise
        self._failed_user.pop((mid, key_id), None)
        if mid[:1] in ("u", "U") and mid != self.my_mid:
            # onHookGetE2EEPublicKey → addE2EEPublicKey(mid, key, spec -1, highPriority 0)
            rec = self._chats.get(mid) or {}
            self._record(mid, e2eeEnabled=True, lastNegotiationTime=self._now_ms(),
                         specVersion=rec.get("specVersion") or 1)
        return entry

    # ── group keys ──

    def _unwrap_with_receiver_key(self, sk: dict) -> bytes:
        my_key_id = sk.get("receiverKeyId")
        if my_key_id not in self._my_keys:
            raise E2EEError(f"group key {sk.get('groupKeyId')} is wrapped for key {my_key_id}, which this "
                            "device does not have (LINE for Mac does not try another key)")
        creator_pk = self.fetch_public_key(sk["creator"], sk["creatorKeyId"])
        return unwrap_group_key(shared_secret(self._my_private(my_key_id), creator_pk["keyData"]),
                                _b(sk["encryptedSharedKey"]))

    def _group_info(self, chat: str, gid: int) -> dict:
        sk = self._group_keys[chat][gid]
        return {"allowedTypes": sorted({0, *(sk.get("allowedTypes") or [])}),
                "specVersion": sk.get("specVersion") or 2, "keyId": gid}

    def _unwrap(self, chat_mid: str, sk: dict) -> dict:
        """addE2EEGroupKey for the latest key: on failure keep the previous key, else fail."""
        try:
            private = self._unwrap_with_receiver_key(sk)
        except Exception as e:
            previous = self._group_keys.get(chat_mid)
            if previous:
                return self._group_info(chat_mid, max(previous))          # "USE PREVIOUS KEY"
            raise E2EEError(f"{chat_mid}: group key could not be decrypted ({e}); encryption cancelled") from e
        self._store_group_key(chat_mid, sk, private)
        return self._group_info(chat_mid, sk["groupKeyId"])

    def _store_group_key(self, chat_mid: str, sk: dict, private: bytes) -> None:
        """addE2EEGroupKey succeeded: stored, the chat enabled with the key's spec / types."""
        self._group_keys.setdefault(chat_mid, {})[sk["groupKeyId"]] = {**sk, "private": private}
        self._save("groupKeys", chat_mid)
        if chat_mid in self._disabled:
            self._disabled.discard(chat_mid)
            self._negotiation.pop(chat_mid, None)
        self._record(chat_mid, e2eeEnabled=True, allowedTypes=list(sk.get("allowedTypes") or []),
                     specVersion=sk.get("specVersion") or 2)

    def fetch_group_key(self, chat_mid: str, group_key_id: int) -> dict:
        """requestGetE2EEGroupKey (decrypting): stored key, else getE2EEGroupSharedKey once."""
        gk = self._group_keys.get(chat_mid, {}).get(group_key_id)
        if gk:
            return gk
        if (chat_mid, group_key_id) in self._failed_group:
            raise E2EEError(f"group key {group_key_id} of {chat_mid} could not be fetched earlier; not requested again")
        try:
            sk = self.client.get_e2ee_group_shared_key(KEY_VERSION, chat_mid, group_key_id)
            private = self._unwrap_with_receiver_key(sk)
        except Exception:
            self._failed_group.add((chat_mid, group_key_id))
            raise
        self._store_group_key(chat_mid, {**sk, "groupKeyId": group_key_id}, private)
        self._negotiation.pop(chat_mid, None)
        return self._group_keys[chat_mid][group_key_id]

    def renew_latest_group_key(self, chat_mid: str) -> dict | None:
        try:
            sk = self.client.get_last_e2ee_group_shared_key(KEY_VERSION, chat_mid)
        except Exception as e:
            if getattr(e, "code", None) == NOT_FOUND:
                return self.register_group_key(chat_mid)
            raise
        return self._unwrap(chat_mid, sk)

    def register_group_key(self, chat_mid: str, attempts: int | None = None) -> dict | None:
        """recreateGroupKey → getLastE2EEPublicKeys → registerE2EEGroupKey, as the module doc says.
        Returns the new key's info, or None when the chat was disabled (the message goes plain).
        `attempts` is ignored: the limit is the app's per-chat counter."""
        while True:
            count = self._recreate_count.get(chat_mid, 0)
            self._recreate_count[chat_mid] = count + 1
            if count >= RECREATE_LIMIT:
                raise E2EEError(f"{chat_mid}: recreateGroupKey reached its limit ({RECREATE_LIMIT} per process)")
            try:
                members = self.renew_latest_public_keys(chat_mid) or {}
            except Exception:
                self.mark_plain(chat_mid, dummy=True)                  # onGetLastE2EEPublicKeys failure
                return None
            mine = members.get(self.my_mid)
            if mine and not (mine.get("keyId") in self._my_keys and
                             _b(mine["keyData"]) == public_of(self._my_keys[mine["keyId"]])):
                self.mark_plain(chat_mid)
                raise E2EEError(f"{chat_mid}: the server's public key for this account differs from the "
                                "local one; LINE for Mac disables the chat and asks for a key exchange")
            if not members:
                raise NotE2EEChat(f"{chat_mid}: no member public keys")
            group_private, _ = generate_key()
            my_private = self._my_private()
            mids, key_ids, wrapped = [], [], []
            for mid, pk in members.items():
                wrapped.append(wrap_group_key(shared_secret(my_private, _b(pk["keyData"])), group_private))
                mids.append(mid)
                key_ids.append(pk["keyId"])
            try:
                sk = self.client.register_e2ee_group_key(KEY_VERSION, chat_mid, mids, key_ids, wrapped)
            except Exception as e:
                if getattr(e, "code", None) == E2EE_RECREATE_GROUP_KEY:
                    continue
                self.mark_plain(chat_mid)                               # 98 / 100 / others
                return None
            info = self._unwrap(chat_mid, sk)
            self._record(chat_mid, lastNegotiationTime=self._now_ms())
            self._negotiation[chat_mid] = info
            return info

    # ── negotiation ──

    def _latest_public_key(self, mid: str) -> int | None:
        """getLatestPublicKey: keys with data, the largest keyId."""
        ids = [k for k, v in self._public_keys.get(mid, {}).items() if v.get("keyData")]
        return max(ids) if ids else None

    def _stored_info(self, chat: str) -> tuple[bool, dict | None]:
        """(decided, info) from the stored ChatE2EEKey; decided False = negotiate."""
        if chat in self._disabled:
            return True, None
        rec = self._chats.get(chat)
        if rec is None:
            return False, None
        if not rec.get("e2eeEnabled"):
            return True, None
        if chat[:1] in ("u", "U"):
            kid = self._latest_public_key(chat)
            if kid is not None:
                return True, {"specVersion": rec.get("specVersion") or 1,
                              "allowedTypes": sorted({0, *(rec.get("allowedTypes") or [])}), "keyId": kid}
        elif self._group_keys.get(chat):
            return True, self._group_info(chat, max(self._group_keys[chat]))
        return (int(rec.get("lastNegotiationTime") or 0) > 0), None

    def negotiate(self, chat_mid: str, force: bool = False) -> dict | None:
        if not force:
            if chat_mid in self._negotiation:
                return self._negotiation[chat_mid]
            decided, info = self._stored_info(chat_mid)
            if decided:
                self._negotiation[chat_mid] = info
                return info
        if chat_mid[:1] in ("u", "U"):
            try:
                res = self.client.negotiate_e2ee_public_key(chat_mid)
            except Exception as e:
                if getattr(e, "code", None) is not None:
                    # onNegotiateE2EEPublicKeyForEncrypt failure: updateDummyE2EEPublicKey (stored),
                    # then cancelAllEncryptPendingMessages: this message is dropped, not resent
                    # (ChatAutoResendManagerImpl 0x101cf37b0, AUDIT_MAC_E2EE §13 K3); later
                    # messages go plain
                    self.mark_plain(chat_mid, dummy=True)
                raise
            if not res or not res.get("publicKey"):
                # ok without a key: e2eeEnabled 0 stored, the pending message is resent plain (§11 E)
                self.mark_plain(chat_mid, dummy=True)
                return None
            allowed = list(res.get("allowedTypes") or [])
            spec = res.get("specVersion") or 2
            self._add_public_key(chat_mid, res["publicKey"], allowed, spec)
            self._record(chat_mid, e2eeEnabled=True, lastNegotiationTime=self._now_ms(),
                         allowedTypes=allowed, specVersion=spec)
            info = {"specVersion": spec, "allowedTypes": sorted({0, *allowed}),
                    "keyId": self._latest_public_key(chat_mid)}
        else:
            # other errors than NOT_FOUND: nothing is stored and the message is not sent encrypted
            # (raised to the caller; what the app then does with the message is not confirmed)
            info = self.renew_latest_group_key(chat_mid)
            if info is None:
                return None
            self._record(chat_mid, lastNegotiationTime=self._now_ms())
        self._negotiation[chat_mid] = info
        return info

    def mark_plain(self, chat_mid: str, dummy: bool = False) -> None:
        """0x101d65960(chat, false): e2eeEnabled false in memory only. dummy=True:
        updateDummyE2EEPublicKey, a stored record {lastNegotiationTime now, e2eeEnabled false}."""
        self._negotiation[chat_mid] = None
        self._disabled.add(chat_mid)
        if dummy:
            self._record(chat_mid, e2eeEnabled=False, lastNegotiationTime=self._now_ms())

    def _channel_secret_for_send(self, to: str, my_key_id: int):
        info = self._negotiation.get(to) or {}
        kid = info.get("keyId")
        if to[:1] in ("u", "U") and kid in self._public_keys.get(to, {}):
            return shared_secret(self._my_private(my_key_id), self._public_keys[to][kid]["keyData"]), kid
        if to[:1] not in ("u", "U") and kid in self._group_keys.get(to, {}):
            return shared_secret(self._group_keys[to][kid]["private"], public_of(self._my_private(my_key_id))), kid
        return super()._channel_secret_for_send(to, my_key_id)
