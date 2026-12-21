"""TDD tests for Step 1 speed improvements (items A-E).

All tests run completely offline (no live input, no ~/.t3-computer-use, no live_*.py).
"""
from __future__ import annotations

from collections import Counter
import json
import time

import pytest
from PIL import Image, ImageDraw

from conftest import FOREIGN_PID, FakeProc, fp
from t3cu import ax, ghost, inputs, safety, screen, server
from t3cu.coords import Space
from test_background import LR, T3, desk, out  # noqa: F401

_REAL_SLEEP = time.sleep
_REAL_WINDOW_SNAPSHOT = ax.window_snapshot


@pytest.fixture
def real_desk(desk, vclock, monkeypatch):
    """`desk` wired to a deterministic VirtualClock and default T3CU_SETTLE=0.8."""
    desk["vclock"] = vclock
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    return desk


def _img(color=(32, 34, 38), box=None):
    im = Image.new("RGB", (400, 300), color)
    if box is not None:
        ImageDraw.Draw(im).rectangle(box, fill=(220, 220, 230))
    return im


def _make_ax_field(val="initial", sel=(0, 0)):
    return {
        "AXRole": "AXTextField",
        "AXSubrole": "",
        "AXTitle": "Caption",
        "AXValue": val,
        "AXSelectedTextRange": sel,
        "AXEnabled": True,
        "AXChildren": [],
        "_frame": (-700.0, -800.0, 240.0, 24.0),
        "_pid": LR["pid"],
        "_wid": 5358,
    }


def _make_ax_btn():
    return {
        "AXRole": "AXButton",
        "AXSubrole": "",
        "AXTitle": "Export",
        "AXEnabled": True,
        "AXChildren": [],
        "_frame": (-900.0, -900.0, 96.0, 28.0),
        "_actions": ["AXPress"],
        "_pid": LR["pid"],
        "_wid": 5358,
    }


def _patch_dict_ax(monkeypatch, field=None, windows=None):
    """Allow dict-based fake AX elements to work with real ax.text_state_of / element_record."""
    apps = {LR["pid"]: LR, T3["pid"]: T3}
    win_list = windows if windows is not None else [{
        "AXRole": "AXWindow", "AXSubrole": "AXStandardWindow",
        "AXTitle": "Lightroom Classic", "AXModal": False, "AXMain": True,
        "AXFocused": True, "AXChildren": [], "_frame": (-1187.0, -1042.0, 1904.0, 1034.0),
        "_pid": LR["pid"], "_wid": 5358,
    }]
    app_el = {"AXRole": "AXApplication", "AXWindows": win_list,
              "AXFocusedUIElement": field, "_pid": LR["pid"]}
    monkeypatch.setattr(ax, "app_element", lambda pid: app_el if pid == LR["pid"] else {"AXWindows": []})
    monkeypatch.setattr(ax, "get", lambda el, attr: el.get(attr) if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "frame", lambda el: el.get("_frame") if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "actions", lambda el: list(el.get("_actions") or []) if isinstance(el, dict) else [])
    monkeypatch.setattr(ax, "caret_rect", lambda el, rng: None)
    monkeypatch.setattr(ax, "_range_of", lambda v: v if isinstance(v, tuple) and len(v) == 2 else None)
    monkeypatch.setattr(ax, "element_app", lambda el: apps.get(el.get("_pid")) if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "element_window_id", lambda el, pid: el.get("_wid") if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "text_state", lambda pid: ax.text_state_of(app_el.get("AXFocusedUIElement"))
                        if pid == LR["pid"] else None)
    return app_el, win_list


# =============================================================================================
# Item A: Event-driven settle
# =============================================================================================

def test_a_settle_exits_early_on_pixel_change_after_quiet_period(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    img_a = _img()
    img_b = _img(box=[40, 40, 160, 120])
    cur = {"im": img_a}
    monkeypatch.setattr(screen, "capture_window", lambda wid, nominal=False: cur["im"])
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: fp(cur["im"]) if wid else None)

    orig_click = inputs.click

    def click_changes_pixels(*a, **k):
        res = orig_click(*a, **k)
        cur["im"] = img_b
        return res

    monkeypatch.setattr(inputs, "click", click_changes_pixels)

    t0 = vc.monotonic()
    res = out(server.click(800, 434.5))
    elapsed = vc.monotonic() - t0

    assert res["ok"] is True
    assert res["changed"] is True
    assert "pixels" in res["change_evidence"]
    assert res["settle"]["ended"] == "quiet"
    # Event-driven settle: exact ~0.12s quiet period, far below old 0.8s fixed sleep
    assert elapsed == pytest.approx(server.SETTLE_QUIET_S, abs=0.05)
    assert sum(vc.sleeps) == pytest.approx(elapsed, abs=1e-6)


def test_a_settle_exits_early_on_text_change_after_quiet_period(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    field = _make_ax_field("hello")
    _patch_dict_ax(monkeypatch, field=field)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)

    orig_key = inputs.key

    def key_changes_text(*a, **k):
        res = orig_key(*a, **k)
        field["AXValue"] = "hello!"
        return res

    monkeypatch.setattr(inputs, "key", key_changes_text)

    t0 = vc.monotonic()
    res = out(server.key("return", app="Lightroom"))
    elapsed = vc.monotonic() - t0

    assert res["ok"] is True
    assert res["changed"] is True
    assert "ax_value" in res["change_evidence"]
    assert res["settle"]["ended"] == "quiet"
    assert elapsed == pytest.approx(server.SETTLE_QUIET_S, abs=0.05)


def test_a_settle_resets_quiet_window_on_ongoing_changes(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    img_a = _img()
    img_b = _img(box=[40, 40, 120, 100])
    img_c = _img(box=[200, 120, 320, 220])
    state = {"t_act": None}

    def current_img():
        if state["t_act"] is None:
            return img_a
        dt = vc.monotonic() - state["t_act"]
        return img_c if dt >= 0.08 else img_b

    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(current_img()) if wid else None)
    orig_click = inputs.click

    def do_click(*a, **k):
        r = orig_click(*a, **k)
        state["t_act"] = vc.monotonic()
        return r

    monkeypatch.setattr(inputs, "click", do_click)

    t0 = vc.monotonic()
    res = out(server.click(800, 434.5))
    elapsed = vc.monotonic() - t0

    assert res["changed"] is True
    assert res["settle"]["ended"] == "quiet"
    # Change 1 at 0s, change 2 at 0.08s -> quiet window resets and ends ~0.225s (not 0.12s, not 0.80s)
    assert elapsed >= 0.20, f"quiet window should have reset on 2nd change, took {elapsed:.3f}s"
    assert elapsed < 0.30, f"should still settle well under 0.8s cap, took {elapsed:.3f}s"


def test_a_no_change_action_waits_full_cap_and_reports_changed_false(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.35")
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)

    t0 = vc.monotonic()
    res = out(server.click(800, 434.5))
    elapsed = vc.monotonic() - t0

    assert res["ok"] is True
    assert res["changed"] is False
    assert res["change_evidence"] == []
    assert "WARNING" in res
    assert res["settle"]["ended"] == "cap"
    assert elapsed == pytest.approx(0.35, abs=0.01)


def test_a_explicit_settle_keeps_exact_fixed_sleep(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    img_a = _img()
    img_b = _img(box=[40, 40, 160, 120])
    cur = {"im": img_a}
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(cur["im"]) if wid else None)

    orig_click = inputs.click

    def click_changes(*a, **k):
        r = orig_click(*a, **k)
        cur["im"] = img_b
        return r

    monkeypatch.setattr(inputs, "click", click_changes)

    res = out(server.click(800, 434.5, settle=0.25))
    assert res["ok"] is True
    assert res["changed"] is True
    assert vc.sleeps == [0.25]


def test_a_ax_verified_write_ends_settle_immediately(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    field = _make_ax_field("old")
    _patch_dict_ax(monkeypatch, field=field)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    monkeypatch.setattr(ax, "set_value", lambda el, v: (el.__setitem__("AXValue", str(v)) or True, "ok"))
    monkeypatch.setattr(ax, "insert_text", lambda el, v: (el.__setitem__("AXValue", el["AXValue"] + v) or True, "ok"))
    monkeypatch.setattr(ax, "set_selection", lambda el, s, n: (el.__setitem__("AXSelectedTextRange", (s, n)) or True, "ok"))
    ref = server.REFS.put(field)

    # 1. set_value with real change -> zero sleep, ax_verified
    vc.reset_sleeps()
    r1 = out(server.set_value("new-val", ref=ref))
    assert r1["changed"] is True and "ax_value" in r1["change_evidence"]
    assert r1["settle"]["ended"] == "ax_verified" and r1["settle"]["polls"] == 0
    assert vc.sleeps == [], f"verified set_value must not sleep, got {vc.sleeps}"

    # 2. type_text(ref=...) with verified insert -> zero sleep, ax_verified
    field["AXSelectedTextRange"] = (len(field["AXValue"]), 0)
    vc.reset_sleeps()
    r2 = out(server.type_text("!", ref=ref))
    assert r2["read_back_matches"] is True and r2["changed"] is True
    assert r2["settle"]["ended"] == "ax_verified" and r2["settle"]["polls"] == 0
    assert vc.sleeps == [], f"verified type_text(ref=) must not sleep, got {vc.sleeps}"

    # 3. select_text with verified selection change -> zero sleep, ax_verified
    vc.reset_sleeps()
    r3 = out(server.select_text(0, 3, ref=ref))
    assert r3["changed"] is True and "ax_selection" in r3["change_evidence"]
    assert r3["settle"]["ended"] == "ax_verified" and r3["settle"]["polls"] == 0
    assert vc.sleeps == [], f"verified select_text must not sleep, got {vc.sleeps}"

    # 4. set_value with NO change (same value) -> must NOT short-circuit; waits full cap
    monkeypatch.setenv("T3CU_SETTLE", "0.25")
    vc.reset_sleeps()
    t0 = vc.monotonic()
    r4 = out(server.set_value(field["AXValue"], ref=ref))
    dt4 = vc.monotonic() - t0
    assert r4["changed"] is False
    assert r4["settle"]["ended"] == "cap"
    assert dt4 == pytest.approx(0.25, abs=0.01)


def test_f2_ax_verified_with_screenshot_after_waits_quiet_window(real_desk, isolated_home, monkeypatch):
    """Finding 2: verified set_value with screenshot_after=True must NOT skip settle (rule 5)."""
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    field = _make_ax_field("old")
    _patch_dict_ax(monkeypatch, field=field)
    img_before = _img()
    img_painted = _img(box=[80, 80, 220, 160])
    paint = {"t_write": None}

    def current_img():
        if paint["t_write"] is not None and vc.monotonic() - paint["t_write"] >= 0.03:
            return img_painted
        return img_before

    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(current_img()) if wid else None)

    def do_set_value(el, v):
        el["AXValue"] = str(v)
        paint["t_write"] = vc.monotonic()
        return True, "ok"

    monkeypatch.setattr(ax, "set_value", do_set_value)

    shot_seen = {}

    def fake_shot(target, max_size=1600, grid=0, fmt="jpeg"):
        shot_seen["at"] = vc.monotonic()
        shot_seen["img"] = current_img()
        return server.SPACES.last, server.ImageContent(type="image", data="AA==", mimeType="image/jpeg")

    monkeypatch.setattr(server, "_shot", fake_shot)
    ref = server.REFS.put(field)

    t0 = vc.monotonic()
    content = server.set_value("new-val", ref=ref, screenshot_after=True)
    elapsed = vc.monotonic() - t0
    res = out(content)

    assert res["ok"] is True and res["changed"] is True
    assert len(content) == 3 and content[1].type == "image"
    assert res["settle"]["ended"] == "quiet"
    # Must wait quiet window (0.12s) after the delayed paint (0.03s -> poll at 0.035s) -> ~0.155s
    assert elapsed >= 0.15, f"screenshot_after=True must wait quiet window after paint, took {elapsed:.3f}s"
    assert elapsed < 0.25, f"should settle via quiet window well under 0.8s cap, took {elapsed:.3f}s"
    assert shot_seen["img"] is img_painted, "screenshot must see the painted frame, not pre-paint"


def test_a_late_sheet_within_cap_is_caught_and_reported(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    btn = _make_ax_btn()
    app_el, win_list = _patch_dict_ax(monkeypatch)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    # Use real ax.window_snapshot against our dict AX tree
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])

    state = {"t_press": None, "added": False}
    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Save Changes?",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }

    orig_get = ax.get

    def get_with_late_sheet(el, attr):
        if state["t_press"] is not None and not state["added"] and vc.monotonic() - state["t_press"] >= 0.25:
            state["added"] = True
            win_list[0]["AXChildren"].append(sheet)
        return orig_get(el, attr)

    monkeypatch.setattr(ax, "get", get_with_late_sheet)
    monkeypatch.setattr(ax, "press", lambda el: (state.__setitem__("t_press", vc.monotonic()) or True, "ok"))
    ref = server.REFS.put(btn)

    t0 = vc.monotonic()
    res = out(server.press_element(ref=ref))
    elapsed = vc.monotonic() - t0

    assert res["ok"] is True
    assert len(res["new_dialogs"]) == 1
    assert res["new_dialogs"][0]["title"] == "Save Changes?"
    assert "ATTENTION" in res
    assert res["changed"] is True and "new_window" in res["change_evidence"]
    assert res["settle"]["ended"] == "quiet"
    # Sheet appears at 0.25s, settles after 0.12s quiet -> ~0.37-0.44s (well under 0.8s cap)
    assert 0.35 <= elapsed <= 0.45, f"expected late-sheet catch in 0.35-0.45s, took {elapsed:.3f}s"


