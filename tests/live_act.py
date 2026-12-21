"""LIVE: `act` batch tool, background only.

    T3CU_LIVE_ACT=1 T3CU_OWNER=live-act python3 tests/live_act.py

Without T3CU_LIVE_ACT=1 it prints why and exits 3 without touching anything. No foreground
input: the real cursor and the frontmost app must not change. One scratch TextEdit document,
closed unsaved. The ghost pointer is shown (T3CU_GHOST=1) so the human can watch it.

  guard      a running guarded app (T3 Code) is refused at batch entry with no window titles;
             foreground mode, activate_app, and mixed-app batches are refused at entry
  batch      background `act` on scratch TextEdit (type, select_text, type_text(ref=),
             wait_for, expect, screenshot_end=True) verified via AX read-back
  expect     failed `expect` stops mid-batch and marks remaining steps `skipped` (no later typing)
  timeout    `wait_for` timeout stops mid-batch and marks remaining steps `skipped`
  stop       simulated interruption during wait_for skips later steps and preserves real STOP
  invariants cursor delta <= 1 pt during tool calls and frontmost app unchanged over the whole run
"""
from __future__ import annotations

import json
import os
import sys
import time

os.environ.setdefault("T3CU_OWNER", "live-act")
os.environ["T3CU_GHOST"] = os.environ.get("T3CU_GHOST_LIVE", "1")

from live_common import cursor, driver_lock, gate, log, passed, scratch_textedit, simulate_stop_after, try_call, value, write_evidence


TOOL_DELTA = [0.0]
STEPS: list = []


def step_act(**kw) -> tuple[dict, int]:
    """Call server.act(...) with cursor travel measured around it; return (payload_or_err, image_count)."""
    from t3cu import server
    c0 = cursor()
    t = time.monotonic()
    images = 0
    try:
        items = server.act(**kw)
        images = sum(1 for x in items if getattr(x, "type", "") == "image")
        res = json.loads(items[0].text)
    except Exception as e:
        res = {"error": str(e)}
    c1 = cursor()
    d = abs(c1[0] - c0[0]) + abs(c1[1] - c0[1])
    TOOL_DELTA[0] += d
    STEPS.append(("act", round(d, 1), round(time.monotonic() - t, 2)))
    return res, images


