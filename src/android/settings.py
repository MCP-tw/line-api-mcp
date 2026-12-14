"""
Local state LINE for Android 26.19.0 keeps from the server, per account (mid), in
<state dir>/android_configurations.json:

  configMap    TalkService getConfigurations (jp.naver.line.android.settings.d):
                 - saveToLocal(): every key of the answer plus REVISION_KEY written into the
                   SharedPreferences SERVICE_LOCALIZATION, key by key (old keys stay);
                 - in memory the answer replaces the whole map (p2.a(map) / new c(map));
                 - an answer with an empty / missing configMap changes nothing (no revision, no save);
                 - init() (process start) reads the stored map back, but its revision check is
                   `containsValue(REVISION_KEY)`, never true: the revision sent is 0 after every
                   restart and only the value of a call in the same process is reused.
               Booleans are the string "Y" only (oh5.a.a(), settings.d.c.a()); a missing key is the
               default (function.e2ee false, function.media.message.flow.v2.* false).
               setEnableE2EE(ctx, z) = setValue("function.e2ee", "Y" / "N"): stored, and the in-memory
               map becomes the whole stored map (settings.d.setValue()).
  e2eeEnable   generalkv E2EE_ENABLE (default false, generalkv.dao.b.b): written from getSettings'
               Settings.e2eeEnable (field 61) by rh5.n.j() (ah.E2EE_ENABLE → case 23 → y.s(zg.R0) →
               rh5.g), set true on E2EE_RETRY_ENCRYPT and false on E2EE_SENDER_DISABLED (lh8.k).
  mediaFlow    ObsFlowCacheDatabase (x41.a / y41.a): chatMid → {image, video, file, audio,
               expiresAt = now + cacheTtlMillis}; a row is deleted on sendMessage error 98 / 122
               (kk8.e4.l()) and on a failed determineMediaMessageFlow; all rows are cleared when any
               of the four flow flags changes (settings.d.onConfigurationUpdated → y41.a.c.a()).

LINE for Android encrypts (lh8.c.b()) only when E2EE_ENABLE and function.e2ee == "Y".
"""

from __future__ import annotations

import time
from pathlib import Path

from ..native.client import SeqStore

REVISION_KEY = "REVISION_KEY"
E2EE_KEY = "function.e2ee"
FLOW_KEYS = {1: "function.media.message.flow.v2.image", 2: "function.media.message.flow.v2.video",
             3: "function.media.message.flow.v2.audio", 14: "function.media.message.flow.v2.file"}
FLOW_FIELDS = {1: "image", 2: "video", 3: "audio", 14: "file"}


def state_file(tokens_file: Path) -> Path:
    """android_configurations.json next to the platform's tokens file."""
    tokens = Path(tokens_file)
    return tokens.with_name(tokens.name.replace("tokens", "configurations"))


