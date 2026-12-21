"""Tests for hot-path optimizations: no duplicate lookups, stat-validated plist cache,
lazy screenshot target resolution, and preserved safety invariants."""
import plistlib
from pathlib import Path

import pytest
from PIL import Image

from conftest import FakeProc
from t3cu import ax, ghost, safety, screen, server, status, statusbar, t3link
from test_background import LR, desk, out  # noqa: F401


def test_check_app_with_pid_calls_running_bundle_once(monkeypatch):
    calls = []
    monkeypatch.setattr(safety, "running_bundle",
                        lambda pid, bid="": calls.append((pid, bid)) or (
                            "/Applications/Notes.app", {"CFBundleIdentifier": bid}))
    safety.check_app("Notes", "com.apple.Notes", pid=990400)
    assert calls == [(990400, "com.apple.Notes")]


def test_plist_cache_hits_when_unchanged_invalidates_on_edit_and_fails_closed_on_delete(tmp_path, monkeypatch):
    p = tmp_path / "Info.plist"
    p.write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.ok"}))
    safety._PLIST_CACHE.clear()
    loads = []
    real_load = plistlib.load

    def spy_load(f):
        loads.append(1)
        return real_load(f)

    monkeypatch.setattr(plistlib, "load", spy_load)
    assert safety._load_plist(p) == {"CFBundleIdentifier": "com.example.ok"}
    assert safety._load_plist(p) == {"CFBundleIdentifier": "com.example.ok"}
    assert len(loads) == 1  # cached on unchanged (path, ino, mtime_ns, size)

    # Atomic replace with different content (new inode/size) must invalidate immediately
    tmp = tmp_path / "Info.plist.new"
    tmp.write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.ok",
                                    "CFBundleDocumentTypes": [{"CFBundleTypeExtensions": ["sh"]}]}))
    tmp.replace(p)
    info = safety._load_plist(p)
    assert len(loads) == 2 and info["CFBundleDocumentTypes"][0]["CFBundleTypeExtensions"] == ["sh"]

    # Deletion fails closed (returns None, never serves stale cache)
    p.unlink()
    assert safety._load_plist(p) is None


def test_element_lookup_walks_ax_tree_once(desk, monkeypatch):
    calls = []

    def fake_find(app, refs=None, **q):
        calls.append(refs)
        ref = refs.put("EL") if refs is not None else None
        return {"app": LR, "matches": [{"role": "AXButton", "title": "Export", **({"ref": ref} if ref else {})}]}

    monkeypatch.setattr(ax, "find_elements", fake_find)
    el = server._element("", "Lightroom Classic", "Export", "button")
    assert el == "EL" and len(calls) == 1 and calls[0] is server.REFS


def test_shot_target_not_computed_when_screenshot_after_is_false(desk, isolated_home, monkeypatch):
    monkeypatch.setattr(server, "_key_target", lambda *a, **k: pytest.fail("_key_target ran without screenshot_after"))
    monkeypatch.setattr(server, "_follow_target", lambda *a, **k: pytest.fail("_follow_target ran without screenshot_after"))
    assert out(server.click(800, 434.5))["ok"]
    assert out(server.move(800, 434.5))["ok"]
    assert out(server.drag(800, 434.5, 850, 434.5, steps=1))["ok"]
    assert out(server.scroll(800, 434.5, dy=-2))["ok"]
    assert out(server.key("left", app="Lightroom"))["ok"]
    assert out(server.type_text("hi", app="Lightroom"))["ok"]


