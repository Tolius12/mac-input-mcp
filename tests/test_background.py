"""v2 background mode: routing, private event source, idle wait, window capture mapping,
ghost IPC, guard on the target app, change verdicts. Everything is mocked: no real events,
no real overlay (conftest sets T3CU_DRY_RUN=1 and T3CU_GHOST=0)."""
import json

import pytest
from PIL import Image

from conftest import FakeProc, fp
from t3cu import ax, ghost, inputs, safety, screen, server
from t3cu.coords import Space, SpaceRegistry

LR = {"pid": 902659, "name": "Lightroom Classic", "bundle_id": "com.adobe.LightroomClassicCC7"}
T3 = {"pid": 900111, "name": "T3 Code (Beta)", "bundle_id": "com.t3tools.t3code"}
LR_WIN = 5358


@pytest.fixture
def desk(monkeypatch):
    """T3 Code is frontmost (the human is in it); Lightroom sits behind it."""
    state = {"front": T3, "under": T3, "fp": [None, None], "activated": [], "idle": 10.0}
    apps = {LR["pid"]: LR, T3["pid"]: T3}
    monkeypatch.setattr(ax, "frontmost_app", lambda: state["front"])
    monkeypatch.setattr(ax, "app_at_point", lambda x, y: state["under"])
    monkeypatch.setattr(ax, "window_snapshot", lambda pid: {})
    monkeypatch.setattr(ax, "app_info", lambda pid: apps.get(pid))
    monkeypatch.setattr(ax, "find_app", lambda n: next(a for a in apps.values() if n.lower() in a["name"].lower()))
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: LR_WIN if pid == LR["pid"] else 77)
    monkeypatch.setattr(ax, "main_window_id", lambda pid: LR_WIN if pid == LR["pid"] else 77)

    def activate(pid):
        state["activated"].append(pid)
        state["front"] = apps[pid]
        return True
    monkeypatch.setattr(ax, "activate_pid", activate)
    fps = iter([])

    def fingerprint(wid, frame=None):
        nonlocal fps
        return next(fps, None)
    monkeypatch.setattr(screen, "window_fingerprint", fingerprint)

    def _set(a, b):
        nonlocal fps
        fps = iter([a, b])
    state["set_fps"] = _set
    # The idle clock: state["idle"] when the fixture was built, advancing with inputs.time
    # (as macOS's does when nobody touches the Mac). A test sets state["idle"] to model input.
    _t0 = inputs.time.monotonic()
    monkeypatch.setattr(inputs, "idle_seconds", lambda: state["idle"] + inputs.time.monotonic() - _t0)
    monkeypatch.setenv("T3CU_SETTLE", "0")
    if not getattr(server.time, "_is_vclock", False):
        monkeypatch.setattr(server.time, "sleep", lambda s: None)
    server.SPACES.__init__()
    # a background window capture of Lightroom: 1904x1034 pt window shown as 1600x869
    server.SPACES.add(Space(id="s1", target="window:Lightroom Classic", kind="window_capture",
                            origin_x=-1187, origin_y=-1042, width_pts=1904, height_pts=1034,
                            img_w=1600, img_h=869, window_id=LR_WIN, pid=LR["pid"]))
    return state


def out(content):
    return json.loads(content[0].text)


# --- mode routing --------------------------------------------------------------------------

def test_background_click_goes_to_target_pid_not_hid(desk, isolated_home):
    res = out(server.click(800, 434.5))
    rec = isolated_home
    assert res["mode"] == "background" and res["target_app"] == "Lightroom Classic"
    assert res["target_window_id"] == LR_WIN
    assert rec.events and set(rec.routes) == {("pid", LR["pid"], LR_WIN)}
    downs = [e for e in rec.events if e[0] == "mouse" and e[1] == "down"]
    gx, gy = -1187 + 800 * 1904 / 1600, -1042 + 434.5 * 1034 / 869
    assert downs[0][2:4] == (round(gx, 2), round(gy, 2))
    assert desk["activated"] == []          # never activated
    assert rec.shared["warps"] == []        # real cursor never touched
    assert res["frontmost_after"] == "T3 Code (Beta)"


def test_background_key_with_app_routes_to_pid(desk, isolated_home):
    server.SPACES.__init__()  # no screenshot: app= alone is enough
    res = out(server.key("right", app="Lightroom"))
    assert res["target_app"] == "Lightroom Classic"
    assert set(isolated_home.routes) == {("pid", LR["pid"], LR_WIN)}
    assert [e[2] for e in isolated_home.events] == [True, False]


