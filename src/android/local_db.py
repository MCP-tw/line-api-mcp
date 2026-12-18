"""
LINE for Android 26.19.0: the local SQLite state that the push stream / full sync fill and the chat
list, unread counts and chat screen read (design: line-api-research/scratchpad/android/
ANDROID_SQLITE_SCHEMA.md, evidence: AUDIT_FULLSYNC_PUSH.md).

<state dir>/android_local.db (0600, next to android_tokens.json), one file per platform, every row
keyed by the account mid. Column names follow the app's own tables, only the ones used here:

  sync_state    gk8.a (local op revision), dk8.l prefs globalRevision / individualRevision,
                sh2.b prefs initial_full_sync_prepared / other_full_sync_requested,
                sh2.v pref last_result (lastPartialFullSyncs)
  full_sync     sh2.s prefs next_local_revision / trigger_reasons / per-category state, written
                when the server asks for a (partial) full sync (sh2.e.d does this before it runs)
  chat          gm3.d table "chat": message_count / read_message_count (unread = the difference,
                dm3.y:514), read_up, last_* columns
  chat_history  fh8.a table "chat_history": server_id, chat_id, from_mid, type, content,
                created_time, delivered_time, parameter, plus the whole message as JSON (ours)
                and kind (fh8.a type: NULL, or UNSENT / UNSENT_SILENT / UNSENT_NO_MARK)
  uen_job       dk8.i "UNIVERSAL_EVENT_NOTI_JOB": pending globalEvents / individualEvents jobs
  reactions     me8.b1 table "reactions" (server_message_id, member_id, chat_id, reaction_time_millis,
                reaction_type, custom_reaction; PK server_message_id + member_id)
  scheduled_message  ScheduledMessageDatabase (l61.o → e61.b0); kept for older databases only:
                the operations 163–168 that filled it are not handled any more

The existing android_local.json (E2EE state, read ranges, contacts, groups, profile) is unchanged.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from ..native.local_store import _dec, _enc

SCHEMA_VERSION = 6
# gm3.d.a: SINGLE 1, ROOM 2, GROUP 3 (SQUARE_GROUP 4 not handled)
CHAT_TYPE = {"u": 1, "r": 2, "c": 3}
# sh2.e.j: the order the full sync runs its categories in (FullSyncCategory names, sh2.s.c)
FULL_SYNC_CATEGORIES = ("profile", "extended_profile", "settings", "general_storage_settings", "contact",
                        "group", "message", "announcement", "chat_room_bgm", "read_count",
                        "lyp_premium_user_status", "ai_assistant_subscription_status", "ai_subscription_status",
                        "multi_profile", "premium_backup_status", "message_request_box", "gcs",
                        "scheduled_message")

_DDL = (
    """CREATE TABLE IF NOT EXISTS sync_state (
        mid TEXT PRIMARY KEY,
        local_revision INTEGER NOT NULL DEFAULT 0,
        global_revision INTEGER NOT NULL DEFAULT 0,
        individual_revision INTEGER NOT NULL DEFAULT 0,
        initial_full_sync_prepared INTEGER NOT NULL DEFAULT 0,
        other_full_sync_requested INTEGER NOT NULL DEFAULT 0,
        last_partial_full_syncs TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS full_sync (
        mid TEXT PRIMARY KEY,
        next_local_revision INTEGER NOT NULL,
        trigger_reasons TEXT NOT NULL,
        categories TEXT NOT NULL,
        requested_at INTEGER NOT NULL,
        progress TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS chat (
        mid TEXT NOT NULL,
        chat_id TEXT NOT NULL,
        type INTEGER,
        last_from_mid TEXT,
        last_message TEXT,
        last_message_id TEXT,
        last_created_time INTEGER,
        message_count INTEGER NOT NULL DEFAULT 0,
        read_message_count INTEGER NOT NULL DEFAULT 0,
        read_up TEXT,
        is_archived INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (mid, chat_id))""",
    "CREATE INDEX IF NOT EXISTS chat_by_time ON chat (mid, last_created_time DESC)",
    """CREATE TABLE IF NOT EXISTS chat_history (
        mid TEXT NOT NULL,
        server_id TEXT NOT NULL,
        chat_id TEXT NOT NULL,
        from_mid TEXT,
        type INTEGER,
        content TEXT,
        created_time INTEGER,
        delivered_time INTEGER,
        parameter TEXT,
        message TEXT NOT NULL,
        kind TEXT,
        status TEXT,
        PRIMARY KEY (mid, server_id))""",
    "CREATE INDEX IF NOT EXISTS history_by_chat ON chat_history (mid, chat_id, created_time)",
    # dk8.i: SharedPreferences "UNIVERSAL_EVENT_NOTI_JOB" — one entry per pending job: a global
    # job's executionTimeMillis (dk8.g.a), an individual job's 0 marker (gk8.g.d)
    """CREATE TABLE IF NOT EXISTS uen_job (
        mid TEXT NOT NULL,
        job_key TEXT NOT NULL,
        execution_time INTEGER NOT NULL,
        PRIMARY KEY (mid, job_key))""",
    # me8.b1 (jd13 me8/b1.java:13-17): reaction_type is the on3.f$b$a dbValue (nice / love / fun /
    # amazing / sad / omg), or "" with custom_reaction = the paid reaction's JSON
    """CREATE TABLE IF NOT EXISTS reactions (
        mid TEXT NOT NULL,
        server_message_id INTEGER NOT NULL,
        member_id TEXT NOT NULL,
        chat_id TEXT NOT NULL,
        reaction_time_millis INTEGER NOT NULL,
        reaction_type TEXT NOT NULL,
        custom_reaction TEXT,
        PRIMARY KEY (mid, server_message_id, member_id))""",
    "CREATE INDEX IF NOT EXISTS reactions_by_time ON reactions (mid, server_message_id, reaction_time_millis)",
    "CREATE INDEX IF NOT EXISTS reactions_by_chat ON reactions (mid, chat_id)",
    # m61.e (jd5 l61/o.java, e61/b0.java): type MESSAGE / E2EE_UNDECRYPTED / INVALID, status FIXED /
    # FAILED; metadata = the message's contentMetadata plus hi8.i.c(message) as JSON
    """CREATE TABLE IF NOT EXISTS scheduled_message (
        mid TEXT NOT NULL,
        id INTEGER NOT NULL,
        type TEXT NOT NULL,
        content_type INTEGER,
        to_mid TEXT,
        text TEXT,
        metadata TEXT,
        registered_time INTEGER,
        scheduled_time INTEGER,
        status TEXT NOT NULL,
        version INTEGER,
        key_id INTEGER,
        PRIMARY KEY (mid, id))""",
)
TABLES = ("sync_state", "full_sync", "chat", "chat_history", "uen_job", "reactions", "scheduled_message")


def db_file(tokens_file) -> Path:
    """android_local.db next to the platform's tokens file."""
    tokens = Path(tokens_file)
    return tokens.with_name(tokens.name.replace("tokens", "local").replace(".json", ".db"))


def chat_id_of(message: dict, me: str) -> str | None:
    """1:1: the peer (from for received, to for sent); group / room: to."""
    to, frm = message.get("to"), message.get("from")
    if not to:
        return None
    if str(to)[:1] in ("u", "U"):
        return to if frm == me else frm
    return to


def preview(message: dict) -> str:
    text = message.get("text")
    if text:
        return text
    return f"[type {int(message.get('contentType') or 0)}]"


# on3.f$b$a dbValue by jm8.se value (ke8.i3: NICE 2 … OMG 7)
PREDEFINED_REACTION = {2: "nice", 3: "love", 4: "fun", 5: "amazing", 6: "sad", 7: "omg"}
# on3.f$a$c dbValue (STATIC 1, ANIMATION 2); an unknown value becomes STATIC (ke8.z:1555-1570)
PAID_RESOURCE_TYPES = (1, 2)


def _field(d, fid, name):
    if not isinstance(d, dict):
        return None
    return d.get(fid, d.get(name))


def paid_reaction_json(product_id: str, emoji_id: str, resource_type: int, version: int) -> str:
    """sn3.b.a → br8.b.d.c(sn3.b.a(f.a)): kotlinx.serialization JSON of
    CustomReaction{paidReactionType: PaidReaction{productId, emojiId, resourceType (on3.f.c writes
    the dbValue int), version}} (jd7 sn3/b.java, on3/f.java:69-78, 178-208)."""
    return json.dumps({"paidReactionType": {"productId": product_id, "emojiId": emoji_id,
                                            "resourceType": int(resource_type), "version": int(version)}},
                      separators=(",", ":"), ensure_ascii=False)


def message_reactions(message: dict) -> list[tuple]:
    """ke8.z (jd13 ke8/z.java:1537-1588): Message.reactions (list<gf {1 fromUserMid, 2 atMillis,
    3 reactionType hf {1 predefinedReactionType se, 2 paidReactionType je {1 productId, 2 emojiId,
    3 resourceType, 4 version}}}>) → on3.e(member, time, type); an entry with neither type is
    dropped. Returns (member, time, reaction_type, custom_reaction) as me8.a1.a stores them."""
    out = []
    for gf in message.get("reactions") or []:
        member, at = _field(gf, 1, "fromUserMid"), _field(gf, 2, "atMillis")
        hf = _field(gf, 3, "reactionType")
        pre, paid = _field(hf, 1, "predefinedReactionType"), _field(hf, 2, "paidReactionType")
        if pre is not None:
            kind = PREDEFINED_REACTION.get(int(pre))
            if kind is None:                       # mm8.q0.f: a missing key throws
                raise ValueError(f"predefined reaction type {pre} has no on3.f$b$a")
            out.append((member, int(at or 0), kind, None))
        elif paid is not None:
            rt = int(_field(paid, 3, "resourceType") or 0)
            custom = paid_reaction_json(str(_field(paid, 1, "productId")), str(_field(paid, 2, "emojiId")),
                                        rt if rt in PAID_RESOURCE_TYPES else 1,
                                        int(_field(paid, 4, "version") or 0))
            out.append((member, int(at or 0), "", custom))
    return out


class AndroidLocalDB:
    def __init__(self, path, mid: str):
        self.path = Path(path)
        self.mid = mid

    # ── connection ──

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            with conn:
                for ddl in _DDL:
                    conn.execute(ddl)
                cols = [r[1] for r in conn.execute("PRAGMA table_info(full_sync)").fetchall()]
                if "progress" not in cols:              # version 1 → 2: per-category state (sh2.s.d)
                    conn.execute("ALTER TABLE full_sync ADD COLUMN progress TEXT NOT NULL DEFAULT '{}'")
                cols = [r[1] for r in conn.execute("PRAGMA table_info(chat_history)").fetchall()]
                if "kind" not in cols:                  # version 2 → 3: fh8.a type UNSENT* (c1)
                    conn.execute("ALTER TABLE chat_history ADD COLUMN kind TEXT")
                if "status" not in cols:                # version 3 → 4: fh8.a status FAILED (kk8.w)
                    conn.execute("ALTER TABLE chat_history ADD COLUMN status TEXT")
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return conn

    def _run(self, fn):
        conn = self._connect()
        try:
            with conn:
                return fn(conn)
        finally:
            conn.close()

    # ── sync_state ──

    def sync_state(self) -> dict:
        def step(c):
            row = c.execute("SELECT * FROM sync_state WHERE mid = ?", (self.mid,)).fetchone()
            if row is None:
                return {"local_revision": 0, "global_revision": 0, "individual_revision": 0,
                        "initial_full_sync_prepared": False, "other_full_sync_requested": False,
                        "last_partial_full_syncs": {}}
            d = dict(row)
            d.pop("mid", None)
            d["initial_full_sync_prepared"] = bool(d["initial_full_sync_prepared"])
            d["other_full_sync_requested"] = bool(d["other_full_sync_requested"])
            d["last_partial_full_syncs"] = {int(k): int(v) for k, v in json.loads(d["last_partial_full_syncs"] or "{}").items()}
            return d
        return self._run(step)

    def update_sync_state(self, **fields) -> None:
        if "last_partial_full_syncs" in fields:
            fields["last_partial_full_syncs"] = json.dumps({str(k): int(v) for k, v in
                                                            (fields["last_partial_full_syncs"] or {}).items()})
        for k in ("initial_full_sync_prepared", "other_full_sync_requested"):
            if k in fields:
                fields[k] = int(bool(fields[k]))

        def step(c):
            c.execute("INSERT OR IGNORE INTO sync_state (mid) VALUES (?)", (self.mid,))
            if fields:
                cols = ", ".join(f"{k} = ?" for k in fields)
                c.execute(f"UPDATE sync_state SET {cols} WHERE mid = ?", (*fields.values(), self.mid))
        self._run(step)

    # ── full_sync ──

    def full_sync(self) -> dict | None:
        def step(c):
            row = c.execute("SELECT * FROM full_sync WHERE mid = ?", (self.mid,)).fetchone()
            if row is None:
                return None
            return {"next_local_revision": row["next_local_revision"],
                    "trigger_reasons": json.loads(row["trigger_reasons"]),
                    "categories": json.loads(row["categories"]), "requested_at": row["requested_at"],
                    "progress": json.loads(row["progress"] or "{}")}
        return self._run(step)

    def save_full_sync(self, next_local_revision: int, trigger_reasons, categories, progress: dict | None = None) -> None:
        """progress: category → {"retry": retry_count, "api": is_api_available} (sh2.s.d); a new
        full sync starts every category at (0, true) (s.d.e)."""
        progress = progress if progress is not None else {c: {"retry": 0, "api": True} for c in categories}
        self._run(lambda c: c.execute(
            "INSERT OR REPLACE INTO full_sync (mid, next_local_revision, trigger_reasons, categories, requested_at, "
            "progress) VALUES (?, ?, ?, ?, ?, ?)",
            (self.mid, int(next_local_revision), json.dumps(list(trigger_reasons)), json.dumps(list(categories)),
             int(time.time() * 1000), json.dumps(progress))))

    # ── uen_job (UniversalEventNotification, dk8.g / dk8.i) ──

    def put_uen_job(self, key: str, execution_time: int) -> None:
        self._run(lambda c: c.execute("INSERT OR REPLACE INTO uen_job (mid, job_key, execution_time) VALUES (?, ?, ?)",
                                      (self.mid, key, int(execution_time))))

    def uen_jobs(self) -> dict:
        rows = self._run(lambda c: c.execute("SELECT job_key, execution_time FROM uen_job WHERE mid = ?",
                                             (self.mid,)).fetchall())
        return {r[0]: r[1] for r in rows}

    # ── chat / chat_history ──

    def _ensure_chat(self, c, chat_id: str) -> None:
        c.execute("INSERT OR IGNORE INTO chat (mid, chat_id, type) VALUES (?, ?, ?)",
                  (self.mid, chat_id, CHAT_TYPE.get(chat_id[:1].lower())))

    def add_message(self, chat_id: str, message: dict, *, count_unread: bool, update_last: bool = True) -> bool:
        """Store a message; False when it was stored before (the same op delivered again). A new
        message becomes the chat's last message when it is not older; count_unread → message_count
        + 1 (am3.s1 updateMessageCount, called for received messages by ke8.z0)."""
        mid_id = str(message.get("id") or "")
        if not mid_id:
            return False
        created = int(message.get("createdTime") or 0)

        def step(c):
            self._ensure_chat(c, chat_id)
            # ke8.i2.c → z2.a (jd13 ke8/i2.java:245-247, z2.java): in the insert transaction, for a new
            # or an already stored message alike, the message's reactions (Message 27, an empty list
            # when absent: the nd constructor) replace the stored ones
            self._replace_message_reactions(c, mid_id, chat_id, message_reactions(message))
            cur = c.execute(
                "INSERT OR IGNORE INTO chat_history (mid, server_id, chat_id, from_mid, type, content, created_time, "
                "delivered_time, parameter, message) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (self.mid, mid_id, chat_id, message.get("from"), int(message.get("contentType") or 0),
                 message.get("text"), created, int(message.get("deliveredTime") or 0) or None,
                 json.dumps(message.get("contentMetadata") or {}, ensure_ascii=False),
                 json.dumps(_enc(message), ensure_ascii=False)))
            if cur.rowcount == 0:
                return False
            if update_last:
                c.execute("UPDATE chat SET last_from_mid = ?, last_message = ?, last_message_id = ?, "
                          "last_created_time = ? WHERE mid = ? AND chat_id = ? "
                          "AND (last_created_time IS NULL OR last_created_time <= ?)",
                          (message.get("from"), preview(message), mid_id, created, self.mid, chat_id, created))
            if count_unread:
                c.execute("UPDATE chat SET message_count = message_count + 1 WHERE mid = ? AND chat_id = ?",
                          (self.mid, chat_id))
            return True
        return self._run(step)

    def write_synced_chat(self, chat_id: str, chat_type: int, last_seen_id: int, delivered_time: int | None,
                          hidden: bool) -> None:
        """am3.b.f / g after a full sync of the chat (dm3.i via k0.a.e): message_count = the stored
        messages (r1.h), read_message_count = message_count − the messages of others after
        lastSeenMessageId (me8 f.j), read_up = lastSeenMessageId, is_archived = isHidden,
        last_created_time = lastDeliveredMessageId.deliveredTime."""
        def step(c):
            self._ensure_chat(c, chat_id)
            total = c.execute("SELECT COUNT(*) FROM chat_history WHERE mid = ? AND chat_id = ?",
                              (self.mid, chat_id)).fetchone()[0]
            unread = c.execute("SELECT COUNT(*) FROM chat_history WHERE mid = ? AND chat_id = ? AND "
                               "(from_mid IS NULL OR from_mid != ?) AND CAST(server_id AS INTEGER) > ?",
                               (self.mid, chat_id, self.mid, int(last_seen_id or 0))).fetchone()[0]
            last = c.execute("SELECT server_id, from_mid, message, created_time FROM chat_history WHERE mid = ? "
                             "AND chat_id = ? ORDER BY created_time DESC, server_id DESC LIMIT 1",
                             (self.mid, chat_id)).fetchone()
            # ours: a message sent while the sync ran is newer than the server's box, and its op 25 is a
            # duplicate afterwards, so the older time would stay
            when = max(int(delivered_time or 0), int(last["created_time"] or 0) if last is not None else 0) or None
            c.execute("UPDATE chat SET type = ?, message_count = ?, read_message_count = ?, read_up = ?, "
                      "is_archived = ?, last_created_time = COALESCE(?, last_created_time) WHERE mid = ? AND chat_id = ?",
                      (chat_type, total, total - unread, str(last_seen_id or 0), int(bool(hidden)),
                       when, self.mid, chat_id))
            if last is not None:
                m = _dec(json.loads(last["message"]))
                c.execute("UPDATE chat SET last_from_mid = ?, last_message = ?, last_message_id = ? "
                          "WHERE mid = ? AND chat_id = ?", (last["from_mid"], preview(m), last["server_id"],
                                                            self.mid, chat_id))
        self._run(step)

    def create_chat_if_missing(self, chat_id: str, created_time: int | None = None) -> bool:
        """am3.d createChatIfNotExists: a new row dm3.i(chat, type, …, Date(createdTime)) only when
        the chat has none (last_created_time = that time)."""
        def step(c):
            cur = c.execute("INSERT OR IGNORE INTO chat (mid, chat_id, type, last_created_time) VALUES (?, ?, ?, ?)",
                            (self.mid, chat_id, CHAT_TYPE.get(chat_id[:1].lower()),
                             int(created_time) if created_time else None))
            return cur.rowcount > 0
        return self._run(step)

    def delete_chat(self, chat_id: str) -> int:
        """ke8.z.h deleteChat (jd13 ke8/z.java:1906-1953): the chat row and its whole history; r2.b
        also deletes the chat's reactions (chat_id=?, ke8/r2.java:257)."""
        def step(c):
            c.execute("DELETE FROM reactions WHERE mid = ? AND chat_id = ?", (self.mid, chat_id))
            n = c.execute("DELETE FROM chat_history WHERE mid = ? AND chat_id = ?", (self.mid, chat_id)).rowcount
            n += c.execute("DELETE FROM chat WHERE mid = ? AND chat_id = ?", (self.mid, chat_id)).rowcount
            return n
        return self._run(step)

    # ── operations on stored messages (kk8.c1 / r3 / j3 / o3 / v / i1 / t2) ──

    def _latest_normal(self, c, chat_id: str):
        """r1.g (me8/y.java:704-751): the newest message that is not unsent (status FIXED: a FAILED
        copy written by op 142 is not)."""
        return c.execute("SELECT server_id, from_mid, created_time, message FROM chat_history WHERE mid = ? AND "
                         "chat_id = ? AND kind IS NULL AND status IS NULL "
                         "ORDER BY created_time DESC, server_id DESC LIMIT 1",
                         (self.mid, chat_id)).fetchone()

    def _zero_chat(self, c, chat_id: str | None) -> None:
        """yl3.e.H / z.l (yl3/f.java:866-870): last_message NULL, message_count, read_message_count
        (and the mention / unread-type columns we do not keep) 0 — every chat when chat_id is None."""
        sql = ("UPDATE chat SET last_message = NULL, last_message_id = NULL, last_from_mid = NULL, "
               "message_count = 0, read_message_count = 0 WHERE mid = ?")
        if chat_id is None:
            c.execute(sql, (self.mid,))
        else:
            c.execute(sql + " AND chat_id = ?", (self.mid, chat_id))

    def _set_last(self, c, chat_id: str, row, count_delta: int = 0) -> None:
        m = _dec(json.loads(row["message"]))
        c.execute("UPDATE chat SET last_from_mid = ?, last_message = ?, last_message_id = ?, "
                  "last_created_time = COALESCE(?, last_created_time), "
                  "message_count = MAX(message_count + ?, 0) WHERE mid = ? AND chat_id = ?",
                  (row["from_mid"], preview(m), row["server_id"], row["created_time"], int(count_delta),
                   self.mid, chat_id))

    def unsend_message(self, server_id: str, kind: str) -> dict | None:
        """kk8.c1 (NOTIFIED_)DESTROY_MESSAGE in one transaction (ke8.z.o): nothing when the message
        is not stored or already unsent; otherwise the row becomes `kind` (UNSENT / UNSENT_SILENT /
        UNSENT_NO_MARK) with content and parameter NULL (me8.a.g), then the chat: no normal message
        left → zeroed (z.l); else the newest normal message becomes the last one and
        message_count − 1 when the unsent message was someone else's and after read_up
        (dm3.y.h: MAX(message_count + i3, 0); read_message_count unchanged). Returns the message
        as it was, or None."""
        def step(c):
            row = c.execute("SELECT * FROM chat_history WHERE mid = ? AND server_id = ?",
                            (self.mid, str(server_id))).fetchone()
            if row is None or row["kind"]:
                return None
            try:                                         # kk8.c1:120 DELETE reactions WHERE server_message_id
                c.execute("DELETE FROM reactions WHERE mid = ? AND server_message_id = ?",
                          (self.mid, int(server_id)))
            except ValueError:
                pass
            old = _dec(json.loads(row["message"]))
            new = {k: v for k, v in old.items() if k not in ("text", "contentMetadata", "chunks", "location")}
            new["contentMetadata"] = {}
            new["_unsent"] = kind
            c.execute("UPDATE chat_history SET kind = ?, content = NULL, parameter = NULL, message = ? "
                      "WHERE mid = ? AND server_id = ?", (kind, json.dumps(_enc(new), ensure_ascii=False),
                                                         self.mid, str(server_id)))
            chat_id = row["chat_id"]
            latest = self._latest_normal(c, chat_id)
            if latest is None:
                self._zero_chat(c, chat_id)
                return old
            chat = c.execute("SELECT read_up FROM chat WHERE mid = ? AND chat_id = ?", (self.mid, chat_id)).fetchone()
            if chat is not None:
                mine = row["from_mid"] in (None, "", self.mid)
                try:
                    read_up = int(chat["read_up"] or 0)
                except ValueError:
                    read_up = 0
                delta = 0 if (read_up >= int(server_id) or mine) else -1
                self._set_last(c, chat_id, latest, delta)
            return old
        return self._run(step)

    def clear_chat_history(self, chat_id: str) -> int:
        """ke8.z.i (SEND_CHAT_REMOVED on a room / unknown chat): the history goes (r2.b, with the
        chat's reactions), the row stays zeroed."""
        def step(c):
            c.execute("DELETE FROM reactions WHERE mid = ? AND chat_id = ?", (self.mid, chat_id))
            n = c.execute("DELETE FROM chat_history WHERE mid = ? AND chat_id = ?", (self.mid, chat_id)).rowcount
            self._zero_chat(c, chat_id)
            return n
        return self._run(step)

    def remove_all_messages(self) -> int:
        """ke8.z.f (REMOVE_ALL_MESSAGES): every chat_history row and every reaction (ke8/z.java:1844-1856),
        every chat zeroed (z.l(null))."""
        def step(c):
            c.execute("DELETE FROM reactions WHERE mid = ?", (self.mid,))
            n = c.execute("DELETE FROM chat_history WHERE mid = ?", (self.mid,)).rowcount
            self._zero_chat(c, None)
            return n
        return self._run(step)

    def latest_server_id(self, chat_id: str) -> int:
        """o3.a.a: the newest stored server id of the chat (0 when none)."""
        row = self._run(lambda c: c.execute("SELECT MAX(CAST(server_id AS INTEGER)) FROM chat_history "
                                            "WHERE mid = ? AND chat_id = ?", (self.mid, chat_id)).fetchone())
        return int(row[0] or 0)

    def set_archived(self, chat_id: str, hidden: bool) -> bool:
        """am3.o1: UPDATE chat SET is_archived = ? — only when it changes (ChatData.getL() != hidden)."""
        def step(c):
            return c.execute("UPDATE chat SET is_archived = ? WHERE mid = ? AND chat_id = ? AND is_archived != ?",
                             (int(bool(hidden)), self.mid, chat_id, int(bool(hidden)))).rowcount > 0
        return self._run(step)

    def own_sticker_usage(self, limit: int = 20, since_ms: int | None = None) -> list[tuple]:
        """The account's own sticker messages (from_mid = this account, type 7, not unsent) counted per
        sticker: [(package_id, sticker_id, count, last_used_ms)], most used first, then most recent.
        Covers stickers sent from the phone (synced) and from this client (store_sent writes the sent
        message here). The app keeps its recent-sticker history only locally too
        (SaveStickerHistoryUseCase, jd10 lu5/b.java:222, no network call)."""
        args = [self.mid, self.mid]
        when = ""
        if since_ms is not None:
            when = " AND created_time >= ?"
            args.append(int(since_ms))
        sql = ("SELECT json_extract(parameter, '$.STKPKGID') AS p, json_extract(parameter, '$.STKID') AS s, "
               "COUNT(*), MAX(created_time) FROM chat_history WHERE mid = ? AND from_mid = ? AND type = 7 "
               "AND (kind IS NULL OR kind = '')" + when + " AND p IS NOT NULL AND s IS NOT NULL "
               "GROUP BY p, s ORDER BY COUNT(*) DESC, MAX(created_time) DESC LIMIT ?")
        args.append(max(1, int(limit)))
        rows = self._run(lambda c: c.execute(sql, args).fetchall())
        return [(str(r[0]), str(r[1]), int(r[2]), int(r[3] or 0)) for r in rows]

    def replace_message(self, server_id: str, message: dict, *, recompute_last: bool = False) -> bool:
        """Rewrite a stored row (content / parameter / message); recompute_last: ae2.a.b, the chat's
        last message from the newest normal message."""
        def step(c):
            row = c.execute("SELECT chat_id FROM chat_history WHERE mid = ? AND server_id = ?",
                            (self.mid, str(server_id))).fetchone()
            if row is None:
                return False
            c.execute("UPDATE chat_history SET content = ?, parameter = ?, message = ? WHERE mid = ? AND server_id = ?",
                      (message.get("text"), json.dumps(message.get("contentMetadata") or {}, ensure_ascii=False),
                       json.dumps(_enc(message), ensure_ascii=False), self.mid, str(server_id)))
            if recompute_last:
                latest = self._latest_normal(c, row["chat_id"])
                if latest is not None:
                    self._set_last(c, row["chat_id"], latest)
            return True
        return self._run(step)

    def row(self, server_id: str) -> dict | None:
        """The stored chat_history row of a server message id (r1.j(k.b(id)); None = ne8.b.C)."""
        def step(c):
            r = c.execute("SELECT rowid AS local_id, * FROM chat_history WHERE mid = ? AND server_id = ?",
                          (self.mid, str(server_id))).fetchone()
            return dict(r) if r else None
        return self._run(step)

    def message_by_id(self, chat_id: str, server_id: str) -> dict | None:
        """A stored, not unsent message of a chat by server id (purely local); None when absent."""
        def step(c):
            return c.execute("SELECT message FROM chat_history WHERE mid = ? AND chat_id = ? AND server_id = ? "
                             "AND (kind IS NULL OR kind = '')", (self.mid, chat_id, str(server_id))).fetchone()
        r = self._run(step)
        return _dec(json.loads(r["message"])) if r and r["message"] else None

    def replace_with_failed(self, server_id: str, copy_key: str, copy_message: dict, parameter: dict,
                            created_time: int) -> bool:
        """kk8.w (FAILED_DELIVERY_MESSAGE) in one transaction (nk8.h → ke8.z.o(nk8.g)):
        ke8.z.n(chat, {server id}) (jd13 ke8/z.java:2044-): the row is deleted; when it was the
        chat's newest normal message (r1.g) the last message is recomputed (z.G, count 0) or the
        chat zeroed (z.l) when none is left; when it was the chat's read_up (ChatData.getM()), read_up
        becomes the newest earlier message of someone else (me8.y.w: chat_id = ?, from_mid != me,
        type IN normal types, created_time < t OR (= t AND id < local id), ORDER BY created_time
        DESC, id DESC). Then a new row (me8.d.a via r2.c.d): server id none (`copy_key` here, the
        table needs one), status FAILED, the same type / content type / content, sender = me,
        `parameter`, delivered_time = the old one, created_time = `created_time`."""
        def step(c):
            row = c.execute("SELECT rowid AS local_id, * FROM chat_history WHERE mid = ? AND server_id = ?",
                            (self.mid, str(server_id))).fetchone()
            if row is None:
                return False
            chat_id = row["chat_id"]
            latest = self._latest_normal(c, chat_id)
            chat = c.execute("SELECT read_up FROM chat WHERE mid = ? AND chat_id = ?", (self.mid, chat_id)).fetchone()
            c.execute("DELETE FROM chat_history WHERE mid = ? AND server_id = ?", (self.mid, str(server_id)))
            try:                                         # z.n → r2.c: reactions of the deleted ids
                c.execute("DELETE FROM reactions WHERE mid = ? AND server_message_id = ?",
                          (self.mid, int(server_id)))
            except ValueError:
                pass
            if latest is not None and latest["server_id"] == str(server_id):
                now = self._latest_normal(c, chat_id)
                if now is None:
                    self._zero_chat(c, chat_id)
                else:
                    self._set_last(c, chat_id, now)
            if chat is not None and chat["read_up"] == str(server_id):
                t = int(row["created_time"] or 0)
                prev = c.execute("SELECT server_id FROM chat_history WHERE mid = ? AND chat_id = ? AND from_mid != ? "
                                 "AND kind IS NULL AND (created_time < ? OR (created_time = ? AND rowid < ?)) "
                                 "ORDER BY created_time DESC, rowid DESC LIMIT 1",
                                 (self.mid, chat_id, self.mid, t, t, row["local_id"])).fetchone()
                if prev is not None:
                    c.execute("UPDATE chat SET read_up = ? WHERE mid = ? AND chat_id = ?",
                              (prev["server_id"], self.mid, chat_id))
            c.execute("INSERT OR REPLACE INTO chat_history (mid, server_id, chat_id, from_mid, type, content, "
                      "created_time, delivered_time, parameter, message, kind, status) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'FAILED')",
                      (self.mid, copy_key, chat_id, self.mid, row["type"], row["content"], int(created_time),
                       row["delivered_time"], json.dumps(parameter, ensure_ascii=False),
                       json.dumps(_enc(copy_message), ensure_ascii=False), row["kind"]))
            return True
        return self._run(step)

    # ── reactions (me8.a1 / ke8.y2 / ke8.z2 / ke8.o0) ──

    def _replace_message_reactions(self, c, server_id: str, chat_id: str, rows: list[tuple]) -> None:
        """z2.a: nothing unless the server id is a long (bq8.v.m); DELETE … WHERE server_message_id,
        then one me8.a1.a insert (CONFLICT_REPLACE) per reaction."""
        try:
            sid = int(server_id)
        except (TypeError, ValueError):
            return
        c.execute("DELETE FROM reactions WHERE mid = ? AND server_message_id = ?", (self.mid, sid))
        for member, at, kind, custom in rows:
            self._put_reaction(c, sid, member, chat_id, kind, custom, at)

    def _put_reaction(self, c, sid: int, member: str, chat_id: str, kind: str, custom: str | None, at: int) -> None:
        # me8.a1.a: insertWithOnConflict(…, 5 = REPLACE); a predefined reaction leaves custom_reaction
        # out of the ContentValues, so the replaced row has it NULL
        c.execute("INSERT OR REPLACE INTO reactions (mid, server_message_id, member_id, chat_id, "
                  "reaction_time_millis, reaction_type, custom_reaction) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (self.mid, int(sid), member, chat_id, int(at), kind, custom))

    def put_reaction(self, server_id: int, member: str, chat_id: str, kind: str, custom: str | None,
                     at: int) -> None:
        """ke8.y2 on3.a.b → me8.a1.a (jd13 me8/a1.java:113-125)."""
        self._run(lambda c: self._put_reaction(c, server_id, member, chat_id, kind, custom, at))

    def delete_reaction(self, server_id: int, member: str) -> int:
        """ke8.y2 on3.a.a: DELETE FROM reactions WHERE server_message_id=? AND member_id=?."""
        return self._run(lambda c: c.execute(
            "DELETE FROM reactions WHERE mid = ? AND server_message_id = ? AND member_id = ?",
            (self.mid, int(server_id), member)).rowcount)

    def reactions(self, server_id) -> list[dict]:
        """ke8.o0: the message's rows ORDER BY reaction_time_millis DESC."""
        try:
            sid = int(server_id)
        except (TypeError, ValueError):
            return []
        rows = self._run(lambda c: c.execute(
            "SELECT member_id, chat_id, reaction_time_millis, reaction_type, custom_reaction FROM reactions "
            "WHERE mid = ? AND server_message_id = ? ORDER BY reaction_time_millis DESC",
            (self.mid, sid)).fetchall())
        return [dict(r) for r in rows]

    def ensure_chat(self, chat_id: str) -> None:
        self._run(lambda c: self._ensure_chat(c, chat_id))

    def chat_ids(self) -> list[str]:
        return [r[0] for r in self._run(lambda c: c.execute("SELECT chat_id FROM chat WHERE mid = ?",
                                                             (self.mid,)).fetchall())]

    def clear_unread(self, chat_id: str, read_up: str | None = None) -> None:
        """am3.l0 clearUnreadCount (read_message_count = message_count), then read_up (am3.f0 → k0.j)."""
        def step(c):
            c.execute("UPDATE chat SET read_message_count = message_count WHERE mid = ? AND chat_id = ?",
                      (self.mid, chat_id))
            if read_up is not None:
                c.execute("UPDATE chat SET read_up = ? WHERE mid = ? AND chat_id = ?", (str(read_up), self.mid, chat_id))
        self._run(step)

    def chats(self) -> list[dict]:
        def step(c):
            rows = c.execute("SELECT * FROM chat WHERE mid = ? ORDER BY last_created_time DESC", (self.mid,)).fetchall()
            return [dict(r) for r in rows]
        return self._run(step)

    def chat(self, chat_id: str) -> dict | None:
        row = self._run(lambda c: c.execute("SELECT * FROM chat WHERE mid = ? AND chat_id = ?",
                                            (self.mid, chat_id)).fetchone())
        return dict(row) if row else None

    def messages(self, chat_id: str, limit: int = 50, before: tuple[int, str] | None = None) -> list[dict]:
        """Newest first; `before` = (created_time, server_id) of an anchor (exclusive)."""
        def step(c):
            if before is None:
                rows = c.execute("SELECT message FROM chat_history WHERE mid = ? AND chat_id = ? "
                                 "ORDER BY created_time DESC, server_id DESC LIMIT ?",
                                 (self.mid, chat_id, int(limit))).fetchall()
            else:
                t, sid = before
                rows = c.execute("SELECT message FROM chat_history WHERE mid = ? AND chat_id = ? AND "
                                 "(created_time < ? OR (created_time = ? AND server_id < ?)) "
                                 "ORDER BY created_time DESC, server_id DESC LIMIT ?",
                                 (self.mid, chat_id, int(t), int(t), str(sid), int(limit))).fetchall()
            out = []
            for r in rows:
                m = _dec(json.loads(r["message"]))
                try:                                     # ke8.o0: what the chat screen shows
                    rs = c.execute("SELECT member_id, reaction_time_millis, reaction_type, custom_reaction "
                                   "FROM reactions WHERE mid = ? AND server_message_id = ? "
                                   "ORDER BY reaction_time_millis DESC", (self.mid, int(m.get("id")))).fetchall()
                except (TypeError, ValueError):
                    rs = []
                if rs:
                    m["_reactions"] = [dict(x) for x in rs]
                out.append(m)
            return out
        return self._run(step)

    def last_rowid(self) -> int:
        return self._run(lambda c: c.execute("SELECT COALESCE(MAX(rowid), 0) FROM chat_history").fetchone()[0])

    def new_messages(self, after_rowid: int, chat_ids: list[str] | None) -> tuple[int, list[tuple[str, dict]]]:
        """(last rowid, [(chat_id, message)]) of rows added after `after_rowid` in these chats (None: all), in the
        order they were stored (ours, for src/mcp/watch.py)."""
        def step(c):
            last = c.execute("SELECT COALESCE(MAX(rowid), 0) FROM chat_history").fetchone()[0]
            if last <= after_rowid or chat_ids == []:
                return last, []
            rows = c.execute("SELECT chat_id, message FROM chat_history WHERE rowid > ? AND rowid <= ? AND mid = ? "
                             + ("" if chat_ids is None else f"AND chat_id IN ({','.join('?' * len(chat_ids))}) ")
                             + "ORDER BY rowid", (after_rowid, last, self.mid, *(chat_ids or ()))).fetchall()
            return last, [(r["chat_id"], _dec(json.loads(r["message"]))) for r in rows]
        return self._run(step)

    def set_parameter(self, server_id: str, key: str, value: str) -> bool:
        """Merge one key into the row's local parameter map only (the message JSON keeps the server
        contentMetadata), e.g. kk8.s2's video_thumbnail_server_operation_revision."""
        def step(c):
            row = c.execute("SELECT parameter FROM chat_history WHERE mid = ? AND server_id = ?",
                            (self.mid, str(server_id))).fetchone()
            if row is None:
                return False
            try:
                par = json.loads(row["parameter"] or "{}")
            except ValueError:
                par = {}
            par = par if isinstance(par, dict) else {}
            par[key] = value
            c.execute("UPDATE chat_history SET parameter = ? WHERE mid = ? AND server_id = ?",
                      (json.dumps(par, ensure_ascii=False), self.mid, str(server_id)))
            return True
        return self._run(step)

    def message(self, server_id: str) -> dict | None:
        row = self._run(lambda c: c.execute("SELECT message FROM chat_history WHERE mid = ? AND server_id = ?",
                                            (self.mid, str(server_id))).fetchone())
        return _dec(json.loads(row["message"])) if row else None

    # ── logout ──

    def forget(self) -> bool:
        """Delete this account's rows; the file goes when no account has any left."""
        if not self.path.exists():
            return False

        def step(c):
            n = 0
            for t in TABLES:
                n += c.execute(f"DELETE FROM {t} WHERE mid = ?", (self.mid,)).rowcount
            left = sum(c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES)
            return n, left
        removed, left = self._run(step)
        if not left:
            try:
                self.path.unlink()
            except OSError:
                pass
        return bool(removed)
