"""
Letter Sealing state as LINE for Android 26.19.0 keeps it (classes13 lh8.h0, AUDIT_USER_ACTIONS §8,
AUDIT_API_COVERAGE M2 / M3). Crypto and message layout are NativeE2EE's; the key / negotiation
bookkeeping follows lh8.h0 instead of the shared code:

  negotiation  persistent (E2EE_KEY_STORE, yg8.c(chatId, enabled, keyId, allowedTypes, checked,
               spec)); stored in android_local.json (local_store.py). A chat is negotiated only
               while it was never checked (h0.B()), or when forced (82/84/86/88/90 resend, lh8.k).
  1:1          h0.s() (lh8/h0.java:759-783): negotiateE2EEPublicKey → a public key: enabled with
               its keyId; none: "not encrypted, checked". A TalkException is NOT caught there: it
               propagates and nothing is stored (the chat stays unchecked).
  group        h0.l() (h0.java:561-598): getLastE2EEGroupSharedKey; NOT_FOUND → h0.b() once; any
               other TalkException propagates, nothing stored; b() → null: h0.z(chat) "not
               encrypted, checked". Then A(enabled, groupKeyId), the creator's public key from the
               local store else getE2EEPublicKey (i() / c1(), no negative cache), unwrap, store.
  register     h0.b() (h0.java:166-264), exactly one round: getLastE2EEPublicKeys → wrap a new
               group key for every member with our current key (our own entry must carry that key
               id, else nh8.a) → registerE2EEGroupKey. A TalkException 98 / 100 (lh8.c.a) →
               h0.z(chat), returns None; any other propagates. The members' public keys are stored
               and a stored 1:1 keyId that differs is updated (lh8.d0). When the answer is not the
               key we wrapped, the creator's key (local else getE2EEPublicKey) and our key of its
               receiverKeyId (else nh8.a) unwrap it.
  send         mk8.b.a(): 1:1 enabled → the peer key of the stored keyId, local first, else
               getE2EEPublicKey (h0.d()); group enabled → the stored group key of the stored keyId
               (h0.f(), local only) — missing → h0.z(chat): "not encrypted, checked", this message
               goes in plain text.
  public keys  h0.n(keyId, mid) (decrypting): memory / database, else getE2EEPublicKey. Answers
               E2EE_INVALID_ARGUMENT 85 / NOT_FOUND 5 / INVALID_MID 9 put (mid, keyId) in the
               negative cache lh8.t; later lookups fail without a request (in memory, per process).
  group keys   h0.e(groupKeyId, chat) (decrypting): memory / database (h0.f()), then the negative
               cache lh8.r (MY_KEY_MISSING / CREATOR_KEY_UNAVAILABLE / SHARED_KEY_UNDECRYPTABLE),
               else getE2EEGroupSharedKey. (Not reached on Android: nothing is received.)
  own key      h0.l(): when the latest group key is not wrapped for one of our keys (j(o8.f) ==
               null) the app registers a new group key (h0.b(), h0.java:575-583) and marks the chat
               plain when that returns null; done the same way here.
"""

from __future__ import annotations

from ..native.e2ee import (DEFAULT_SPEC_VERSION, KEY_VERSION, E2EEError, NativeE2EE, _b, generate_key,
                           public_of, shared_secret, unwrap_group_key, wrap_group_key)
from .local_store import AndroidLocalStore, local_file

E2EE_INVALID_ARGUMENT = 85
NOT_FOUND = 5
INVALID_MID = 9
UNRESOLVABLE_KEY_CODES = (E2EE_INVALID_ARGUMENT, NOT_FOUND, INVALID_MID)   # lh8.h0 n.a cases 1–3
RETRY_PLAIN_CODES = (98, 100)              # lh8.c.a(): E2EE_RETRY_PLAIN, E2EE_GROUP_TOO_MANY_MEMBERS

MY_KEY_MISSING = "MY_KEY_MISSING"
CREATOR_KEY_UNAVAILABLE = "CREATOR_KEY_UNAVAILABLE"
SHARED_KEY_UNDECRYPTABLE = "SHARED_KEY_UNDECRYPTABLE"


class UnresolvableKey(E2EEError):
    """A key the app's negative cache (lh8.t / lh8.r) marks as unresolvable: no request is made."""


class OwnKeyMissing(E2EEError):
    """nh8.a: our key is not the one the server expects (the app then re-registers its own key,
    h0.a() + w(), which is not implemented here)."""


def _is_user(mid: str) -> bool:
    return mid[:1] in ("u", "U")