def test_background_key_without_app_is_refused_even_after_a_window_screenshot(desk, isolated_home):
    # round 4: keys need an explicit app; a window screenshot is not a keyboard target
    with pytest.raises(RuntimeError, match="explicit target"):
        server.key("left")
    assert isolated_home.events == []


def test_foreground_uses_hid_waits_for_idle_and_restores(desk, isolated_home):
    desk["under"] = LR  # target window is clear at the point
    isolated_home.shared["cursor"] = (100.0, 200.0)
    res = out(server.click(10, 10, mode="foreground"))
    assert set(isolated_home.routes) == {"hid"}
    assert res["foreground"]["idle_wait"]["idle"] is True
    assert isolated_home.shared["warps"] == [(100.0, 200.0)]  # cursor put back
    assert res["foreground"]["cursor_restored"] is True


def test_foreground_key_activates_target_then_restores_front(desk, isolated_home):
    res = out(server.key("cmd+z", app="Lightroom", mode="foreground"))
    assert desk["activated"] == [LR["pid"], T3["pid"]]
    assert res["focus_restored"][0]["to"] == "T3 Code (Beta)"
    assert res["focus_restored"][0]["when"] == "right after the action"
    assert set(isolated_home.routes) == {"hid"}


def test_foreground_refuses_while_human_is_active(desk, isolated_home, monkeypatch):
    desk["under"] = LR  # target window is clear at the point
    desk["idle"] = 0.4
    monkeypatch.setenv("T3CU_IDLE_MAX", "0")
    with pytest.raises(RuntimeError, match="REFUSED: Foreground mode waits"):
        server.click(10, 10, mode="foreground")
    assert isolated_home.events == []
    rec = json.loads((safety.home() / "actions.log").read_text().splitlines()[-1])
    assert rec["result"].startswith("refused") and rec["mode"] == "foreground"


def test_bad_mode_rejected(desk, isolated_home):
    with pytest.raises(ValueError, match="mode"):
        server.click(1, 1, mode="sideways")
    assert isolated_home.events == []


def test_audit_records_mode(desk, isolated_home):
    server.key("right", app="Lightroom")
    rec = json.loads((safety.home() / "actions.log").read_text().splitlines()[-1])
    assert rec["mode"] == "background" and rec["target_app"] == "Lightroom Classic"
    assert rec["frontmost"] == "T3 Code (Beta)"


# --- guard checks the TARGET in background mode ----------------------------------------------

def test_background_allowed_while_t3_is_frontmost(desk, isolated_home):
    assert desk["front"] == T3
    assert out(server.click(5, 5))["ok"]


def test_background_refuses_t3_as_explicit_target(desk, isolated_home):
    with pytest.raises(RuntimeError, match="App guard"):
        server.key("a", app="T3 Code")
    assert isolated_home.events == []


def test_background_key_falling_back_to_frontmost_t3_refuses_with_hint(desk, isolated_home):
    server.SPACES.__init__()
    with pytest.raises(RuntimeError, match="pass app="):
        server.type_text("hello")
    assert isolated_home.events == []


def test_background_click_on_display_point_over_t3_refuses(desk, isolated_home):
    server.SPACES.__init__()
    server.SPACES.add(Space(id="s9", target="1", kind="display", origin_x=0, origin_y=0,
                            width_pts=1000, height_pts=500, img_w=1000, img_h=500))
    with pytest.raises(RuntimeError, match="App guard"):
        server.click(10, 10)
    assert isolated_home.events == []


# --- change verdicts ---------------------------------------------------------------------------

def test_unchanged_window_warns_and_says_read_back(desk, isolated_home):
    im = Image.new("RGB", (100, 80), (10, 10, 10))
    desk["set_fps"](fp(im), fp(im))
    res = out(server.click(5, 5))
    assert res["changed"] is False and res["change_evidence"] == []
    assert "read the state back" in res["WARNING"] and "never re-type" in res["WARNING"]


def test_changed_window_reports_true(desk, isolated_home):
    a = Image.new("RGB", (100, 80), (10, 10, 10))
    b = a.copy()
    b.paste((200, 200, 200), (0, 0, 50, 80))
    desk["set_fps"](fp(a), fp(b))
    res = out(server.click(5, 5))
    assert res["changed"] is True and res["change_evidence"] == ["pixels"] and "WARNING" not in res


