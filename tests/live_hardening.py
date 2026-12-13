"""LIVE: the 2026-12-10 hardening build, background only. NOT run by builders.

    T3CU_LIVE_HARDENING=1 T3CU_OWNER=live-hardening python3 tests/live_hardening.py

Without T3CU_LIVE_HARDENING=1 it prints why and exits 3 without touching anything. No foreground
input: the real cursor and the frontmost app must not change. One scratch TextEdit document,
closed unsaved. The ghost pointer is shown (T3CU_GHOST=1) so the human can watch it.

  speed      find_app('Finder') and check_app(Finder, pid) medians (informational, no pass bar)
  guard      a running guarded app (T3 Code) is refused to screenshot(window:) and list_windows,
             and the refusal lists no window titles; the screen-capture tools are refused by bundle
  model      t3link reads this thread's model and formats a label (only when T3CODE_THREAD_ID is set)
  textedit   covered window capture, background type_text by window id, AX readback, and
             wait(app, text) finding the marker through the guard-bound read
  stop       simulated STOP after 1 s ends the wait within 4 s
  invariants at most 1 pt of cursor travel during sampled calls, same frontmost app at start and end
"""
from __future__ import annotations

import os
import statistics
import sys
import time

os.environ.setdefault("T3CU_OWNER", "live-hardening")
os.environ["T3CU_GHOST"] = os.environ.get("T3CU_GHOST_LIVE", "1")

from live_common import simulate_stop_after, call, cursor, driver_lock, gate, log, passed, scratch_textedit, try_call, value, write_evidence


TOOL_DELTA = [0.0]  # cursor travel measured only while our own tool calls run
STEPS: list = []    # (tool, travel pt, seconds): steady travel over a long read is the human's mouse


def step(fn, *a, **k) -> dict:
    """try_call with the cursor sampled around it: travel during the call counts against us."""
    c0 = cursor()
    t = time.monotonic()
    r = try_call(fn, *a, **k)
    c1 = cursor()
    d = abs(c1[0] - c0[0]) + abs(c1[1] - c0[1])
    TOOL_DELTA[0] += d
    STEPS.append((fn.__name__, round(d, 1), round(time.monotonic() - t, 2)))
    return r


def shot_meta(fn, *a, **k) -> dict:
    """screenshot returns [image, text]: the JSON metadata is the text item."""
    c0 = cursor()
    try:
        items = fn(*a, **k)
        texts = [i.text for i in items if getattr(i, "type", "") == "text"]
        meta = {"images": sum(1 for i in items if getattr(i, "type", "") == "image"),
                "text_head": (texts[0][:100] if texts else "")}
    except Exception as e:
        meta = {"error": str(e)}
    c1 = cursor()
    TOOL_DELTA[0] += abs(c1[0] - c0[0]) + abs(c1[1] - c0[1])
    return meta


def _median_ms(fn, n=15) -> float:
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t) * 1000)
    return round(statistics.median(ts), 2)


def main() -> int:
    gate("T3CU_LIVE_HARDENING", "Background-only check of the hardening build.")
    from t3cu import ax, safety, server, t3link

    cur0, front0 = cursor(), (ax.frontmost_app() or {}).get("pid")

    # speed (informational)
    finder = ax.find_app("Finder")
    log("speed_find_app_exact_ms", None, ms=_median_ms(lambda: ax.find_app("Finder")))
    log("speed_check_app_ms", None,
        ms=_median_ms(lambda: safety.check_app(finder["name"], finder.get("bundle_id"), pid=finder["pid"])))

    # guard: a running guarded app, refused with no titles
    try:
        t3 = ax.find_app("T3 Code")
    except ValueError:
        t3 = None
    if t3:
        for name, fn in (("screenshot", lambda: server.screenshot(target=f"window:{t3['name']}")),
                         ("list_windows", lambda: server.list_windows(t3["name"]))):
            r = try_call(fn)
            err = r.get("error", "")
            log(f"guard_refuses_{name}", "REFUSED" in err and "Windows:" not in err, error=err[:160])
    else:
        log("guard_refuses_running_guarded_app", None, note="T3 Code not running; skipped")
    for nm, bid in (("Screenshot", "com.apple.screenshot.launcher"), ("screencaptureui", "com.apple.screencaptureui")):
        try:
            safety.check_app(nm, bid)
            log(f"guard_refuses_{nm}", False)
        except safety.Refused as e:
            log(f"guard_refuses_{nm}", True, reason=str(e)[:120])

    # model label
    if os.environ.get("T3CODE_THREAD_ID"):
        t = time.perf_counter()
        provider, model = t3link.thread_model(max_age=0)
        ms = round((time.perf_counter() - t) * 1000)
        label = t3link.format_model_label(model, provider)
        log("model_label", bool(label), model=model, provider=provider, label=label, lookup_ms=ms)
    else:
        log("model_label", None, note="not inside a T3 Code thread; skipped")

    # textedit, background only
    mark = f"t3cu-live-{int(time.time())}"
    with driver_lock(), scratch_textedit(mark) as (title, area, wid):
        shot = shot_meta(server.screenshot, target=f"window:{wid}")
        log("covered_window_capture", "error" not in shot and shot.get("images", 0) >= 1,
            error=shot.get("error"), images=shot.get("images"), text_head=shot.get("text_head"))
        add = " typed-in-background"
        r = step(server.type_text, add, app="TextEdit", window=str(wid))
        time.sleep(0.4)
        got = value(area)
        log("background_type_text", add.strip() in got, error=r.get("error"), text_tail=got[-40:])
        fe = step(server.find_elements, app="TextEdit", text=mark)
        log("find_elements_bound_read", "error" not in fe and mark in str(fe), error=fe.get("error"))
        w = step(server.wait, app="TextEdit", text=mark, timeout=5)
        log("wait_finds_marker_bound_read", bool(w.get("found")), result={k: w.get(k) for k in ("found", "reason")})

        t = time.monotonic()
        with simulate_stop_after(1.0):
            r = try_call(server.wait, app="TextEdit", text="never-present-zz9", timeout=15)
        took = time.monotonic() - t
        log("simulated_stop_ends_wait", "simulated STOP" in r.get("error", "") and took < 4.0,
            took_s=took, error=r.get("error", "")[:120])

    cur1, front1 = cursor(), (ax.frontmost_app() or {}).get("pid")
    delta = round(abs(cur1[0] - cur0[0]) + abs(cur1[1] - cur0[1]), 1)
    # whole-run travel includes the human's own mouse use; only travel during our calls is ours
    log("cursor_unmoved_by_tools", TOOL_DELTA[0] <= 1.0, during_tool_calls_pt=round(TOOL_DELTA[0], 1),
        whole_run_pt=delta, steps=STEPS)
    log("frontmost_unchanged", front1 == front0)
    write_evidence("live-hardening")
    return 0 if passed() else 1


if __name__ == "__main__":
    sys.exit(main())
