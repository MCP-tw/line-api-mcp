"""
Human-like pacing for interactive use (MCP tools).

The extension itself never sleeps: its requests are triggered by a person clicking,
so the rhythm comes from the human. When a model drives the account, this module
adds that rhythm back: a short think time before each action, a reading pause before
replying to a chat that was just read, and typing time proportional to the message.

Every delay is random. Durations follow a right-skewed (log-normal) shape clipped to
the configured range — mostly near the short end, sometimes noticeably longer — plus
an occasional extra "distraction" pause, so no two waits look alike.

Configuration (environment variables; seconds):
    LINE_PACING=0                  disable all pacing
    LINE_DELAY_ACTION=0.8,2.5      before each user-level action (tool call)
    LINE_DELAY_READ_REPLY=2,4      minimum gap between reading a chat and sending to it
    LINE_TYPING_CPS=5,8            typing speed range, characters per second
    LINE_TYPING_MAX=8              cap for typing time
    LINE_DELAY_UNSEND=1,2          before unsending
    LINE_DELAY_SCROLL=0.6,1.8      between history pages (scrolling up)
    LINE_DELAY_THUMBNAIL=0.3,1.0   before loading a thumbnail (it scrolls into view)
    LINE_DELAY_ATTACH=1.5,4        picking a file and pressing send
    LINE_DELAY_DISTRACTION=0.08,1,3  probability, min, max of an extra pause
"""

from __future__ import annotations

import math
import os
import random
import threading
import time


def _range(name: str, default: tuple[float, ...]) -> tuple[float, ...]:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        vals = tuple(float(x) for x in raw.split(","))
        return vals if len(vals) == len(default) else default
    except ValueError:
        return default


class Pacer:
    def __init__(self, enabled: bool | None = None, rng: random.Random | None = None,
                 sleep=time.sleep, clock=time.monotonic):
        if enabled is None:
            enabled = os.environ.get("LINE_PACING", "1") not in ("0", "false", "off", "no")
        self.enabled = enabled
        self.rng = rng or random.SystemRandom()
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._last_read: dict[str, float] = {}   # chat id -> clock() when last read

        self.action = _range("LINE_DELAY_ACTION", (0.8, 2.5))
        self.read_reply = _range("LINE_DELAY_READ_REPLY", (2.0, 4.0))
        self.typing_cps = _range("LINE_TYPING_CPS", (5.0, 8.0))
        self.typing_max = _range("LINE_TYPING_MAX", (8.0,))[0]
        self.unsend = _range("LINE_DELAY_UNSEND", (1.0, 2.0))
        self.scroll = _range("LINE_DELAY_SCROLL", (0.6, 1.8))
        self.thumbnail = _range("LINE_DELAY_THUMBNAIL", (0.3, 1.0))
        self.attach = _range("LINE_DELAY_ATTACH", (1.5, 4.0))
        self.distraction = _range("LINE_DELAY_DISTRACTION", (0.08, 1.0, 3.0))

    # ── random durations ──

    def sample(self, lo: float, hi: float) -> float:
        """Right-skewed random duration in [lo, hi]."""
        if hi <= lo:
            return max(0.0, lo)
        # log-normal with median ~ 35% into the range, clipped; resample a few times before clipping
        span = hi - lo
        for _ in range(4):
            x = self.rng.lognormvariate(math.log(0.35), 0.55)
            if x <= 1.0:
                return lo + x * span
        return lo + self.rng.uniform(0.6, 1.0) * span

    def _maybe_distraction(self) -> float:
        p, lo, hi = self.distraction
        return self.rng.uniform(lo, hi) if self.rng.random() < p else 0.0

    def _wait(self, seconds: float) -> float:
        if self.enabled and seconds > 0:
            self._sleep(seconds)
        return seconds if self.enabled else 0.0

    # ── hooks ──

    def before_action(self) -> float:
        """Think time before a user-level action (opening a chat, searching, ...)."""
        return self._wait(self.sample(*self.action) + self._maybe_distraction())

    def mark_read(self, chat_id: str) -> None:
        with self._lock:
            self._last_read[chat_id] = self._clock()

    def typing_time(self, text: str) -> float:
        cps = self.rng.uniform(*self.typing_cps)
        t = len(text) / cps * self.rng.uniform(0.85, 1.2)
        # floor and cap are random too, so very short / very long texts don't get a fixed wait
        floor = self.rng.uniform(0.6, 1.4)
        cap = self.typing_max * self.rng.uniform(0.75, 1.0)
        return min(cap, max(floor, t))

    def before_send(self, chat_id: str, text: str) -> float:
        """Reading pause (if the chat was just read) + typing time."""
        wait = self.typing_time(text)
        with self._lock:
            read_at = self._last_read.get(chat_id)
        if read_at is not None:  # finish reading first, then type
            wait += max(0.0, self.sample(*self.read_reply) - (self._clock() - read_at))
        return self._wait(wait + self._maybe_distraction())

    def before_scroll(self) -> float:
        """Pause between loading older pages, like scrolling up through a chat."""
        return self._wait(self.sample(*self.scroll) + self._maybe_distraction())

    def before_thumbnail(self) -> float:
        """Thumbnails load lazily as they scroll into view: a short, random pause."""
        return self._wait(self.sample(*self.thumbnail))

    def before_attach(self, chat_id: str) -> float:
        """Opening the file picker, choosing a file, pressing send (plus any reading time left)."""
        wait = self.sample(*self.attach)
        with self._lock:
            read_at = self._last_read.get(chat_id)
        if read_at is not None:
            wait += max(0.0, self.sample(*self.read_reply) - (self._clock() - read_at))
        return self._wait(wait + self._maybe_distraction())

    def before_unsend(self) -> float:
        return self._wait(self.sample(*self.unsend))