# --- private event source and explicit flags ---------------------------------------------------

class FakeQuartz:
    """Records Quartz calls made by QuartzBackend/PidBackend."""
    kCGEventSourceStatePrivate = -1
    kCGHIDEventTap = 0
    kCGMouseEventClickState = 1
    kCGScrollEventUnitLine = 1
    kCGMouseEventWindowUnderMousePointer = 91
    kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent = 92
    kCGEventMouseMoved, kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGEventLeftMouseDragged = 5, 1, 2, 6
    kCGEventRightMouseDown, kCGEventRightMouseUp, kCGEventRightMouseDragged = 3, 4, 7
    kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGEventOtherMouseDragged = 25, 26, 27

    def __init__(self):
        self.calls = []
        self._n = 0

    def _ev(self, *info):
        self._n += 1
        return {"id": self._n, "info": info, "fields": {}, "flags": None}

    def CGEventSourceCreate(self, state):
        self.calls.append(("source", state))
        return "PRIVATE_SRC"

    def CGEventCreateKeyboardEvent(self, src, code, down):
        return self._ev("key", src, code, down)

    def CGEventCreateMouseEvent(self, src, etype, loc, button):
        return self._ev("mouse", src, etype, loc, button)

    def CGEventCreateScrollWheelEvent(self, src, unit, n, dy, dx):
        return self._ev("scroll", src, dy, dx)

    def CGEventSetFlags(self, ev, f):
        ev["flags"] = f

    def CGEventSetIntegerValueField(self, ev, field, v):
        ev["fields"][field] = v

    def CGEventSetLocation(self, ev, loc):
        ev["loc"] = loc

    def CGEventKeyboardSetUnicodeString(self, ev, n, s):
        ev["unicode"] = s

    def CGEventPostToPid(self, pid, ev):
        self.calls.append(("post_pid", pid, ev))

    def CGEventPost(self, tap, ev):
        self.calls.append(("post_hid", tap, ev))


def test_pid_backend_uses_private_source_and_explicit_flags():
    Q = FakeQuartz()
    b = inputs.PidBackend(902659, 5358, Quartz=Q)
    assert ("source", -1) in Q.calls
    inputs.key("right", backend=b)
    inputs.type_text("é", backend=b)
    inputs.click(10, 20, backend=b)
    posts = [c for c in Q.calls if c[0].startswith("post")]
    assert posts and all(c[0] == "post_pid" and c[1] == 902659 for c in posts)
    for _, _, ev in posts:
        assert ev["info"][1] == "PRIVATE_SRC"      # never the shared session source
        assert ev["flags"] is not None             # flags always set explicitly (0 included)
    keys = [ev for _, _, ev in posts if ev["info"][0] == "key" and "unicode" not in ev]
    assert keys and all(ev["flags"] == 0 for ev in keys)
    mice = [ev for _, _, ev in posts if ev["info"][0] == "mouse"]
    assert all(ev["fields"][91] == 5358 and ev["fields"][92] == 5358 for ev in mice)
    with pytest.raises(RuntimeError):
        b.warp(0, 0)


def test_pid_backend_scroll_carries_location():
    Q = FakeQuartz()
    inputs.scroll(-300, 40, -3, backend=inputs.PidBackend(1, None, Quartz=Q))
    scrolls = [c[2] for c in Q.calls if c[0] == "post_pid" and c[2]["info"][0] == "scroll"]
    assert scrolls[0]["loc"] == (-300, 40)


def test_hid_backend_posts_to_hid_tap():
    Q = FakeQuartz()
    inputs.key("a", backend=inputs.QuartzBackend(Quartz=Q))
    assert {c[0] for c in Q.calls if c[0].startswith("post")} == {"post_hid"}


def test_backend_for_routing():
    rec = inputs.RecordingBackend()
    inputs.set_backend(rec)
    assert inputs.backend_for("foreground") is rec
    bg = inputs.backend_for("background", 42, 7)
    assert bg.route == ("pid", 42, 7) and bg.events is rec.events
    with pytest.raises(ValueError):
        inputs.backend_for("background", None)
    with pytest.raises(ValueError):
        inputs.backend_for("upside-down", 1)


# --- idle wait -------------------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_wait_for_idle_returns_immediately_when_idle():
    c = Clock()
    r = inputs.wait_for_idle(3, 30, idle_fn=lambda: 5.0, sleep_fn=c.sleep, now_fn=c.now)
    assert r["idle"] and r["waited"] == 0