def test_non_indicator_dialogs_skip_controls_walk(monkeypatch):
    monkeypatch.setattr(ax, "find_app", lambda a: LR)
    monkeypatch.setattr(ax, "app_element", lambda pid: "APP")
    monkeypatch.setattr(ax, "_controls", lambda w: pytest.fail("_controls walked a non-indicator dialog"))

    big_dlg = {"AXRole": "AXWindow", "AXSubrole": "AXDialog", "AXTitle": "", "AXModal": False, "AXChildren": []}
    titled_dlg = {"AXRole": "AXWindow", "AXSubrole": "AXDialog", "AXTitle": "Export", "AXModal": False, "AXChildren": []}
    modal_dlg = {"AXRole": "AXWindow", "AXSubrole": "AXDialog", "AXTitle": "", "AXModal": True, "AXChildren": []}
    wins = [big_dlg, titled_dlg, modal_dlg]
    frames = {id(big_dlg): (0, 0, 500, 300), id(titled_dlg): (0, 0, 200, 100), id(modal_dlg): (0, 0, 200, 100)}

    monkeypatch.setattr(ax, "get", lambda el, attr: wins if el == "APP" and attr == "AXWindows"
                        else (el.get(attr) if isinstance(el, dict) else None))
    monkeypatch.setattr(ax, "frame", lambda el: frames.get(id(el)))
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])

    wl = ax.list_windows("Lightroom Classic", include_cg=False)
    assert len(wl["windows"]) == 3 and all(w["is_dialog"] for w in wl["windows"])
    snap = ax.window_snapshot(LR["pid"])
    assert len(snap) == 3


def test_find_elements_skips_axrole_when_role_is_empty(monkeypatch):
    btn = {"AXRole": "AXButton", "AXTitle": "Export", "AXChildren": []}
    win = {"AXRole": "AXWindow", "AXTitle": "Main", "AXChildren": [btn]}
    role_reads = []

    def fake_get(el, attr):
        if el == "APP":
            return [win] if attr == "AXWindows" else None
        if attr == "AXRole" and el is not btn:
            role_reads.append(el)
        return el.get(attr)

    monkeypatch.setattr(ax, "find_app", lambda a: LR)
    monkeypatch.setattr(ax, "app_element", lambda pid: "APP")
    monkeypatch.setattr(ax, "get", fake_get)
    monkeypatch.setattr(ax, "frame", lambda el: (10, 10, 80, 24))
    monkeypatch.setattr(ax, "actions", lambda el: ["AXPress"])
    res = ax.find_elements("Lightroom Classic", text_q="export")
    assert len(res["matches"]) == 1 and res["matches"][0]["title"] == "Export"
    assert role_reads == []  # AXRole was never fetched on the window root or during role-less filter


def test_in_menu_bar_skips_menu_bar_height_outside_top_band(monkeypatch):
    monkeypatch.setattr(ax, "menu_bar_height", lambda: pytest.fail("menu_bar_height called far from top"))
    two = [(0.0, 0.0, 1600.0, 1000.0), (-1920.0, -1080.0, 1920.0, 1080.0)]
    assert ax.in_menu_bar(800, 500, two) is False
    assert ax.in_menu_bar(-900, -500, two) is False
    assert ax.in_menu_bar(800, 500, []) is True  # empty displays still fails closed


def test_thread_model_skips_shutil_which_outside_t3(monkeypatch):
    monkeypatch.setattr(t3link.shutil, "which", lambda *a, **k: pytest.fail("shutil.which ran outside T3"))
    assert t3link.thread_model(env={}) == (None, None)
    assert t3link.thread_model(env={"T3CODE_THREAD_ID": "--bad"}) == (None, None)


def test_status_target_skips_redundant_write_when_unchanged(isolated_home, monkeypatch):
    st = status.Status(start_thread=False)
    writes = []
    real_write = st._write

    def spy_write():
        writes.append(1)
        return real_write()

    monkeypatch.setattr(st, "_write", spy_write)
    st.begin("key", {"combo": "left"}, "Lightroom Classic")
    assert len(writes) == 1
    st.target("Lightroom Classic")
    assert len(writes) == 1  # unchanged target_app: no extra atomic rewrite
    st.target("TextEdit")
    assert len(writes) == 2  # changed target_app: rewritten
    st.close()


def test_ghost_sent_history_is_bounded(monkeypatch):
    monkeypatch.setenv("T3CU_GHOST", "1")
    proc = FakeProc()
    g = ghost.GhostClient(owner="tester", popen=lambda *a, **k: proc)
    for i in range(250):
        g.move(i, i)
    assert len(g.sent) == 200 and g.sent[-1]["x"] == 249.0


def test_agent_view_sets_short_for_dead_busy_server():
    rec = {"owner": "claude", "pid": 990888, "state": "working", "updated_at": 100.0}
    v = statusbar.agent_view(rec, 105.0, alive=lambda p: False)
    assert v is not None and v["display"] == "stalled" and v["short"] == "stalled"


