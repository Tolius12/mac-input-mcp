"""Round-2 fixes (Neon's cross-review): lock identity + atomicity, window targeting for keys,
compositing without sibling documents, automatic focus restore, activate_app idle gate and
path guard, change detection (AX text + caret-proof pixels), disabled AX items, new
focused_element/select_text tools, ghost idle redraw. All mocked: no real events."""
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from conftest import FOREIGN_PID, REAL
from t3cu import ax, ghost, inputs, safety, screen, server
from t3cu.coords import Space

TE = {"pid": 900500, "name": "TextEdit", "bundle_id": "com.apple.TextEdit"}
T3 = {"pid": 900111, "name": "T3 Code (Beta)", "bundle_id": "com.t3tools.t3code"}
DOC_A, DOC_B = 9001, 9002


def out(content):
    return json.loads(content[0].text)


@pytest.fixture
def te(monkeypatch):
    """T3 Code frontmost; TextEdit behind it with two documents, B focused."""
    state = {"front": T3, "activated": [], "events": [], "idle": 10.0, "focused_doc": DOC_B,
             "raise_works": True, "steal_on_act": False, "text": [None, None], "fps": []}
    apps = {TE["pid"]: TE, T3["pid"]: T3}
    monkeypatch.setattr(ax, "frontmost_app", lambda: state["front"])
    monkeypatch.setattr(ax, "app_info", lambda pid: apps.get(pid))
    monkeypatch.setattr(ax, "find_app", lambda n: next(a for a in apps.values() if n.lower() in a["name"].lower()))
    monkeypatch.setattr(ax, "app_at_point", lambda x, y: TE)
    monkeypatch.setattr(ax, "window_snapshot", lambda pid: {})
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: DOC_A)
    monkeypatch.setattr(ax, "main_window_id", lambda pid: state["focused_doc"])
    titles = {DOC_A: "t3cu-A", DOC_B: "t3cu-B"}
    monkeypatch.setattr(ax, "window_title", lambda pid, wid: titles.get(wid))
    monkeypatch.setattr(ax, "normal_window_count", lambda pid: 2)

    def by_title(pid, q):
        hits = [w for w, t in titles.items() if q.lower() in t.lower()]
        if len(hits) != 1:
            raise ValueError(f"No window titled like '{q}'.")
        return hits[0]
    monkeypatch.setattr(ax, "window_id_by_title", by_title)

    def focus(pid, wid, **k):
        state["events"].append(("focus", wid))
        if state["focused_doc"] == wid:
            return {"focused": True, "was_focused": True, "tried": False, "title": titles[wid]}
        if state["raise_works"]:
            state["focused_doc"] = wid
            return {"focused": True, "was_focused": False, "tried": True, "title": titles[wid]}
        return {"focused": False, "tried": True, "title": titles[wid]}
    monkeypatch.setattr(ax, "focus_window_in_app", focus)

    def activate(pid):
        state["events"].append(("activate", pid))
        state["activated"].append(pid)
        state["front"] = apps[pid]
        return True
    monkeypatch.setattr(ax, "activate_pid", activate)
    texts = iter([])

    def text_state(pid):
        return next(texts, None)
    monkeypatch.setattr(ax, "text_state", text_state)
    monkeypatch.setattr(ax, "text_state_of", lambda el: next(texts, None))
    monkeypatch.setattr(ax, "element_window_id", lambda el, pid: state.get("el_wid"))

    def set_text(*seq):
        nonlocal texts
        texts = iter(seq)
    state["set_text"] = set_text
    fps = iter([])
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: next(fps, None))

    def set_fps(*seq):
        nonlocal fps
        fps = iter(seq)
    state["set_fps"] = set_fps
    # The idle clock: state["idle"] when the fixture was built, advancing with real time
    # (as macOS's does when nobody touches the Mac). A test sets state["idle"] to model input.
    import time as _time
    _t0 = _time.monotonic()
    monkeypatch.setattr(inputs, "idle_seconds", lambda: state["idle"] + _time.monotonic() - _t0)
    monkeypatch.setenv("T3CU_SETTLE", "0")
    monkeypatch.setattr(server.time, "sleep", lambda s: state["events"].append(("sleep", s)))
    server.SPACES.__init__()
    return state