def test_wait_for_idle_waits_until_human_stops():
    c = Clock()
    stop_at = 4.0  # human stops typing at t=4
    idle = lambda: 0.0 if c.t < stop_at else c.t - stop_at
    r = inputs.wait_for_idle(3, 30, idle_fn=idle, sleep_fn=c.sleep, now_fn=c.now)
    assert r["idle"] and 7.0 <= r["waited"] <= 8.5


def test_wait_for_idle_gives_up_after_max_wait():
    c = Clock()
    r = inputs.wait_for_idle(3, 30, idle_fn=lambda: 0.1, sleep_fn=c.sleep, now_fn=c.now)
    assert r["idle"] is False and 30 <= r["waited"] <= 31.5


# --- window capture and coordinate mapping -----------------------------------------------------

def _win(wid, frame, layer=0, alpha=1.0, pid=902659):
    return {"window_id": wid, "pid": pid, "owner": "LR", "name": f"w{wid}", "layer": layer,
            "frame": list(frame), "on_screen": True, "alpha": alpha}


def test_pick_main_and_attached_skip_hidden_panels():
    main = _win(1, (-1187, -1042, 1904, 1034))
    sheet = _win(2, (-500, -900, 400, 200))
    hidden_panel = _win(3, (-862, -764, 324, 833), alpha=0.0)
    menu = _win(4, (600, -300, 300, 400), layer=101)
    elsewhere = _win(5, (3000, 0, 100, 100))
    front_to_back = [menu, sheet, hidden_panel, main, elsewhere]
    assert ax.pick_main_window(front_to_back)["window_id"] == 1
    assert ax.pick_main_window(front_to_back, ax_frame=(-500, -900, 400, 200))["window_id"] == 2
    parts = ax.attached_windows(front_to_back, main)
    assert [p["window_id"] for p in parts] == [1, 2, 4]  # back to front; hidden + far away dropped


def test_window_capture_mapping_and_compositing():
    """Main window 400x200 pt captured at 2x; a popup overlaps its right edge on a higher layer
    and extends the canvas; a same-layer panel hanging below is clipped."""
    main = _win(10, (100, -300, 400, 200))
    popup = _win(11, (450, -250, 100, 50), layer=101)
    panel = _win(12, (150, -150, 100, 200))
    colors = {10: (255, 0, 0), 11: (0, 0, 255), 12: (0, 255, 0)}

    def window_fn(target):
        assert target == "window:Lightroom Classic"
        return {"window_id": 10, "pid": 902659, "app": LR, "frame": main["frame"], "layer": 0,
                "title": "Library", "parts": [main, panel, popup]}

    def cap(wid):
        w = {10: main, 11: popup, 12: panel}[wid]
        return Image.new("RGB", (int(w["frame"][2] * 2), int(w["frame"][3] * 2)), colors[wid])

    reg = SpaceRegistry()
    img, sp = screen.take(reg, "window:Lightroom Classic", max_size=10000,
                          window_fn=window_fn, window_capture_fn=cap)
    assert sp.kind == "window_capture" and sp.window_id == 10 and sp.pid == 902659
    # canvas = main grown by the popup (x to 550), not by the panel (y stays <= -100)
    assert (sp.origin_x, sp.origin_y, sp.width_pts, sp.height_pts) == (100, -300, 450, 200)
    assert img.size == (900, 400)  # 2 px per point
    # pixels map back to global points through the space
    assert sp.to_global(0, 0) == (100, -300)
    assert sp.to_global(900, 400) == (550, -100)
    px = lambda gx, gy: img.getpixel(tuple(int(v) for v in sp.from_global(gx, gy)))
    assert px(200, -250) == (255, 0, 0)   # main
    assert px(520, -225) == (0, 0, 255)   # popup on top, outside main
    assert px(200, -120) == (0, 255, 0)   # panel inside main (clipped at main's bottom)


def test_click_on_window_capture_maps_to_global(desk, isolated_home):
    res = out(server.click(0, 0))
    assert res["global"] == [-1187.0, -1042.0]
    res = out(server.click(1600, 869))
    assert res["global"] == [717.0, -8.0]


# --- ghost cursor ------------------------------------------------------------------------------