def test_a_late_external_dialog_within_cap_is_caught_and_reported(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)

    state = {"t_act": None}
    save_panel = {
        "ext|990999|8888": {
            "cg": True, "external_process": True, "pid": 990999,
            "owner": "openAndSavePanelService", "bundle_id": "com.apple.appkit.xpc.openAndSavePanelService",
            "title": "Save", "layer": 0, "frame": [-800.0, -800.0, 600.0, 400.0],
            "window_id": 8888, "overlaps_target": True, "is_dialog": True,
        }
    }

    def ext_snap(**k):
        if state["t_act"] is not None and vc.monotonic() - state["t_act"] >= 0.22:
            return save_panel
        return {}

    monkeypatch.setattr(ax, "external_popup_snapshot", ext_snap)
    orig_key = inputs.key

    def key_triggers_late_panel(*a, **k):
        r = orig_key(*a, **k)
        state["t_act"] = vc.monotonic()
        return r

    monkeypatch.setattr(inputs, "key", key_triggers_late_panel)

    t0 = vc.monotonic()
    res = out(server.key("cmd+s", app="Lightroom"))
    elapsed = vc.monotonic() - t0

    assert len(res["new_dialogs"]) == 1
    assert res["new_dialogs"][0]["owner"] == "openAndSavePanelService"
    assert "ATTENTION" in res
    assert res["settle"]["ended"] == "quiet"
    assert 0.32 <= elapsed <= 0.42, f"expected late external dialog in 0.32-0.42s, took {elapsed:.3f}s"


