"""Live tests for the pointer overlay, dialogs and stdio commands.

    T3CU_LIVE_SMOKE=1 T3CU_OWNER=live-smoke python3 tests/live_smoke.py [--demo]

Without T3CU_LIVE_SMOKE=1 it prints why and exits 3 without touching anything. It drives the
server over stdio MCP for the smoke part (the way every client does) and in-process for the
ghost and dialog checks. Scratch TextEdit documents only, closed unsaved.

L5 smoke, background (over MCP): lock; screenshot the scratch window while covered; type_text
  into it by window id; select_text(0, -1); read_value shows the marker; unlock. Pass: exit 0, no
  leftover document, cursor delta 0 pt, frontmost unchanged, lock free at the end.
L4a ghost click-through: the ghost shown at a point over the scratch text, then a foreground
  click at that point moves the caret (the ghost never takes the click).
L4b dialogs: foreground cmd+s on the unsaved scratch document -> the save sheet is in
  new_dialogs with ATTENTION, and press_element(Cancel) dismisses it.
L4c (--demo, with the user watching): the ghost glides and ripples for 10 s at the scratch window.
A system password prompt cannot be triggered safely; that dialog path stays mock-only.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

from live_common import (ROOT, call, cursor, driver_lock, gate, log, passed, scratch_textedit, te_docs, try_call,
                         value, write_evidence)

os.environ.setdefault("T3CU_OWNER", "live-smoke")


async def smoke_over_mcp(title: str, wid: int, mark: str) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {**os.environ, "T3CU_SETTLE": "0.6", "T3CU_GHOST": "1"}
    params = StdioServerParameters(command=str(ROOT / "bin" / "t3cu-server"), args=[], env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()

            async def tool(name, **args):
                res = await s.call_tool(name, args)
                text = next((c.text for c in res.content if c.type == "text"), "")
                return res.isError, text

            steps = [("lock", {"ttl_seconds": 300}),
                     ("screenshot", {"target": f"window:{wid}", "max_size": 800}),
                     ("type_text", {"text": " smoke ✓ héllo", "app": "TextEdit", "window": str(wid)}),
                     ("select_text", {"start": 0, "length": -1, "app": "TextEdit"}),
                     ("read_value", {"app": "TextEdit", "title": mark}),
                     ("unlock", {})]
            for name, args in steps:
                err, text = await tool(name, **args)
                log(f"l5_{name}", not err, response=text[:300])


def main() -> int:
    gate("T3CU_LIVE_SMOKE", "It types into a scratch TextEdit document and, for L4, takes focus briefly.")
    from t3cu import ax, safety, server
    front0, cur0 = ax.frontmost_app(), cursor()
    mark = f"t3cu-smoke-{os.getpid()}"
    with scratch_textedit(mark) as (title, area, wid):
        asyncio.run(smoke_over_mcp(title, wid, mark))
        log("l5_text_landed", "smoke ✓ héllo" in value(area))
        log("l5_cursor_and_front_unchanged", cursor() == cur0 and ax.frontmost_app()["pid"] == front0["pid"],
            cursor_delta=[round(a - b, 1) for a, b in zip(cursor(), cur0)])
        with driver_lock():
            frame = ax.window_frame(None, wid)
            px, py = frame[0] + frame[2] - 40, frame[1] + 60
            call(server.select_text, 0, 0, app="TextEdit")
            g = server._ghost()
            log("l4a_ghost_shown", g.move(px, py), ghost=g.status())
            time.sleep(0.5)
            r = try_call(server.click, px, py, space="global", app="TextEdit", mode="foreground")
            caret = list(ax._range_of(ax.get(area, "AXSelectedTextRange")) or [0])
            log("l4a_click_passes_through_ghost", "error" not in r and caret[0] > 0, caret=caret, error=r.get("error"))
            r = try_call(server.key, "cmd+s", app="TextEdit", window=str(wid), mode="foreground")
            sheet = bool(r.get("new_dialogs")) and "ATTENTION" in r
            d = try_call(server.press_element, app="TextEdit", title="Cancel", role="button")
            log("l4b_save_sheet_reported_and_dismissed", sheet and "error" not in d,
                new_dialogs=r.get("new_dialogs"), dismiss_error=d.get("error"))
            if "--demo" in sys.argv:
                for i in range(10):
                    (g.click if i % 2 else g.move)(frame[0] + 60 + 40 * i, frame[1] + 80 + 15 * i)
                    time.sleep(1.0)
                log("l4c_demo_shown", None, note="Ask the user to confirm they saw the labelled pointer and the ripple")
            g.hide()
        if front0:
            ax.activate_pid(front0["pid"])
    log("l5_no_leftover_document", title not in te_docs())
    log("l5_lock_free", not safety.lock_status()["locked"])
    write_evidence("live_smoke")
    return 0 if passed() else 1


if __name__ == "__main__":
    sys.exit(main())
