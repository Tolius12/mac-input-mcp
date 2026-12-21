"""LIVE speed benchmark for t3-computer-use (background only, not collected by pytest).

    T3CU_LIVE_SPEED=1 T3CU_OWNER=live-speed python3 tests/live_speed.py [--runs 3] [--task-runs 1]

Without T3CU_LIVE_SPEED=1 it prints why and exits 3 without touching anything.
Exits 2 when the Mac is locked, the kill switch (STOP) is on, or another live
holder owns the driver lock. Never removes a STOP file (never creates one).

Background mode ONLY:
  - Uses one scratch TextEdit document, closed unsaved at the end.
  - Acquires and releases the driver lock cleanly.
  - Real cursor must not move during tool calls (<= 1.0 pt) and frontmost app
    must remain unchanged over the whole run.
  - Measures per-tool median/min/max ms + time breakdown for:
      key, type_text, click, press_element, set_value, screenshot,
      find_elements, list_windows, wait (poll 1 + poll 2)
    plus a scripted 10-step background task.
  - Prints a readable summary table to stdout and writes JSON evidence to:
      dev/evidence/live-speed-<UTC>.json
"""
from __future__ import annotations

import argparse
import functools
import json
import linecache
import os
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

os.environ.setdefault("T3CU_OWNER", "live-speed")
os.environ["T3CU_GHOST"] = os.environ.get("T3CU_GHOST_LIVE", "1")

from live_common import (  # noqa: E402
    cursor,
    driver_lock,
    gate,
    log,
    passed,
    scratch_textedit,
    write_evidence,
)

BUCKETS = (
    "settle_sleep",
    "ghost_glide",
    "input_sleep",
    "fg_restore_sleep",
    "wait_poll_sleep",
    "ax_focus_sleep",
    "other_sleep",
    "snapshots",
    "fingerprints",
    "audit_writes",
    "status_writes",
    "lock_ops",
    "guard_checks",
    "screenshot_io",
    "ax_lookup",
    "other",
)

TOOL_DELTA = [0.0]
STEP_DELTAS: list[tuple[str, float, float]] = []


class _BreakdownTracker:
    """Thread-scoped exclusive-time stack tracker (main thread only; ignores status heartbeat)."""

    def __init__(self):
        self.active = False
        self._owner_tid = 0
        self.totals: dict[str, float] = {}
        self._stack: list[list] = []
        self.real_sleep = time.sleep

    def reset(self):
        self.totals = {b: 0.0 for b in BUCKETS}
        self._stack.clear()

    def start(self):
        self.reset()
        self._owner_tid = threading.get_ident()
        self.active = True

    def stop(self, total_ms: float) -> dict[str, float]:
        self.active = False
        self._owner_tid = 0
        self._stack.clear()
        known = sum(v for k, v in self.totals.items() if k != "other")
        self.totals["other"] = max(0.0, total_ms - known)
        return {k: round(v, 3) for k, v in self.totals.items()}

    def _mine(self) -> bool:
        return self.active and threading.get_ident() == self._owner_tid

    def enter(self, bucket: str):
        if not self._mine():
            return
        self._stack.append([bucket, time.perf_counter(), 0.0])

    def exit(self, bucket: str):
        if not self._mine() or not self._stack:
            return
        b, t0, child_ms = self._stack.pop()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        excl_ms = max(0.0, elapsed_ms - child_ms)
        self.totals[b] = self.totals.get(b, 0.0) + excl_ms
        if self._stack:
            self._stack[-1][2] += elapsed_ms

    def sleep(self, bucket: str, seconds: float):
        if not self._mine():
            self.real_sleep(seconds)
            return
        self.enter(bucket)
        try:
            self.real_sleep(seconds)
        finally:
            self.exit(bucket)


_TRACKER = _BreakdownTracker()


def _wrap(obj, attr: str, bucket: str):
    orig = getattr(obj, attr)

    @functools.wraps(orig)
    def wrapped(*a, **k):
        if not _TRACKER._mine():
            return orig(*a, **k)
        _TRACKER.enter(bucket)
        try:
            return orig(*a, **k)
        finally:
            _TRACKER.exit(bucket)

    setattr(obj, attr, wrapped)
    return orig


