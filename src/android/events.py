"""
Keeps the push stream (push.py: full sync + operations) running while the MCP server is in use, as
the app does while it is open. Everything the Android tools read (friends, groups, chat list,
history) is in android_local.db, and only this stream fills it.

The app has ONE stream per account, but every Claude session starts its own MCP server process:
android_push.lock (flock) lets one process hold the stream; the others read the same database and
take over when that process ends. ensure() is called before each tool call.

Ours, not the app's: after the stream has given up (push.PushListener.run: 3 reconnects in a row)
it is started again by the next tool call, at most every RESTART_SECONDS, and never after an
answer that would only repeat (HTTP status, expired login, unsupported full sync).
"""

from __future__ import annotations

import threading
import time

from ..common.filelock import lock_exclusive, unlock

RESTART_SECONDS = 10
FIRST_SYNC_WAIT_SECONDS = 600         # after that the tools answer with what there is


class Stopped(BaseException):
    """Raised inside the listener thread by stop() (not an error, never retried)."""


class EventsThread:
    def __init__(self, client):
        self.client = client
        self.lock_file = client.device.tokens_file.with_name("android_push.lock")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._ended_at = 0.0
        self._checked_at = 0.0
        self._foreign = 0
        self._waiting_since = 0.0
        self.state = "not started"
        self.error: str | None = None
        self.fatal = False

    def ensure(self) -> None:
        if self._stop.is_set() or self.fatal or (self._thread and self._thread.is_alive()):
            return
        if self._ended_at and time.monotonic() - self._ended_at < RESTART_SECONDS:
            return
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        lock = open(self.lock_file, "a", encoding="utf-8")
        try:
            lock_exclusive(lock, blocking=False)
        except OSError:
            lock.close()
            self.state = "running in another process"
            return
        self.state, self.error = "running", None
        self._thread = threading.Thread(target=self._run, args=(lock,), daemon=True, name="line-android-push")
        self._thread.start()

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout)

    def check(self) -> None:
        """Called by the stream about once a second: ends it after stop(), and when the saved login
        is no longer this client's (logged out or logged in again by another process)."""
        if self._stop.is_set():
            raise Stopped()
        now = time.monotonic()
        if now - self._checked_at < 1:
            return
        self._checked_at = now
        self.client.adopt_saved_token()               # refreshed by another process: same login
        # twice in a row: our own refresh changes the client first and the file right after
        self._foreign = self._foreign + 1 if self.client.saved_state() == "other" else 0
        if self._foreign >= 2:
            self.fatal = True
            raise Stopped()

    def _run(self, lock) -> None:
        from .backend import AndroidBackend
        try:
            self.client.listen(check=self.check)
            self.state = "stopped"
        except Stopped:
            self.state = "stopped"
        except Exception as e:
            t = AndroidBackend.translate(e)
            self.state, self.error = "failed", f"{type(e).__name__}: {t}"
            cause = e.__cause__ if e.__cause__ is not None else e
            self.fatal = not (isinstance(cause, OSError)
                              or (getattr(cause, "io", False) and not getattr(cause, "status", None))
                              or type(cause).__name__ == "FullSyncFailed")
        finally:
            self._ended_at = time.monotonic()
            unlock(lock)
            lock.close()                                  # releases the lock

    def first_sync_running(self) -> bool:
        """The first full sync after a login has not finished (and something is running it). Later
        syncs do not count: the local data is complete then. Gives up after 10 minutes, so a sync
        that never ends does not block the tools."""
        if self.state not in ("running", "running in another process") or \
                self.client.local_db.sync_state()["local_revision"] > 0:
            self._waiting_since = 0.0
            return False
        now = time.monotonic()
        self._waiting_since = self._waiting_since or now
        return now - self._waiting_since < FIRST_SYNC_WAIT_SECONDS

    def status(self) -> dict:
        db = self.client.local_db
        pending, rev = db.full_sync(), db.sync_state()["local_revision"]
        out = {"push": self.state}
        if self.error:
            out["error"] = self.error
        if pending and pending["categories"] and rev < pending["next_local_revision"]:
            # the stored list only changes when the run ends; fullSyncDone is written per category
            done = self.client.local.section("fullSyncDone")
            out["full_sync"] = "in progress"
            out["remaining"] = [c for c in pending["categories"]
                                if int(done.get(c) or 0) < int(pending["requested_at"])]
        else:                                        # categories the server refused stay listed: not pending
            out["full_sync"] = "done" if rev > 0 else "not started"
        return out