def main() -> int:
    gate("T3CU_LIVE_ACT", "Background-only live proof of the act batch tool.")
    from t3cu import ax, safety, server

    cur0, front0 = cursor(), (ax.frontmost_app() or {}).get("pid")

    # 1. Guarded target refused at entry with no window titles
    try:
        t3 = ax.find_app("T3 Code")
    except ValueError:
        t3 = None
    if t3:
        r = try_call(server.act, app=t3["name"], window="NeverLookedUp", steps=[{"do": "key", "combo": "right"}])
        err = r.get("error", "")
        log("guard_refuses_batch_at_entry", "REFUSED" in err and "Windows:" not in err, error=err[:160])
    else:
        log("guard_refuses_batch_at_entry", None, note="T3 Code not running; skipped")

    # 2. Foreground mode, activate_app, and mixed-app batch refused at entry
    mark = f"t3cu-live-act-{int(time.time())}"
    with driver_lock(), scratch_textedit(mark) as (title, area, wid):
        r_fg = try_call(server.act, app="TextEdit", window=str(wid), mode="foreground",
                        steps=[{"do": "key", "combo": "right"}])
        log("refuses_foreground_mode", "REFUSED" in r_fg.get("error", ""), error=r_fg.get("error", "")[:140])

        r_act = try_call(server.act, app="TextEdit", window=str(wid),
                         steps=[{"do": "activate_app", "app": "TextEdit"}])
        log("refuses_activate_app", "REFUSED" in r_act.get("error", ""), error=r_act.get("error", "")[:140])

        r_mix = try_call(server.act, app="TextEdit", window=str(wid),
                         steps=[{"do": "key", "combo": "right"}, {"do": "key", "combo": "right", "app": "Finder"}])
        log("refuses_mixed_app", "REFUSED" in r_mix.get("error", ""), error=r_mix.get("error", "")[:140])

        # Find the text area ref so we can exercise AX + key steps in one batch
        fe = try_call(server.find_elements, app="TextEdit", role="textarea", window=str(wid))
        area_ref = ((fe.get("matches") or [{}])[0]).get("ref") or ""
        log("found_scratch_textarea_ref", bool(area_ref), ref=area_ref)

        # 3. Happy-path multi-step background batch + screenshot_end
        add1 = "xxxx-batch-one"
        add2 = "REPL"
        steps_ok = [
            {"do": "type", "text": add1, "expect": {"changed": True, "no_dialog": True}},
            {"do": "wait_for", "value_len_gt": len(mark), "timeout": 3.0},
        ]
        if area_ref:
            steps_ok.append({"do": "select_text", "ref": area_ref, "start": 0, "length": 4})
            steps_ok.append({"do": "type_text", "ref": area_ref, "text": add2})
        res_ok, imgs = step_act(app="TextEdit", window=str(wid), steps=steps_ok, screenshot_end=True)
        got = value(area)
        text_ok = (add1[4:] in got and add2 in got) if area_ref else (add1 in got)
        log("happy_path_batch",
            bool(res_ok.get("ok")) and res_ok.get("completed") == len(steps_ok) and imgs >= 1 and text_ok,
            completed=res_ok.get("completed"), of=res_ok.get("of"), images=imgs,
            final_obs_has_untrusted=bool((res_ok.get("final_obs") or {}).get("untrusted")),
            text_tail=got[-40:])

        # 4. Failed expect stops mid-batch and skips remaining steps
        never_typed = "NEVER-SHOULD-TYPE-EXPECT"
        res_exp, _ = step_act(app="TextEdit", window=str(wid), steps=[
            {"do": "key", "combo": "right", "expect": {"window_title": "NoSuchWindowTitleZZ9"}},
            {"do": "type", "text": never_typed},
        ])
        got_exp = value(area)
        log("failed_expect_stops_and_skips",
            res_exp.get("ok") is False
            and res_exp.get("stopped_at") == 0
            and (res_exp.get("steps") or [{}])[0].get("status") == "expect_failed"
            and (res_exp.get("steps") or [{}, {}])[1].get("status") == "skipped"
            and never_typed not in got_exp,
            stopped_at=res_exp.get("stopped_at"), reason=str(res_exp.get("reason", ""))[:120])

        # 5. wait_for timeout stops mid-batch and skips remaining steps
        never_timeout = "NEVER-SHOULD-TYPE-TIMEOUT"
        res_to, _ = step_act(app="TextEdit", window=str(wid), steps=[
            {"do": "wait_for", "element_text": "never-present-zz9", "timeout": 0.4},
            {"do": "type", "text": never_timeout},
        ])
        got_to = value(area)
        log("wait_for_timeout_stops_and_skips",
            res_to.get("ok") is False
            and res_to.get("stopped_at") == 0
            and (res_to.get("steps") or [{}])[0].get("status") == "surprise"
            and (res_to.get("steps") or [{}, {}])[1].get("status") == "skipped"
            and never_timeout not in got_to,
            stopped_at=res_to.get("stopped_at"), reason=str(res_to.get("reason", ""))[:120])

        # Keep checking the real STOP file throughout the simulated interruption.
        never_stop = "NEVER-SHOULD-TYPE-STOP"
        t = time.monotonic()
        with simulate_stop_after(0.6):
            res_stop, _ = step_act(app="TextEdit", window=str(wid), steps=[
                {"do": "wait_for", "element_text": "never-present-zz9", "timeout": 8.0},
                {"do": "type", "text": never_stop},
            ])
        took = round(time.monotonic() - t, 2)
        got_stop = value(area)
        log("stop_mid_batch_halts_and_skips",
            res_stop.get("ok") is False
            and (res_stop.get("steps") or [{}])[0].get("status") == "stopped"
            and (res_stop.get("steps") or [{}, {}])[1].get("status") == "skipped"
            and never_stop not in got_stop
            and took < 3.5,
            took_s=took, reason=str(res_stop.get("reason", ""))[:120])
        log("simulated_stop_ended", not safety.stop_path().exists())

    cur1, front1 = cursor(), (ax.frontmost_app() or {}).get("pid")
    delta = round(abs(cur1[0] - cur0[0]) + abs(cur1[1] - cur0[1]), 1)
    log("cursor_unmoved_by_tools", TOOL_DELTA[0] <= 1.0,
        during_tool_calls_pt=round(TOOL_DELTA[0], 1), whole_run_pt=delta, steps=STEPS)
    log("frontmost_unchanged", front1 == front0)
    write_evidence("live-act")
    return 0 if passed() else 1


if __name__ == "__main__":
    sys.exit(main())
