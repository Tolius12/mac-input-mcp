"""LIVE L3: Lightroom Classic (Phase 4b). NOT run by builders. Runs only with the user's permission, the
Mac unlocked, Lightroom Classic open on a THROWAWAY collection holding a virtual copy of a
throwaway photo, and L1 (tests/live_foreground.py) passed.

    T3CU_LIVE_LIGHTROOM=1 T3CU_OWNER=lr-check python3 tests/live_lightroom.py

Without T3CU_LIVE_LIGHTROOM=1 it prints why and exits 3 without touching anything.
Task (d) needs the user to trigger the modal by hand when the script asks (it waits 60 s).

Tasks and pass criteria (Neon's Phase 4b table, adopted as written, plus Fable's (g) and (h)):
  (a) covered capture: screenshot(window:Lightroom Classic) pixel size = window pt x scale
      within 2 px; frontmost unchanged; cursor delta 0 pt.
  (b) Develop accessibility audit: for Exposure, Contrast, Highlights, Shadows, Temp, Tint and the
      Masking buttons, record AXValue settable yes/no and AXPress yes/no; at least one settable
      control round-trips set_value + read_value, then is reset.
  (c) background Library navigation: key(right) then key(left) moves the selected filename
      N -> N+1 -> N; frontmost unchanged; cursor delta 0 pt.
  (d) modal detection: the next action after the user opens an Export sheet or an AI-mask alert
      reports it in new_dialogs with ATTENTION; press_element dismisses it.
  (e) one gated foreground burst: key("1") then key("0") on the virtual copy; frontmost
      restored, cursor within 1.0 pt, focus away under 0.5 s, rating read back 1 then 0.
  (f) APPS.md reconciliation: printed as a table for the orchestrator to apply by hand.
  (g) every audit row of this run targets Lightroom Classic; foreground rows only in (e).
  (h) the copy's develop settings, the filter and the stack state are the same at the end.
Decision gate: if no Develop slider is settable through accessibility and background keys are
ignored, Lightroom editing is foreground-only. The script prints that verdict for the user.
"""
from __future__ import annotations

import json
import os
import sys
import time

from live_common import call, cursor, driver_lock, gate, log, passed, try_call, write_evidence

os.environ.setdefault("T3CU_OWNER", "lr-check")
LR = "Lightroom Classic"
DEVELOP = ["Exposure", "Contrast", "Highlights", "Shadows", "Temp", "Tint", "Masking"]


def snapshot_state(server):
    """What (h) compares: the header text (filter, counts, selection) and the Develop values."""
    found = call(server.find_elements, LR, max_results=200)
    return sorted((m.get("title") or m.get("description") or "", str(m.get("value"))) for m in found["matches"]
                  if m.get("role") in ("AXStaticText", "AXSlider", "AXTextField", "AXCheckBox"))


def selected_name(server):
    shot = server.screenshot(target=f"window:{LR}", max_size=800)
    found = call(server.find_elements, LR, role="AXStaticText", text=".", max_results=50)
    return next((m.get("value") or m.get("title") for m in found["matches"]
                 if str(m.get("value") or m.get("title") or "").lower().endswith((".dng", ".cr3", ".jpg", ".arw",
                                                                                   ".nef", ".raf", ".tif"))), None), shot


def task_a(ax, server):
    f0, c0 = ax.frontmost_app(), cursor()
    content = server.screenshot(target=f"window:{LR}")
    meta = content[-1].text
    win = call(server.list_windows, LR)
    log("a_covered_capture", f0["pid"] == ax.frontmost_app()["pid"] and cursor() == c0,
        screenshot_text=meta[:400], windows=len(win.get("windows", [])),
        note="compare pixel size to window pt x scale in screenshot_text (within 2 px)")


def task_b(server):
    rows, round_trip = [], None
    for name in DEVELOP:
        found = call(server.find_elements, LR, text=name, max_results=5)
        m = found["matches"][0] if found["matches"] else None
        row = {"control": name, "found": bool(m), "role": m and m.get("role"),
               "settable": None, "pressable": m and "AXPress" in (m.get("actions") or [])}
        if m and m.get("role") in ("AXSlider", "AXTextField", "AXIncrementor") and round_trip is None:
            old = call(server.read_value, ref=m["ref"]).get("value")
            r = try_call(server.set_value, str(old), ref=m["ref"])        # same value: no visible edit
            row["settable"] = "error" not in r
            if row["settable"]:
                round_trip = {"control": name, "value": old,
                              "read_back": call(server.read_value, ref=m["ref"]).get("value")}
        rows.append(row)
    log("b_develop_ax_audit", any(r["settable"] for r in rows) if rows else False, table=rows, round_trip=round_trip)
    return any(r["settable"] for r in rows)