def test_a_late_focus_steal_during_settle_still_restored(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    state = {"t_act": None, "stole": False}

    def front():
        if state["t_act"] is not None and not state["stole"] and vc.monotonic() - state["t_act"] >= 0.15:
            state["stole"] = True
            real_desk["front"] = LR
        return real_desk["front"]

    monkeypatch.setattr(ax, "frontmost_app", front)
    orig_key = inputs.key

    def do_key(*a, **k):
        r = orig_key(*a, **k)
        state["t_act"] = vc.monotonic()
        return r

    monkeypatch.setattr(inputs, "key", do_key)

    res = out(server.key("left", app="Lightroom"))
    assert res["focus_restored"][-1]["when"].startswith("after settle")
    assert real_desk["front"] == T3


def test_a_downscale_fingerprint_and_fast_compare_pure():
    a = fp(_img())
    b = fp(_img(box=[60, 60, 140, 110]))
    qa = screen.downscale_fingerprint(a)
    qb = screen.downscale_fingerprint(b)
    assert qa["img"].size == (100, 75)
    assert screen.compare_fingerprints_fast(qa, qa)["changed"] is False
    assert screen.compare_fingerprints_fast(qa, qb)["changed"] is True

    # 2px blinking caret at 1x should not trigger fast compare
    c_im = _img()
    ImageDraw.Draw(c_im).rectangle([100, 100, 101, 116], fill=(255, 255, 255))
    qc = screen.downscale_fingerprint(fp(c_im))
    assert screen.compare_fingerprints_fast(qa, qc)["changed"] is False


# =============================================================================================
# Item B: Ghost glide overlap
# =============================================================================================

def _enable_fake_ghost(monkeypatch):
    monkeypatch.setenv("T3CU_GHOST", "1")
    proc = FakeProc()
    server.GHOST = ghost.GhostClient(owner="tester", popen=lambda *a, **k: proc)
    return proc


def test_b_ghost_move_sent_before_snapshots_and_sleeps_only_remaining_glide(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0")
    proc = _enable_fake_ghost(monkeypatch)
    order = []

    orig_move = ghost.GhostClient.move
    orig_snaps = server._snapshots
    orig_click = inputs.click

    def spy_move(self, *a, **k):
        order.append("ghost_move")
        return orig_move(self, *a, **k)

    snap_calls = [0]

    def spy_snaps(pids):
        order.append("snapshots")
        snap_calls[0] += 1
        if snap_calls[0] == 1:
            vc.advance(0.12)
        return orig_snaps(pids)

    def spy_click(*a, **k):
        order.append("click")
        return orig_click(*a, **k)

    monkeypatch.setattr(ghost.GhostClient, "move", spy_move)
    monkeypatch.setattr(server, "_snapshots", spy_snaps)
    monkeypatch.setattr(inputs, "click", spy_click)

    vc.reset_sleeps()
    t0 = vc.monotonic()
    res = out(server.click(800, 434.5))
    elapsed = vc.monotonic() - t0

    assert res["ok"] is True
    assert order.index("ghost_move") < order.index("snapshots") < order.index("click")
    # Overlap: 0.12s snapshots + exact 0.08s remaining glide == 0.20s (old code: 0.12 + 0.20 = 0.32s)
    assert len(vc.sleeps) == 1
    assert vc.sleeps[0] == pytest.approx(ghost.GLIDE_S - 0.12, abs=1e-6)
    assert elapsed == pytest.approx(ghost.GLIDE_S, abs=1e-6)
    ops = [m["op"] for m in proc.lines()]
    assert "move" in ops and "click" in ops


def test_b_ghost_overlap_zero_extra_sleep_when_snapshots_cover_glide(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0")
    proc = _enable_fake_ghost(monkeypatch)
    orig_snaps = server._snapshots

    def slow_snaps(pids):
        vc.advance(0.22)
        return orig_snaps(pids)

    monkeypatch.setattr(server, "_snapshots", slow_snaps)
    vc.reset_sleeps()

    res = out(server.click(800, 434.5))
    assert res["ok"] is True
    assert vc.sleeps == [], f"expected no extra glide sleep when snapshots covered GLIDE_S, got {vc.sleeps}"
    assert any(m["op"] == "click" for m in proc.lines())


def test_b_ghost_already_parked_at_same_point_skips_redundant_glide_sleep(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0")
    proc = _enable_fake_ghost(monkeypatch)

    # 1. First move to (800, 434.5) waits for the full glide so the human sees it arrive
    vc.reset_sleeps()
    assert out(server.move(800, 434.5))["ok"] is True
    assert vc.sleeps == [pytest.approx(ghost.GLIDE_S, abs=1e-6)]

    # 2. Clicking the EXACT same point while parked there needs 0 glide wait, still ripples
    vc.reset_sleeps()
    assert out(server.click(800, 434.5))["ok"] is True
    assert vc.sleeps == [], f"same-point click must skip redundant glide sleep, got {vc.sleeps}"
    assert any(m["op"] == "click" for m in proc.lines())

    # 3. Clicking a DIFFERENT point glides again so the human sees it travel there
    vc.reset_sleeps()
    assert out(server.click(900, 500))["ok"] is True
    assert vc.sleeps == [pytest.approx(ghost.GLIDE_S, abs=1e-6)]

    # 4. After hide(), moving to the same point re-appears and waits full glide again
    server.GHOST.hide()
    vc.reset_sleeps()
    assert out(server.click(900, 500))["ok"] is True
    assert vc.sleeps == [pytest.approx(ghost.GLIDE_S, abs=1e-6)]


def test_b_ghost_never_moves_before_safety_refusal(real_desk, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_SETTLE", "0")

    # 1. Kill switch (STOP)
    proc = _enable_fake_ghost(monkeypatch)
    (safety.home() / "STOP").write_text("stop")
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.click(800, 434.5)
    assert proc.lines() == []
    (safety.home() / "STOP").unlink()

    # 2. Guarded app (check_app refuses T3 Code)
    proc2 = _enable_fake_ghost(monkeypatch)
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.click(100, 100, space="global", app="T3 Code")
    assert proc2.lines() == []

    # 3. Held lock (another live process holds the screen lock)
    proc3 = _enable_fake_ghost(monkeypatch)
    safety.home().mkdir(parents=True, exist_ok=True)
    now = time.time()
    (safety.home() / "lock.json").write_text(json.dumps({
        "owner": "other-agent", "pid": FOREIGN_PID, "session": "foreign-sess",
        "acquired_at": now, "refreshed_at": now, "ttl": 600,
    }))
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.click(800, 434.5)
    assert proc3.lines() == []
    (safety.home() / "lock.json").unlink()

    # 4. Covered window (another window of the same app covers the screenshotted window at the point)
    proc4 = _enable_fake_ghost(monkeypatch)
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: 9999)
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.click(800, 434.5)
    assert proc4.lines() == []


# =============================================================================================
# Item C: Adaptive wait(app, text) polling
# =============================================================================================

def test_c_wait_poll_starts_fast_and_backs_off_to_cap(desk, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "list_windows", lambda app, **k: {"windows": []})
    monkeypatch.setattr(ax, "find_elements", lambda app, **k: {"matches": []})

    now = [1000.0]
    slept = []

    def fake_time():
        return now[0]

    def fake_sleep(s):
        slept.append(round(s, 6))
        now[0] += s

    monkeypatch.setattr(server.time, "time", fake_time)
    monkeypatch.setattr(server.time, "sleep", fake_sleep)

    res = out(server.wait(app="Lightroom", text="NeverAppears", timeout=3.0))
    assert res == {"found": False, "timeout": 3.0}
    assert len(slept) >= 5
    # Fast initial poll, strictly backing off, capped at 0.4s, never overshooting timeout
    assert slept[0] <= 0.06, f"expected fast initial poll (<=0.06s), got {slept[0]}"
    assert slept[0] < slept[1] < slept[2], f"expected backoff sequence, got {slept[:5]}"
    assert max(slept) <= 0.4 + 1e-6
    assert abs(sum(slept) - 3.0) < 0.01


def test_c_wait_poll2_hit_completes_quickly_with_real_sleep(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setattr(ax, "list_windows", lambda app, **k: {"windows": []})
    polls = [0]

    def find(app, **k):
        polls[0] += 1
        if polls[0] >= 2:
            return {"matches": [{"role": "AXStaticText", "value": "Ready", "ref": "e1"}]}
        return {"matches": []}

    monkeypatch.setattr(ax, "find_elements", find)

    vc.reset_sleeps()
    res = out(server.wait(app="Lightroom", text="Ready", timeout=5.0))

    assert res["found"] is True and res["kind"] == "element"
    assert polls[0] == 2
    assert vc.sleeps == [pytest.approx(server.WAIT_POLL_MIN_S, abs=1e-6)]


def test_c_wait_adaptive_poll_preserves_stop_and_per_poll_guard(real_desk, isolated_home, monkeypatch):
    vc = real_desk["vclock"]
    monkeypatch.setattr(ax, "list_windows", lambda app, **k: {"windows": []})
    guard_calls = [0]
    real_check = safety.check_app

    def spy_check(*a, **k):
        guard_calls[0] += 1
        return real_check(*a, **k)

    monkeypatch.setattr(safety, "check_app", spy_check)

    polls = [0]

    def find(app, **k):
        polls[0] += 1
        if polls[0] == 1:
            (safety.home() / "STOP").write_text("stop")
        return {"matches": []}

    monkeypatch.setattr(ax, "find_elements", find)

    vc.reset_sleeps()
    with pytest.raises(RuntimeError, match="REFUSED: Kill switch"):
        server.wait(app="Lightroom", text="Never", timeout=10.0)

    # Stop caught on poll 2 after exact WAIT_POLL_MIN_S (40 ms, faster than old 400 ms) and guard ran before poll 1
    assert polls[0] == 1
    assert guard_calls[0] >= 2  # entry _read + poll 1
    assert vc.sleeps == [pytest.approx(server.WAIT_POLL_MIN_S, abs=1e-6)]


def test_f7_wait_never_sleeps_less_than_last_poll_cost(desk, isolated_home, monkeypatch):
    """Finding 7: wait(app, text) sleeps at least last_poll_cost (capped by remaining) to keep duty cycle <= 50%."""
    monkeypatch.setattr(ax, "list_windows", lambda app, **k: {"windows": []})

    now = [1000.0]
    mono = [500.0]
    poll_costs = [0.25, 0.60, 0.25, 0.25]
    slept = []

    def fake_find(app, **k):
        c = poll_costs.pop(0) if poll_costs else 0.25
        now[0] += c
        mono[0] += c
        return {"matches": []}

    def fake_sleep(s):
        slept.append(round(s, 6))
        now[0] += s
        mono[0] += s

    monkeypatch.setattr(ax, "find_elements", fake_find)
    monkeypatch.setattr(server.time, "time", lambda: now[0])
    monkeypatch.setattr(server.time, "monotonic", lambda: mono[0])
    monkeypatch.setattr(server.time, "sleep", fake_sleep)

    res = out(server.wait(app="Lightroom", text="NeverAppears", timeout=2.0))
    assert res == {"found": False, "timeout": 2.0}
    # Poll 1 took 0.25s (> 0.04s poll_s) -> must sleep 0.25s
    assert slept[0] == pytest.approx(0.25, abs=1e-4)
    # Poll 2 took 0.60s (> 0.06s poll_s and > 0.4s WAIT_POLL_MAX_S) -> must sleep 0.60s
    assert slept[1] == pytest.approx(0.60, abs=1e-4)
    # Poll 3 took 0.25s, leaving only 2.0 - (0.25+0.25+0.60+0.60+0.25) = 0.05s -> capped by remaining
    assert slept[2] == pytest.approx(0.05, abs=1e-4)


# =============================================================================================
# Item D: Safe input pacing reductions in inputs.py
# =============================================================================================

def _sleep_recorder():
    slept = []

    class _Rec(inputs.RecordingBackend):
        def sleep(self, s: float):
            slept.append(s)

    return _Rec(), slept


def test_d_click_sleeps_default_50_30_opt_in_fast_and_no_trailing_sleep(monkeypatch):
    for v in ("T3CU_CLICK_MOVE_SLEEP", "T3CU_CLICK_HOLD"):
        monkeypatch.delenv(v, raising=False)
    rec, slept = _sleep_recorder()
    inputs.click(10, 20, backend=rec)
    # Single click without modifiers: move->down (50ms), down->up (30ms), no dead trailing sleep
    assert slept == [0.05, 0.03]

    # Double click keeps 30ms inter-click gap, no dead trailing sleep
    rec2, slept2 = _sleep_recorder()
    inputs.click(10, 20, count=2, backend=rec2)
    assert slept2 == [0.05, 0.03, 0.03, 0.03]

    # Modifier click keeps 30ms pause before modifier release
    rec3, slept3 = _sleep_recorder()
    inputs.click(10, 20, modifiers="cmd", backend=rec3)
    assert slept3 == [0.05, 0.03, 0.03]

    # Opt-in fast 10ms pacing via T3CU_CLICK_MOVE_SLEEP / T3CU_CLICK_HOLD (clamped to [0.005, 0.2])
    monkeypatch.setenv("T3CU_CLICK_MOVE_SLEEP", "0.01")
    monkeypatch.setenv("T3CU_CLICK_HOLD", "0.01")
    rec4, slept4 = _sleep_recorder()
    inputs.click(10, 20, backend=rec4)
    assert slept4 == [0.01, 0.01]

    monkeypatch.setenv("T3CU_CLICK_MOVE_SLEEP", "0.001")
    assert inputs.click_move_sleep() == 0.005
    monkeypatch.setenv("T3CU_CLICK_MOVE_SLEEP", "5.0")
    assert inputs.click_move_sleep() == 0.2
    monkeypatch.setenv("T3CU_CLICK_HOLD", "0.001")
    assert inputs.click_hold_sleep() == 0.005
    monkeypatch.setenv("T3CU_CLICK_HOLD", "5.0")
    assert inputs.click_hold_sleep() == 0.2


def test_d_key_sleeps_default_30ms_opt_in_15ms_and_no_trailing_sleep(monkeypatch):
    monkeypatch.delenv("T3CU_KEY_SLEEP", raising=False)
    rec, slept = _sleep_recorder()
    inputs.key("right", repeat=1, backend=rec)
    # Single key: down->up (30ms default), no dead trailing sleep after final up
    assert slept == [0.03]

    # Repeated key keeps 30ms inter-press gap, still no trailing sleep after last up
    rec2, slept2 = _sleep_recorder()
    inputs.key("right", repeat=3, backend=rec2)
    assert slept2 == [0.03, 0.03, 0.03, 0.03, 0.03]

    # Opt-in 15ms pacing via T3CU_KEY_SLEEP
    monkeypatch.setenv("T3CU_KEY_SLEEP", "0.015")
    rec3, slept3 = _sleep_recorder()
    inputs.key("right", repeat=2, backend=rec3)
    assert slept3 == [0.015, 0.015, 0.015]


def test_d_scroll_uses_move_sleep_while_drag_and_type_text_preserve_pacing(monkeypatch):
    monkeypatch.delenv("T3CU_CLICK_MOVE_SLEEP", raising=False)
    rec, slept = _sleep_recorder()
    inputs.scroll(10, 20, -3, backend=rec)
    assert slept == [0.05]

    # Opt-in fast move sleep applies to scroll too
    monkeypatch.setenv("T3CU_CLICK_MOVE_SLEEP", "0.01")
    rec_fast, slept_fast = _sleep_recorder()
    inputs.scroll(10, 20, -3, backend=rec_fast)
    assert slept_fast == [0.01]

    # drag and type_text keep their conservative pacing untouched
    rec_d, slept_d = _sleep_recorder()
    inputs.drag(0, 0, 100, 0, steps=2, hold=0.15, backend=rec_d)
    assert slept_d == [0.05, 0.15, 0.015, 0.015, 0.15]

    rec_t, slept_t = _sleep_recorder()
    inputs.type_text("abc", backend=rec_t)
    assert slept_t == [0.01, 0.01, 0.01]


# =============================================================================================
# Item E: Snapshot / fingerprint chaining (<250ms, unchanged frontmost)
# =============================================================================================

def test_e_snapshot_chain_reuses_after_within_250ms_when_frontmost_unchanged(real_desk, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_SETTLE", "0")
    img_a = _img()
    img_b = _img(box=[40, 40, 120, 100])
    img_c = _img(box=[180, 120, 280, 200])
    cur = {"im": img_a}
    counts = {"snaps": 0, "ext": 0, "fp": 0}

    orig_snaps = server._snapshots
    orig_ext = server._external

    def spy_snaps(pids):
        counts["snaps"] += 1
        return orig_snaps(pids)

    def spy_ext(ext_args):
        counts["ext"] += 1
        return orig_ext(ext_args)

    def spy_fp(wid, frame=None):
        counts["fp"] += 1
        return fp(cur["im"]) if wid else None

    monkeypatch.setattr(server, "_snapshots", spy_snaps)
    monkeypatch.setattr(server, "_external", spy_ext)
    monkeypatch.setattr(screen, "window_fingerprint", spy_fp)

    # Step 1: img_a -> img_b (takes before + after = 2 calls each)
    orig_click = inputs.click
    monkeypatch.setattr(inputs, "click", lambda *a, **k: (orig_click(*a, **k), cur.__setitem__("im", img_b))[0])
    r1 = out(server.click(800, 434.5))
    assert r1["changed"] is True and counts == {"snaps": 2, "ext": 2, "fp": 2}

    # Step 2 (<250ms later, same pid/wid, frontmost unchanged): reuses Step 1's after as before (+1 call each)
    monkeypatch.setattr(inputs, "click", lambda *a, **k: (orig_click(*a, **k), cur.__setitem__("im", img_c))[0])
    r2 = out(server.click(800, 434.5))
    assert r2["changed"] is True and "pixels" in r2["change_evidence"]
    assert counts == {"snaps": 3, "ext": 3, "fp": 3}

    # Step 3 (<250ms later, NO change): still reports changed=False accurately
    monkeypatch.setattr(inputs, "click", orig_click)
    r3 = out(server.click(800, 434.5))
    assert r3["changed"] is False and r3["change_evidence"] == []
    assert counts == {"snaps": 4, "ext": 4, "fp": 4}


def test_e_snapshot_chain_expires_after_250ms(real_desk, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    counts = {"fp": 0}
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: (counts.__setitem__("fp", counts["fp"] + 1) or fp(same)))

    out(server.click(800, 434.5))
    assert counts["fp"] == 2
    real_desk["vclock"].advance(0.27)
    out(server.click(800, 434.5))
    # Expired: must take fresh before + after (total 4, not 3)
    assert counts["fp"] == 4


def test_e_snapshot_chain_invalidates_when_frontmost_changes(real_desk, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    counts = {"fp": 0}
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: (counts.__setitem__("fp", counts["fp"] + 1) or fp(same)))

    out(server.click(800, 434.5))
    assert counts["fp"] == 2
    # Human switches to another app between actions
    real_desk["front"] = {"pid": 900222, "name": "Notes", "bundle_id": "com.apple.Notes"}
    out(server.click(800, 434.5))
    assert counts["fp"] == 4


def test_e_snapshot_chain_catches_late_dialog_between_steps(real_desk, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same))
    snap = {}
    monkeypatch.setattr(ax, "window_snapshot", lambda pid: dict(snap))

    r1 = out(server.click(800, 434.5))
    assert r1["new_dialogs"] == []
    events_after_r1 = len(isolated_home.events)

    # A late sheet appears in the gap between Step 1 and Step 2 (<250ms)
    snap["sheet|Main|Save|(-900, -900, 400, 180)"] = {
        "role": "AXSheet", "subrole": "AXDialog", "title": "Save",
        "modal": True, "is_dialog": True, "frame": [-900.0, -900.0, 400.0, 180.0],
    }
    # Step 2 must drop the chain via cheap check and REFUSE BEFORE posting any event
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Save.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == events_after_r1
    log = [json.loads(line) for line in (safety.home() / "actions.log").read_text().splitlines()]
    assert log[-1]["result"].startswith("refused:") and "Save" in log[-1]["result"]

    # Retry after refusal goes through (caller has now been warned and may intentionally act)
    r3 = out(server.click(800, 434.5))
    assert r3["ok"] is True
    assert len(isolated_home.events) > events_after_r1


# =============================================================================================
# Finding 1: Carry-over dialog guard (two-stage / late dialogs never lost)
# =============================================================================================

def _two_stage_sheet(monkeypatch, sheet_at=None, title="Replace existing file?", clock=None):
    """immediate pixel change at click, late AXSheet either
    event-driven via `st['arm']()` (default when sheet_at is None) or timed via `clock`."""
    app_el, win_list = _patch_dict_ax(monkeypatch)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])
    img_a, img_b = _img(), _img(box=[40, 40, 160, 120])
    now_fn = (clock.monotonic if clock is not None else server.time.monotonic)
    st = {"t": None, "added": False, "armed": False, "im": img_a}
    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": title,
        "AXModal": True, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    orig_get = ax.get

    def arm():
        st["armed"] = True

    st["arm"] = arm

    def get(el, attr):
        if not st["added"]:
            if st["armed"]:
                st["added"] = True
                win_list[0]["AXChildren"].append(sheet)
            elif sheet_at is not None and st["t"] is not None and now_fn() - st["t"] >= sheet_at:
                st["added"] = True
                win_list[0]["AXChildren"].append(sheet)
        return orig_get(el, attr)

    monkeypatch.setattr(ax, "get", get)
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(st["im"]) if wid else None)
    orig_click = inputs.click

    def click(*a, **k):
        r = orig_click(*a, **k)
        st["im"] = img_b
        if st["t"] is None:
            st["t"] = now_fn()
        return r

    monkeypatch.setattr(inputs, "click", click)
    return st, win_list, sheet


def test_f1_two_stage_sheet_refused_before_next_event_and_retry_succeeds(real_desk, isolated_home, monkeypatch):
    """must fail before Finding 1 fix, pass after.
    Keeps timed sheet_at=0.6s under vclock to prove early settle exits ~450 ms before the sheet."""
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    _two_stage_sheet(monkeypatch, sheet_at=0.60, title="Replace existing file?", clock=vc)

    t0 = vc.monotonic()
    r1 = out(server.click(800, 434.5))
    assert r1["ok"] is True
    assert r1["new_dialogs"] == []  # early settle exited after pixel highlight, ~450ms before sheet
    assert vc.monotonic() - t0 < 0.25
    events_after_k = len(isolated_home.events)

    vc.advance(0.55)  # model turn (>250 ms chain TTL, past 600 ms sheet arrival)

    # Step k+1 MUST refuse before any event is posted, naming the dialog neutrally
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*cause unknown.*Replace existing file\?.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == events_after_k, "refusal must happen before any event is posted"

    # Refusal must be audited like other refusals
    log = [json.loads(line) for line in (safety.home() / "actions.log").read_text().splitlines()]
    assert log[-1]["tool"] == "click"
    assert log[-1]["result"].startswith("refused:") and "Replace existing file?" in log[-1]["result"]

    # Retry after refusal goes through (e.g. caller now intentionally acts on the sheet)
    r3 = out(server.click(800, 434.5))
    assert r3["ok"] is True
    assert len(isolated_home.events) > events_after_k


def test_f1_chained_late_sheet_refused_before_event(real_desk, isolated_home, monkeypatch):
    """Same two-stage sheet arriving inside the <250 ms chain window: refused before event, not after."""
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    st, _win_list, _sheet = _two_stage_sheet(monkeypatch, title="Confirm Delete", clock=vc)

    r1 = out(server.click(800, 434.5))
    assert r1["new_dialogs"] == []
    events_after_k = len(isolated_home.events)

    # Event-driven: arm sheet while still well within the 250 ms chain TTL (50 ms elapsed)
    vc.advance(0.05)
    st["arm"]()

    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Confirm Delete.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == events_after_k

    # Retry succeeds
    r3 = out(server.click(800, 434.5))
    assert r3["ok"] is True
    assert len(isolated_home.events) > events_after_k


def test_f1_dialog_already_reported_by_step_k_not_refused_on_step_k_plus_1(real_desk, isolated_home, monkeypatch):
    """When step k already caught and reported the sheet, step k+1 must NOT refuse on the same sheet."""
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    btn = _make_ax_btn()
    app_el, win_list = _patch_dict_ax(monkeypatch)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])
    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Save Changes?",
        "AXModal": True, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    monkeypatch.setattr(ax, "press", lambda el: (win_list[0]["AXChildren"].append(sheet) or True, "ok"))
    ref = server.REFS.put(btn)

    r1 = out(server.press_element(ref=ref))
    assert len(r1["new_dialogs"]) == 1 and r1["new_dialogs"][0]["title"] == "Save Changes?"
    assert "ATTENTION" in r1

    # Step k+1 runs without refusal because step k already reported Save Changes?
    r2 = out(server.click(800, 434.5))
    assert r2["ok"] is True
    assert r2["new_dialogs"] == []