# --- 1. lock: one holder per server process, atomic + serialised writes -------------------------

def test_same_owner_name_in_another_process_is_refused():
    now = time.time()
    safety._write_lock({"owner": "tester", "pid": FOREIGN_PID, "session": "x", "acquired_at": now,
                        "refreshed_at": now, "ttl": 600})
    with pytest.raises(safety.Refused, match=r"'tester' \(pid"):
        safety.acquire()
    with pytest.raises(safety.Refused):
        safety.check_lock()
    assert safety.read_lock()["pid"] == FOREIGN_PID


def test_recycled_pid_with_other_session_is_not_mine():
    now = time.time()
    safety._write_lock({"owner": "tester", "pid": os.getpid(), "session": "old-process",
                        "acquired_at": now, "refreshed_at": now, "ttl": 600})
    assert not safety.is_mine(safety.read_lock())
    with pytest.raises(safety.Refused):
        safety.release()


def test_lock_record_carries_identity_and_no_temp_files_linger():
    data = safety.acquire()
    assert data["pid"] == os.getpid() and data["session"] == safety.SESSION
    assert safety.lock_status()["mine"] is True
    leftovers = [p.name for p in safety.home().iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_concurrent_processes_exactly_one_wins(tmp_path):
    """Eight processes race for the lock at once: flock + atomic replace mean exactly one
    holds it and every other one is refused. The winner holds until every loser has answered."""
    src = str(Path(__file__).resolve().parents[1] / "src")
    script = textwrap.dedent(f"""
        import sys, time; sys.path.insert(0, {src!r})
        from t3cu import safety
        t = float(sys.argv[1])
        while time.time() < t: time.sleep(0.001)
        try:
            safety.acquire(); print("WON", flush=True); sys.stdin.read()
        except safety.Refused:
            print("REFUSED", flush=True)
    """)
    env = {**os.environ, "T3CU_HOME": str(tmp_path / "race"), "T3CU_OWNER": "claude"}
    start = time.time() + 0.3
    procs = [subprocess.Popen([sys.executable, "-c", script, str(start)], env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
             for _ in range(8)]
    try:
        results = [p.stdout.readline().strip() for p in procs]
    finally:
        for p in procs:
            p.stdin.close()
            p.wait(timeout=20)
    assert results.count("WON") == 1 and results.count("REFUSED") == 7, results


# --- 2. compositing: never paint sibling documents or windows behind ----------------------------

def W(wid, frame, layer=0, name="", alpha=1.0):
    return {"window_id": wid, "pid": 900500, "owner": "TextEdit", "name": name, "layer": layer,
            "frame": list(frame), "alpha": alpha, "sharing": 1, "on_screen": True}


def test_attached_windows_skips_sibling_docs_and_windows_behind():
    main = W(1, (0, 0, 500, 400), name="Untitled")
    sib_front = W(2, (50, 50, 500, 400), name="Untitled 5")   # another doc IN FRONT of main
    sheet = W(3, (100, 0, 300, 200))                            # its save sheet, in front
    menu = W(4, (10, 10, 100, 300), layer=101)                  # a popup menu
    behind = W(5, (20, 20, 500, 400), name="Untitled 6")        # a doc BEHIND main
    front_to_back = [menu, sib_front, sheet, main, behind]
    parts = ax.attached_windows(front_to_back, main, sibling_ids=[2, 5])
    assert [w["window_id"] for w in parts] == [1, 3, 4]  # back to front: main, sheet, menu
    # even without sibling info, windows behind main are never composited over it
    assert 5 not in [w["window_id"] for w in ax.attached_windows(front_to_back, main)]


def test_sibling_document_ids_match_ax_standard_windows():
    main = W(1, (0, 0, 500, 400), name="A")
    cg = [main, W(2, (50, 50, 500, 400), name="B"), W(3, (100, 0, 300, 200))]
    axw = [{"subrole": "AXStandardWindow", "frame": (0, 0, 500, 400), "title": "A"},
           {"subrole": "AXStandardWindow", "frame": (50, 50, 500, 400), "title": "B"},
           {"subrole": "AXDialog", "frame": (100, 0, 300, 200), "title": ""}]
    assert ax.sibling_document_ids(cg, axw, main) == [2]
    assert ax.match_ax_window(axw, cg[1])["title"] == "B"


def test_main_window_id_uses_ax_focused_frame(monkeypatch):
    wins = [W(1, (0, 0, 900, 700), name="big"), W(2, (50, 50, 400, 300), name="focused")]
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: wins)
    monkeypatch.setattr(ax, "focused_frame", lambda pid: (50, 50, 400, 300))
    assert ax.main_window_id(500) == 2


# --- 3. keyboard goes to the REQUESTED window, or is refused -------------------------------------

def test_focus_window_in_app_raises_then_verifies(monkeypatch):
    cg = [W(DOC_A, (0, 0, 500, 400), name="A"), W(DOC_B, (50, 50, 500, 400), name="B")]
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: cg)
    monkeypatch.setattr(ax.time, "sleep", lambda s: None)
    focused = {"t": "B"}

    def axw(pid):
        return [{"el": t, "title": t, "subrole": "AXStandardWindow", "frame": tuple(f), "main": t == focused["t"],
                 "focused": t == focused["t"]} for t, f in (("A", (0, 0, 500, 400)), ("B", (50, 50, 500, 400)))]
    monkeypatch.setattr(ax, "ax_windows", axw)
    real = REAL["focus_window_in_app"]
    raised, mained = [], []
    res = real(500, DOC_A, set_main=mained.append,                 # AXMain alone does not take here
               raise_fn=lambda el: (raised.append(el), focused.update(t="A")))
    assert res["focused"] and res["tried"] and mained == ["A"] and raised == ["A"] and res["used_raise"]
    assert real(500, DOC_A)["was_focused"] is True
    res = real(500, DOC_B, set_main=lambda el: None, raise_fn=lambda el: None)  # both ignored
    assert res["focused"] is False and res["tried"]