def test_ghost_client_sends_json_lines():
    procs = []

    def popen(*a, **k):
        procs.append(FakeProc(*a, **k))
        return procs[-1]
    import os
    os.environ["T3CU_GHOST"] = "1"
    try:
        g = ghost.GhostClient(owner="claude", popen=popen, python="py")
        assert g.status().startswith("idle")
        assert g.move(10.04, -20) and g.click(10, -20, button="right") and g.hide()
    finally:
        os.environ["T3CU_GHOST"] = "0"
    assert len(procs) == 1  # one helper, started lazily, reused
    assert procs[0].args[:3] == ["py", "-m", "t3cu.ghost"] and procs[0].args[-1] == "claude"
    assert procs[0].lines() == [{"op": "move", "x": 10.0, "y": -20.0},
                                {"op": "click", "x": 10.0, "y": -20.0, "button": "right"},
                                {"op": "hide"}]
    assert g.status() == "hidden (claude; shows again on the next pointer action)"


def test_ghost_off_by_env_and_failed_start(monkeypatch):
    assert ghost.GhostClient(popen=lambda *a, **k: 1 / 0).status() == "off: disabled (T3CU_GHOST=0)"
    monkeypatch.setenv("T3CU_GHOST", "1")

    def boom(*a, **k):
        raise OSError("no window server")
    g = ghost.GhostClient(popen=boom)
    assert g.move(1, 1) is False and "failed to start" in g.status()
    dead = FakeProc()
    dead.returncode = 1
    g2 = ghost.GhostClient(popen=lambda *a, **k: dead)
    assert g2.move(1, 1) is True       # started (fake), then died
    assert g2.move(2, 2) is False and "exited" in g2.status()