def test_f1_late_external_dialog_preserved_across_unlock_gap_and_takeover(real_desk, isolated_home, monkeypatch):
    """External dialog host caught by carry-over guard; unlock(), long gaps, and took_over keep/record it."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same))
    ext = {}
    monkeypatch.setattr(ax, "external_popup_snapshot", lambda **k: dict(ext))
    panel = {
        "ext|990999|8888": {
            "cg": True, "external_process": True, "pid": 990999,
            "owner": "openAndSavePanelService", "bundle_id": "com.apple.appkit.xpc.openAndSavePanelService",
            "title": "Save", "layer": 0, "frame": [-800.0, -800.0, 600.0, 400.0],
            "window_id": 8888, "overlaps_target": True, "is_dialog": True,
        }
    }

    # 1. External dialog appears after step 1 -> step 2 refused before event
    out(server.click(800, 434.5))
    events_before = len(isolated_home.events)
    ext.update(panel)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Save.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == events_before

    # 2. unlock() + relock preserves dialog state -> late panel still refused
    ext.clear()
    out(server.click(800, 434.5))
    server.unlock()
    server.lock()
    events_before = len(isolated_home.events)
    ext.update(panel)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Save.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == events_before

    # 3. Long gap (no TTL expiry) preserves dialog state -> late panel still refused
    ext.clear()
    out(server.click(800, 434.5))
    server._LAST_DIALOG_STATE[LR["pid"]]["t"] -= 3600.0
    events_before = len(isolated_home.events)
    ext.update(panel)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Save.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == events_before

    # 4. took_over on step k DOES store dialog state so a late panel after it is caught
    ext.clear()
    server.clear_snapshot_cache()
    calls = [0]

    def hi_takeover(start):
        calls[0] += 1
        return calls[0] >= 4  # 3 per_event checks (move/down/up) pass; #4 triggers in restore()

    orig_front = ax.frontmost_app

    def front_for_takeover():
        return LR if calls[0] == 4 else orig_front()

    monkeypatch.setattr(server, "_human_input_since", hi_takeover)
    monkeypatch.setattr(ax, "frontmost_app", front_for_takeover)
    r_to = out(server.click(800, 434.5))
    assert "focus_left_alone" in r_to
    assert LR["pid"] in server._LAST_DIALOG_STATE

    monkeypatch.setattr(server, "_human_input_since", lambda start: False)
    monkeypatch.setattr(ax, "frontmost_app", orig_front)
    events_before = len(isolated_home.events)
    ext.update(panel)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Save.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == events_before


# =============================================================================================
# Finding 3: Settle poll timing, AX drop after slow poll, cap budget, settle reporting
# =============================================================================================

def test_f3_slow_ax_poll_drops_ax_signals_and_stays_within_cap(real_desk, isolated_home, monkeypatch):
    """ax.window_sheet_count fake taking 0.3 s -> AX dropped after poll 1, exact cap."""
    vc = real_desk["vclock"]
    cap = 0.5
    monkeypatch.setenv("T3CU_SETTLE", str(cap))
    _patch_dict_ax(monkeypatch)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)

    ax_calls = [0]
    orig_wsc = ax.window_sheet_count

    def slow_wsc(pid):
        ax_calls[0] += 1
        vc.advance(0.30)
        return orig_wsc(pid)

    monkeypatch.setattr(ax, "window_sheet_count", slow_wsc)

    t0 = vc.monotonic()
    res = out(server.click(800, 434.5))
    elapsed = vc.monotonic() - t0

    assert res["ok"] is True and res["changed"] is False
    assert ax_calls[0] == 1, f"AX signal should drop after 1 slow poll, called {ax_calls[0]} times"
    assert elapsed == pytest.approx(cap, abs=0.01), f"settle overran cap ({cap}s): took {elapsed:.3f}s"
    assert "settle" in res
    s = res["settle"]
    assert s["ended"] == "cap"
    assert s["polls"] >= 1
    assert s["max_poll_ms"] == pytest.approx(300.0, abs=1.0)
    assert s["ms"] == pytest.approx(cap * 1000.0, abs=10.0)


def test_f3_slow_ax_poll_still_keeps_pixels_cg_and_external_signals(real_desk, isolated_home, monkeypatch):
    """After a slow poll drops AX signals, CG/external/pixel signals still run and detect changes."""
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    _patch_dict_ax(monkeypatch)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])
    img_a, img_b = _img(), _img(box=[40, 40, 160, 120])
    st = {"t": None}

    def cur_img():
        if st["t"] is not None and vc.monotonic() - st["t"] >= 0.34:
            return img_b
        return img_a

    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(cur_img()) if wid else None)
    orig_click = inputs.click
    monkeypatch.setattr(inputs, "click", lambda *a, **k: (orig_click(*a, **k), st.__setitem__("t", vc.monotonic()))[0])

    ax_calls = [0]
    orig_wsc = ax.window_sheet_count

    def slow_wsc(pid):
        ax_calls[0] += 1
        vc.advance(0.25)
        return orig_wsc(pid)

    monkeypatch.setattr(ax, "window_sheet_count", slow_wsc)

    t0 = vc.monotonic()
    res = out(server.click(800, 434.5))
    elapsed = vc.monotonic() - t0

    assert res["changed"] is True and "pixels" in res["change_evidence"]
    assert ax_calls[0] == 1
    assert res["settle"]["ended"] == "quiet"
    assert elapsed < 0.55, f"pixel signal should still finish early after AX dropped, took {elapsed:.3f}s"


def test_f3_slow_non_ax_poll_never_overruns_cap(real_desk, isolated_home, monkeypatch):
    """Don't start another poll when now + last_poll_s > deadline; sleep out the remainder."""
    vc = real_desk["vclock"]
    cap = 0.50
    monkeypatch.setenv("T3CU_SETTLE", str(cap))
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    orig_q = screen.window_fingerprint_quarter
    polls = [0]

    def slow_q(wid, frame=None):
        polls[0] += 1
        vc.advance(0.18)
        return orig_q(wid, frame)

    monkeypatch.setattr(screen, "window_fingerprint_quarter", slow_q)

    t0 = vc.monotonic()
    res = out(server.click(800, 434.5))
    elapsed = vc.monotonic() - t0

    assert res["changed"] is False
    # Exact 2 polls * 0.18s + 0.035s == 0.395s; starting a 3rd would hit 0.61s > cap -> sleeps remainder to cap
    assert polls[0] == 2, f"expected exact 2 polls before sleeping remainder, ran {polls[0]}"
    assert elapsed == pytest.approx(cap, abs=0.01), f"slow non-AX poll overran cap ({cap}s): took {elapsed:.3f}s"
    assert res["settle"]["ended"] == "cap"


def test_f3_settle_timing_reported_for_all_modes(real_desk, isolated_home, monkeypatch):
    """result['settle'] always reports ms, polls, max_poll_ms, ended in {quiet, cap, ax_verified, fixed}."""
    field = _make_ax_field("old")
    _patch_dict_ax(monkeypatch, field=field)
    monkeypatch.setattr(ax, "set_value", lambda el, v: (el.__setitem__("AXValue", str(v)) or True, "ok"))
    img_a, img_b = _img(), _img(box=[40, 40, 160, 120])
    cur = {"im": img_a}
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(cur["im"]) if wid else None)
    ref = server.REFS.put(field)

    # 1. ax_verified
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    r_ax = out(server.set_value("v1", ref=ref))
    assert r_ax["settle"]["ended"] == "ax_verified"
    assert r_ax["settle"]["polls"] == 0 and r_ax["settle"]["ms"] == 0.0 and r_ax["settle"]["max_poll_ms"] == 0.0

    # 2. fixed (explicit settle >= 0)
    r_fix = out(server.click(800, 434.5, settle=0.05))
    assert r_fix["settle"]["ended"] == "fixed"
    assert r_fix["settle"]["polls"] == 0 and r_fix["settle"]["ms"] >= 40.0

    # 3. cap (no change)
    monkeypatch.setenv("T3CU_SETTLE", "0.15")
    r_cap = out(server.click(800, 434.5))
    assert r_cap["settle"]["ended"] == "cap"
    assert r_cap["settle"]["polls"] >= 1 and r_cap["settle"]["ms"] >= 130.0

    # 4. quiet (pixel change)
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    orig_click = inputs.click
    monkeypatch.setattr(inputs, "click", lambda *a, **k: (orig_click(*a, **k), cur.__setitem__("im", img_b))[0])
    r_q = out(server.click(800, 434.5))
    assert r_q["settle"]["ended"] == "quiet"
    assert r_q["settle"]["polls"] >= 2 and r_q["settle"]["max_poll_ms"] >= 0.0 and r_q["settle"]["ms"] >= 100.0


def test_e_snapshot_chain_cleared_on_unlock_and_skipped_in_foreground(real_desk, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    counts = {"fp": 0}
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: (counts.__setitem__("fp", counts["fp"] + 1) or fp(same)))

    out(server.click(800, 434.5))
    assert counts["fp"] == 2
    server.unlock()
    out(server.click(800, 434.5))
    assert counts["fp"] == 4  # unlock cleared the chain

    # Foreground mode never chains
    real_desk["under"] = LR
    out(server.click(800, 434.5, mode="foreground"))
    assert counts["fp"] == 6


# =============================================================================================
# Finding 5: Chained snapshot age reporting and no false changed:true from between-call changes
# =============================================================================================

def test_f5_chained_result_reports_before_snapshot_age_ms(real_desk, isolated_home, monkeypatch):
    """Finding 5: chained calls report before_snapshot={chained: True, age_ms: N}; fresh calls chained: False."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same))

    r1 = out(server.click(800, 434.5))
    assert r1["before_snapshot"] == {"chained": False}

    real_desk["vclock"].advance(0.05)
    r2 = out(server.click(800, 434.5))
    assert r2["before_snapshot"]["chained"] is True
    assert r2["before_snapshot"]["age_ms"] == pytest.approx(50.0, abs=1.0)


def test_f5_between_call_non_dialog_window_drops_chain_no_false_changed_true(real_desk, isolated_home, monkeypatch):
    """Finding 5: a non-dialog window appearing in the <250 ms gap must drop the chain so a no-op
    step k+1 does not falsely report changed:true (keeping rule 9's WARNING intact)."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    img_a, img_b = _img(), _img(box=[40, 40, 160, 120])
    cur = {"im": img_a}
    snap = {}
    monkeypatch.setattr(ax, "window_snapshot", lambda pid: dict(snap))
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(cur["im"]))

    r1 = out(server.click(800, 434.5))
    assert r1["changed"] is False

    # Between step 1 and step 2 (<250 ms), a non-dialog window + repaint land in the target app
    snap["ax|AXWindow|AXStandardWindow|Inspector|(-500, -500, 300, 400)"] = {
        "role": "AXWindow", "subrole": "AXStandardWindow", "title": "Inspector",
        "modal": False, "is_dialog": False, "frame": [-500.0, -500.0, 300.0, 400.0],
    }
    cur["im"] = img_b

    # Step 2 is a background click that the app ignores (no-op)
    r2 = out(server.click(800, 434.5))
    assert r2["before_snapshot"] == {"chained": False}
    assert r2["changed"] is False
    assert r2["change_evidence"] == []
    assert "WARNING" in r2


# =============================================================================================
# Finding 6: Missing safety-key & signal tests (each must catch its mutation)
# =============================================================================================

