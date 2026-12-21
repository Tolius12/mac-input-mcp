"""Regression tests for document ownership, window lookup and batch behavior."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

from test_background import desk  # noqa: F401


def _import_live_common():
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import live_common
    return live_common


# =============================================================================================
# Finding 1 (P1): tests/live_common.py — scratch_textedit must NEVER close a TextEdit document
# it did not itself create, including documents opened/created by the user during the 0.8s sleep.
# =============================================================================================

def test_f1_scratch_textedit_never_closes_user_doc_opened_during_sleep(monkeypatch):
    """If the user creates or opens TextEdit documents during scratch_textedit's post-creation
    sleep (before te_docs() scans), scratch_textedit must NOT claim or close them — it must
    track only the exact document it created and close only that document (even if the test body
    later overwrites the marker text)."""
    live_common = _import_live_common()

    docs_state: dict[str, tuple[dict, dict, int]] = {
        "UserNotes.rtf": ({"title": "UserNotes.rtf"}, {"text": "important user notes"}, 1001),
    }
    closed_targets: list[tuple[str, object]] = []
    created_flag = [False]

    def fake_osa(script: str) -> str:
        if "make new document" in script:
            m = re.search(r'text:("(?:[^"\\]|\\.)*")', script)
            assert m is not None, f"unexpected make script: {script}"
            text_val = json.loads(m.group(1))
            docs_state["Untitled 36"] = ({"title": "Untitled 36"}, {"text": text_val}, 19291)
            created_flag[0] = True
            if "id of" in script and "return" in script:
                return "19291\tUntitled 36"
            return ""
        m_id = re.search(r"whose id is (\d+)", script)
        if "close" in script and m_id:
            wid = int(m_id.group(1))
            closed_targets.append(("id", wid))
            for k, (_a, _area, w) in list(docs_state.items()):
                if w == wid:
                    docs_state.pop(k, None)
            return ""
        m_name = re.search(r'whose name is ("(?:[^"\\]|\\.)*")', script)
        if "close" in script and m_name:
            name = json.loads(m_name.group(1))
            closed_targets.append(("name", name))
            docs_state.pop(name, None)
            return ""
        return ""

    def fake_sleep(secs: float) -> None:
        # User opens/creates documents during the 0.8s sleep after `make new document`!
        if created_flag[0] and secs >= 0.5:
            docs_state["Untitled 35"] = ({"title": "Untitled 35"}, {"text": "my unsaved draft"}, 19292)
            docs_state["Budget.rtf"] = ({"title": "Budget.rtf"}, {"text": "Q4 numbers"}, 19293)

    monkeypatch.setattr(live_common, "osa", fake_osa)
    monkeypatch.setattr(live_common, "te_docs", lambda: dict(docs_state))
    monkeypatch.setattr(live_common, "_textedit_running", lambda: True)
    monkeypatch.setattr(live_common, "value", lambda area: area["text"])
    monkeypatch.setattr(live_common.time, "sleep", fake_sleep)
    monkeypatch.setattr(live_common, "RESULTS", [])

    mark = "t3cu-f1-race-99999"
    with live_common.scratch_textedit(mark) as (title, area, wid):
        assert title == "Untitled 36"
        assert wid == 19291
        assert mark in area["text"]
        # User documents opened during the sleep MUST still be open and untouched
        assert "UserNotes.rtf" in docs_state
        assert "Untitled 35" in docs_state
        assert "Budget.rtf" in docs_state
        # Simulate test body mutating the marker text (as live_act.py does via select_text + type_text)
        area["text"] = area["text"].replace("t3cu", "REPL", 1)
        # Simulate user opening another document during the run
        docs_state["LaterUser.rtf"] = ({"title": "LaterUser.rtf"}, {"text": "opened later"}, 19294)

    # After exit: ONLY the script-created document (Untitled 36 / wid 19291) was closed
    assert "Untitled 36" not in docs_state
    assert "UserNotes.rtf" in docs_state
    assert "Untitled 35" in docs_state
    assert "Budget.rtf" in docs_state
    assert "LaterUser.rtf" in docs_state
    assert len(closed_targets) == 1
    assert closed_targets[0] in (("id", 19291), ("name", "Untitled 36"))
    cleanup_logs = [r for r in live_common.RESULTS if r["check"] == "cleanup_scratch_doc"]
    assert cleanup_logs and cleanup_logs[-1]["pass"] is True


def test_f1_scratch_textedit_fallback_by_marker_only_never_closes_user_docs(monkeypatch):
    """Even when AppleScript returns no window id (e.g., slow cold launch), scratch_textedit
    identifies its document strictly by unique marker text (never by 'new since before'),
    sets bounds on that exact window id, and closes ONLY that window."""
    live_common = _import_live_common()

    docs_state: dict[str, tuple[dict, dict, int]] = {}
    closed_wids: list[int] = []
    bounds_wids: list[int] = []
    created = [False]

    def fake_osa(script: str) -> str:
        if "make new document" in script:
            m = re.search(r'text:("(?:[^"\\]|\\.)*")', script)
            assert m is not None
            text_val = json.loads(m.group(1))
            docs_state["Untitled 2"] = ({"title": "Untitled 2"}, {"text": text_val}, 20002)
            created[0] = True
            return "id:\tname:Untitled 2"  # no winId yet on slow cold launch
        m_b = re.search(r"set bounds of \(first window whose id is (\d+)\)", script)
        if m_b:
            bounds_wids.append(int(m_b.group(1)))
            return ""
        m_c = re.search(r"close \(every window whose id is (\d+)\) saving no", script)
        if m_c:
            wid = int(m_c.group(1))
            closed_wids.append(wid)
            for k, (_a, _area, w) in list(docs_state.items()):
                if w == wid:
                    docs_state.pop(k, None)
            return ""
        raise AssertionError(f"unexpected osa command: {script}")

    def fake_sleep(secs: float) -> None:
        if created[0] and secs >= 0.5:
            docs_state["UserDoc.txt"] = ({"title": "UserDoc.txt"}, {"text": "user text"}, 20001)

    monkeypatch.setattr(live_common, "osa", fake_osa)
    monkeypatch.setattr(live_common, "te_docs", lambda: dict(docs_state))
    monkeypatch.setattr(live_common, "_textedit_running", lambda: True)
    monkeypatch.setattr(live_common, "value", lambda area: area["text"])
    monkeypatch.setattr(live_common.time, "sleep", fake_sleep)
    monkeypatch.setattr(live_common, "RESULTS", [])

    mark = "t3cu-f1-fallback-88888"
    with live_common.scratch_textedit(mark) as (title, area, wid):
        assert title == "Untitled 2"
        assert wid == 20002
        assert bounds_wids == [20002]
        assert "UserDoc.txt" in docs_state

    assert closed_wids == [20002]
    assert "Untitled 2" not in docs_state
    assert "UserDoc.txt" in docs_state


# =============================================================================================
# Finding 2 (P1): src/t3cu/server.py — wait_for must clear _LAST_AFTER on entry so a subsequent
# ignored action within 250ms cannot chain onto the pre-wait snapshot and report changed:True.
# =============================================================================================

def test_f2_wait_for_clears_snapshot_chain_so_ignored_next_step_reports_no_change(
    desk, isolated_home, monkeypatch
):
    from t3cu import inputs, screen, server
    from test_background import out
    from test_step2_act import _make_batch_env

    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    server.clear_snapshot_cache()

    # Step 0 (click) mutates pixels (fp_flip 0 -> 1) and caches _LAST_AFTER (fp = img_b).
    # Step 1 (wait_for changed=True) sees pixels change back (fp_flip 1 -> 0) within 250ms
    # without changing window/sheet signatures, and then disables further mutation so Step 2
    # (click) is ignored by the app.
    orig_fp = screen.window_fingerprint
    fp_calls = [0]
    step0_done = [False]
    wait_mutated = [False]
    orig_click = inputs.click
    click_count = [0]

    def tracking_click(*a, **k):
        click_count[0] += 1
        res = orig_click(*a, **k)
        if click_count[0] == 1:
            step0_done[0] = True
            env["mutate"] = False  # Step 2 click will be ignored!
        return res

    def mutating_fp(wid, frame=None):
        if step0_done[0] and not wait_mutated[0]:
            fp_calls[0] += 1
            # First call after Step 0 is wait_for's base_fp (or Step 0's fp_after).
            # Flip on the 3rd call (during wait_for's poll) so wait_for observes the update!
            if fp_calls[0] == 3:
                env["fp_flip"] ^= 1
                wait_mutated[0] = True
        return orig_fp(wid, frame)

    monkeypatch.setattr(inputs, "click", tracking_click)
    monkeypatch.setattr(screen, "window_fingerprint", mutating_fp)

    res = out(server.act(
        app="Lightroom",
        stop_on_no_change=True,
        steps=[
            {"do": "click", "x": 800, "y": 434.5},
            {"do": "wait_for", "changed": True, "timeout": 1.0},
            {"do": "click", "x": 800, "y": 434.5},
        ],
    ))

    assert wait_mutated[0] is True, "sanity: wait_for must have observed the pixel update"
    assert res["steps"][0]["status"] == "done"
    assert res["steps"][1]["status"] == "done"
    # Step 2 was ignored by the app: it MUST NOT chain onto Step 0's pre-wait _LAST_AFTER!
    assert res["ok"] is False
    assert res["stopped_at"] == 2
    assert res["steps"][2]["changed"] is False
    assert res["steps"][2]["status"] == "surprise"
    assert "no change" in (res.get("reason") or "").lower()


# =============================================================================================
# Finding 3 (P1): src/t3cu/server.py — scroll must be classified as a trigger step so it runs
# _event_driven_settle before the after-fingerprint change comparison.
# =============================================================================================

def test_f3_scroll_is_trigger_step_and_settles_before_change_comparison(
    desk, isolated_home, monkeypatch
):
    import time
    from t3cu import inputs, screen, server
    from test_background import out
    from test_step2_act import _make_batch_env

    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    server.clear_snapshot_cache()
    env["mutate"] = False  # scroll renders asynchronously, not synchronously inside inputs.scroll

    scroll_posted_at = [None]
    rendered = [False]
    orig_scroll = inputs.scroll

    def async_scroll(*a, **k):
        res = orig_scroll(*a, **k)
        scroll_posted_at[0] = env["vclock"].monotonic()
        return res

    orig_fp = screen.window_fingerprint
    orig_fp_q = screen.window_fingerprint_quarter

    def maybe_render():
        if scroll_posted_at[0] is not None and not rendered[0]:
            if env["vclock"].monotonic() >= scroll_posted_at[0] + 0.03:
                env["fp_flip"] ^= 1
                rendered[0] = True

    def async_fp(wid, frame=None):
        maybe_render()
        return orig_fp(wid, frame)

    def async_fp_q(wid, frame=None):
        maybe_render()
        return orig_fp_q(wid, frame)

    settle_caps = []
    orig_ev = server._event_driven_settle

    def spy_ev(cap, **k):
        settle_caps.append(cap)
        return orig_ev(cap, **k)

    monkeypatch.setattr(inputs, "scroll", async_scroll)
    monkeypatch.setattr(screen, "window_fingerprint", async_fp)
    monkeypatch.setattr(screen, "window_fingerprint_quarter", async_fp_q)
    monkeypatch.setattr(server, "_event_driven_settle", spy_ev)

    res = out(server.act(
        app="Lightroom",
        stop_on_no_change=True,
        steps=[{"do": "scroll", "x": 800, "y": 434.5, "dy": -3}],
    ))

    assert len(settle_caps) == 1 and settle_caps[0] >= server.ACT_MIN_SETTLE_S
    assert rendered[0] is True
    assert res["ok"] is True
    assert res["completed"] == 1
    assert res["steps"][0]["changed"] is True
    assert res["steps"][0]["status"] == "done"


# =============================================================================================
# Finding 4 (P2): src/t3cu/server.py — when window_at_point returns None on a batch point step,
# wid resolution must fall through to window -> batch.default_wid -> sp.window_id -> main_window_id
# (mirroring resolve_target), rather than stopping at None and making changed="unknown".
# =============================================================================================

def test_f4_batch_point_step_falls_back_when_window_at_point_returns_none(
    desk, isolated_home, monkeypatch
):
    from t3cu import ax, screen, server
    from test_background import LR, out
    from test_step2_act import _make_batch_env

    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    server.clear_snapshot_cache()
    env["win_at_point"] = None  # Simulate window_at_point returning None!

    seen_wids: list[int | None] = []
    orig_fp = screen.window_fingerprint

    def spy_fp(wid, frame=None):
        seen_wids.append(wid)
        return orig_fp(wid, frame)

    monkeypatch.setattr(screen, "window_fingerprint", spy_fp)

    # Case 1: batch has explicit window -> must fall back to batch.default_wid (5358)
    seen_wids.clear()
    res1 = out(server.act(
        app="Lightroom",
        window="Lightroom Classic - Library",
        stop_on_no_change=True,
        steps=[{"do": "click", "x": 800, "y": 434.5}],
    ))
    assert res1["ok"] is True, f"expected ok=True via batch.default_wid fallback, got: {res1}"
    assert res1["steps"][0]["changed"] is True
    assert 5358 in seen_wids and None not in seen_wids

    # Case 2: no batch window, screenshot space has LR pid (window_id=5358) while main_window_id
    # returns a different id -> must prefer sp.window_id (5358) over main_window_id
    server.clear_snapshot_cache()
    monkeypatch.setattr(ax, "main_window_id", lambda pid: 9999 if pid == LR["pid"] else 7701)
    seen_wids.clear()
    res2 = out(server.act(
        app="Lightroom",
        stop_on_no_change=True,
        steps=[{"do": "click", "x": 800, "y": 434.5}],
    ))
    assert res2["ok"] is True, f"expected ok=True via sp.window_id fallback, got: {res2}"
    assert res2["steps"][0]["changed"] is True
    assert 5358 in seen_wids and 9999 not in seen_wids and None not in seen_wids

    # Case 3: no batch window and space='global' (no sp.pid) -> must fall back to main_window_id
    server.clear_snapshot_cache()
    monkeypatch.setattr(ax, "main_window_id", lambda pid: 5358 if pid == LR["pid"] else 7701)
    seen_wids.clear()
    res3 = out(server.act(
        app="Lightroom",
        stop_on_no_change=True,
        steps=[{"do": "click", "x": -500, "y": -500, "space": "global"}],
    ))
    assert res3["ok"] is True, f"expected ok=True via main_window_id fallback, got: {res3}"
    assert res3["steps"][0]["changed"] is True
    assert 5358 in seen_wids and None not in seen_wids


# =============================================================================================
# Finding 5 (P2): src/t3cu/ax.py — _match_rec_wid must accept both 'name' and 'title' on CG
# entries so _dialog_guard_items (passing window_snapshot CG entries keyed by 'title') never
# raises KeyError and still prefers exact title matches.
# =============================================================================================

def test_f5_dialog_guard_and_match_rec_wid_accept_title_and_name_cg_entries(isolated_home):
    from t3cu import ax, server

    server.clear_snapshot_cache()
    dlg_frame = [100.0, 100.0, 400.0, 200.0]

    # Realistic window_snapshot schema: CG entries store titles under "title" (no "name" key),
    # and a titled AX dialog lacks "window_id" (e.g. a sheet/dialog snapshot record without pre-bound wid).
    win_snap = {
        "ax|AXWindow|AXDialog|Save Changes?|[100.0, 100.0, 400.0, 200.0]": {
            "role": "AXWindow",
            "subrole": "AXDialog",
            "title": "Save Changes?",
            "modal": True,
            "frame": dlg_frame,
            "is_dialog": True,
        },
        "cg|8001": {
            "cg": True,
            "title": "Other Overlay",
            "layer": 3,
            "frame": dlg_frame,
            "window_id": 8001,
            "is_dialog": True,
        },
        "cg|8002": {
            "cg": True,
            "title": "Save Changes?",
            "layer": 3,
            "frame": dlg_frame,
            "window_id": 8002,
            "is_dialog": True,
        },
    }

    # Must NOT raise KeyError; must match the titled AX dialog to CG window 8002 by title.
    items = server._dialog_guard_items(win_snap, {})
    idents = [ident for ident, _w in items]
    assert ("cg", 8002) in idents

    # Carry-over dialog guard (_unreported_dialogs + _record_dialog_state) must work cleanly too.
    unreported, had_prev = server._unreported_dialogs(999111, win_snap, {})
    assert had_prev is False
    assert any(w.get("title") == "Save Changes?" for w in unreported)
    server._record_dialog_state(999111, win_snap, {})
    unreported_after, had_prev_after = server._unreported_dialogs(999111, win_snap, {})
    assert had_prev_after is True
    assert unreported_after == []

    # Direct check: _match_rec_wid works for BOTH cg_windows ("name") and window_snapshot ("title") schemas,
    # as well as entries missing both keys.
    cg_with_name = [
        {"window_id": 9001, "name": "Other", "layer": 3, "frame": dlg_frame},
        {"window_id": 9002, "name": "Save Changes?", "layer": 3, "frame": dlg_frame},
    ]
    assert ax._match_rec_wid(dlg_frame, "Save Changes?", cg_with_name, prefer_raised=True) == 9002

    cg_with_title = [
        {"window_id": 9101, "title": "Other", "layer": 3, "frame": dlg_frame},
        {"window_id": 9102, "title": "Save Changes?", "layer": 3, "frame": dlg_frame},
    ]
    assert ax._match_rec_wid(dlg_frame, "Save Changes?", cg_with_title, prefer_raised=True) == 9102

    cg_without_label = [
        {"window_id": 9201, "layer": 3, "frame": dlg_frame},
    ]
    assert ax._match_rec_wid(dlg_frame, "Save Changes?", cg_without_label, prefer_raised=True) == 9201