def test_type_text_raises_requested_window_before_typing(te, isolated_home):
    res = out(server.type_text("Z", app="TextEdit", window="t3cu-A"))
    assert ("focus", DOC_A) in te["events"]
    assert res["target_window_id"] == DOC_A and res["keyboard_window"]["focused"] is True
    assert isolated_home.routes and all(r == ("pid", TE["pid"], DOC_A) for r in isolated_home.routes)


def test_keys_refused_when_requested_window_cannot_be_focused(te, isolated_home):
    te["raise_works"] = False
    with pytest.raises(RuntimeError, match="REFUSED: Keys would land in another window"):
        server.type_text("Z", app="TextEdit", window="t3cu-A")
    assert isolated_home.events == []
    log = (safety.home() / "actions.log").read_text()
    assert "refused: Keys would land" in log


def test_keys_default_to_last_window_screenshot_of_that_app(te, isolated_home):
    server.SPACES.add(Space(id="s1", target="window:TextEdit", kind="window_capture", origin_x=0, origin_y=0,
                            width_pts=500, height_pts=400, img_w=500, img_h=400, window_id=DOC_A, pid=TE["pid"]))
    res = out(server.key("left", app="TextEdit"))
    assert res["target_window_id"] == DOC_A and ("focus", DOC_A) in te["events"]


def test_unknown_window_title_is_refused(te, isolated_home):
    with pytest.raises(RuntimeError, match="REFUSED: No window titled"):
        server.key("left", app="TextEdit", window="nope")
    assert isolated_home.events == []