def test_f6_e4_chain_invalidates_on_different_wid(real_desk, isolated_home, monkeypatch):
    """Mutation E4: different wid on the same pid must take a fresh snapshot pass."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    counts = {"fp": 0}
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: (counts.__setitem__("fp", counts["fp"] + 1) or fp(same)))
    cur_wid = [5358]
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: cur_wid[0])
    monkeypatch.setattr(ax, "main_window_id", lambda pid: cur_wid[0])

    out(server.click(800, 434.5, space="global", app="Lightroom"))
    assert counts["fp"] == 2

    cur_wid[0] = 5359  # different window of the same app (same pid, same frontmost)
    r2 = out(server.click(800, 434.5, space="global", app="Lightroom"))
    assert r2["before_snapshot"] == {"chained": False}
    assert counts["fp"] == 4


def test_f6_e5_chain_invalidates_on_different_pid(real_desk, isolated_home, monkeypatch):
    """Mutation E5: different pid (even with the same wid!) must take a fresh snapshot pass."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    NOTES = {"pid": 900222, "name": "Notes", "bundle_id": "com.apple.Notes"}
    apps = {LR["pid"]: LR, T3["pid"]: T3, NOTES["pid"]: NOTES}
    monkeypatch.setattr(ax, "app_info", lambda pid: apps.get(pid))
    monkeypatch.setattr(ax, "find_app", lambda n: next(a for a in apps.values() if n.lower() in a["name"].lower()))
    # Intentionally return the SAME wid for both pids so ONLY the pid check separates them
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: 5358)
    monkeypatch.setattr(ax, "main_window_id", lambda pid: 5358)
    same = _img()
    counts = {"fp": 0, "snap": 0}
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: (counts.__setitem__("fp", counts["fp"] + 1) or fp(same)))
    monkeypatch.setattr(ax, "window_snapshot",
                        lambda pid: (counts.__setitem__("snap", counts["snap"] + 1) or {}))

    out(server.click(800, 434.5, space="global", app="Lightroom"))
    assert counts == {"fp": 2, "snap": 2}

    r2 = out(server.click(800, 434.5, space="global", app="Notes"))
    assert r2["before_snapshot"] == {"chained": False}
    # Must short-circuit on pid before running the chained _win_sigs check (4 snaps, not 5)
    assert counts == {"fp": 4, "snap": 4}


def test_f6_e6_chain_not_stored_after_dialog_takeover_or_prior_main(real_desk, isolated_home, monkeypatch):
    """Mutation E6: chain must not be stored when step k reported a dialog, had took_over, or restored prior_main."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    counts = {"fp": 0}
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: (counts.__setitem__("fp", counts["fp"] + 1) or fp(same)))

    # 1. Step k reported a dialog
    snap = {}
    monkeypatch.setattr(ax, "window_snapshot", lambda pid: dict(snap))
    orig_click = inputs.click

    def click_opens_dialog(*a, **k):
        r = orig_click(*a, **k)
        snap["sheet|Main|Confirm|(-900, -900, 400, 180)"] = {
            "role": "AXSheet", "subrole": "AXDialog", "title": "Confirm",
            "modal": True, "is_dialog": True, "frame": [-900.0, -900.0, 400.0, 180.0],
        }
        return r

    monkeypatch.setattr(inputs, "click", click_opens_dialog)
    r1 = out(server.click(800, 434.5))
    assert len(r1["new_dialogs"]) == 1 and counts["fp"] == 2
    monkeypatch.setattr(inputs, "click", orig_click)
    r2 = out(server.click(800, 434.5))
    assert r2["before_snapshot"] == {"chained": False}
    assert counts["fp"] == 4

    # 2. Step k had took_over (trigger during restore("right after the action"), then front returns T3
    # before front_after so front_pid still matches T3 and ONLY `not took_over` blocks storing the chain)
    snap.clear()
    server.clear_snapshot_cache()
    counts["fp"] = 0
    hi_calls = [0]
    returned_lr = [False]

    def hi_on_4th(start):
        hi_calls[0] += 1
        return hi_calls[0] == 4

    orig_front = ax.frontmost_app

    def front_once_lr():
        if hi_calls[0] == 4 and not returned_lr[0]:
            returned_lr[0] = True
            return LR
        return orig_front()

    monkeypatch.setattr(server, "_human_input_since", hi_on_4th)
    monkeypatch.setattr(ax, "frontmost_app", front_once_lr)
    r_to = out(server.click(800, 434.5))
    assert "focus_left_alone" in r_to and r_to["frontmost_after"] == T3["name"] and counts["fp"] == 2
    monkeypatch.setattr(server, "_human_input_since", lambda start: False)
    monkeypatch.setattr(ax, "frontmost_app", orig_front)
    r_after_to = out(server.click(800, 434.5))
    assert r_after_to["before_snapshot"] == {"chained": False}
    assert counts["fp"] == 4

    # 3. Step k restored prior_main (kb_window had prior & tried=True on step k; step k+1 is a click)
    server.clear_snapshot_cache()
    counts["fp"] = 0
    monkeypatch.setattr(ax, "focus_window_in_app", lambda pid, wid, **k: {
        "focused": True, "tried": True, "was_focused": False, "prior": {"el": object(), "title": "Other"},
    })
    monkeypatch.setattr(ax, "restore_main_window", lambda el: True)
    r_kb = out(server.key("right", app="Lightroom"))
    assert r_kb.get("prior_window_restored") is True and counts["fp"] == 2
    r_after_kb = out(server.click(800, 434.5))
    assert r_after_kb["before_snapshot"] == {"chained": False}
    assert counts["fp"] == 4


def test_f6_e7_chain_skipped_across_idle_wait_and_kb_raise(real_desk, isolated_home, monkeypatch):
    """Mutation E7: never chain when idle wait ran (target frontmost) or when kb_window tried a raise."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    counts = {"fp": 0}
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: (counts.__setitem__("fp", counts["fp"] + 1) or fp(same)))

    # 1. idle is not None: target LR is frontmost on both step 1 and step 2 so front_pid matches;
    # only `idle is None` prevents chaining!
    real_desk["front"] = LR
    out(server.click(800, 434.5))
    assert counts["fp"] == 2
    r_idle = out(server.click(800, 434.5))
    assert r_idle["before_snapshot"] == {"chained": False}
    assert counts["fp"] == 4

    # 2. kb_window["tried"] is True on step 2 (front is T3, idle is None, pid/wid/front_pid all match)
    real_desk["front"] = T3
    server.clear_snapshot_cache()
    counts["fp"] = 0
    out(server.click(800, 434.5))
    assert counts["fp"] == 2
    monkeypatch.setattr(ax, "focus_window_in_app", lambda pid, wid, **k: {
        "focused": True, "tried": True, "was_focused": False,
    })
    r_kb = out(server.key("right", app="Lightroom"))
    assert r_kb["before_snapshot"] == {"chained": False}
    assert counts["fp"] == 4


def test_f6_e8_chain_cleared_on_refusal_in_between(real_desk, isolated_home, monkeypatch):
    """Mutation E8: a refused call between step 1 and step 2 clears the snapshot chain."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    counts = {"fp": 0}
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: (counts.__setitem__("fp", counts["fp"] + 1) or fp(same)))

    out(server.click(800, 434.5))
    assert counts["fp"] == 2

    # Refused call in between (<250ms)
    (safety.home() / "STOP").write_text("stop")
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.click(800, 434.5)
    (safety.home() / "STOP").unlink()

    r2 = out(server.click(800, 434.5))
    assert r2["before_snapshot"] == {"chained": False}
    assert counts["fp"] == 4


def test_f6_e9_chain_does_not_reuse_text_state_for_different_element(real_desk, isolated_home, monkeypatch):
    """Mutation E9: chaining between two different text elements must read fresh text_state for element 2."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    field1 = _make_ax_field("alpha")
    field2 = _make_ax_field("beta")
    field2["AXTitle"] = "Keywords"
    _patch_dict_ax(monkeypatch, field=field1)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    monkeypatch.setattr(ax, "set_value", lambda el, v: (el.__setitem__("AXValue", str(v)) or True, "ok"))
    ref1 = server.REFS.put(field1)
    ref2 = server.REFS.put(field2)

    # Step 1 edits field1 ("alpha" -> "alpha2"); chain holds field1's text state
    r1 = out(server.set_value("alpha2", ref=ref1))
    assert r1["changed"] is True

    # Step 2 (<250ms, same pid/wid/front) writes field2's ALREADY-CURRENT value "beta" (a no-op!).
    # If chain reused field1's tx ("alpha2") for field2, step 2 would falsely report changed=True!
    r2 = out(server.set_value("beta", ref=ref2))
    assert r2["before_snapshot"]["chained"] is True
    assert r2["changed"] is False and r2["change_evidence"] == []


def test_f6_a7_front_app_signal_ends_settle_early_and_restores_focus(real_desk, isolated_home, monkeypatch):
    """Mutation A7: target taking frontmost with no pixel or AX change ends settle early (<0.5s at cap 0.8)
    and restores focus to the human's app."""
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    st = {"t_act": None, "stole": False}

    def front():
        if st["t_act"] is not None and not st["stole"] and vc.monotonic() - st["t_act"] >= 0.06:
            st["stole"] = True
            real_desk["front"] = LR
        return real_desk["front"]

    monkeypatch.setattr(ax, "frontmost_app", front)
    orig_key = inputs.key

    def do_key(*a, **k):
        r = orig_key(*a, **k)
        st["t_act"] = vc.monotonic()
        return r

    monkeypatch.setattr(inputs, "key", do_key)

    t0 = vc.monotonic()
    res = out(server.key("left", app="Lightroom"))
    elapsed = vc.monotonic() - t0

    assert elapsed < 0.25, f"front-app signal should end settle early (<0.25s), took {elapsed:.3f}s"
    assert res["settle"]["ended"] == "quiet"
    assert res["focus_restored"][-1]["when"].startswith("after settle")
    assert real_desk["front"] == T3


def test_f6_real_window_snapshot_no_change_waits_full_cap(real_desk, isolated_home, monkeypatch):
    """real ax.window_snapshot + window_sheet_count signature path
    must keep the full-cap wait on a no-change action (signatures match)."""
    vc = real_desk["vclock"]
    monkeypatch.setenv("T3CU_SETTLE", "0.35")
    _patch_dict_ax(monkeypatch)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)

    t0 = vc.monotonic()
    res = out(server.click(800, 434.5))
    elapsed = vc.monotonic() - t0

    assert res["changed"] is False
    assert res["settle"]["ended"] == "cap"
    assert elapsed == pytest.approx(0.35, abs=0.01)


def test_f6_reduce_then_L_matches_L_then_reduce_pure():
    """downscaling RGB then converting to L matches L then reduce within <=3 grey levels."""
    import random
    from PIL import ImageChops
    rng = random.Random(1)
    im = Image.new("RGB", (401, 299))
    im.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(401 * 299)])
    a = screen.downscale_fingerprint(fp(im))["img"]
    b = im.reduce(4).convert("L")
    assert a.size == b.size
    assert ImageChops.difference(a, b).getextrema()[1] <= 3


# =============================================================================================
# Round-2 Finding A: Carry-over dialog memory must NOT be wiped by refusals, unlock, abort,
# TTL, foreground, or takeover; cold-start open dialog must refuse once.
# =============================================================================================

def _setup_late_sheet_r2(monkeypatch, title="Replace existing file?"):
    monkeypatch.setenv("T3CU_SETTLE", "0.8")
    st, _win_list, _sheet = _two_stage_sheet(monkeypatch, title=title)
    r1 = out(server.click(800, 434.5))
    assert r1["new_dialogs"] == []
    # Event-driven: arm sheet after step 1 returned and advance past chain TTL
    st["arm"]()
    if getattr(server.time, "_is_vclock", False):
        server.time.advance(0.30)


def test_r2_a_unrelated_refusal_on_other_app_preserves_dialog_memory(real_desk, isolated_home, monkeypatch):
    """Inverted probe P1: refusal on guarded app T3 Code must not wipe Lightroom's dialog memory."""
    _setup_late_sheet_r2(monkeypatch)
    n = len(isolated_home.events)
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.key("a", app="T3 Code")
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Replace existing file\?.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n


def test_r2_a_keyboard_without_app_refusal_preserves_dialog_memory(real_desk, isolated_home, monkeypatch):
    """Inverted probe P1b: missing-app refusal must not wipe Lightroom's dialog memory."""
    _setup_late_sheet_r2(monkeypatch)
    n = len(isolated_home.events)
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.key("return")
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Replace existing file\?.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n


def test_r2_a_long_gap_does_not_expire_dialog_memory(real_desk, isolated_home, monkeypatch):
    """Inverted probe P2: a >30 s (or 1 hour) model turn must not forget a late sheet."""
    _setup_late_sheet_r2(monkeypatch)
    assert LR["pid"] in server._LAST_DIALOG_STATE
    server._LAST_DIALOG_STATE[LR["pid"]]["t"] -= 3600.0
    n = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Replace existing file\?.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n


def test_r2_a_unlock_then_relock_preserves_dialog_memory(real_desk, isolated_home, monkeypatch):
    """Finding A: unlock() + lock() must not wipe dialog memory."""
    _setup_late_sheet_r2(monkeypatch)
    server.unlock()
    server.lock()
    n = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Replace existing file\?.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n