def test_server_background_click_drives_ghost(desk, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_GHOST", "1")
    monkeypatch.setenv("T3CU_OWNER", "claude")  # the ghost follows safety.owner() on each action
    proc = FakeProc()
    server.GHOST = ghost.GhostClient(owner="claude", popen=lambda *a, **k: proc)
    res = out(server.click(800, 434.5, button="right"))
    msgs = proc.lines()
    assert [m["op"] for m in msgs] == ["move", "click"]
    assert (msgs[1]["x"], msgs[1]["y"], msgs[1]["button"]) == (round(res["global"][0], 1),
                                                               round(res["global"][1], 1), "right")
    assert res["ghost"] == "on (claude)"


def test_server_input_works_when_ghost_cannot_start(desk, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_GHOST", "1")

    def boom(*a, **k):
        raise OSError("nope")
    server.GHOST = ghost.GhostClient(popen=boom)
    res = out(server.click(5, 5))
    assert res["ok"] and res["ghost"].startswith("off: helper failed to start")
    assert any(e[1] == "down" for e in isolated_home.events if e[0] == "mouse")


def test_foreground_does_not_use_ghost(desk, isolated_home, monkeypatch):
    desk["under"] = LR  # target window is clear at the point
    monkeypatch.setenv("T3CU_GHOST", "1")
    proc = FakeProc()
    server.GHOST = ghost.GhostClient(popen=lambda *a, **k: proc)
    res = out(server.click(5, 5, mode="foreground"))
    assert proc.lines() == [] and "ghost" not in res


def test_ghost_pure_helpers():
    assert ghost.parse_message('{"op":"move","x":"1.5","y":2}') == {"op": "move", "x": 1.5, "y": 2.0}
    assert ghost.parse_message('{"op":"click","x":1}') is None
    assert ghost.parse_message("not json") is None
    assert ghost.parse_message('{"op":"explode"}') is None
    assert ghost.parse_message('{"op":"hide"}') == {"op": "hide"}
    assert ghost.ease(0) == 0 and ghost.ease(1) == 1 and ghost.ease(0.5) == pytest.approx(0.5)
    assert ghost.lerp_point((0, 0), (10, -10), 1.0) == (10, -10)
    assert ghost.color_for("claude") != ghost.color_for("codex")
    assert ghost.color_for("claude-2") == ghost.color_for("claude")
    assert ghost.color_for("someone") == ghost.color_for("someone")


# --- menus via AX (pure parts) -----------------------------------------------------------------

def test_menu_path_parsing():
    assert ax.split_menu_path("File > Export…") == ["File", "Export…"]
    assert ax.split_menu_path("Photo → Develop Settings > Reset") == ["Photo", "Develop Settings", "Reset"]
    with pytest.raises(ValueError):
        ax.split_menu_path("File")
    assert ax._menu_title_match("Export…", "export...")
    assert ax._menu_title_match("Export...", "Export")
    assert not ax._menu_title_match("Export with Preset", "Export")


# --- fixes from the feasibility run and the security review -------------------------------------

def test_foreground_click_refused_when_another_app_covers_the_point(desk, isolated_home):
    desk["under"] = T3  # Lightroom window is covered by T3 Code at that point
    with pytest.raises(RuntimeError, match="App guard|would land on"):
        server.click(10, 10, mode="foreground")
    assert isolated_home.events == []


def test_foreground_click_refused_when_point_belongs_to_other_allowed_app(desk, isolated_home):
    other = {"pid": 900999, "name": "Finder", "bundle_id": "com.apple.finder"}
    desk["under"] = other
    with pytest.raises(RuntimeError, match="would land on 'Finder'"):
        server.click(10, 10, mode="foreground")
    assert isolated_home.events == []


def test_foreground_key_refused_if_activation_did_not_take(desk, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "activate_pid", lambda pid: True)  # claims success, front stays T3
    with pytest.raises(RuntimeError, match="nothing was typed"):
        server.key("a", app="Lightroom", mode="foreground")
    assert isolated_home.events == []
    rec = json.loads((safety.home() / "actions.log").read_text().splitlines()[-1])
    assert rec["result"].startswith("refused")


def test_unknown_target_fails_closed(desk, isolated_home):
    server.SPACES.__init__()
    server.SPACES.add(Space(id="s9", target="1", kind="display", origin_x=0, origin_y=0,
                            width_pts=100, height_pts=100, img_w=100, img_h=100))
    desk["under"] = None
    for m in ("background", "foreground"):
        with pytest.raises(RuntimeError, match="REFUSED"):
            server.click(5, 5, mode=m)
    assert isolated_home.events == []
    with pytest.raises(safety.Refused, match="unknown"):
        safety.check_app("", "")


def test_overlay_windows_are_not_hit_targets(monkeypatch):
    ghost_win = dict(_win(1, (0, 0, 1496, 967), layer=25, pid=4242), sharing=0)
    lr_win = _win(2, (0, 0, 800, 600))
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True:
                        [w for w in (ghost_win, lr_win) if pid is None or w["pid"] == pid])
    monkeypatch.setattr(ax, "_app_info", lambda pid: {902659: LR, 4242: {"pid": 904242, "name": "python3", "bundle_id": ""}}[pid])
    monkeypatch.setattr(ax, "_IGNORED_PIDS_FN", lambda: {4242})   # the ghost helper's pid
    assert ax.app_at_point(100, 100)["name"] == "Lightroom Classic"
    assert ax.window_at_point(4242, 100, 100) is None
    assert ax.is_overlay(ghost_win) and not ax.is_overlay(lr_win)


def test_H1_only_the_ghost_pid_is_an_overlay(monkeypatch):
    """F3: a window that opts out of capture (sharing 0) or is transparent but is NOT the ghost
    still counts as under the point."""
    hidden = dict(_win(1, (0, 0, 1496, 967), layer=0, pid=4343), sharing=0)
    clear = dict(_win(3, (0, 0, 1496, 967), layer=0, pid=4444), alpha=0.0)
    monkeypatch.setattr(ax, "_IGNORED_PIDS_FN", lambda: {4242})
    assert not ax.is_overlay(hidden) and not ax.is_overlay(clear)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True:
                        [w for w in (hidden, _win(2, (0, 0, 800, 600))) if pid is None or w["pid"] == pid])
    monkeypatch.setattr(ax, "_app_info", lambda pid: {"pid": pid, "name": f"p{pid}", "bundle_id": "x.y"})
    assert ax.app_at_point(100, 100)["pid"] == 4343


def test_other_apps_new_windows_do_not_count_as_change(desk, isolated_home, monkeypatch):
    im = Image.new("RGB", (100, 80), (10, 10, 10))
    desk["set_fps"](fp(im), fp(im))
    snaps = {"n": 0}

    def snap(pid):
        snaps["n"] += 1
        if pid == T3["pid"] and snaps["n"] > 2:  # the human opens a window in T3 Code meanwhile
            return {"cg|1": {"cg": True, "title": "x", "layer": 0, "frame": [0, 0, 10, 10],
                             "window_id": 1, "is_dialog": False}}
        return {}
    monkeypatch.setattr(ax, "window_snapshot", snap)
    res = out(server.click(5, 5))
    assert res["changed"] is False and "WARNING" in res