def test_single_window_app_without_ax_match_is_allowed(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "focus_window_in_app", lambda pid, wid, **k: {"focused": False, "tried": False,
                                                                     "reason": "no accessibility window matches it"})
    monkeypatch.setattr(ax, "normal_window_count", lambda pid: 1)
    res = out(server.key("left", app="TextEdit"))
    assert res["keyboard_window"]["focused"] is True and "single-window" in res["keyboard_window"]["note"]


# --- 4. focus restore is automatic and immediate ------------------------------------------------

def test_focus_stolen_by_action_is_restored_before_settle(te, isolated_home, monkeypatch):
    orig = inputs.type_text

    def stealing(text, backend=None):
        te["front"] = TE  # the app activates itself while handling the event
        return orig(text, backend=backend)
    monkeypatch.setattr(inputs, "type_text", stealing)
    res = out(server.type_text("x", app="TextEdit", settle=0.5))
    assert res["focus_restored"][0] == {"when": "right after the action", "from": "TextEdit",
                                        "to": "T3 Code (Beta)", "ok": True}
    ev = te["events"]
    assert ev.index(("activate", T3["pid"])) < ev.index(("sleep", 0.5))  # restored BEFORE settle
    assert res["frontmost_after"] == "T3 Code (Beta)" and "ATTENTION" not in res


def test_late_focus_grab_is_restored_after_settle(te, isolated_home, monkeypatch):
    calls = {"n": 0}

    def front():
        calls["n"] += 1
        return te["front"]
    monkeypatch.setattr(ax, "frontmost_app", front)

    def sleep(s):
        te["events"].append(("sleep", s))
        if s == 0.5:
            te["front"] = TE  # activation lands during the settle
    monkeypatch.setattr(server.time, "sleep", sleep)
    res = out(server.key("left", app="TextEdit", settle=0.5))
    assert res["focus_restored"][-1]["when"].startswith("after settle")
    assert te["front"] == T3


def test_press_element_restores_focus_even_to_guarded_t3(te, isolated_home, monkeypatch):
    el = object()
    monkeypatch.setattr(server, "_element", lambda *a: el)
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXButton", "enabled": True,
                                                                    "center": [10, 10]})
    monkeypatch.setattr(ax, "element_app", lambda e: TE)

    def press(e):
        te["front"] = TE  # zoom-button style self-activation
        return True, "AXPress ok"
    monkeypatch.setattr(ax, "press", press)
    res = out(server.press_element(ref="e1"))
    assert res["focus_restored"][0]["to"] == "T3 Code (Beta)" and te["front"] == T3


# --- 5. activate_app: idle gate, path guard, no auto-restore ------------------------------------

def test_activate_app_waits_for_idle_and_refuses_when_busy(te, isolated_home, monkeypatch):
    te["idle"] = 0.2
    monkeypatch.setenv("T3CU_IDLE_MAX", "0")
    with pytest.raises(RuntimeError, match="REFUSED: This action takes focus"):
        server.activate_app("TextEdit")
    assert te["activated"] == []


def test_activate_app_keeps_focus_on_target(te, isolated_home):
    res = out(server.activate_app("TextEdit"))
    assert te["activated"] == [TE["pid"]] and "focus_restored" not in res


def test_activate_app_path_is_normalised_and_guarded(te, isolated_home, tmp_path, monkeypatch):
    app = tmp_path / "Terminal.app" / "Contents"
    app.mkdir(parents=True)
    import plistlib
    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.apple.Terminal",
                                                     "CFBundleName": "Terminal"}))
    assert safety.app_spec(str(tmp_path / "Terminal.app")) == ("Terminal", "com.apple.Terminal")
    assert safety.app_spec("/Applications/Foo.app/") == ("Foo", "")
    monkeypatch.setattr(ax, "find_app", lambda n: (_ for _ in ()).throw(ValueError("not running")))
    ran = []
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: ran.append(a))
    with pytest.raises(RuntimeError, match="REFUSED: App guard"):
        server.activate_app(str(tmp_path / "Terminal.app"))
    assert ran == []


# --- 6. change detection ------------------------------------------------------------------------