def test_r2_a_aborted_action_preserves_dialog_memory(real_desk, isolated_home, monkeypatch):
    """Finding A: an _Aborted action (STOP mid-burst) keeps prior dialog memory so a late sheet is caught."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    app_el, win_list = _patch_dict_ax(monkeypatch)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])
    # Step 1 records clean baseline
    out(server.click(800, 434.5))
    assert LR["pid"] in server._LAST_DIALOG_STATE

    # Step 2 aborts part-way (STOP written after first event)
    calls = [0]
    orig_stop = safety.check_stop

    def stop_mid_action():
        calls[0] += 1
        if calls[0] >= 3:  # entry check passes; per_event trips
            raise safety.Refused("STOP file present")
        return orig_stop()

    monkeypatch.setattr(safety, "check_stop", stop_mid_action)
    with pytest.raises(RuntimeError, match="STOPPED"):
        server.click(800, 434.5)
    monkeypatch.setattr(safety, "check_stop", orig_stop)
    assert LR["pid"] in server._LAST_DIALOG_STATE

    # Sheet lands before next action -> refused before event
    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Abort Late Sheet",
        "AXModal": True, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    win_list[0]["AXChildren"].append(sheet)
    n = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Abort Late Sheet.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n


def test_r2_a_foreground_action_stores_dialog_memory(real_desk, isolated_home, monkeypatch):
    """Finding A: foreground actions also store dialog memory so a late sheet is caught."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    monkeypatch.setenv("T3CU_IDLE_MIN", "0")
    monkeypatch.setattr(inputs, "wait_for_idle", lambda **k: {"idle": True, "waited": 0.0, "idle_seconds": 5.0})
    monkeypatch.setattr(server, "_foreground_prepare", lambda *a, **k: {"cursor_before": (10.0, 10.0)})
    monkeypatch.setattr(server, "_check_frontmost_is", lambda *a, **k: None)
    monkeypatch.setattr(server, "_check_under_point", lambda *a, **k: None)
    app_el, win_list = _patch_dict_ax(monkeypatch)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])

    server.clear_snapshot_cache()
    r1 = out(server.click(800, 434.5, mode="foreground"))
    assert r1["ok"] is True
    assert LR["pid"] in server._LAST_DIALOG_STATE

    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Late After Foreground",
        "AXModal": True, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    win_list[0]["AXChildren"].append(sheet)
    n = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Late After Foreground.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n


def test_r2_a_cold_start_open_dialog_refused_once_then_allowed(real_desk, isolated_home, monkeypatch):
    """Finding A item 5: with no prior dialog memory for pid, an already-open dialog refuses once,
    then records it so the agent can act on it."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    app_el, win_list = _patch_dict_ax(monkeypatch)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])
    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Preexisting Sheet",
        "AXModal": True, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    win_list[0]["AXChildren"].append(sheet)
    server.clear_snapshot_cache()
    assert LR["pid"] not in server._LAST_DIALOG_STATE

    n = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Preexisting Sheet.*Nothing was sent"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n

    # Now acknowledged; retry succeeds
    r2 = out(server.click(800, 434.5))
    assert r2["ok"] is True
    assert len(isolated_home.events) > n


def test_r2_a_dead_pid_pruned_and_capped_at_64(real_desk, isolated_home, monkeypatch):
    """Finding A: dead pids are pruned and _LAST_DIALOG_STATE is capped at 64 entries."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same))
    live_pids = {LR["pid"]} | set(range(800001, 800075))
    dead_pid = 899999
    orig_app_info = ax.app_info

    def fake_app_info(pid):
        if pid == dead_pid:
            return None
        if pid in live_pids:
            return orig_app_info(pid) or {"pid": pid, "name": f"App{pid}", "bundle_id": f"com.test.{pid}"}
        return orig_app_info(pid)

    monkeypatch.setattr(ax, "app_info", fake_app_info)
    # Part 1 (kills R2_A4): fewer than 64 entries so the cap CANNOT evict dead_pid — only dead-pid pruning can!
    server.clear_snapshot_cache()
    home_now = str(safety.home())
    server._LAST_DIALOG_STATE[dead_pid] = {"t": 0.0, "home": home_now, "dialog_counts": Counter()}
    server._LAST_DIALOG_STATE[800001] = {"t": 0.0, "home": home_now, "dialog_counts": Counter()}
    server._LAST_DIALOG_STATE[800002] = {"t": 0.0, "home": home_now, "dialog_counts": Counter()}

    out(server.click(800, 434.5))
    assert dead_pid not in server._LAST_DIALOG_STATE, "dead_pid must be pruned even with <64 entries"
    assert 800001 in server._LAST_DIALOG_STATE and 800002 in server._LAST_DIALOG_STATE
    assert LR["pid"] in server._LAST_DIALOG_STATE

    # Part 2 (kills R2_A5): >64 live entries capped at 64
    for p in range(800001, 800075):
        server._LAST_DIALOG_STATE[p] = {"t": 0.0, "home": home_now, "dialog_counts": Counter()}

    out(server.click(800, 434.5))
    assert LR["pid"] in server._LAST_DIALOG_STATE
    assert len(server._LAST_DIALOG_STATE) <= 64


def test_r3_a1_a2_already_reported_dialog_not_rerefused_after_unlock_or_refusal(real_desk, isolated_home, monkeypatch):
    """Kills R2_A1 and R2_A2: an already-reported dialog stays in _LAST_DIALOG_STATE and is NOT
    re-refused after unlock() or after an unrelated refusal in _act_inner."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    _app_el, win_list = _patch_dict_ax(monkeypatch)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])

    out(server.click(800, 434.5))  # clean baseline
    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Save Changes?",
        "AXModal": True, "AXChildren": [], "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    win_list[0]["AXChildren"].append(sheet)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Save Changes\?"):
        server.click(800, 434.5)  # reported once and recorded

    # R2_A1: unlock() must preserve _LAST_DIALOG_STATE so the next click is NOT re-refused
    out(server.unlock())
    assert LR["pid"] in server._LAST_DIALOG_STATE
    r1 = out(server.click(800, 434.5))
    assert r1["ok"] is True

    # R2_A2: unrelated refusal inside _act_inner (guarded app) must preserve _LAST_DIALOG_STATE
    with pytest.raises(RuntimeError, match="REFUSED:"):
        server.key("a", app="T3 Code")
    assert LR["pid"] in server._LAST_DIALOG_STATE
    r2 = out(server.click(800, 434.5))
    assert r2["ok"] is True


# =============================================================================================
# Round-2 Finding H: Dialog identity for carry-over guard must NOT include title/frame,
# so a progress sheet whose title or frame changes is refused ONCE, never forever.
# =============================================================================================

def test_r2_h_retitled_progress_sheet_not_refused_forever(real_desk, isolated_home, monkeypatch):
    """Inverted probe P3: a progress sheet titled 'Exporting k of 20' refuses once, then allows
    acting (e.g. pressing Cancel) even as its title and frame change on every subsequent call."""
    _setup_late_sheet_r2(monkeypatch, title="Exporting 1 of 20")
    n0 = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Exporting 1 of 20"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n0

    sheet = None
    for w in ax.app_element(LR["pid"])["AXWindows"]:
        for ch in w.get("AXChildren") or []:
            if ch.get("AXRole") == "AXSheet":
                sheet = ch
    assert sheet is not None

    for k in range(2, 5):
        sheet["AXTitle"] = f"Exporting {k} of 20"
        sheet["_frame"] = (-900.0 + k * 2, -900.0 + k * 2, 420.0, 180.0)  # animating/moving frame
        before_n = len(isolated_home.events)
        r = out(server.click(800, 434.5))
        assert r["ok"] is True
        assert len(isolated_home.events) > before_n


def test_r2_h_cg_dialog_retitled_and_moved_keeps_identity_and_second_sheet_still_caught(
    real_desk, isolated_home, monkeypatch
):
    """A dialog matched to a CG window id stays recognized across title/frame moves; a second
    sheet opening on the same parent IS still caught and refused."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    app_el, win_list = _patch_dict_ax(monkeypatch)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)

    cg_state = [
        {"window_id": 5358, "pid": LR["pid"], "owner": LR["name"], "name": "Lightroom",
         "layer": 0, "frame": [-1187.0, -1042.0, 1904.0, 1034.0], "on_screen": True, "alpha": 1.0},
    ]
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [
        w for w in cg_state if pid is None or w["pid"] == pid
    ])

    # Step 1 clean baseline
    out(server.click(800, 434.5))

    # Late AXDialog window with CG id 7701 appears
    dlg_ax = {
        "AXRole": "AXWindow", "AXSubrole": "AXDialog", "AXTitle": "Progress 10%",
        "AXModal": True, "AXChildren": [], "_frame": (-700.0, -700.0, 400.0, 200.0), "_pid": LR["pid"],
    }
    dlg_cg = {
        "window_id": 7701, "pid": LR["pid"], "owner": LR["name"], "name": "Progress 10%",
        "layer": 3, "frame": [-700.0, -700.0, 400.0, 200.0], "on_screen": True, "alpha": 1.0,
    }
    win_list.append(dlg_ax)
    cg_state.append(dlg_cg)

    n = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Progress 10%"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n

    # User moves dialog and its title updates to 50% -> same CG id 7701 -> NOT refused
    dlg_ax["AXTitle"] = "Progress 50%"
    dlg_ax["_frame"] = (-620.0, -650.0, 400.0, 200.0)
    dlg_cg["name"] = "Progress 50%"
    dlg_cg["frame"] = [-620.0, -650.0, 400.0, 200.0]
    r = out(server.click(800, 434.5))
    assert r["ok"] is True

    # Now a SECOND distinct sheet (no CG window) appears on parent -> count increases -> MUST refuse!
    sheet1 = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Sheet A",
        "AXModal": True, "AXChildren": [], "_frame": (-900.0, -900.0, 300.0, 150.0), "_pid": LR["pid"],
    }
    win_list[0]["AXChildren"].append(sheet1)
    n2 = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Sheet A"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n2

    # Second sheet on same parent (same fallback role/subrole/parent_window_id) -> count 2 > 1 -> MUST refuse!
    sheet2 = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Confirm Cancel?",
        "AXModal": True, "AXChildren": [], "_frame": (-880.0, -880.0, 260.0, 120.0), "_pid": LR["pid"],
    }
    win_list[0]["AXChildren"].append(sheet2)
    n3 = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Confirm Cancel\?"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n3


# =============================================================================================
# Round-3 Finding K: fallback dialog identity uses the AX element's own identity (el_hash:
# CFHash for real AXUIElementRef, id() for dict fakes), falling back to title if hash missing.
# =============================================================================================

