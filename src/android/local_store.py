"""
What LINE for Android 26.19.0 reads from its local databases instead of asking the server, kept
per account (mid) in <state dir>/android_local.json (0600, like the E2EE key file):

  e2ee         E2EE_KEY_STORE (lh8.h0 / xg8.b / zg8.b): per chat the negotiation state
               yg8.c(chatId, enabled, keyId, allowedTypes, checked, spec), the peers' public keys
               and the unwrapped group keys. A chat is negotiated only while it was never checked
               (h0.B() = !(enabled || checked)); afterwards the stored state is used.
               The negative caches lh8.t / lh8.r are in-memory only in the app (ConcurrentHashMap),
               so they are not stored here either (src/android/e2ee.py).
  readRanges   lj8.a: the time a chat's read ranges were synced. ij8.e.a() calls
               getMessageReadRange only while that time is <= 0 and writes currentTimeMillis()
               after a success; later changes come from push operations (which we do not have),
               so the stored ranges are the snapshot of that one call.
  contacts     the local contact table: ContactDataManager.k(set, …, false) asks getContactsV3
               only for mids it does not have (mainchatdata.contact.c.k()).
  groups       the local group table: GroupDataManager.getGroupData (xm3.r) reads it and returns
               null when the group is missing.
  profile      the local profile written by getProfile after login (ew3.l$a.a).

Nothing here is updated by the server later (no push stream): what was stored once is what the
app would show from its database until an operation changed it.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..native.local_store import LocalStore, _dec, _enc, local_file  # noqa: F401  (re-exported)


class AndroidLocalStore(LocalStore):
    # ── read ranges (lj8.a) ──

    def read_ranges(self, chat_id: str) -> dict | None:
        """Stored {syncedAt, ranges} of the one getMessageReadRange call made for the chat."""
        row = self.section("readRanges").get(chat_id)
        return row if isinstance(row, dict) and int(row.get("syncedAt") or 0) > 0 else None

    def save_read_ranges(self, chat_id: str, ranges: dict) -> None:
        self.put("readRanges", chat_id, {"syncedAt": int(time.time() * 1000), "ranges": ranges})

    # ── profile ──

    def profile(self) -> dict | None:
        p = self._read().get("profile")
        return _dec(p) if isinstance(p, dict) and p else None

    def save_profile(self, profile: dict) -> None:
        def step(data: dict):
            rec = dict(data.get(self.mid) or {})
            rec["profile"] = _enc(profile)
            data[self.mid] = rec
        self.store.update(step)