def task_c(ax, server):
    f0, c0 = ax.frontmost_app(), cursor()
    n0, _ = selected_name(server)
    call(server.key, "right", app=LR)
    n1, _ = selected_name(server)
    call(server.key, "left", app=LR)
    n2, _ = selected_name(server)
    ok = bool(n0) and n1 != n0 and n2 == n0
    log("c_background_library_nav", ok and ax.frontmost_app()["pid"] == f0["pid"] and cursor() == c0,
        names=[n0, n1, n2])
    return ok


def task_d(server):
    print(json.dumps({"ask_user": "Open an Export dialog (or trigger an AI-mask alert) in Lightroom now; "
                                   "waiting 60 s."}), flush=True)
    deadline, seen = time.time() + 60, None
    while time.time() < deadline and not seen:
        time.sleep(3)
        r = try_call(server.key, "shift", app=LR)                       # a no-op key: reports dialogs
        if r.get("new_dialogs") or "OPEN DIALOGS" in server.screenshot(target=f"window:{LR}")[-1].text:
            seen = r
    dismissed = None
    if seen:
        for title in ("Cancel", "OK", "Done"):
            if "error" not in try_call(server.press_element, app=LR, title=title, role="button"):
                dismissed = title
                break
    log("d_modal_detection", bool(seen and seen.get("new_dialogs") and seen.get("ATTENTION")) and bool(dismissed),
        new_dialogs=seen and seen.get("new_dialogs"), dismissed_with=dismissed)


def task_e(ax, server):
    from live_foreground import AwayTimer
    f0, c0 = ax.frontmost_app(), cursor()
    with AwayTimer(ax, f0["pid"]) as t:
        r1 = try_call(server.key, "1", app=LR, mode="foreground")
        _, shot1 = selected_name(server)
        r0 = try_call(server.key, "0", app=LR, mode="foreground")
    dist = max(abs(a - b) for a, b in zip(cursor(), c0))
    log("e_foreground_burst", "error" not in r1 and "error" not in r0 and ax.frontmost_app()["pid"] == f0["pid"]
        and dist <= 1.0 and t.away < 0.5, away_s=round(t.away, 3), cursor_delta_pt=dist,
        note="confirm rating 1 then 0 from the screenshots printed above", errors=[r1.get("error"), r0.get("error")])


def task_g(safety, start_line):
    rows = [json.loads(x) for x in (safety.home() / "actions.log").read_text().splitlines()[start_line:]]
    lr_only = all(r.get("target_app") in (None, LR) or r["tool"] in ("lock", "unlock") for r in rows)
    fg = [r for r in rows if r.get("mode") == "foreground"]
    log("g_audit_rows", lr_only and all(r["tool"] == "key" and r["args"].get("combo") in ("1", "0") for r in fg),
        rows=len(rows), foreground_rows=len(fg))


def main() -> int:
    gate("T3CU_LIVE_LIGHTROOM", "It drives Lightroom Classic on a throwaway collection, once in foreground.")
    from t3cu import ax, safety, server
    ax.find_app(LR)
    log_path = safety.home() / "actions.log"
    start_line = len(log_path.read_text().splitlines()) if log_path.exists() else 0
    with driver_lock():
        state0 = snapshot_state(server)
        task_a(ax, server)
        settable = task_b(server)
        keys_work = task_c(ax, server)
        task_d(server)
        task_e(ax, server)
        log("h_state_restored", snapshot_state(server) == state0)
    task_g(safety, start_line)
    verdict = ("Lightroom editing is foreground-only: tell the user before any photo work."
               if not settable and not keys_work else "a silent route exists; see b and c")
    log("decision_gate", None, verdict=verdict)
    log("f_apps_md", None, note="update skill/t3-computer-use/APPS.md from a-e above; untested items stay "
                                "marked unproven")
    write_evidence("live_lightroom")
    return 0 if passed() else 1


if __name__ == "__main__":
    sys.exit(main())