def test_r3_k_fallback_identity_catches_same_kind_dialog_swap(real_desk, isolated_home, monkeypatch):
    """Inverted probe P8: sheet A (no CG match) is reported; A closes and a different sheet B
    of the same role/subrole on the same parent opens. B MUST be refused before any event."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    _app_el, win_list = _patch_dict_ax(monkeypatch)
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])

    def _sheet(title):
        return {
            "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": title, "AXModal": True,
            "AXChildren": [], "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
        }

    out(server.click(800, 434.5))  # clean baseline
    a = _sheet("Save As")
    win_list[0]["AXChildren"].append(a)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Save As"):
        server.click(800, 434.5)  # A: refused once, now acknowledged

    # Swap A for a different sheet B of the exact same role/subrole on the same parent
    win_list[0]["AXChildren"].remove(a)
    b = _sheet("Replace existing file?")
    win_list[0]["AXChildren"].append(b)
    n = len(isolated_home.events)
    with pytest.raises(RuntimeError, match=r"REFUSED:.*ATTENTION.*Replace existing file\?"):
        server.click(800, 434.5)
    assert len(isolated_home.events) == n

    # Same sheet B retitled/moved in place keeps its element identity -> NOT refused again
    b["AXTitle"] = "Replacing 1 of 1"
    b["_frame"] = (-890.0, -895.0, 420.0, 180.0)
    r = out(server.click(800, 434.5))
    assert r["ok"] is True and len(isolated_home.events) > n


def test_r3_k_no_el_hash_fallback_includes_title(real_desk, isolated_home, monkeypatch):
    """If a dialog record has neither CG window_id nor el_hash, fallback identity includes title
    so swapping one dialog for another with a different title is still caught."""
    snap_a = {
        "sheet|LR|Save As|None": {
            "role": "AXSheet", "subrole": "AXDialog", "title": "Save As",
            "frame": None, "modal": True, "is_dialog": True, "parent_window_id": 5358,
        }
    }
    snap_b = {
        "sheet|LR|Replace?|None": {
            "role": "AXSheet", "subrole": "AXDialog", "title": "Replace?",
            "frame": None, "modal": True, "is_dialog": True, "parent_window_id": 5358,
        }
    }
    server.clear_snapshot_cache()
    server._record_dialog_state(LR["pid"], snap_a, {})
    unreported, had_prev = server._unreported_dialogs(LR["pid"], snap_b, {})
    assert had_prev is True
    assert len(unreported) == 1 and unreported[0]["title"] == "Replace?"


def test_r3_k_real_ax_element_hash_uses_cfhash_and_is_stable():
    """Real AXUIElementRef instances that are CFEqual produce the exact same CFHash-based
    el_hash even though their Python wrapper object ids differ."""
    import os
    import CoreFoundation
    from ApplicationServices import AXUIElementCreateApplication

    e1 = AXUIElementCreateApplication(os.getpid())
    e2 = AXUIElementCreateApplication(os.getpid())
    assert id(e1) != id(e2)
    assert CoreFoundation.CFEqual(e1, e2)
    h1 = ax._element_hash(e1)
    h2 = ax._element_hash(e2)
    assert h1 == h2 == int(CoreFoundation.CFHash(e1))


# =============================================================================================
# Live Fix 1: Real macOS TextEdit document windows report AXSubrole='AXDialog' even though they
# are non-modal layer-0 standard windows with enabled Close/Minimize/FullScreen chrome and no
# default/cancel dialog buttons. Only real dialogs/sheets/alerts/panels should count as dialogs.
# =============================================================================================

def _real_captured_textedit_window(title="Untitled 36", frame=(-982.0, -1003.0, 586.0, 488.0),
                                   pid=77528, children=None):
    """Exact AX attributes captured live from TextEdit (com.apple.TextEdit) document window
    'Untitled 36' on macOS."""
    close_btn = {"AXRole": "AXButton", "AXSubrole": "AXCloseButton", "AXEnabled": True,
                 "AXTitle": "", "AXIdentifier": ""}
    min_btn = {"AXRole": "AXButton", "AXSubrole": "AXMinimizeButton", "AXEnabled": True,
               "AXTitle": "", "AXIdentifier": ""}
    fs_btn = {"AXRole": "AXButton", "AXSubrole": "AXFullScreenButton", "AXEnabled": True,
              "AXTitle": "", "AXIdentifier": ""}
    base_children = [
        {"AXRole": "AXScrollArea", "AXSubrole": "", "AXTitle": "", "AXIdentifier": "_NS:8", "AXChildren": []},
        {"AXRole": "AXGroup", "AXSubrole": "", "AXTitle": "", "AXIdentifier": "", "AXChildren": []},
        close_btn,
        fs_btn,
        min_btn,
        {"AXRole": "AXMenuButton", "AXSubrole": "", "AXTitle": "", "AXIdentifier": ""},
        {"AXRole": "AXStaticText", "AXSubrole": "", "AXTitle": "", "AXIdentifier": ""},
    ]
    if children:
        base_children.extend(children)
    return {
        "AXRole": "AXWindow",
        "AXSubrole": "AXDialog",
        "AXRoleDescription": "dialog",
        "AXTitle": title,
        "AXIdentifier": "_NS:31",
        "AXDocument": None,
        "AXModal": False,
        "AXMain": False,
        "AXFocused": False,
        "AXMinimized": False,
        "AXFullScreen": False,
        "AXDefaultButton": None,
        "AXCancelButton": None,
        "AXCloseButton": close_btn,
        "AXMinimizeButton": min_btn,
        "AXZoomButton": fs_btn,
        "AXFullScreenButton": fs_btn,
        "AXChildren": base_children,
        "_frame": frame,
        "_pid": pid,
    }


def test_live_fix1_real_textedit_axdialog_document_window_not_refused_cold_start(
    real_desk, isolated_home, monkeypatch
):
    """Real captured TextEdit document windows ('Untitled 35', 'Untitled 36') with
    AXSubrole='AXDialog', AXModal=False, no default/cancel buttons, enabled Close/Minimize/
    FullScreen buttons, and CG layer 0 must NOT be classified as dialogs or trigger a cold-start
    carry-over dialog refusal."""
    monkeypatch.setenv("T3CU_SETTLE", "0")
    te = {"pid": 77528, "name": "TextEdit", "bundle_id": "com.apple.TextEdit"}
    win35 = _real_captured_textedit_window("Untitled 35", (140.0, 180.0, 586.0, 488.0), pid=te["pid"])
    win36 = _real_captured_textedit_window("Untitled 36", (-982.0, -1003.0, 586.0, 488.0), pid=te["pid"])
    win_list = [win35, win36]
    app_el = {"AXRole": "AXApplication", "AXWindows": win_list, "AXFocusedWindow": win35}

    monkeypatch.setattr(ax, "find_app", lambda n: te if "textedit" in n.lower() else LR)
    monkeypatch.setattr(ax, "app_info", lambda p: te if p == te["pid"] else (LR if p == LR["pid"] else None))
    monkeypatch.setattr(ax, "app_element", lambda p: app_el)
    monkeypatch.setattr(ax, "get", lambda el, attr: el.get(attr) if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "frame", lambda el: el.get("_frame") if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [
        {"window_id": 19292, "pid": te["pid"], "owner": "TextEdit", "name": "Untitled 35",
         "layer": 0, "frame": [140.0, 180.0, 586.0, 488.0], "on_screen": True, "alpha": 1.0, "sharing": 1},
    ] if (pid is None or pid == te["pid"]) else [])
    monkeypatch.setattr(ax, "window_frame", lambda p, w: (140.0, 180.0, 586.0, 488.0))
    monkeypatch.setattr(ax, "window_title", lambda p, w: "Untitled 35")
    monkeypatch.setattr(ax, "focused_window_id", lambda p, on_screen_first=False: 19292)
    monkeypatch.setattr(ax, "main_window_id", lambda p: 19292)
    monkeypatch.setattr(ax, "focus_window_in_app", lambda *a, **k: {
        "focused": True, "title": "Untitled 35", "was_focused": True, "tried": False, "prior": None})
    same = _img()
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: fp(same) if wid else None)

    lw = ax.list_windows(te, include_cg=True)
    assert len(lw["windows"]) == 2
    assert all(w["subrole"] == "AXDialog" for w in lw["windows"])
    assert all(w["is_dialog"] is False for w in lw["windows"])

    snap = ax.window_snapshot(te["pid"])
    ax_recs = [v for k, v in snap.items() if k.startswith("ax|")]
    assert len(ax_recs) == 2
    assert all(r["is_dialog"] is False for r in ax_recs)
    # server._is_dialog must respect explicit is_dialog=False even when subrole=='AXDialog'
    assert all(server._is_dialog(r) is False for r in ax_recs)

    server.clear_snapshot_cache()
    unrep, had_prev = server._unreported_dialogs(te["pid"], snap, {})
    assert unrep == [] and had_prev is False

    # Cold-start key() on TextEdit must NOT refuse with ATTENTION
    n0 = len(isolated_home.events)
    res = out(server.key("right", app="TextEdit", window="19292"))
    assert res["ok"] is True
    assert res["new_dialogs"] == []
    assert len(isolated_home.events) > n0


def test_live_fix1_real_dialogs_sheets_alerts_modals_panels_still_refused(
    real_desk, isolated_home, monkeypatch
):
    """Safety preservation: sheets, modal dialogs, dialogs with default/cancel buttons,
    dialogs lacking enabled Close/Minimize/FullScreen chrome, raised-layer windows, and
    AXSystemDialog/AXFloatingWindow MUST still be classified is_dialog=True and refused cold-start."""
    te = {"pid": 77528, "name": "TextEdit", "bundle_id": "com.apple.TextEdit"}
    monkeypatch.setattr(ax, "app_element", lambda p: {"AXRole": "AXApplication", "AXWindows": cur_wins})
    monkeypatch.setattr(ax, "get", lambda el, attr: el.get(attr) if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "frame", lambda el: el.get("_frame") if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "window_snapshot", _REAL_WINDOW_SNAPSHOT)

    cur_cg = []
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: list(cur_cg))

    # 1. Real AXSheet attached to the TextEdit document window
    sheet = {"AXRole": "AXSheet", "AXSubrole": "", "AXTitle": "Save", "AXModal": False,
             "AXChildren": [], "_frame": (200.0, 220.0, 390.0, 318.0), "_pid": te["pid"]}
    cur_wins = [_real_captured_textedit_window("Untitled 36", children=[sheet])]
    snap = ax.window_snapshot(te["pid"])
    unrep, _ = server._unreported_dialogs(te["pid"], snap, {})
    assert len(unrep) == 1 and unrep[0]["role"] == "AXSheet"

    # 2. Modal AXDialog (even with all traffic-light buttons present & enabled)
    w_modal = _real_captured_textedit_window("Alert")
    w_modal["AXModal"] = True
    cur_wins = [w_modal]
    snap = ax.window_snapshot(te["pid"])
    assert any(r["is_dialog"] for r in snap.values())
    assert len(server._unreported_dialogs(te["pid"], snap, {})[0]) == 1

    # 3. Non-modal AXDialog with AXDefaultButton or AXCancelButton
    for btn_key in ("AXDefaultButton", "AXCancelButton"):
        w_btn = _real_captured_textedit_window("Export")
        w_btn[btn_key] = {"AXRole": "AXButton", "AXTitle": "OK", "AXEnabled": True}
        cur_wins = [w_btn]
        snap = ax.window_snapshot(te["pid"])
        assert len(server._unreported_dialogs(te["pid"], snap, {})[0]) == 1, f"{btn_key} must stay dialog"

    # 4. Non-modal AXDialog missing or having disabled Close / Minimize / FullScreen button
    for chrome_key in ("AXCloseButton", "AXMinimizeButton", "AXFullScreenButton"):
        w_missing = _real_captured_textedit_window("Preferences")
        w_missing[chrome_key] = None
        cur_wins = [w_missing]
        assert len(server._unreported_dialogs(te["pid"], ax.window_snapshot(te["pid"]), {})[0]) == 1
        w_disabled = _real_captured_textedit_window("Preferences")
        w_disabled[chrome_key] = {"AXRole": "AXButton", "AXEnabled": False}
        cur_wins = [w_disabled]
        assert len(server._unreported_dialogs(te["pid"], ax.window_snapshot(te["pid"]), {})[0]) == 1

    # 5. Raised CG layer (> 0) overrides standard chrome -> stays dialog
    w_raised = _real_captured_textedit_window("Floating Inspector", (140.0, 180.0, 586.0, 488.0))
    cur_wins = [w_raised]
    cur_cg[:] = [{"window_id": 19300, "pid": te["pid"], "owner": "TextEdit", "name": "Floating Inspector",
                  "layer": 3, "frame": [140.0, 180.0, 586.0, 488.0], "on_screen": True, "alpha": 1.0, "sharing": 1}]
    assert len(server._unreported_dialogs(te["pid"], ax.window_snapshot(te["pid"]), {})[0]) == 1
    cur_cg.clear()

    # 6. AXSystemDialog / AXFloatingWindow / AXSystemFloatingWindow always stay dialogs
    for sr in ("AXSystemDialog", "AXFloatingWindow", "AXSystemFloatingWindow"):
        w_sr = _real_captured_textedit_window("Panel")
        w_sr["AXSubrole"] = sr
        cur_wins = [w_sr]
        assert len(server._unreported_dialogs(te["pid"], ax.window_snapshot(te["pid"]), {})[0]) == 1


# =============================================================================================
# Live Fix 3: scratch_textedit must pick ONLY the document holding `mark` (and/or returned
# window id) and close ONLY that scratch document on exit without touching any pre-existing,
# launch-extra, or user-opened TextEdit document.
# =============================================================================================

def test_live_fix3_scratch_textedit_closes_launch_extra_doc_and_preserves_user_docs(monkeypatch):
    import re
    import sys
    from pathlib import Path
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import live_common

    # Simulate TextEdit having one pre-existing user doc ("UserNotes.rtf"), and on
    # `make new document` another document ("Untitled 35") appearing alongside the
    # requested doc ("Untitled 36") holding `mark`. Because an unrelated doc cannot be
    # distinguished from a user-created doc during sleep, ONLY "Untitled 36" may be closed.
    docs_state: dict[str, tuple[dict, dict, int]] = {
        "UserNotes.rtf": ({"title": "UserNotes.rtf"}, {"text": "important user notes"}, 1001),
    }
    closed_wids: list[int] = []
    closed_titles: list[str] = []
    osa_cmds: list[str] = []

    def fake_osa(script: str) -> str:
        osa_cmds.append(script)
        if "make new document" in script:
            m = re.search(r'text:("(?:[^"\\]|\\.)*")', script)
            assert m is not None
            text_val = json.loads(m.group(1))
            docs_state["Untitled 35"] = ({"title": "Untitled 35"}, {"text": ""}, 19292)
            docs_state["Untitled 36"] = ({"title": "Untitled 36"}, {"text": text_val}, 19291)
            return "id:19291\tname:Untitled 36"
        m_id = re.search(r"close \(every window whose id is (\d+)\) saving no", script)
        if m_id:
            wid = int(m_id.group(1))
            closed_wids.append(wid)
            for k, (_a, _area, w) in list(docs_state.items()):
                if w == wid:
                    docs_state.pop(k, None)
        elif "close (every window whose name is " in script:
            name = json.loads(script.split("whose name is ", 1)[1].split(") saving no", 1)[0])
            closed_titles.append(name)
            docs_state.pop(name, None)
        return ""

    monkeypatch.setattr(live_common, "osa", fake_osa)
    monkeypatch.setattr(live_common, "te_docs", lambda: dict(docs_state))
    monkeypatch.setattr(live_common, "_textedit_running", lambda: True)
    monkeypatch.setattr(live_common, "value", lambda area: area["text"])
    monkeypatch.setattr(live_common.time, "sleep", lambda _s: None)
    monkeypatch.setattr(live_common, "RESULTS", [])

    mark = "t3cu-speed-99999"
    with live_common.scratch_textedit(mark) as (title, area, wid):
        # Must pick the doc that actually holds `mark` and NEVER close unrelated docs
        assert title == "Untitled 36"
        assert wid == 19291
        assert mark in area["text"]
        assert "Untitled 35" in docs_state
        # Simulate user opening their own unrelated document during the run
        docs_state["UserOpenedDuringRun.rtf"] = (
            {"title": "UserOpenedDuringRun.rtf"}, {"text": "my own doc"}, 1002
        )

    # After exiting: ONLY the exact script-created doc ("Untitled 36" / wid 19291) is closed;
    # neither pre-existing, unrelated newly observed, nor user-opened docs were touched.
    assert closed_wids == [19291]
    assert closed_titles == []
    assert "Untitled 36" not in docs_state
    assert "Untitled 35" in docs_state
    assert "UserNotes.rtf" in docs_state
    assert "UserOpenedDuringRun.rtf" in docs_state
    cleanup_logs = [r for r in live_common.RESULTS if r["check"] == "cleanup_scratch_doc"]
    assert cleanup_logs and cleanup_logs[-1]["pass"] is True


# =============================================================================================
# Live Fix 4: find_app avoids scanning all ~195 NSWorkspace PIDs when CG owners already have
# an exact match, and uses a live-verified short-TTL PID hint for off-screen apps launched
# after server start (never returning a stale, exited, or PID-reused app).
# =============================================================================================

def test_live_fix4_find_app_short_circuits_nsworkspace_and_uses_live_verified_hint(monkeypatch):
    import types
    import Quartz as RQ

    class _RA:
        def __init__(self, pid, name, bid):
            self.p, self.n, self.b = pid, name, bid
        def processIdentifier(self): return self.p
        def localizedName(self): return self.n
        def bundleIdentifier(self): return self.b

    # 150 unrelated apps in frozen NSWorkspace (simulating macOS background agents/apps);
    # TextEdit (pid 77528) launched after process start and its window is on another Space
    # (present in allw, absent from onscreen and frozen ra_list).
    ra_list = [_RA(50000 + i, f"BgApp{i}", f"com.bg.app{i}") for i in range(150)]
    te_ra = _RA(77528, "TextEdit", "com.apple.TextEdit")
    live = {r.p: r for r in ra_list}
    live[77528] = te_ra
    onscreen: list[int] = []
    allw: list[int] = [77528]
    cg_calls: list[bool] = []
    app_info_pids: list[int] = []

    def fake_cg(opts, _):
        is_on = bool(opts & RQ.kCGWindowListOptionOnScreenOnly)
        cg_calls.append(is_on)
        src = onscreen if is_on else allw
        return [{"kCGWindowOwnerPID": p, "kCGWindowNumber": i + 1} for i, p in enumerate(src)]

    def fake_by_pid(p):
        app_info_pids.append(p)
        return live.get(p)

    fq = types.SimpleNamespace(
        kCGWindowListOptionOnScreenOnly=RQ.kCGWindowListOptionOnScreenOnly,
        kCGWindowListOptionAll=RQ.kCGWindowListOptionAll,
        kCGWindowListExcludeDesktopElements=RQ.kCGWindowListExcludeDesktopElements,
        kCGNullWindowID=0,
        CGWindowListCopyWindowInfo=fake_cg,
    )
    ws = types.SimpleNamespace(runningApplications=lambda: ra_list)
    fa = types.SimpleNamespace(
        NSWorkspace=types.SimpleNamespace(sharedWorkspace=lambda: ws),
        NSRunningApplication=types.SimpleNamespace(runningApplicationWithProcessIdentifier_=fake_by_pid),
    )
    monkeypatch.setattr(ax, "Quartz", fq)
    monkeypatch.setattr(ax, "AppKit", fa)
    if hasattr(ax, "_APP_PID_HINT"):
        ax._APP_PID_HINT.clear()

    # Call 1 (cold): must find TextEdit WITHOUT calling _app_info on the 150 NSWorkspace PIDs
    info1 = ax.find_app("TextEdit")
    assert info1["pid"] == 77528 and info1["bundle_id"] == "com.apple.TextEdit"
    assert len(app_info_pids) < 10, f"expected short-circuit, but called _app_info {len(app_info_pids)} times"

    # Call 2 (warm, within TTL): must NOT call kCGWindowListOptionAll (False), and MUST still
    # verify pid 77528 live via _app_info
    cg_calls.clear()
    app_info_pids.clear()
    info2 = ax.find_app("TextEdit")
    assert info2["pid"] == 77528
    assert False not in cg_calls, f"expected fast hint path without OptionAll, got cg_calls={cg_calls}"
    assert 77528 in app_info_pids

    # Safety: PID reuse (77528 is now Terminal!) must NEVER return Terminal for "TextEdit"
    live[77528] = _RA(77528, "Terminal", "com.apple.Terminal")
    allw[:] = [77528]
    with pytest.raises(ValueError, match="App not running"):
        ax.find_app("TextEdit")

    # Safety: app exit (77528 gone) must evict hint and raise ValueError
    live[77528] = te_ra
    ax.find_app("TextEdit")  # re-populate hint
    live.pop(77528)
    allw.clear()
    with pytest.raises(ValueError, match="App not running"):
        ax.find_app("TextEdit")


def test_live_fix4_find_elements_short_circuits_role_and_keeps_secure_guard(monkeypatch):
    """find_elements(role='AXTextArea') skips AXSubrole when AXRole already matches, while
    find_elements(text_q=...) still NEVER fetches AXValue on AXSecureTextField (by role or subrole)."""
    fetched: list[tuple[str, str]] = []
    ta = {"AXRole": "AXTextArea", "AXSubrole": "", "AXTitle": "Body", "AXChildren": []}
    sec_by_sub = {"AXRole": "AXTextField", "AXSubrole": "AXSecureTextField",
                  "AXTitle": "Password", "AXValue": "hunter2", "AXChildren": []}
    sec_by_role = {"AXRole": "AXSecureTextField", "AXSubrole": "",
                   "AXTitle": "PIN", "AXValue": "9999", "AXChildren": []}
    win = {"AXRole": "AXWindow", "AXTitle": "Doc", "AXChildren": [ta, sec_by_sub, sec_by_role]}

    def fake_get(el, attr):
        if el == "APP":
            return [win] if attr == "AXWindows" else None
        if isinstance(el, dict):
            if el in (sec_by_sub, sec_by_role) and attr == "AXValue":
                raise AssertionError("AXValue must NEVER be read on AXSecureTextField!")
            fetched.append((el.get("AXTitle", ""), attr))
            return el.get(attr)
        return None

    monkeypatch.setattr(ax, "find_app", lambda a: LR)
    monkeypatch.setattr(ax, "app_element", lambda pid: "APP")
    monkeypatch.setattr(ax, "get", fake_get)
    monkeypatch.setattr(ax, "frame", lambda el: (10, 10, 100, 30))
    monkeypatch.setattr(ax, "actions", lambda el: [])

    # Role match on AXTextArea: should only fetch AXSubrole inside element_record (1 time), NOT twice
    res = ax.find_elements(LR, role="AXTextArea")
    assert len(res["matches"]) == 1
    assert fetched.count(("Body", "AXSubrole")) == 1

    # text_q must never touch AXValue on either secure text field
    res_sec = ax.find_elements(LR, text_q="hunter2")
    assert res_sec["matches"] == []
    res_pin = ax.find_elements(LR, text_q="9999")
    assert res_pin["matches"] == []


def test_live_fix3_te_docs_matches_wid_by_title_when_frame_shifts(monkeypatch):
    """If CG and AX frames temporarily disagree right after AppleScript `set bounds`,
    live_common.te_docs falls back to matching the layer-0 CG window by exact title."""
    import sys
    from pathlib import Path
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import live_common

    te = {"pid": 77528, "name": "TextEdit", "bundle_id": "com.apple.TextEdit"}
    ta = {"AXRole": "AXTextArea", "AXChildren": []}
    win_el = {"AXRole": "AXWindow", "AXChildren": [ta]}
    monkeypatch.setattr(ax, "find_app", lambda n: te)
    monkeypatch.setattr(ax, "ax_windows", lambda pid: [
        {"el": win_el, "title": "Untitled 36", "frame": (140.0, 180.0, 600.0, 400.0)}
    ])
    monkeypatch.setattr(ax, "cg_windows", lambda pid, on_screen_only=False: [
        {"window_id": 19378, "pid": pid, "layer": 0, "name": "Untitled 36",
         "frame": [-982.0, -1003.0, 586.0, 488.0]}
    ])
    monkeypatch.setattr(ax, "get", lambda el, a: el.get(a) if isinstance(el, dict) else None)

    docs = live_common.te_docs()
    assert docs["Untitled 36"][2] == 19378


def test_live_fix1b_screencapture_full_display_backdrop_not_reported_as_dialog(monkeypatch):
    """Real captured macOS Screenshot (com.apple.screencaptureui) untitled full-display layer-24
    backdrop window [0, 0, 1496, 967] must not be treated as a modal dialog in
    external_popup_snapshot, while smaller/titled/other-layer Screenshot windows, empty displays,
    and other guarded apps' layer-24 windows MUST still be reported."""
    from conftest import REAL

    sc_info = {"pid": 59206, "name": "Screenshot", "bundle_id": "com.apple.screencaptureui"}
    other_info = {"pid": 59207, "name": "1Password", "bundle_id": "com.1password.1password"}
    displays = [(0.0, 0.0, 1496.0, 967.0)]

    backdrop = {
        "window_id": 14957, "pid": 59206, "owner": "Screenshot", "name": "",
        "layer": 24, "frame": [0.0, 0.0, 1496.0, 967.0], "on_screen": True, "alpha": 1.0, "sharing": 1,
    }
    small_hud = dict(backdrop, window_id=14958, frame=[300.0, 300.0, 420.0, 80.0])
    titled_win = dict(backdrop, window_id=14959, name="Screenshot Options")
    other_layer = dict(backdrop, window_id=14960, layer=8)
    other_app_win = dict(backdrop, window_id=14961, pid=59207, owner="1Password")

    infos = {59206: sc_info, 59207: other_info}
    cur_cg = [backdrop]
    cur_displays = list(displays)

    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: list(cur_cg))
    monkeypatch.setattr(ax, "_app_info", lambda p: infos.get(p))
    monkeypatch.setattr(ax, "display_rects", lambda: list(cur_displays))

    real_ext = REAL["external_popup_snapshot"]
    target = (140.0, 180.0, 600.0, 400.0)

    # Full-display untitled layer-24 backdrop from com.apple.screencaptureui -> skipped
    assert real_ext(exclude_pids=[77528], target_frame=target, front_pid=57457) == {}

    # Empty displays (cannot read display geometry) -> fail closed (still reported!)
    cur_displays.clear()
    assert len(real_ext(exclude_pids=[77528], target_frame=target, front_pid=57457)) == 1
    cur_displays[:] = displays

    # Smaller HUD, titled window, different layer, or different app -> ALL still reported!
    for w, label in (
        (small_hud, "small_hud"),
        (titled_win, "titled_win"),
        (other_layer, "other_layer"),
        (other_app_win, "other_app_win"),
    ):
        cur_cg[:] = [w]
        snap = real_ext(exclude_pids=[77528], target_frame=target, front_pid=57457)
        assert len(snap) == 1, f"{label} must still be reported as external popup"