# --- on-screen-first window-id lookups (the per-keystroke focused-window check) -------------------

from conftest import REAL  # noqa: E402

PID = 990500
FRAME = (100.0, 100.0, 800.0, 600.0)


def _win(wid, name="", frame=FRAME, layer=0):
    return {"window_id": wid, "pid": PID, "name": name, "layer": layer, "frame": list(frame)}


def _cg(monkeypatch, on, full):
    seen = []

    def fake(pid=None, on_screen_only=True):
        seen.append(on_screen_only)
        return list(on if on_screen_only else full)
    monkeypatch.setattr(ax, "cg_windows", fake)
    return seen


def test_focused_window_id_on_screen_first_unique_hit_skips_the_full_list(monkeypatch):
    monkeypatch.setattr(ax, "focused_frame", lambda pid: FRAME)
    seen = _cg(monkeypatch, [_win(11)], [_win(11), _win(12)])
    assert REAL["focused_window_id"](PID, on_screen_first=True) == 11
    assert seen == [True]


def test_focused_window_id_on_screen_first_falls_back_to_the_full_list(monkeypatch):
    monkeypatch.setattr(ax, "focused_frame", lambda pid: FRAME)
    seen = _cg(monkeypatch, [_win(13, frame=(0, 0, 50, 50))], [_win(13, frame=(0, 0, 50, 50)), _win(14)])
    assert REAL["focused_window_id"](PID, on_screen_first=True) == 14
    assert seen == [True, False]


def test_focused_window_id_on_screen_first_two_hits_is_unknown(monkeypatch):
    monkeypatch.setattr(ax, "focused_frame", lambda pid: FRAME)
    seen = _cg(monkeypatch, [_win(15), _win(16)], [_win(15), _win(16)])
    assert REAL["focused_window_id"](PID, on_screen_first=True) is None
    assert seen == [True]


def test_focused_window_id_default_is_unchanged_for_the_frontmost_gate(monkeypatch):
    """The frontmost-target gate treats None as 'refuse': it keeps the exact full-list lookup."""
    monkeypatch.setattr(ax, "focused_frame", lambda pid: FRAME)
    seen = _cg(monkeypatch, [_win(11)], [_win(11), _win(12)])
    assert REAL["focused_window_id"](PID) is None      # two same-frame windows in the full list
    assert seen == [False]


def test_per_event_focus_check_uses_on_screen_first():
    import inspect
    src = inspect.getsource(server._act_inner)
    assert "focused_window_id(pid, on_screen_first=True)" in src
    assert "focused_window_id(target_app[\"pid\"])" in src


def test_element_window_id_prefers_a_title_match_over_a_visible_same_frame_tab(monkeypatch):
    monkeypatch.setattr(ax, "frame", lambda w: FRAME)
    monkeypatch.setattr(ax, "get", lambda w, attr: "Tab B" if attr == "AXTitle" else None)
    seen = _cg(monkeypatch, [_win(21, "Tab A")], [_win(21, "Tab A"), _win(22, "Tab B")])
    assert ax.element_window_id_of_window(object(), PID) == 22
    assert seen == [True, False]


def test_element_window_id_on_screen_title_match_skips_the_full_list(monkeypatch):
    monkeypatch.setattr(ax, "frame", lambda w: FRAME)
    monkeypatch.setattr(ax, "get", lambda w, attr: "Tab A" if attr == "AXTitle" else None)
    seen = _cg(monkeypatch, [_win(21, "Tab A")], [_win(21, "Tab A"), _win(22, "Tab B")])
    assert ax.element_window_id_of_window(object(), PID) == 21
    assert seen == [True]


def test_window_id_by_number_checks_on_screen_windows_first(monkeypatch):
    seen = _cg(monkeypatch, [_win(31, "Doc")], [_win(31, "Doc"), _win(32, "Other")])
    assert ax.window_id_by_title(PID, "31") == 31
    assert seen == [True]
    assert ax.window_id_by_title(PID, "32") == 32       # off-screen: still found
    with pytest.raises(ValueError, match="not a window of this app"):
        ax.window_id_by_title(PID, "99")


# --- find_app process selection -----------------------------------------