def _classify_sleep_caller() -> str:
    try:
        frame = sys._getframe(2)
    except ValueError:
        return "other_sleep"
    co_name = frame.f_code.co_name
    filename = frame.f_code.co_filename
    src = linecache.getline(filename, frame.f_lineno)
    if "GLIDE_S" in src:
        return "ghost_glide"
    if "_settle_default" in src or co_name in ("_event_driven_settle", "_dialog_only_quiet_settle"):
        return "settle_sleep"
    if co_name == "_act_inner" and "0.15" in src:
        return "fg_restore_sleep"
    if co_name == "_restore_front":
        return "fg_restore_sleep"
    if co_name == "_wait_for_text":
        return "wait_poll_sleep"
    if co_name == "focus_window_in_app":
        return "ax_focus_sleep"
    if co_name == "sleep" and filename.endswith("inputs.py"):
        return "input_sleep"
    return "other_sleep"


def _instrumented_sleep(seconds: float):
    bucket = _classify_sleep_caller() if _TRACKER._mine() else "other_sleep"
    _TRACKER.sleep(bucket, seconds)


def _install_instrumentation():
    from t3cu import ax, ghost, inputs, safety, screen, server, status

    time.sleep = _instrumented_sleep
    server.time.sleep = _instrumented_sleep
    inputs.time.sleep = _instrumented_sleep
    ax.time.sleep = _instrumented_sleep

    # Guard checks
    _wrap(safety, "check_stop", "guard_checks")
    _wrap(safety, "check_app", "guard_checks")
    _wrap(server, "_check_session", "guard_checks")
    _wrap(server, "_check_window_cover", "guard_checks")
    _wrap(server, "_check_under_point", "guard_checks")
    _wrap(server, "_check_frontmost_is", "guard_checks")
    _wrap(server, "_human_input_since", "guard_checks")
    _wrap(server, "_start_clock", "guard_checks")

    # Snapshots
    _wrap(server, "_snapshots", "snapshots")
    _wrap(server, "_external", "snapshots")
    _wrap(server, "_text_state", "snapshots")
    _wrap(ax, "diff_new_windows", "snapshots")

    # Fingerprints (preserve _DEFAULT_WINDOW_FINGERPRINT so window_fingerprint_quarter stays on its fast path)
    _wrap(screen, "window_fingerprint", "fingerprints")
    if hasattr(screen, "_DEFAULT_WINDOW_FINGERPRINT"):
        screen._DEFAULT_WINDOW_FINGERPRINT = screen.window_fingerprint
    if hasattr(screen, "window_fingerprint_quarter"):
        _wrap(screen, "window_fingerprint_quarter", "fingerprints")
    _wrap(screen, "compare_fingerprints", "fingerprints")

    # Audit, status, lock
    _wrap(safety, "audit", "audit_writes")
    _wrap(status.Status, "_write", "status_writes")
    _wrap(safety, "check_lock", "lock_ops")
    _wrap(safety, "refresh_mine", "lock_ops")
    _wrap(safety, "acquire", "lock_ops")
    _wrap(safety, "release", "lock_ops")

    # Ghost IPC
    _wrap(ghost.GhostClient, "move", "ghost_glide")
    _wrap(ghost.GhostClient, "click", "ghost_glide")
    _wrap(ghost.GhostClient, "status", "ghost_glide")

    # Screenshot capture/encode
    _wrap(screen, "take", "screenshot_io")
    _wrap(screen, "encode", "screenshot_io")

    # AX lookups
    _wrap(ax, "find_elements", "ax_lookup")
    _wrap(ax, "list_windows", "ax_lookup")
    _wrap(ax, "find_app", "ax_lookup")
    _wrap(ax, "element_record", "ax_lookup")
    _wrap(ax, "window_frame", "ax_lookup")
    _wrap(ax, "window_title", "ax_lookup")


