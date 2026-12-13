"""LIVE L1 + L2a-c: foreground mode (Phase 4a). NOT run by builders: it takes focus and the real
cursor for moments at a time, so it runs only with the Mac unlocked and the user away (or saying yes).

    T3CU_LIVE_FOREGROUND=1 T3CU_OWNER=fg-check python3 tests/live_foreground.py

Without T3CU_LIVE_FOREGROUND=1 it prints why and exits 3 without touching anything.
Needs the event tap (Input Monitoring for the app running it; checked first, exit 2 without it).

Scratch TextEdit documents only, made through AppleScript (covered by the frontmost app at the
start), closed unsaved at the end. Second app for L2a: Calculator (harmless if keys stray).

L1, each foreground call:
  (1) click: the caret moves to the clicked line on the first call (read through accessibility);
  (2) key cmd+a: the selection covers the whole document;
  (3) frontmost after == frontmost before;  (4) cursor back within 1.0 pt;
  (5) focus away under 1.0 s per call (polled every 10 ms; value printed);
  (6) drag, 30 steps: no gap over 50 ms between posted drag events;
  (7) audit rows say mode foreground with the idle wait.
L1t (tap mode, 2026-11-29 finish round): the keyboard paths that are still unproven live.
  Requires lock_status.human_input_monitor == "event tap" (else exit 2: in the idle-clock
  fallback every foreground burst stops after one event, which proves nothing).
  (t1) type_text, 40 chars at the end of the document: all 40 land, no STOPPED;
  (t2) key "left" repeat=5: the caret moves exactly 5 left;
  (t3) key cmd+z: TextEdit undoes the typing (the route APPS.md gives Lightroom's undo);
  (t4) scroll dy=-10 in a 300-line document: AXVisibleCharacterRange moves down, no STOPPED.
  Each also passes (3)-(5) above.
L2a: 400-character foreground type_text; the script activates Calculator at about 1 s ->
     STOPPED after N events with N < 800, the document holds only what was sent, focus stays on
     Calculator, the cursor is not warped back, the row is audited.
L2b: STOP simulated 1 s into a 400-character foreground burst and into a 200-step foreground drag
     -> stops within one event; no modifier or mouse button is left down.
L2c: TextEdit frontmost with two scratch documents: background type_text(window=<unfocused>) is
     refused and the focused document is unchanged; select_text waits for idle first.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

from live_common import simulate_stop_after
from live_common import (call, cursor, driver_lock, gate, log, osa, passed, scratch_textedit, try_call,
                         value, write_evidence)

os.environ.setdefault("T3CU_OWNER", "fg-check")


class AwayTimer:
    """Polls the frontmost app every 10 ms and sums the time it was not `pid`."""

    def __init__(self, ax, pid):
        self.ax, self.pid, self.away, self._stop = ax, pid, 0.0, threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        last = time.monotonic()
        while not self._stop.is_set():
            time.sleep(0.01)
            now = time.monotonic()
            f = self.ax.frontmost_app()
            if not f or f["pid"] != self.pid:
                self.away += now - last
            last = now

    def __enter__(self):
        self.t.start()
        return self

    def __exit__(self, *a):
        time.sleep(0.3)  # catch a late steal
        self._stop.set()
        self.t.join()


class DragClock:
    """Timestamps every drag event the server posts (wraps the guarded backend)."""

    def __init__(self, server):
        self.server, self.times = server, []

    def __enter__(self):
        cls = self.server._GuardedBackend
        self.real = cls.mouse
        clock = self

        def mouse(this, kind, x, y, *a, **k):
            if kind == "drag":
                clock.times.append(time.monotonic())
            return clock.real(this, kind, x, y, *a, **k)
        cls.mouse = mouse
        return self

    def __exit__(self, *a):
        self.server._GuardedBackend.mouse = self.real

    def max_gap_ms(self):
        gaps = [b - a for a, b in zip(self.times, self.times[1:])]
        return round(max(gaps) * 1000, 1) if gaps else None


def selection(ax, area):
    return list(ax._range_of(ax.get(area, "AXSelectedTextRange")) or [])


def nothing_held():
    import Quartz
    st = Quartz.kCGEventSourceStateHIDSystemState
    flags = Quartz.CGEventSourceFlagsState(st) & 0x00FF0000  # shift, ctrl, alt, cmd
    return flags == 0 and not any(Quartz.CGEventSourceButtonState(st, b) for b in range(3))


def audited_foreground(safety, n=1):
    rows = [json.loads(line) for line in (safety.home() / "actions.log").read_text().splitlines()][-n:]
    return all(r.get("mode") == "foreground" for r in rows), rows


def foreground_call(ax, name, fn, *a, check=None, **k):
    front0, cur0 = ax.frontmost_app(), cursor()
    with AwayTimer(ax, front0["pid"]) as t:
        r = try_call(fn, *a, mode="foreground", **k)
    cur1, front1 = cursor(), ax.frontmost_app()
    dist = max(abs(cur1[0] - cur0[0]), abs(cur1[1] - cur0[1]))
    effect = bool(check()) if check and "error" not in r else False
    log(name, "error" not in r and effect and front1["pid"] == front0["pid"] and dist <= 1.0 and t.away < 1.0,
        effect=effect, frontmost_before=front0["name"], frontmost_after=front1["name"],
        cursor_delta_pt=round(dist, 2), away_s=round(t.away, 3),
        idle_wait=(r.get("foreground") or {}).get("idle_wait"), error=r.get("error"))
    return r


def l1(ax, safety, server, title, area, wid):
    frame = ax.window_frame(None, wid)
    under = ax.app_at_point(frame[0] + frame[2] / 2, frame[1] + frame[3] / 2)
    log("l1_target_covered_at_start", None, app_under_center=under and under["name"])
    call(server.select_text, 0, 0, app="TextEdit")                      # caret at the start
    first_line_y = frame[1] + 60
    foreground_call(ax, "l1_click", server.click, frame[0] + frame[2] - 40, first_line_y,
                    space="global", app="TextEdit", check=lambda: selection(ax, area)[0] > 0)
    foreground_call(ax, "l1_cmd_a", server.key, "cmd+a", app="TextEdit", window=str(wid),
                    check=lambda: selection(ax, area) == [0, len(value(area))])
    with DragClock(server) as clock:
        foreground_call(ax, "l1_drag", server.drag, frame[0] + 30, first_line_y, frame[0] + 200, first_line_y,
                        space="global", app="TextEdit", steps=30, check=lambda: selection(ax, area)[1] > 0)
    log("l1_drag_smooth", clock.max_gap_ms() is not None and clock.max_gap_ms() <= 50,
        drag_events=len(clock.times), max_gap_ms=clock.max_gap_ms())
    ok, rows = audited_foreground(safety, 3)
    log("l1_audited_foreground", ok and all("idle_wait" in json.dumps(r) or r.get("result") == "ok" for r in rows),
        rows=rows)


def l1t(ax, safety, server, title, area, wid):
    """Foreground keys, typing and scroll in tap mode: none may stop on the server's own events."""
    frame = ax.window_frame(None, wid)
    end = len(value(area))
    call(server.select_text, end, 0, app="TextEdit")                    # caret at the end
    before = value(area)
    typed = "tap mode typing check 0123456789 ABCDEFG"                   # 40 chars
    r = foreground_call(ax, "l1t_type_40", server.type_text, typed, app="TextEdit", window=str(wid),
                        check=lambda: value(area) == before + typed)
    log("l1t_type_no_false_stop", "STOPPED" not in r.get("error", ""), error=r.get("error"))
    sel0 = selection(ax, area)
    foreground_call(ax, "l1t_key_left_x5", server.key, "left", repeat=5, app="TextEdit", window=str(wid),
                    check=lambda: bool(sel0) and selection(ax, area)[0] == sel0[0] - 5)
    foreground_call(ax, "l1t_cmd_z_undoes_typing", server.key, "cmd+z", app="TextEdit", window=str(wid),
                    check=lambda: value(area) == before)
    ok, msg = ax.set_value(area, "\n".join(f"line {i:03d} of the scroll check" for i in range(300)))
    time.sleep(0.5)
    call(server.select_text, 0, 0, app="TextEdit")
    vis0 = list(ax._range_of(ax.get(area, "AXVisibleCharacterRange")) or [])
    r = foreground_call(ax, "l1t_scroll_down", server.scroll, frame[0] + frame[2] / 2, frame[1] + frame[3] / 2,
                        dy=-10, space="global", app="TextEdit",
                        check=lambda: bool(vis0) and (list(ax._range_of(ax.get(area, "AXVisibleCharacterRange"))
                                                           or [0])[0] > vis0[0]))
    log("l1t_scroll_no_false_stop", ok and "STOPPED" not in r.get("error", ""), long_text_set=[ok, msg],
        visible_before=vis0, error=r.get("error"))


