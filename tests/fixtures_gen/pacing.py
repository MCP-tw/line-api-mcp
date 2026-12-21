import os
import random

from _out import write

for k in list(os.environ):
    if k == "LINE_PACING" or k.startswith(("LINE_DELAY_", "LINE_TYPING_")):
        del os.environ[k]

from src.common import pacing
from src.common.pacing import Pacer

_SEED = random.Random(20261221)
SEQUENCE = [_SEED.random() for _ in range(97)]
SEQUENCE[3:7] = [0.999, 0.001, 0.98, 0.0005]


class Replay(random.Random):
    def __init__(self):
        super().__init__()
        self.i = 0

    def random(self):
        v = SEQUENCE[self.i % len(SEQUENCE)]
        self.i += 1
        return v


class Clock:
    def __init__(self, times):
        self.times, self.i = times, 0

    def __call__(self):
        v = self.times[self.i % len(self.times)]
        self.i += 1
        return v


CLOCK = [100.0, 100.5, 101.25, 140.0, 141.0, 190.0]


def run(enabled: bool) -> dict:
    sleeps = []
    p = Pacer(enabled=enabled, rng=Replay(), sleep=sleeps.append, clock=Clock(CLOCK))
    calls = []

    def call(name, *args):
        calls.append({"call": name, "args": list(args), "result": getattr(p, name)(*args)})

    call("before_action")
    call("mark_read", "c1")
    call("before_send", "c1", "hello")
    call("before_send", "c2", "這是一則比較長的中文訊息，用來測試打字時間的上限" * 3)
    call("before_scroll")
    call("before_thumbnail")
    call("mark_read", "c3")
    call("before_attach", "c3")
    call("before_attach", "c4")
    call("before_unsend")
    call("typing_time", "")
    for lo, hi in [(0.8, 2.5), (2.0, 2.0), (-1.0, -2.0), (0.0, 10.0)]:
        calls.append({"call": "sample", "args": [lo, hi], "result": p.sample(lo, hi)})
    for _ in range(20):
        call("before_action")
    return {"enabled": enabled, "calls": calls, "sleeps": sleeps, "rng_draws": p.rng.i}


def ranges() -> list:
    cases = []
    for raw, default in [(None, (0.8, 2.5)), ("", (0.8, 2.5)), ("1,2", (0.8, 2.5)), (" 1.5 , 3 ", (0.8, 2.5)),
                         ("1,2,3", (0.8, 2.5)), ("x,1", (0.8, 2.5)), ("4", (8.0,)), ("1e1", (8.0,)),
                         ("0.1,1,2", (0.08, 1.0, 3.0)), ("0.1,,2", (0.08, 1.0, 3.0))]:
        if raw is None:
            os.environ.pop("LINE_X", None)
        else:
            os.environ["LINE_X"] = raw
        cases.append({"raw": raw, "default": list(default), "result": list(pacing._range("LINE_X", default))})
    os.environ.pop("LINE_X", None)
    return cases


if __name__ == "__main__":
    write("pacing.json", {"sequence": SEQUENCE, "clock": CLOCK, "runs": [run(True), run(False)],
                          "ranges": ranges()})