def _timed_tool(label: str, fn, expect_image: bool = False) -> tuple[float, dict[str, float], dict]:
    """Run one tool call, sampling cursor travel and recording exclusive time breakdown."""
    c0 = cursor()
    _TRACKER.start()
    t0 = time.perf_counter()
    err = None
    res = None
    try:
        res = fn()
    except Exception as e:
        err = str(e)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    bd = _TRACKER.stop(elapsed_ms)
    c1 = cursor()
    d = abs(c1[0] - c0[0]) + abs(c1[1] - c0[1])
    TOOL_DELTA[0] += d
    STEP_DELTAS.append((label, round(d, 1), round(elapsed_ms / 1000.0, 3)))

    meta: dict = {"ok": err is None}
    if err is not None:
        meta["error"] = err[:200]
    elif expect_image:
        meta["images"] = sum(1 for i in (res or []) if getattr(i, "type", "") == "image")
        meta["ok"] = meta["images"] >= 1
    else:
        try:
            payload = json.loads(res[0].text)
            if "ok" in payload:
                meta["ok"] = bool(payload["ok"])
            if "found" in payload:
                meta["ok"] = bool(payload["found"])
        except Exception as e:
            meta["ok"] = False
            meta["error"] = f"unparseable response: {e}"
    return elapsed_ms, bd, meta


def _find_safe_button_ref(wid: int) -> str | None:
    """Pick a safe non-chrome button inside the scratch TextEdit window (never close/minimize/zoom)."""
    from t3cu import ax, server

    unsafe_subroles = {"AXCloseButton", "AXMinimizeButton", "AXFullScreenButton", "AXZoomButton"}
    unsafe_words = ("close", "minimize", "zoom", "full screen", "delete", "save", "print", "share")

    wframe = ax.window_frame(ax.find_app("TextEdit")["pid"], wid)
    min_y = (wframe[1] + 32.0) if wframe else -1e9

    for role in ("AXCheckBox", "AXRadioButton", "AXButton"):
        res = json.loads(server.find_elements(app="TextEdit", window=str(wid), role=role, max_results=30)[0].text)
        for m in res.get("matches", []):
            if m.get("enabled") is False:
                continue
            if m.get("subrole") in unsafe_subroles:
                continue
            label = " ".join(str(m.get(k) or "") for k in ("title", "description", "identifier", "help")).lower()
            if any(w in label for w in unsafe_words):
                continue
            c = m.get("center")
            if c and c[1] <= min_y:
                continue
            if m.get("ref") and "AXPress" in (m.get("actions") or []):
                return m["ref"]
    return None