def l2a(ax, safety, server, title, area):
    start, cur0 = value(area), cursor()
    osa('tell application "Calculator" to launch')
    calc = ax.find_app("Calculator")
    threading.Timer(1.0, lambda: ax.activate_pid(calc["pid"])).start()
    r = try_call(server.type_text, "a" * 400, app="TextEdit", window=title, mode="foreground")
    time.sleep(0.5)
    err = r.get("error", "")
    n = int(err.split("STOPPED after ")[1].split()[0]) if "STOPPED after " in err else None
    added = value(area)[len(start):]
    front = ax.frontmost_app()
    last = json.loads((safety.home() / "actions.log").read_text().splitlines()[-1])
    log("l2a_mid_burst_stop", n is not None and n < 800 and set(added) <= {"a"} and len(added) <= (n + 1) // 2
        and front["name"] == "Calculator" and cursor() == cur0 and last["result"].startswith("stopped"),
        events=n, chars_landed=len(added), frontmost=front["name"], error=err[:200])
    osa('tell application "Calculator" to quit')


def l2b(ax, safety, server, title, area, wid):
    frame = ax.window_frame(None, wid)

    for name, fn, a, k in (
            ("l2b_stop_typing", server.type_text, ("b" * 400,), {"app": "TextEdit", "window": title}),
            ("l2b_stop_drag", server.drag, (frame[0] + 30, frame[1] + 60, frame[0] + 300, frame[1] + 60),
             {"space": "global", "app": "TextEdit", "steps": 200})):
        with simulate_stop_after(1.0):
            r = try_call(fn, *a, mode="foreground", **k)
        log(name, "STOPPED" in r.get("error", "") and "simulated STOP" in r.get("error", "") and nothing_held(),
            error=r.get("error", "")[:200], nothing_held=nothing_held())