def page(text_px=0, caret_x=None):
    im = Image.new("L", (400, 300), 255)
    d = ImageDraw.Draw(im)
    if text_px:
        d.rectangle([20, 20, 20 + text_px, 34], fill=0)  # glyphs
    if caret_x is not None:
        d.line([caret_x, 20, caret_x, 36], fill=0, width=1)
    return {"img": im, "frame": (0, 0, 400, 300)}


def test_caret_blink_alone_is_not_a_change():
    v = screen.compare_fingerprints(page(40, caret_x=62), page(40))
    assert v["changed"] is False and v["caret_blink_ignored"] is True


def test_one_character_edit_is_a_change():
    # a 7-px glyph appears and the caret moves 7 px right
    v = screen.compare_fingerprints(page(40, caret_x=62), page(47, caret_x=69))
    assert v["changed"] is True


def test_masked_caret_region_is_ignored():
    a, b = page(40, caret_x=62), page(40, caret_x=200)  # caret jumped (cmd+right): two thin lines
    assert screen.compare_fingerprints(a, b)["changed"] is True  # pixels see a caret move
    assert screen.compare_fingerprints(a, b, mask_rects=[(61, 20, 2, 17), (199, 20, 2, 17)])["changed"] is False


def test_unknown_fingerprint_and_resize():
    assert screen.compare_fingerprints(None, page())["changed"] is None
    small = {"img": Image.new("L", (10, 10)), "frame": (0, 0, 10, 10)}
    assert screen.compare_fingerprints(page(), small)["changed"] is True


def ts(digest="a", n=5, sel=(5, 0), caret=None):
    return {"role": "AXTextArea", "window": "t3cu-A", "value_digest": digest, "value_len": n,
            "selection": list(sel), "caret_rect": caret}


def test_text_change_pure():
    assert ax.text_change(ts(), ts()) is None
    assert ax.text_change(ts(), ts(digest="b", n=6)) == "value"
    assert ax.text_change(ts(), ts(sel=(0, 0))) == "selection"
    assert ax.text_change(None, ts()) is None


def test_one_char_typed_reports_changed_via_ax_even_if_pixels_flat(te, isolated_home):
    te["set_text"](ts(), ts(digest="b", n=6, sel=(6, 0)))
    te["set_fps"](page(40), page(40))
    res = out(server.type_text("Z", app="TextEdit"))
    assert res["changed"] is True and res["change_evidence"] == ["ax_value"] and "WARNING" not in res
    assert res["focused_text"]["value_len"] == 6


def test_caret_move_reports_changed_via_ax_selection(te, isolated_home):
    te["set_text"](ts(sel=(5, 0), caret=(61, 20, 2, 17)), ts(sel=(0, 0), caret=(19, 20, 2, 17)))
    te["set_fps"](page(40, caret_x=62), page(40, caret_x=20))
    res = out(server.key("cmd+left", app="TextEdit"))
    assert res["changed"] is True and res["change_evidence"] == ["ax_selection"]


def test_idle_key_with_blinking_caret_reports_unchanged(te, isolated_home):
    te["set_text"](ts(), ts())
    te["set_fps"](page(40, caret_x=62), page(40))
    res = out(server.key("f13", app="TextEdit"))
    assert res["changed"] is False and "read the state back" in res["WARNING"]


def test_verdict_unknown_only_when_nothing_readable():
    assert server.change_verdict(None, None)["changed"] is None
    assert server.change_verdict(None, None, text_before=ts(), text_after=ts())["changed"] is False
    assert server.change_verdict(None, None, new_target_window=True)["evidence"] == ["new_window"]


# --- 7. disabled AX items refuse instead of silently "ok" ---------------------------------------

def test_press_element_disabled_refuses(te, isolated_home, monkeypatch):
    monkeypatch.setattr(server, "_element", lambda *a: object())
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXButton", "enabled": False})
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    pressed = []
    monkeypatch.setattr(ax, "press", lambda e: pressed.append(e) or (True, "ok"))
    with pytest.raises(RuntimeError, match="disabled"):
        server.press_element(ref="e1")
    assert pressed == [] and isolated_home.events == []