def test_premerge_fix2a_is_screencapture_backdrop_rejects_titled_foreign_and_wrong_layer():
    """Direct unit test of ax.is_screencapture_backdrop (independent of external_popup_snapshot's
    pre-filter): titled windows (C1), foreign/missing bundles (C4), non-layer-24 windows (e.g. 25),
    non-full-display frames (C2), and empty display bounds (C3) must all return False."""
    displays = [(0.0, 0.0, 1496.0, 967.0)]
    sc_info = {"pid": 59206, "name": "Screenshot", "bundle_id": "com.apple.screencaptureui"}
    backdrop = {
        "window_id": 14957, "pid": 59206, "owner": "Screenshot", "name": "",
        "layer": 24, "frame": [0.0, 0.0, 1496.0, 967.0], "on_screen": True, "alpha": 1.0,
    }
    assert ax.is_screencapture_backdrop(backdrop, sc_info, displays) is True
    assert ax.is_screencapture_backdrop(dict(backdrop, name="Screenshot Options"), sc_info, displays) is False
    assert ax.is_screencapture_backdrop(
        backdrop, {"pid": 59207, "name": "1Password", "bundle_id": "com.1password.1password"}, displays
    ) is False
    assert ax.is_screencapture_backdrop(backdrop, None, displays) is False
    assert ax.is_screencapture_backdrop(dict(backdrop, layer=25), sc_info, displays) is False
    assert ax.is_screencapture_backdrop(dict(backdrop, layer=0), sc_info, displays) is False
    assert ax.is_screencapture_backdrop(
        dict(backdrop, frame=[300.0, 300.0, 420.0, 80.0]), sc_info, displays
    ) is False
    assert ax.is_screencapture_backdrop(backdrop, sc_info, []) is False