def l2c(ax, server, title):
    with scratch_textedit(f"t3cu-L2c-{os.getpid()}", bounds=(200, 220, 800, 620)) as (other, area2, _):
        te = ax.find_app("TextEdit")
        ax.activate_pid(te["pid"])                     # TextEdit frontmost, `other` focused
        time.sleep(0.8)
        before = value(area2)
        r = try_call(server.type_text, "x", app="TextEdit", window=title)
        log("l2c_unfocused_window_refused", "human's frontmost app" in r.get("error", "") and value(area2) == before,
            error=r.get("error", "")[:200])
        r = try_call(server.select_text, 0, 0, app="TextEdit")
        log("l2c_select_text_waits_for_idle", bool(r.get("target_was_frontmost")) and bool(r.get("idle_wait")),
            idle_wait=r.get("idle_wait"), error=r.get("error"))


def main() -> int:
    gate("T3CU_LIVE_FOREGROUND", "It takes focus and the real cursor for moments at a time.")
    from t3cu import ax, safety, server
    mon = call(server.lock_status).get("human_input_monitor")
    log("preflight_event_tap", mon == "event tap", human_input_monitor=mon)
    if mon != "event tap":
        print(json.dumps({"abort": "needs the event tap (enable Input Monitoring to the app running this "
                                   "script); in the idle-clock fallback every foreground burst stops itself"}))
        write_evidence("live_foreground")
        return 2
    front0 = ax.frontmost_app()
    with driver_lock():
        with scratch_textedit(f"t3cu-L1-{os.getpid()} first line of the scratch document") as (title, area, wid):
            l1(ax, safety, server, title, area, wid)
            l1t(ax, safety, server, title, area, wid)
            l2a(ax, safety, server, title, area)
            l2b(ax, safety, server, title, area, wid)
            l2c(ax, server, title)
    if front0:
        ax.activate_pid(front0["pid"])
    write_evidence("live_foreground")
    return 0 if passed() else 1


if __name__ == "__main__":
    sys.exit(main())
