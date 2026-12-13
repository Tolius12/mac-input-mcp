"""LIVE L0: calibrate the idle clock behind "the user's input wins" (F1). NOT run by builders.

    T3CU_LIVE_L0=1 T3CU_OWNER=l0-check python3 tests/live_l0_idle.py

Without T3CU_LIVE_L0=1 it prints why and exits 3 without touching anything. Nobody may touch
the Mac while it runs (about 10 s).

F1 stops an action when the macOS idle clock (seconds since the last hardware input) reads
lower than it should, and assumes the server's own events do not reset that clock. This
script measures the assumption. It samples the clock every 50 ms while the server types 40
characters into a scratch TextEdit document, once in background and once in foreground.

Pass, for each mode: every sample >= elapsed time since the burst started - 0.1 s (Fable's
criterion), i.e. the server's own events did not reset the clock. It also prints the largest
shortfall against (idle at start + elapsed); T3CU_INPUT_SLACK must stay above it.
If either mode fails, F1's signal is unusable: redesign it (tagged events plus a listen-only
event tap) before F1 counts as proven.
"""
from __future__ import annotations

import os
import sys
import threading
import time

from live_common import call, driver_lock, gate, log, passed, scratch_textedit, value, write_evidence

os.environ.setdefault("T3CU_OWNER", "l0-check")
# F1 itself must not stop the bursts being measured.
os.environ["T3CU_INPUT_SLACK"] = "100000"


class Sampler:
    def __init__(self, idle_fn, every=0.05):
        self.idle_fn, self.every = idle_fn, every
        self.samples: list[tuple[float, float]] = []
        self._stop = threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            self.samples.append((time.monotonic(), self.idle_fn()))
            time.sleep(self.every)

    def __enter__(self):
        self.t0, self.idle0 = time.monotonic(), self.idle_fn()
        self.t.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        self.t.join()


def measure(mode: str, fn, *args, **kw):
    from t3cu import inputs
    with Sampler(inputs.idle_seconds) as s:
        res = call(fn, *args, mode=mode, **kw)
    worst_elapsed = min((idle - (t - s.t0) for t, idle in s.samples), default=None)
    worst_baseline = min((idle - (s.idle0 + t - s.t0) for t, idle in s.samples), default=None)
    ok = worst_elapsed is not None and worst_elapsed >= -0.1
    log(f"l0_{mode}", ok, samples=len(s.samples), idle_at_start=round(s.idle0, 3),
        min_sample_minus_elapsed=round(worst_elapsed, 3) if worst_elapsed is not None else None,
        min_sample_minus_expected=round(worst_baseline, 3) if worst_baseline is not None else None,
        typed=res.get("typed_chars"), foreground=res.get("foreground"))


def main() -> int:
    gate("T3CU_LIVE_L0", "It types 40 characters twice into a scratch TextEdit document, once in foreground.")
    from t3cu import server
    with driver_lock(), scratch_textedit(f"t3cu-L0-{os.getpid()}") as (title, area, _wid):
        start = value(area)
        measure("background", server.type_text, "b" * 40, app="TextEdit", window=title)
        measure("foreground", server.type_text, "f" * 40, app="TextEdit", window=title)
        log("l0_text_landed", value(area) == start + "b" * 40 + "f" * 40, length=len(value(area)))
    write_evidence("live_l0_idle")
    return 0 if passed() else 1


if __name__ == "__main__":
    sys.exit(main())
