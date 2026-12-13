"""LIVE: Lightroom Classic Exposure, background set_value then revert_value, read back each step,
plus the stale-value guard (revert refuses when the slider no longer shows what the agent left).

    T3CU_LIVE_LR_REVERT=check python3 tests/live_lightroom_revert.py   # preconditions only, touches nothing
    T3CU_LIVE_LR_REVERT=1     python3 tests/live_lightroom_revert.py   # the edits and the reverts

Touches ONE setting of ONE photo: Exposure of the photo shown in Develop. Its current value is
START, recorded at the start and restored at the end (no fixed photo or value needed; pin one
with T3CU_LR_PHOTO=<file name> if you want). Preconditions, else it prints why and exits 2 without acting:
Develop open with exactly one photo name visible (confirm "1 selected" in the filmstrip header),
the Exposure slider readable, and Lightroom NOT the user's frontmost app (an AX action on their
frontmost app waits for them to be idle; this script refuses instead).

R1  set_value START+0.10 reads back START+0.10
R2  revert_value reads back exactly START, restored=true
R3  stale guard: set START+0.10 again, then move the slider to START+0.20 by a raw AX write (the
    stand-in for the user's drag or another photo). revert_value must refuse with "Nothing was
    written" and leave START+0.20.
R4  cleanup: set_value START, read back START (the photo ends as it started)
R5  Lightroom never became frontmost.
If R1 reads back but R2 refuses as stale, Lightroom applied the value after the read-back
(Fable probe G1): record it; APPS.md's background-undo route then needs a settle before revert.
"""
from __future__ import annotations

import os
import sys
import time

from live_common import call, driver_lock, gate, log, passed, try_call, write_evidence

os.environ.setdefault("T3CU_OWNER", "lr-revert")
LR = "Lightroom Classic"
PHOTO = os.environ.get("T3CU_LR_PHOTO", "")
STEP = 0.10


def exposure_slider():
    """(label record, slider record) on the Develop Basic panel's Exposure row, read-only."""
    from t3cu import server
    labels = [m for m in call(server.find_elements, LR, text="Exposure")["matches"]
              if m.get("identifier") == "Exposure2012" and m.get("center")]
    if len(labels) != 1:
        return None, None
    y = labels[0]["center"][1]
    sliders = [m for m in call(server.find_elements, LR, role="slider", max_results=80)["matches"]
               if m.get("center") and abs(m["center"][1] - y) <= 4]
    return labels[0], (sliders[0] if len(sliders) == 1 else None)


def preconditions() -> tuple[bool, dict]:
    from t3cu import ax, server
    front = ax.frontmost_app() or {}
    names = sorted({str(m.get("value")) for m in call(server.find_elements, LR, text=".CR", max_results=10)["matches"]
                    if m.get("role") == "AXStaticText"})
    label, slider = exposure_slider()
    try:
        start = float(slider["value"]) if slider else None
    except (TypeError, ValueError):
        start = None
    st = {"frontmost": front.get("name"), "photo_names": names, "exposure_label": bool(label),
          "slider": slider and {k: slider.get(k) for k in ("ref", "value", "center")}, "start": start,
          "why_not": []}
    if front.get("name") == LR:
        st["why_not"].append("Lightroom is the frontmost app (the user may be using it)")
    if len(names) != 1:
        st["why_not"].append(f"expected exactly one photo name, saw {names}")
    elif PHOTO and not names[0].endswith(PHOTO):
        st["why_not"].append(f"pinned photo {PHOTO} is not the one shown")
    if slider is None or start is None:
        st["why_not"].append("Exposure slider not found or unreadable (is Develop open?)")
    elif start + 2 * STEP > 5.0:
        st["why_not"].append("Exposure too high to add 0.20")
    return not st["why_not"], st


def read(ref) -> float:
    from t3cu import ax, server
    return float(ax.get(server.REFS.get(ref), "AXValue"))


def main() -> int:
    mode = os.environ.get("T3CU_LIVE_LR_REVERT")
    if mode == "check":
        os.environ["T3CU_LIVE_LR_REVERT"] = "1"
    gate("T3CU_LIVE_LR_REVERT", "Sets Exposure on the shown photo, reverts it, and restores it.")
    from t3cu import ax, server
    ok, st = preconditions()
    log("preconditions", ok, **st)
    if not ok or mode == "check":
        write_evidence("live_lightroom_revert")
        return 0 if mode == "check" else 2
    start, ref = st["start"], st["slider"]["ref"]
    fronts = []
    with driver_lock():
        try:
            r1 = try_call(server.set_value, f"{start + STEP:.2f}", ref=ref)
            v1 = read(ref)
            fronts.append(r1.get("frontmost_after"))
            log("r1_set_plus_0_10", abs(v1 - (start + STEP)) < 1e-6, response=r1, read_back=v1)
            r2 = try_call(server.revert_value, r1.get("ref", ref))
            v2 = read(ref)
            fronts.append(r2.get("frontmost_after"))
            log("r2_revert_exact", abs(v2 - start) < 1e-9 and r2.get("restored") is True, response=r2, read_back=v2,
                late_apply_suspected="Nothing was written" in r2.get("error", ""))

            r3a = try_call(server.set_value, f"{start + STEP:.2f}", ref=r2.get("ref", ref))
            time.sleep(0.5)
            okw, msg = ax.set_value(server.REFS.get(ref), f"{start + 2 * STEP:.2f}")  # not through the server
            time.sleep(0.5)
            v3a = read(ref)
            r3 = try_call(server.revert_value, r3a.get("ref", ref))
            v3 = read(ref)
            fronts.append(r3a.get("frontmost_after"))
            log("r3_stale_revert_refused", okw and abs(v3a - (start + 2 * STEP)) < 1e-6
                and "Nothing was written" in r3.get("error", "") and abs(v3 - v3a) < 1e-9,
                raw_write=[okw, msg], value_before_revert=v3a, response=r3, read_back=v3)
        finally:
            r4 = try_call(server.set_value, f"{start:.2f}", ref=ref)
            v4 = read(ref)
            fronts.append(r4.get("frontmost_after"))
            log("r4_restored_start", abs(v4 - start) < 1e-6, response=r4, read_back=v4, start=start)
        log("r5_lightroom_never_front", (ax.frontmost_app() or {}).get("name") != LR and LR not in fronts,
            frontmost_after=fronts)
    write_evidence("live_lightroom_revert")
    return 0 if passed() else 1


if __name__ == "__main__":
    sys.exit(main())