class AndroidE2EE(NativeE2EE):
    def __init__(self, client):
        super().__init__(client)
        self._bad_public: set[tuple[str, int]] = set()           # lh8.t
        self._bad_group: dict[tuple[str, int], str] = {}          # lh8.r
        # h0.h == null after h0.a() (code 83 / 99 without our key): a tablet never registers a new
        # own key (h0.c() is null on SECONDARY, so h0.x() does nothing); for the rest of the process
        # sends go out plain (mk8.b.a: no own key → message unencrypted). The constructor's q()
        # reloads the newest stored key in a new process.
        self.own_key_dropped = False
        device = getattr(client, "device", None)
        self.local = AndroidLocalStore(local_file(device.tokens_file), self.my_mid) if device else None
        self._load()

    def drop_own_key(self) -> None:
        """h0.a(): h = null, the unresolvable-key caches cleared."""
        self.own_key_dropped = True
        self._bad_public.clear()
        self._bad_group.clear()

    # ── persistence ──

    def _load(self) -> None:
        if not self.local:
            return
        sec = self.local.section("e2ee")
        for chat, info in (sec.get("negotiation") or {}).items():
            self._negotiation[chat] = info if isinstance(info, dict) else None
        for mid, keys in (sec.get("publicKeys") or {}).items():
            self._public_keys[mid] = {int(k): {**v, "keyId": int(k)} for k, v in (keys or {}).items()}
        for chat, keys in (sec.get("groupKeys") or {}).items():
            self._group_keys[chat] = {int(k): v for k, v in (keys or {}).items()}

    def _save(self, part: str, key: str) -> None:
        if not self.local:
            return
        sec = self.local.section("e2ee")
        if part == "negotiation":
            data = dict(sec.get("negotiation") or {})
            data[key] = self._negotiation.get(key)
        elif part == "publicKeys":
            data = dict(sec.get("publicKeys") or {})
            data[key] = {str(k): v for k, v in self._public_keys.get(key, {}).items()}
        else:
            data = dict(sec.get("groupKeys") or {})
            data[key] = {str(k): v for k, v in self._group_keys.get(key, {}).items()}
        self.local.put("e2ee", part, data)

    def _set_state(self, chat_mid: str, info: dict | None) -> None:
        """h0.A(yg8.c): memory and database."""
        self._negotiation[chat_mid] = info
        self._save("negotiation", chat_mid)

    # ── public keys ──

    def _add_public_key(self, mid, pk, allowed=None, spec=None):
        entry = super()._add_public_key(mid, pk, allowed, spec)
        self._save("publicKeys", mid)
        return entry

    def fetch_public_key(self, mid: str, key_id: int) -> dict:
        """h0.n(keyId, mid): local, negative cache lh8.t, then getE2EEPublicKey."""
        if mid == self.my_mid and key_id in self._my_keys:
            return super().fetch_public_key(mid, key_id)
        cached = self._public_keys.get(mid, {}).get(key_id)
        if cached:
            return cached
        if (mid, key_id) in self._bad_public:
            raise UnresolvableKey(f"User E2EE public key is known to be unresolvable. keyId={key_id} ({mid})")
        try:
            return super().fetch_public_key(mid, key_id)
        except Exception as e:
            if getattr(e, "code", None) in UNRESOLVABLE_KEY_CODES:
                self._bad_public.add((mid, key_id))
            raise

    def _public_key(self, mid: str, key_id: int) -> dict:
        """h0.i(keyId, mid) else c1(): local, else getE2EEPublicKey (no negative cache: h0.l() /
        h0.b() / h0.d() call c1 directly)."""
        if mid == self.my_mid and key_id in self._my_keys:
            return {"keyId": key_id, "keyData": public_of(self._my_keys[key_id])}
        cached = self._public_keys.get(mid, {}).get(key_id)
        if cached:
            return cached
        return self._add_public_key(mid, self.client.get_e2ee_public_key(mid, KEY_VERSION, key_id))

    # ── group keys ──

    def _store_group_key(self, chat_mid: str, sk: dict, private: bytes) -> dict:
        """h0.C(chat, keyVersion, private, groupKeyId)."""
        self._group_keys.setdefault(chat_mid, {})[sk["groupKeyId"]] = {**sk, "private": private}
        self._save("groupKeys", chat_mid)
        return self._group_keys[chat_mid][sk["groupKeyId"]]

    @staticmethod
    def _group_state(sk: dict) -> dict:
        return {"allowedTypes": list(sk.get("allowedTypes") or []),
                "specVersion": sk.get("specVersion") or DEFAULT_SPEC_VERSION, "keyId": sk["groupKeyId"]}

    def _unwrap_for(self, chat_mid: str, sk: dict) -> dict:
        """The creator's public key (local else getE2EEPublicKey) and our key of receiverKeyId."""
        my_key_id = sk.get("receiverKeyId")
        if my_key_id not in self._my_keys:
            raise OwnKeyMissing(f"{chat_mid}: group key {sk.get('groupKeyId')} is wrapped for key "
                                f"{my_key_id}, which this device does not have")
        creator_pk = self._public_key(sk["creator"], sk["creatorKeyId"])
        private = unwrap_group_key(shared_secret(self._my_private(my_key_id), _b(creator_pk["keyData"])),
                                   _b(sk["encryptedSharedKey"]))
        return self._store_group_key(chat_mid, sk, private)

    def _unwrap(self, chat_mid: str, sk: dict) -> dict:
        """(NativeE2EE hook) unwrap and store; no getLastE2EEPublicKeys afterwards (h0.l / h0.e)."""
        self._unwrap_for(chat_mid, sk)
        return self._group_state(sk)

    def fetch_group_key(self, chat_mid: str, group_key_id: int) -> dict:
        """h0.e(groupKeyId, chat): local, negative cache lh8.r, then getE2EEGroupSharedKey."""
        gk = self._group_keys.get(chat_mid, {}).get(group_key_id)
        if gk:
            return gk
        bad = self._bad_group.get((chat_mid, group_key_id))
        if bad:
            raise UnresolvableKey(f"Group E2EE key is known to be unresolvable ({bad}). groupKeyId={group_key_id}")
        sk = self.client.get_e2ee_group_shared_key(KEY_VERSION, chat_mid, group_key_id)
        my_key_id = sk.get("receiverKeyId")
        if my_key_id not in self._my_keys:
            self._bad_group[(chat_mid, group_key_id)] = MY_KEY_MISSING
            raise E2EEError(f"{chat_mid}: group key {group_key_id} is not wrapped for a key of this device")
        try:
            creator_pk = self.fetch_public_key(sk["creator"], sk["creatorKeyId"])
        except UnresolvableKey:
            self._bad_group[(chat_mid, group_key_id)] = CREATOR_KEY_UNAVAILABLE
            raise
        except Exception as e:
            if getattr(e, "code", None) in UNRESOLVABLE_KEY_CODES:
                self._bad_group[(chat_mid, group_key_id)] = CREATOR_KEY_UNAVAILABLE
            raise
        try:
            private = unwrap_group_key(shared_secret(self._my_private(my_key_id), creator_pk["keyData"]),
                                       _b(sk["encryptedSharedKey"]))
        except Exception:
            self._bad_group[(chat_mid, group_key_id)] = SHARED_KEY_UNDECRYPTABLE
            raise
        return self._store_group_key(chat_mid, sk, private)

    def register_group_key(self, chat_mid: str, attempts: int | None = None) -> dict | None:
        """h0.b(chat): one registration round (`attempts` is ignored: the app has no loop here).
        Returns the registered E2EEGroupSharedKey, or None when there were no member keys or the
        server answered 98 / 100 (the chat is then "not encrypted, checked")."""
        mine_id = self.latest_my_key_id                  # h0.h, the current key of this device
        mine = self._my_private(mine_id)
        members = self.client.get_last_e2ee_public_keys(chat_mid) or {}     # Y(chat)
        if not members:
            return None
        group_private, _ = generate_key()
        mids, key_ids, wrapped, own_wrapped = [], [], [], None
        for mid, pk in members.items():
            w = wrap_group_key(shared_secret(mine, _b(pk["keyData"])), group_private)
            if mid == self.my_mid:
                if pk["keyId"] != mine_id:
                    raise OwnKeyMissing(f"{chat_mid}: the server lists our key {pk['keyId']}, this device "
                                        f"uses {mine_id}")
                own_wrapped = w
            mids.append(mid)
            key_ids.append(pk["keyId"])
            wrapped.append(w)
        for mid, pk in members.items():                  # lh8.z / d0: store keys, update 1:1 keyId
            if mid == self.my_mid:
                continue
            self._add_public_key(mid, pk)
            info = self._negotiation.get(mid)
            if isinstance(info, dict) and info.get("keyId") != pk["keyId"]:
                self._set_state(mid, {**info, "keyId": pk["keyId"]})
        try:
            sk = self.client.register_e2ee_group_key(KEY_VERSION, chat_mid, mids, key_ids, wrapped)
        except Exception as e:
            if getattr(e, "code", None) in RETRY_PLAIN_CODES:
                self.mark_plain(chat_mid)                # c.a(code) → z(chat), b() returns null
                return None
            raise
        if own_wrapped is not None and _b(sk["encryptedSharedKey"]) == own_wrapped:
            self._store_group_key(chat_mid, sk, group_private)
        else:
            self._unwrap_for(chat_mid, sk)
        self._set_state(chat_mid, self._group_state(sk))     # A(chat, enabled, groupKeyId, …)
        return sk

    def renew_latest_group_key(self, chat_mid: str) -> dict | None:
        return self._negotiate_group(chat_mid)

    def renew_latest_public_keys(self, chat_mid: str) -> dict:
        # only reached from register_group_key (h0.b(): Y(chatId) before wrapping)
        return super().renew_latest_public_keys(chat_mid)

    # ── negotiation (mk8.b.a, h0.s / h0.l) ──

    def _negotiate_user(self, mid: str) -> dict | None:
        """h0.s(mid): exceptions propagate, nothing stored for them."""
        res = self.client.negotiate_e2ee_public_key(mid)
        pk = (res or {}).get("publicKey")
        if not pk:
            self._set_state(mid, None)                   # yg8.c(mid, false, 0, EMPTY, true, DEFAULT)
            return None
        allowed = list(res.get("allowedTypes") or [])
        spec = res.get("specVersion") or DEFAULT_SPEC_VERSION
        self._add_public_key(mid, pk, allowed, spec)
        info = {"specVersion": spec, "allowedTypes": allowed, "keyId": pk["keyId"]}
        self._set_state(mid, info)
        return info

    def _negotiate_group(self, chat_mid: str) -> dict | None:
        """h0.l(chat)."""
        try:
            sk = self.client.get_last_e2ee_group_shared_key(KEY_VERSION, chat_mid)     # X1
        except Exception as e:
            if getattr(e, "code", None) != NOT_FOUND:
                raise                                    # not caught by h0.l: nothing stored
            sk = self.register_group_key(chat_mid)       # b(), once
            if sk is None:
                self.mark_plain(chat_mid)
                return None
        if not sk:
            self.mark_plain(chat_mid)
            return None
        if sk.get("receiverKeyId") not in self._my_keys:
            # h0.l (jd13 lh8/h0.java): the state is set from the latest key (A(...)), then, as the own
            # key j(receiverKeyId) is not on this device, a new group key is registered (b(chat))
            self._set_state(chat_mid, self._group_state(sk))
            new = self.register_group_key(chat_mid)
            if not new:                                  # b() == null → z(chat) (h0.java:577-580)
                self.mark_plain(chat_mid)
                return None
            return self._group_state(new)
        info = self._group_state(sk)
        self._set_state(chat_mid, info)                  # A(...) before the key is unwrapped
        if sk["groupKeyId"] not in self._group_keys.get(chat_mid, {}):
            self._unwrap_for(chat_mid, sk)
        return info

    def negotiate(self, chat_mid: str, force: bool = False) -> dict | None:
        if not force and chat_mid in self._negotiation:
            info = self._negotiation[chat_mid]
            if not info:
                return None
            key_id = info.get("keyId")
            if _is_user(chat_mid):
                # h0.d(): the peer key of the stored keyId, local first, else getE2EEPublicKey
                if key_id and key_id not in self._public_keys.get(chat_mid, {}):
                    self._add_public_key(chat_mid, self.client.get_e2ee_public_key(chat_mid, KEY_VERSION, key_id),
                                         info.get("allowedTypes"), info.get("specVersion"))
            elif key_id and key_id not in self._group_keys.get(chat_mid, {}):
                # h0.f(keyId) == null → h0.z(chat): not encrypted, checked; this message is plain
                self.mark_plain(chat_mid)
                return None
            return info
        return self._negotiate_user(chat_mid) if _is_user(chat_mid) else self._negotiate_group(chat_mid)

    def mark_plain(self, chat_mid: str) -> None:
        """h0.z(chat): "not encrypted, checked", stored."""
        self._set_state(chat_mid, None)

    def _channel_secret_for_send(self, to: str, my_key_id: int):
        info = self._negotiation.get(to) or {}
        key_id = info.get("keyId")
        if _is_user(to) and key_id in self._public_keys.get(to, {}):
            return shared_secret(self._my_private(my_key_id), self._public_keys[to][key_id]["keyData"]), key_id
        if not _is_user(to) and key_id in self._group_keys.get(to, {}):
            return shared_secret(self._group_keys[to][key_id]["private"], public_of(self._my_private(my_key_id))), key_id
        return super()._channel_secret_for_send(to, my_key_id)