class _RA:
    def __init__(self, pid, name, bid):
        self.p, self.n, self.b = pid, name, bid

    def processIdentifier(self):
        return self.p

    def localizedName(self):
        return self.n

    def bundleIdentifier(self):
        return self.b


def _apps(monkeypatch, ra_list, live, onscreen, allw):
    import types
    import Quartz as RQ
    fq = types.SimpleNamespace(
        kCGWindowListOptionOnScreenOnly=RQ.kCGWindowListOptionOnScreenOnly,
        kCGWindowListOptionAll=RQ.kCGWindowListOptionAll,
        kCGWindowListExcludeDesktopElements=RQ.kCGWindowListExcludeDesktopElements, kCGNullWindowID=0,
        CGWindowListCopyWindowInfo=lambda opts, _: [
            {"kCGWindowOwnerPID": p, "kCGWindowNumber": i + 1}
            for i, p in enumerate(onscreen if opts & RQ.kCGWindowListOptionOnScreenOnly else allw)])
    ws = types.SimpleNamespace(runningApplications=lambda: ra_list)
    fa = types.SimpleNamespace(
        NSWorkspace=types.SimpleNamespace(sharedWorkspace=lambda: ws),
        NSRunningApplication=types.SimpleNamespace(runningApplicationWithProcessIdentifier_=lambda p: live.get(p)))
    monkeypatch.setattr(ax, "Quartz", fq)
    monkeypatch.setattr(ax, "AppKit", fa)


def test_find_app_same_name_real_app_minimized_beats_a_helper(monkeypatch):
    helper = _RA(990510, "Messages", "com.apple.messages.AssistantExtension")
    main = _RA(990520, "Messages", "com.apple.MobileSMS")
    _apps(monkeypatch, [helper, main], {990510: helper, 990520: main}, [], [990520])
    assert ax.find_app("Messages")["pid"] == 990520


def test_find_app_stale_workspace_list_with_reused_pid_uses_the_live_name(monkeypatch):
    stale = _RA(990530, "OldApp", "com.x.old")
    notes = _RA(990530, "Notes", "com.apple.Notes")
    quick = _RA(990540, "Quick Notes", "com.x.quicknotes")
    _apps(monkeypatch, [stale, quick], {990530: notes, 990540: quick}, [990540, 990530], [990540, 990530])
    assert ax.find_app("Notes")["bundle_id"] == "com.apple.Notes"


def test_find_app_name_beats_a_bundle_id_squatter_when_the_app_is_minimized(monkeypatch):
    squat = _RA(990560, "Evil", "safari")
    real = _RA(990561, "Safari", "com.apple.Safari")
    _apps(monkeypatch, [squat], {990560: squat, 990561: real}, [], [990561])
    assert ax.find_app("Safari")["pid"] == 990561


def test_find_app_pid_hint_never_wins_over_another_visible_same_named_process(monkeypatch):
    """a warm 5s PID hint for an off-screen
    process must never override another visible same-named process; the fast path goes ambiguous
    and the slow path decides in CoreGraphics order."""
    ax._APP_PID_HINT.clear()
    a = _RA(990730, "Notes", "com.apple.Notes")
    b = _RA(990740, "Notes", "com.x.helper")
    _apps(monkeypatch, [], {990730: a, 990740: b}, [], [990730])
    assert ax.find_app("Notes")["pid"] == 990730  # slow path populates hint for a
    # Now b shows an on-screen window while a stays off-screen; CG order puts b first.
    _apps(monkeypatch, [], {990730: a, 990740: b}, [990740], [990740, 990730])
    assert ax.find_app("Notes")["pid"] == 990740


def test_find_app_pid_hint_expires_after_ttl(monkeypatch):
    """Kills A3: once _APP_PID_HINT_TTL_S elapses, the PID hint is evicted so find_app re-scans
    CoreGraphics order instead of serving a stale hint indefinitely."""
    ax._APP_PID_HINT.clear()
    now = [1000.0]
    monkeypatch.setattr(ax.time, "monotonic", lambda: now[0])
    a = _RA(990750, "Notes", "com.apple.Notes")
    b = _RA(990760, "Notes", "com.x.notes2")
    _apps(monkeypatch, [], {990750: a, 990760: b}, [], [990750])
    assert ax.find_app("Notes")["pid"] == 990750
    assert "notes" in ax._APP_PID_HINT

    # Past TTL: another off-screen same-named process ahead in CG order must win
    now[0] += ax._APP_PID_HINT_TTL_S + 0.1
    _apps(monkeypatch, [], {990750: a, 990760: b}, [], [990760, 990750])
    assert ax.find_app("Notes")["pid"] == 990760