def test_menu_disabled_refuses(te, isolated_home, monkeypatch):
    el = object()
    monkeypatch.setattr(ax, "find_menu_item", lambda app, path: (el, TE, ["Edit", "Select All"]))
    monkeypatch.setattr(ax, "get", lambda e, a: False if a == "AXEnabled" else None)
    pressed = []
    monkeypatch.setattr(ax, "press", lambda e: pressed.append(e) or (True, "ok"))
    with pytest.raises(RuntimeError, match="disabled .AXEnabled=false"):
        server.menu("TextEdit", "Edit > Select All")
    assert pressed == []


# --- 8. focused_element / select_text ----------------------------------------------------------

def test_focused_element_hides_value_and_reports_selection(te, monkeypatch):
    monkeypatch.setattr(ax, "focused_element", lambda pid: "EL")
    monkeypatch.setattr(ax, "app_element", lambda pid: "APP")
    monkeypatch.setattr(ax, "get", lambda e, a: {"AXFocusedWindow": "WIN", "AXTitle": "t3cu-A"}.get(a))
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXTextArea", "value": "secret", "ref": "e9"})
    te["set_text"](ts(n=6, sel=(2, 3)))
    res = out(server.focused_element("TextEdit"))
    assert res["focused_window"] == "t3cu-A"
    assert res["element"]["selection"] == [2, 3] and "value" not in res["element"] and res["element"]["value_len"] == 6


def test_select_text_all_sets_range_and_reads_back(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "focused_element", lambda pid: "EL")
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    monkeypatch.setattr(ax, "get", lambda e, a: "hello world" if a == "AXValue" else "R")
    monkeypatch.setattr(ax, "_range_of", lambda v: (0, 11))
    calls = []
    monkeypatch.setattr(ax, "set_selection", lambda el, s, n: calls.append((s, n)) or (True, "ok"))
    te["set_text"](ts(sel=(5, 0)), ts(sel=(0, 11)))
    res = out(server.select_text(0, -1, app="TextEdit"))
    assert calls == [(0, 11)] and res["selection_now"] == [0, 11]
    assert res["changed"] is True and res["change_evidence"] == ["ax_selection"]
    assert isolated_home.events == []  # accessibility only: no key or mouse events


def test_select_text_refuses_guarded_owner(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "focused_element", lambda pid: "EL")
    monkeypatch.setattr(ax, "element_app", lambda e: T3)
    monkeypatch.setattr(ax, "set_selection", lambda *a: pytest.fail("must not select in T3 Code"))
    with pytest.raises(RuntimeError, match="REFUSED: App guard"):
        server.select_text(0, 0, app="T3 Code")


# --- 9. ghost: drag shows the end point; idle ticks don't repaint -------------------------------

def test_drag_moves_ghost_to_end_point(te, isolated_home, monkeypatch):
    moves = []

    class G:
        def move(self, x, y):
            moves.append((round(x), round(y)))
            return False

        def click(self, *a, **k):
            pass

        def status(self):
            return "fake"
    monkeypatch.setattr(server, "_ghost", lambda: G())
    server.drag(10, 10, 300, 200, space="global", app="TextEdit")
    assert moves[0] == (10, 10) and moves[-1] == (300, 200)


def test_ghost_needs_redraw():
    assert ghost.needs_redraw(True, 0, 1.0, 1.0)
    assert ghost.needs_redraw(False, 1, 1.0, 1.0)
    assert ghost.needs_redraw(False, 0, 0.5, 0.6)       # fading
    assert ghost.needs_redraw(False, 0, 0.0, None)      # one frame after hide
    assert not ghost.needs_redraw(False, 0, 0.0, 0.0)   # hidden and idle: no work
    assert not ghost.needs_redraw(False, 0, 1.0, 1.0)   # parked and visible: no work