def _format_table(tool_results: list[dict], task_summary: dict, runs: int) -> str:
    cols = [
        ("Tool", 20, "<"),
        ("Med ms", 8, ">"),
        ("Min ms", 8, ">"),
        ("Max ms", 8, ">"),
        ("Settle", 7, ">"),
        ("Ghost", 7, ">"),
        ("In/OthSlp", 9, ">"),
        ("Snaps", 7, ">"),
        ("FP", 7, ">"),
        ("Aud/St/Lk", 9, ">"),
        ("Guard", 7, ">"),
        ("Other", 7, ">"),
    ]
    hdr = " | ".join(f"{name:{align}{w}}" for name, w, align in cols)
    sep = "-+-".join("-" * w for _, w, _ in cols)
    lines = [f"Live Speed Benchmark (background-only TextEdit, N={runs} runs/tool)", "", hdr, sep]

    def _row(label: str, med: float, mn: float, mx: float, bd: dict[str, float]) -> str:
        in_oth = (bd["input_sleep"] + bd["fg_restore_sleep"] + bd["wait_poll_sleep"]
                  + bd["ax_focus_sleep"] + bd["other_sleep"])
        asl = bd["audit_writes"] + bd["status_writes"] + bd["lock_ops"]
        other = bd["screenshot_io"] + bd["ax_lookup"] + bd["other"]
        vals = [
            label, f"{med:.1f}", f"{mn:.1f}", f"{mx:.1f}",
            f"{bd['settle_sleep']:.1f}", f"{bd['ghost_glide']:.1f}",
            f"{in_oth:.1f}", f"{bd['snapshots']:.1f}", f"{bd['fingerprints']:.1f}",
            f"{asl:.1f}", f"{bd['guard_checks']:.1f}", f"{other:.1f}",
        ]
        return " | ".join(f"{v:{align}{w}}" for v, (_, w, align) in zip(vals, cols))

    for t in tool_results:
        if t.get("skipped"):
            lines.append(f"{t['tool']:<20} | SKIPPED: {t['skipped']}")
        else:
            lines.append(_row(t["tool"], t["median_ms"], t["min_ms"], t["max_ms"], t["breakdown_median_ms"]))
    lines.append(sep)
    lines.append(_row("10-step task", task_summary["median_ms"], task_summary["min_ms"],
                      task_summary["max_ms"], task_summary["breakdown_median_ms"]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Live background-only speed benchmark for t3-computer-use.")
    ap.add_argument("--runs", type=int, default=3, help="Runs per tool (default: 3)")
    ap.add_argument("--task-runs", type=int, default=1, help="Runs of the 10-step task (default: 1)")
    args = ap.parse_args(argv)
    runs = max(1, args.runs)
    task_runs = max(1, args.task_runs)

    gate("T3CU_LIVE_SPEED", "Live background-only speed benchmark on a scratch TextEdit document.")

    from t3cu import ax, ghost, server

    _install_instrumentation()

    cur0, front0 = cursor(), (ax.frontmost_app() or {}).get("pid")
    mark = f"t3cu-speed-{int(time.time())}"
    tool_results: list[dict] = []
    task_summary: dict = {}

    with driver_lock(), scratch_textedit(mark) as (title, area, wid):
        # Initial screenshot to register the scratch window's coordinate space and get center pixel.
        init_items = server.screenshot(target=f"window:{wid}")
        sp = server.SPACES.last
        cx, cy = round(sp.img_w / 2.0, 1), round(sp.img_h / 2.0, 1)

        # Find the scratch document's AXTextArea ref and an optional safe formatting button ref.
        fe_area = json.loads(
            server.find_elements(app="TextEdit", window=str(wid), role="AXTextArea", max_results=5)[0].text
        )
        area_ref = fe_area["matches"][0]["ref"] if fe_area.get("matches") else None
        safe_btn_ref = _find_safe_button_ref(wid)
        log("setup_scratch_targets", bool(area_ref), wid=wid, title=title,
            area_ref=area_ref, safe_btn_ref=safe_btn_ref, click_xy=[cx, cy],
            init_images=sum(1 for i in init_items if getattr(i, "type", "") == "image"))

        counter = [0]

        def _do_set_value():
            counter[0] += 1
            return server.set_value(f"{mark} val-{counter[0]}", ref=area_ref)

        def _do_wait_poll2():
            delayed = f"{mark}-d{int(time.time() * 1000) % 100000}"
            timer = threading.Timer(0.2, lambda: ax.set_value(area, f"{mark} {delayed}"))
            timer.start()
            try:
                return server.wait(app="TextEdit", text=delayed, timeout=5)
            finally:
                timer.cancel()
                timer.join(timeout=2.0)

        cases = [
            ("key", lambda: server.key("right", app="TextEdit", window=str(wid)), False, None),
            ("type_text", lambda: server.type_text(" hello", app="TextEdit", window=str(wid)), False, None),
            ("click", lambda: server.click(cx, cy), False, None),
            ("press_element", (lambda: server.press_element(ref=safe_btn_ref)) if safe_btn_ref else None,
             False, None if safe_btn_ref else "no safe non-chrome button in scratch TextEdit window"),
            ("set_value", _do_set_value if area_ref else None,
             False, None if area_ref else "AXTextArea ref not found"),
            ("screenshot", lambda: server.screenshot(target=f"window:{wid}"), True, None),
            ("find_elements", lambda: server.find_elements(app="TextEdit", window=str(wid), role="AXTextArea"),
             False, None),
            ("list_windows", lambda: server.list_windows(app="TextEdit"), False, None),
            ("wait (poll 1 hit)", lambda: server.wait(app="TextEdit", text=mark, timeout=5), False, None),
            ("wait (poll 2 hit)", _do_wait_poll2, False, None),
        ]

        for name, fn, expect_img, skip_reason in cases:
            if skip_reason or fn is None:
                rec = {"tool": name, "skipped": skip_reason or "unavailable"}
                tool_results.append(rec)
                log(f"bench_{name}", None, skipped=rec["skipped"])
                continue
            samples_ms: list[float] = []
            breakdowns: list[dict[str, float]] = []
            all_ok = True
            last_err = None
            for _ in range(runs):
                ms, bd, meta = _timed_tool(name, fn, expect_image=expect_img)
                samples_ms.append(round(ms, 2))
                breakdowns.append(bd)
                if not meta.get("ok"):
                    all_ok = False
                    last_err = meta.get("error")
            bd_med = {b: round(statistics.median(d[b] for d in breakdowns), 2) for b in BUCKETS}
            rec = {
                "tool": name,
                "runs": runs,
                "median_ms": round(statistics.median(samples_ms), 2),
                "min_ms": round(min(samples_ms), 2),
                "max_ms": round(max(samples_ms), 2),
                "mean_ms": round(statistics.mean(samples_ms), 2),
                "breakdown_median_ms": bd_med,
                "samples_ms": samples_ms,
            }
            tool_results.append(rec)
            log(f"bench_{name}", all_ok, median_ms=rec["median_ms"], min_ms=rec["min_ms"],
                max_ms=rec["max_ms"], breakdown_median_ms=bd_med, error=last_err)

        # Scripted 10-step background task against the scratch TextEdit document.
        step8_label = "8. press_element" if safe_btn_ref else "8. type_text"
        step8_fn = (
            (lambda: server.press_element(ref=safe_btn_ref))
            if safe_btn_ref
            else (lambda: server.type_text(" ok", app="TextEdit", window=str(wid)))
        )
        task_steps = [
            ("1. list_windows", lambda: server.list_windows(app="TextEdit"), False),
            ("2. screenshot", lambda: server.screenshot(target=f"window:{wid}"), True),
            ("3. find_elements", lambda: server.find_elements(app="TextEdit", window=str(wid), role="AXTextArea"), False),
            ("4. click", lambda: server.click(cx, cy), False),
            ("5. set_value", _do_set_value, False),
            ("6. type_text", lambda: server.type_text(" bench", app="TextEdit", window=str(wid)), False),
            ("7. key", lambda: server.key("return", app="TextEdit", window=str(wid)), False),
            (step8_label, step8_fn, False),
            ("9. wait (poll 1)", lambda: server.wait(app="TextEdit", text=mark, timeout=5), False),
            ("10. screenshot", lambda: server.screenshot(target=f"window:{wid}"), True),
        ]

        task_samples: list[float] = []
        task_bds: list[dict[str, float]] = []
        step_samples: dict[str, list[float]] = {s[0]: [] for s in task_steps}
        task_ok = True
        for _ in range(task_runs):
            run_total = 0.0
            run_bd = {b: 0.0 for b in BUCKETS}
            for sname, sfn, expect_img in task_steps:
                ms, bd, meta = _timed_tool(f"task:{sname}", sfn, expect_image=expect_img)
                step_samples[sname].append(round(ms, 2))
                run_total += ms
                for b in BUCKETS:
                    run_bd[b] += bd[b]
                if not meta.get("ok"):
                    task_ok = False
            task_samples.append(round(run_total, 2))
            task_bds.append({b: round(v, 2) for b, v in run_bd.items()})

        task_summary = {
            "runs": task_runs,
            "median_ms": round(statistics.median(task_samples), 2),
            "min_ms": round(min(task_samples), 2),
            "max_ms": round(max(task_samples), 2),
            "breakdown_median_ms": {
                b: round(statistics.median(d[b] for d in task_bds), 2) for b in BUCKETS
            },
            "per_step_median_ms": [
                {"step": sname, "median_ms": round(statistics.median(step_samples[sname]), 2)}
                for sname, *_ in task_steps
            ],
            "samples_ms": task_samples,
        }
        log("bench_10_step_task", task_ok, **task_summary)

    cur1, front1 = cursor(), (ax.frontmost_app() or {}).get("pid")
    delta = round(abs(cur1[0] - cur0[0]) + abs(cur1[1] - cur0[1]), 1)
    log("cursor_unmoved_by_tools", TOOL_DELTA[0] <= 1.0,
        during_tool_calls_pt=round(TOOL_DELTA[0], 1), whole_run_pt=delta, steps=STEP_DELTAS)
    log("frontmost_unchanged", front1 == front0, front_before=front0, front_after=front1)

    log("summary_meta", None, config={
        "runs": runs, "task_runs": task_runs,
        "settle_default_s": server._settle_default(),
        "ghost_glide_s": ghost.GLIDE_S,
        "ghost_env": os.environ.get("T3CU_GHOST"),
    }, tools=tool_results, scripted_10_step_task=task_summary)

    print()
    print(_format_table(tool_results, task_summary, runs))
    write_evidence("live-speed")
    return 0 if passed() else 1


if __name__ == "__main__":
    sys.exit(main())