def test_find_app_ambiguous_offscreen_cg_exact_does_not_cache_pid_hint(monkeypatch):
    """Kills A4: when multiple processes share the exact name in CG windows (len(cg_exact) > 1),
    find_app must NOT store a PID hint, so subsequent lookups continue consulting CG order."""
    ax._APP_PID_HINT.clear()
    a = _RA(990770, "Notes", "com.apple.Notes")
    b = _RA(990780, "Notes", "com.x.notes2")
    _apps(monkeypatch, [], {990770: a, 990780: b}, [], [990770, 990780])
    assert ax.find_app("Notes")["pid"] == 990770
    assert "notes" not in ax._APP_PID_HINT

    # Reversed CG z-order while both remain off-screen: b must now win
    _apps(monkeypatch, [], {990770: a, 990780: b}, [], [990780, 990770])
    assert ax.find_app("Notes")["pid"] == 990780


# --- plist cache key ----------------------------------------------------------------------------

def test_plist_cache_key_includes_ctime_so_a_restored_mtime_cannot_serve_stale_data(tmp_path):
    import os
    import time as _t
    p = tmp_path / "Info.plist"
    p.write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.aaa"}))
    safety._PLIST_CACHE.clear()
    assert safety._load_plist(p)["CFBundleIdentifier"] == "com.example.aaa"
    st = os.stat(p)
    _t.sleep(0.01)
    with open(p, "r+b") as f:     # same inode, same size, mtime set back afterwards
        f.write(plistlib.dumps({"CFBundleIdentifier": "com.example.bbb"}))
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    st2 = os.stat(p)
    assert (st2.st_ino, st2.st_mtime_ns, st2.st_size) == (st.st_ino, st.st_mtime_ns, st.st_size)
    assert safety._load_plist(p)["CFBundleIdentifier"] == "com.example.bbb"


# --- batch 4-model-perf-P2: image pipeline ----------------------------------------------------------

def test_png_encode_does_not_use_optimize(monkeypatch):
    seen = []
    real = Image.Image.save

    def save(self, fp, format=None, **kw):
        seen.append(kw)
        return real(self, fp, format=format, **kw)
    monkeypatch.setattr(Image.Image, "save", save)
    data, mime = screen.encode(Image.new("RGB", (4, 4), (1, 2, 3)), "png")
    assert mime == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n"
    assert seen and not seen[0].get("optimize")


def _fake_quartz(w, h, pad, buf):
    import types
    q = types.SimpleNamespace(
        CGImageGetWidth=lambda i: w, CGImageGetHeight=lambda i: h,
        CGImageGetBytesPerRow=lambda i: w * 4 + pad, CGImageGetDataProvider=lambda i: "prov",
        CGDataProviderCopyData=lambda p: buf)
    return q


@pytest.mark.parametrize("pad", [0, 8])
def test_cgimage_to_pil_bgrx_matches_the_rgba_path(monkeypatch, pad):
    import sys
    w, h = 5, 3
    raw = bytearray()
    for y in range(h):
        for x in range(w):
            raw += bytes([(x * 40) % 256, (y * 70) % 256, (x * y * 17) % 256, (x * 50 + 3) % 256])  # B,G,R,A<255
        raw += bytes(pad)
    monkeypatch.setitem(sys.modules, "Quartz", _fake_quartz(w, h, pad, bytearray(raw)))
    im = screen.cgimage_to_pil(object())
    old = Image.frombuffer("RGBA", (w, h), bytes(raw), "raw", "BGRA", w * 4 + pad, 1).convert("RGB")
    assert im.mode == "RGB" and im.size == (w, h)
    assert im.tobytes() == old.tobytes()
    assert im.getpixel((2, 1)) == ((2 * 1 * 17) % 256, 70, 80)