class AndroidAccountState:
    """The per-mid state above. `current` is the in-memory configuration of this process (settings.d
    serviceConfiguration / obsoleteSettings); `revision` the in-memory revision (0 at start)."""

    def __init__(self, path: Path, mid: str):
        self.store = SeqStore(path)
        self.mid = mid
        self.revision = 0
        rec = self._read()
        stored = rec.get("configMap")
        # settings.d.init(): the stored map is loaded when there is one; o2.a ("never loaded")
        # stays true otherwise, and the login flow then calls getConfigurations (hg5.b)
        self.loaded = isinstance(stored, dict) and bool(stored)
        self.current: dict[str, str] = dict(stored) if self.loaded else {}

    # ── storage ──

    def _read(self) -> dict:
        return self.store.update(lambda data: dict(data.get(self.mid) or {}))

    def _write(self, fn) -> object:
        def step(data: dict):
            rec = dict(data.get(self.mid) or {})
            out = fn(rec)
            data[self.mid] = rec
            return out
        return self.store.update(step)

    # ── configurations ──

    def flag(self, key: str) -> bool:
        return self.current.get(key) == "Y"

    def apply_configurations(self, revision, config_map: dict | None) -> bool:
        """loadInitialConfigurations() / settings.d.a.d() after a successful call. False when the map
        was empty (nothing changes)."""
        if not config_map:
            return False
        new = {str(k): "" if v is None else str(v) for k, v in config_map.items()}
        old_flags = {k: self.flag(k) for k in FLOW_KEYS.values()}

        def step(rec: dict):
            stored = dict(rec.get("configMap") or {})
            stored.update(new)
            rec["configMap"] = stored
            rec[REVISION_KEY] = int(revision or 0)          # written, never read back (containsValue)
            rec["savedAt"] = int(time.time())
        self._write(step)
        self.current = new
        self.revision = int(revision or 0)
        self.loaded = True
        if any(self.flag(k) != v for k, v in old_flags.items()):
            self.clear_media_flows()
        return True

    def set_value(self, key: str, value: str) -> None:
        """settings.d.setValue(): store one key; the in-memory map becomes the stored map."""
        def step(rec: dict):
            stored = dict(rec.get("configMap") or {})
            stored[key] = value
            rec["configMap"] = stored
            return stored
        self.current = dict(self._write(step))

    def set_enable_e2ee(self, enabled: bool) -> None:
        self.set_value(E2EE_KEY, "Y" if enabled else "N")

    # ── generalkv E2EE_ENABLE ──

    @property
    def e2ee_enable(self) -> bool:
        return bool(self._read().get("e2eeEnable", False))

    def set_e2ee_enable(self, enabled: bool) -> None:
        def step(rec: dict):
            rec["e2eeEnable"] = bool(enabled)
        self._write(step)

    def e2ee_send_enabled(self) -> bool:
        """lh8.c.b(): E2EE_ENABLE && obsoleteSettings.k (function.e2ee == "Y")."""
        return self.e2ee_enable and self.flag(E2EE_KEY)

    # ── ObsFlowCacheDatabase ──

    def media_flow(self, chat_mid: str, now_ms: int | None = None) -> dict | None:
        row = (self._read().get("mediaFlow") or {}).get(chat_mid)
        now_ms = int(time.time() * 1000) if now_ms is None else now_ms
        if isinstance(row, dict) and int(row.get("expiresAt") or 0) > now_ms:
            return row
        return None

    def save_media_flow(self, chat_mid: str, flows: dict, expires_at_ms: int) -> None:
        def step(rec: dict):
            rows = dict(rec.get("mediaFlow") or {})
            rows[chat_mid] = {**flows, "expiresAt": int(expires_at_ms)}
            rec["mediaFlow"] = rows
        self._write(step)

    def delete_media_flow(self, chat_mid: str) -> None:
        def step(rec: dict):
            rows = dict(rec.get("mediaFlow") or {})
            if rows.pop(chat_mid, None) is not None:
                rec["mediaFlow"] = rows
        self._write(step)

    def clear_media_flows(self) -> None:
        def step(rec: dict):
            if rec.get("mediaFlow"):
                rec["mediaFlow"] = {}
        self._write(step)

    # ── message_content_obs_id_cache.db (qk8.c, Room v6, rk8/g.java:26-27) ──
    #   V1  message_content_obs_id_cache     file_hash PK, sampled_data_hash, obs_id, chat_type
    #                                        (0 MAIN_CHAT / 1 OPEN_CHAT)
    #   V2  message_content_encryption_cache file_hash PK, sampled_data_hash, key_material,
    #                                        server_message_id, space_id, object_id, file_size
    # Rows are only INSERT OR REPLACEd and SELECTed; nothing in the APK deletes them (no expiry).

    OBS_TABLES = ("message_content_obs_id_cache", "message_content_encryption_cache")

    def obs_cache_find(self, table: str, sampled: str, file_hash: str) -> dict | None:
        """rk8.d.a / rk8.a.a: EXISTS(sampled_data_hash = ?), then rk8.d.c / rk8.a.c: the row whose
        file_hash = ? (qk8.c.a / qk8.c.b)."""
        rows = ((self._read().get("obsCache") or {}).get(table) or {})
        if not any(r.get("sampled_data_hash") == sampled for r in rows.values()):
            return None
        row = rows.get(file_hash)
        return dict(row) if row else None

    def obs_cache_put(self, table: str, row: dict) -> None:
        """INSERT OR REPLACE keyed by file_hash (rk8.f.a / rk8.c.a)."""
        def step(rec: dict):
            cache = dict(rec.get("obsCache") or {})
            rows = dict(cache.get(table) or {})
            rows[row["file_hash"]] = dict(row)
            cache[table] = rows
            rec["obsCache"] = cache
            rec.pop("obsIdCache", None)          # the earlier SHA-256 list (not the app's keys)
        self._write(step)


# ── device-wide state (not per account) ──
#
# ANDROID_ID: Settings.Secure "android_id" of the tablet. Android 8+ gives every app signing key its
# own value: SettingsProvider.generateSsaidLocked() = HmacSHA256(random user key, package signature)
# → HexEncoding.encodeToString(…, false /* upperCase */).substring(0, 16) (AOSP android14-release
# SettingsProvider.java:2901-2947): 16 lower-case hex digits, fixed for the install, kept across
# logins / logouts. The app hashes it: mj8.d.e(ctx) = pf8.a.b(android_id) = MD5 of its bytes as
# lower-case hex (pf8.a.a("MD5", …), mf8.a.a) — the udidHash of notifyRegistrationComplete.
#
# RETRY_NOTIFY_REGISTRATION_COMPLETE: pl8.a's SharedPreferences (MARKET_TRACKING_MANAGER, one per
# install). pl8.c: a failed notifyRegistrationComplete sets it, a successful one removes it; the
# splash task (com.linecorp.line.splash.d) sends the call again on the next start while it is set.

RETRY_NOTIFY_KEY = "RETRY_NOTIFY_REGISTRATION_COMPLETE"


def device_file(tokens_file: Path) -> Path:
    """android_device.json next to the platform's tokens file."""
    tokens = Path(tokens_file)
    return tokens.with_name(tokens.name.replace("tokens", "device"))


class AndroidDeviceState:
    def __init__(self, path: Path):
        self.store = SeqStore(path)

    def android_id(self) -> str:
        import secrets

        def step(data: dict):
            v = data.get("android_id")
            if not (isinstance(v, str) and len(v) == 16):
                v = secrets.token_bytes(8).hex()
                data["android_id"] = v
            return v
        return self.store.update(step)

    def udid_hash(self) -> str:
        import hashlib
        return hashlib.md5(self.android_id().encode()).hexdigest()

    @property
    def retry_notify_registration_complete(self) -> bool:
        return bool(self.store.update(lambda data: data.get(RETRY_NOTIFY_KEY, False)))

    def set_retry_notify_registration_complete(self, on: bool) -> None:
        def step(data: dict):
            if on:
                data[RETRY_NOTIFY_KEY] = True
            else:
                data.pop(RETRY_NOTIFY_KEY, None)
        self.store.update(step)
