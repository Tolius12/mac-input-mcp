"""Step 5, part 3: dialog reporting (P5), foreground pointer activation (P6), the AXMain-first
window switch (P7), type_text(ref=) (P8), the ghost state machine (P9), the live-call ban
(P10), the human's own input during an action (F1), the ghost-pid-only overlay rule (F3,
in test_background) and select-all read after the wait (F5).
All mocked: fake pids, no real events, no live accessibility calls."""
import json
import time

import pytest

from conftest import REAL
from t3cu import ax, ghost, inputs, safety, server
from test_background import LR, LR_WIN, T3, desk, out  # noqa: F401
from test_round2 import DOC_A, DOC_B, TE, te  # noqa: F401

SAVE_PANEL = {"ext|990600|5001": {"cg": True, "external_process": True, "pid": 990600,
                                  "owner": "openAndSavePanelService",
                                  "bundle_id": "com.apple.appkit.xpc.openAndSavePanelService",
                                  "title": "Save", "layer": 0, "frame": [140, 140, 320, 220],
                                  "window_id": 5001, "overlaps_target": True, "is_dialog": True}}


def last_log():
    return json.loads((safety.home() / "actions.log").read_text().splitlines()[-1])


def _after_first(seq):
    """A stand-in that returns seq[0] on the first call and seq[1] afterwards."""
    n = {"c": 0}

    def f(*a, **k):
        n["c"] += 1
        return seq[0] if n["c"] == 1 else seq[1]
    return f


# --- P5: dialogs of the target and of system hosts; never the human's own (S4-S3 inverted) -------

def test_p5_human_dialog_in_his_own_app_is_not_the_agents(desk, isolated_home, monkeypatch):
    snaps = {"n": 0}

    def snap(pid):
        assert pid == LR["pid"], "only the target app is watched"
        return {}
    monkeypatch.setattr(ax, "window_snapshot", snap)
    res = out(server.key("right", app="Lightroom"))
    assert res["new_dialogs"] == [] and "ATTENTION" not in res
    assert snaps["n"] == 0


def test_p5_system_dialog_host_over_the_target_is_reported(desk, isolated_home, monkeypatch):
    calls = []

    def ext(**k):
        calls.append(k)
        return {} if len(calls) == 1 else SAVE_PANEL
    monkeypatch.setattr(ax, "external_popup_snapshot", ext)
    res = out(server.key("cmd+s", app="Lightroom"))
    assert [d["owner"] for d in res["new_dialogs"]] == ["openAndSavePanelService"]
    assert "ATTENTION" in res
    assert calls[0]["exclude_pids"] == [LR["pid"]] and calls[0]["front_pid"] == T3["pid"]


def test_p5_external_popup_snapshot_pure(monkeypatch):
    """Port of Neon's test: catch the XPC save panel and an alert over the target; ignore the
    human's normal windows, their own menu over the target, far-away popups and the ghost."""
    wins = [
        {"window_id": 1, "pid": 900500, "owner": "DuckDuckGo", "name": "Browser", "layer": 0, "frame": [0, 0, 1200, 900]},
        {"window_id": 2, "pid": 900600, "owner": "openAndSavePanelService", "name": "Save", "layer": 0, "frame": [200, 200, 400, 300]},
        {"window_id": 3, "pid": 900700, "owner": "Some Helper", "name": "Alert", "layer": 8, "frame": [300, 300, 300, 180]},
        {"window_id": 4, "pid": 900800, "owner": "Window Server", "name": "", "layer": 10, "frame": [0, 0, 500, 500]},
        {"window_id": 5, "pid": 900042, "owner": "TextEdit", "name": "Doc", "layer": 0, "frame": [100, 100, 400, 300]},
        {"window_id": 6, "pid": 900500, "owner": "DuckDuckGo", "name": "Menu", "layer": 8, "frame": [120, 120, 220, 200]},
        {"window_id": 7, "pid": 900900, "owner": "Slack", "name": "Toast", "layer": 8, "frame": [900, 800, 200, 100]},
        {"window_id": 8, "pid": 904242, "owner": "Python", "name": "", "layer": 25, "frame": [0, 0, 1496, 967]},
    ]
    infos = {900600: {"bundle_id": "com.apple.appkit.xpc.openAndSavePanelService"}}
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: wins)
    monkeypatch.setattr(ax, "_app_info", lambda pid: infos.get(pid, {"bundle_id": "x.y"}))
    monkeypatch.setattr(ax, "_IGNORED_PIDS_FN", lambda: {904242})
    snap = REAL["external_popup_snapshot"](exclude_pids=[900042], target_frame=[100, 100, 400, 300],
                                           front_pid=900500)
    assert set(snap) == {"ext|900600|2", "ext|900700|3"}
    assert all(v["is_dialog"] and v["external_process"] for v in snap.values())


# --- P6: foreground pointer activates the target first ---------------------------------------------

def test_p6_foreground_click_on_covered_target_activates_then_clicks(desk, isolated_home):
    """The normal case on this Mac: Lightroom sits behind T3 Code. Before activation T3 Code is
    under the point; after it, Lightroom is."""
    desk["under"] = T3
    real_activate = ax.activate_pid

    def activate(pid):
        ok = real_activate(pid)
        desk["under"] = desk["front"]
        return ok
    ax.activate_pid = activate
    try:
        res = out(server.click(800, 434.5, mode="foreground"))
    finally:
        ax.activate_pid = real_activate
    assert res["ok"] and res["foreground"]["activated"]
    assert desk["activated"][0] == LR["pid"]                 # activated before any event
    assert [e for e in isolated_home.events if e[0] == "mouse" and e[1] == "down"]
    assert res["frontmost_after"] == "T3 Code (Beta)"         # focus given back


def test_p6_foreground_click_refused_when_still_covered_after_activation(desk, isolated_home):
    other = {"pid": 900999, "name": "Finder", "bundle_id": "com.apple.finder"}
    desk["under"] = other
    with pytest.raises(RuntimeError, match="REFUSED: after activation .*would land on 'Finder'"):
        server.click(10, 10, mode="foreground")
    assert isolated_home.events == []
    assert desk["activated"] == [LR["pid"], T3["pid"]]


# --- P7: AXMain first, AXRaise only if needed, earlier main window put back --------------------------

def _two_docs(monkeypatch, focused):
    from test_round2 import W
    cg = [W(DOC_A, (0, 0, 500, 400), name="A"), W(DOC_B, (50, 50, 500, 400), name="B")]
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: cg)
    monkeypatch.setattr(ax.time, "sleep", lambda s: None)

    def axw(pid):
        return [{"el": t, "title": t, "subrole": "AXStandardWindow", "frame": tuple(f), "main": t == focused["t"],
                 "focused": t == focused["t"]} for t, f in (("A", (0, 0, 500, 400)), ("B", (50, 50, 500, 400)))]
    monkeypatch.setattr(ax, "ax_windows", axw)


def test_p7_axmain_alone_takes_so_no_raise(monkeypatch):
    focused = {"t": "B"}
    _two_docs(monkeypatch, focused)
    raised = []
    res = REAL["focus_window_in_app"](500, DOC_A, set_main=lambda el: focused.update(t=el),
                                      raise_fn=raised.append)
    assert res["focused"] and not res["used_raise"] and raised == []
    assert res["prior"]["title"] == "B"


def test_p7_window_lifted_over_humans_app_is_reported(monkeypatch):
    focused = {"t": "B"}
    _two_docs(monkeypatch, focused)
    above = iter([False, True])
    monkeypatch.setattr(ax, "window_above_app", lambda wid, other: next(above))
    res = REAL["focus_window_in_app"](500, DOC_A, front_pid=900111, set_main=lambda el: focused.update(t=el))
    assert res["lifted"] is True


def _switching_focus(te, monkeypatch, lifted=False):
    restored = []

    def focus(pid, wid, **k):
        te["events"].append(("focus", wid))
        te["focused_doc"] = wid
        return {"focused": True, "tried": True, "was_focused": False, "lifted": lifted,
                "prior": {"el": "prior-el-B", "title": "t3cu-B"}}
    monkeypatch.setattr(ax, "focus_window_in_app", focus)
    monkeypatch.setattr(ax, "restore_main_window", lambda el: restored.append(el) or True)
    return restored


def test_p7_prior_main_window_restored_after_background_keys(te, isolated_home, monkeypatch):
    restored = _switching_focus(te, monkeypatch)
    res = out(server.type_text("hi", app="TextEdit", window="t3cu-A"))
    assert restored == ["prior-el-B"] and res["prior_window_restored"] is True
    assert "prior" not in res["keyboard_window"]


def test_p7_prior_main_kept_when_a_dialog_opened(te, isolated_home, monkeypatch):
    restored = _switching_focus(te, monkeypatch)
    monkeypatch.setattr(ax, "external_popup_snapshot", _after_first([{}, SAVE_PANEL]))
    res = out(server.key("cmd+s", app="TextEdit", window="t3cu-A"))
    assert restored == [] and res["prior_window_restored"] is False and res["new_dialogs"]


def test_p7_lifted_window_gives_the_human_his_app_back(te, isolated_home, monkeypatch):
    _switching_focus(te, monkeypatch, lifted=True)
    res = out(server.key("left", app="TextEdit", window="t3cu-A"))
    assert te["activated"] == [T3["pid"]]
    assert any(r.get("note") == "the target window rose above the human's app" for r in res["focus_restored"])


# --- P8: type_text(ref=) inserts at the selection ---------------------------------------------------

class _Field:
    def __init__(self, value, sel):
        self.value, self.sel = value, sel


def _field(monkeypatch, value="Hello world", sel=(6, 5), works=True):
    f = _Field(value, sel)
    monkeypatch.setattr(ax, "element_app", lambda el: TE)
    monkeypatch.setattr(ax, "element_window_id", lambda el, pid: DOC_A)

    def get(el, attr):
        return {"AXValue": f.value, "AXSelectedTextRange": f.sel}.get(attr)
    monkeypatch.setattr(ax, "get", get)
    monkeypatch.setattr(ax, "_range_of", lambda v: v)

    def insert(el, text):
        if not works:
            return False, "AXSelectedText is not settable on this element"
        s, n = f.sel
        f.value = f.value[:s] + text + f.value[s + n:]
        return True, "AXSelectedText insert ok"
    monkeypatch.setattr(ax, "insert_text", insert)
    return f, server.REFS.put(object())


def test_p8_type_text_ref_inserts_over_selection_and_reads_back(te, isolated_home, monkeypatch):
    f, ref = _field(monkeypatch)
    res = out(server.type_text("there", ref=ref))
    assert f.value == "Hello there"
    assert res["method"] == "AXSelectedText" and res["read_back_matches"] is True
    assert isolated_home.events == []                    # no key events at all
    assert last_log()["args"] == {"ref": ref, "length": 5}  # never the text


def test_p8_type_text_ref_refuses_foreground_and_reports_unsettable(te, isolated_home, monkeypatch):
    f, ref = _field(monkeypatch, works=False)
    with pytest.raises(ValueError, match="leave mode"):
        server.type_text("x", ref=ref, mode="foreground")
    with pytest.raises(RuntimeError, match="not settable.*set_value"):
        server.type_text("x", ref=ref)
    assert f.value == "Hello world"


def test_p8_real_insert_text_uses_selected_text(monkeypatch):
    writes = []
    monkeypatch.setattr(ax, "AXUIElementIsAttributeSettable", lambda el, a, _: (0, True))
    monkeypatch.setattr(ax, "AXUIElementSetAttributeValue", lambda el, a, v: writes.append((a, v)) or 0)
    assert ax.insert_text("el", "abc") == (True, "AXSelectedText insert ok")
    assert writes == [("AXSelectedText", "abc")]
    monkeypatch.setattr(ax, "AXUIElementIsAttributeSettable", lambda el, a, _: (0, False))
    assert ax.insert_text("el", "abc")[0] is False


# --- P9: the ghost's state, without AppKit ------------------------------------------------------------

def test_p9_ghost_first_move_snaps_then_glides():
    st = ghost.GhostState()
    assert st.handle({"op": "move", "x": 100.0, "y": 200.0}, now=1.0) is True
    assert st.pos == (100.0, 200.0) and st.alpha == 1.0
    st.handle({"op": "move", "x": 300.0, "y": 400.0}, now=2.0)
    assert st.tick(2.0 + ghost.GLIDE_S / 2) is True
    assert 100 < st.pos[0] < 300 and 200 < st.pos[1] < 400
    st.tick(2.0 + ghost.GLIDE_S + 0.01)
    assert st.pos == (300.0, 400.0) and st.glide_to is None


def test_p9_ghost_click_ripples_when_the_glide_lands():
    st = ghost.GhostState()
    st.handle({"op": "click", "x": 10.0, "y": 10.0}, now=5.0)
    assert len(st.ripples) == 1 and st.ripples[0][2] == pytest.approx(5.0 + ghost.GLIDE_S)
    st.tick(5.0 + ghost.GLIDE_S + ghost.RIPPLE_S + 0.1)
    assert st.ripples == []


def test_p9_ghost_fades_after_idle_and_then_stops_repainting():
    st = ghost.GhostState()
    st.handle({"op": "move", "x": 1.0, "y": 1.0}, now=0.0)
    st.tick(1.0)
    assert st.alpha == 1.0
    st.tick(ghost.IDLE_FADE_S + ghost.FADE_S / 2)
    assert 0 < st.alpha < 1
    st.tick(ghost.IDLE_FADE_S + ghost.FADE_S + 1)
    assert st.alpha == 0.0
    assert st.tick(ghost.IDLE_FADE_S + ghost.FADE_S + 2) is False   # idle and hidden: no repaint


def test_p9_ghost_hide_and_quit():
    st = ghost.GhostState()
    st.handle({"op": "move", "x": 1.0, "y": 1.0}, now=0.0)
    assert st.handle({"op": "hide"}, now=0.5) is False
    assert st.alpha == 0.0 and st.tick(0.6) is True                   # one repaint clears it
    st.handle({"op": "quit"}, now=1.0)
    assert st.quit is True


# --- P10: the fixture that forbids live accessibility writes and activation ----------------------------

@pytest.mark.parametrize("name", ["AXUIElementSetAttributeValue", "AXUIElementPerformAction",
                                  "AXUIElementCreateApplication", "activate_pid"])
def test_p10_live_ax_writes_and_activation_are_forbidden_in_unit_tests(name):
    with pytest.raises(AssertionError, match="live call"):
        getattr(ax, name)(1, "AXMain", True) if name.startswith("AX") else getattr(ax, name)(1)


# --- F1: the human's own input during an action (F4-2, F5-1, R5-2, R4-5b, N5-8) -------------------------

def _hook_after(rec, n, fn, monkeypatch, kind="unicode"):
    """Run fn() once the n-th event has been recorded (class-level, so the pid-bound
    recorder that background mode uses is hooked too)."""
    real = getattr(inputs.RecordingBackend, kind)
    fired = {"done": False}

    def wrapped(self, *a, **k):
        real(self, *a, **k)
        if len(rec.events) == n and not fired["done"]:
            fired["done"] = True
            fn()
    monkeypatch.setattr(inputs.RecordingBackend, kind, wrapped)


def test_f1_background_human_clicks_into_target_mid_typing_stops_and_leaves_focus(desk, isolated_home, monkeypatch):
    def user_clicks_lightroom():
        desk["front"], desk["idle"] = LR, 0.0
    _hook_after(isolated_home, 4, user_clicks_lightroom, monkeypatch)
    with pytest.raises(RuntimeError, match="STOPPED after 4 events.*human started using 'Lightroom Classic'"):
        server.type_text("hello world", app="Lightroom")
    assert desk["activated"] == []                            # focus stays with them in Lightroom
    downs = [e for e in isolated_home.events if e[0] == "unicode" and e[2]]
    ups = [e for e in isolated_home.events if e[0] == "unicode" and not e[2]]
    assert len(downs) == len(ups)
    assert last_log()["result"].startswith("stopped after 4 events")


def test_f1_target_stealing_focus_without_human_input_is_still_restored(desk, isolated_home, monkeypatch):
    _hook_after(isolated_home, 4, lambda: desk.update(front=LR), monkeypatch)   # the app, not the user
    res = out(server.type_text("hello world", app="Lightroom"))
    assert res["ok"] and desk["activated"] == [T3["pid"]]
    assert res["focus_restored"] and "focus_left_alone" not in res


def test_f1_background_human_in_another_app_does_not_stop_the_agent(desk, isolated_home, monkeypatch):
    _hook_after(isolated_home, 4, lambda: desk.update(idle=0.0), monkeypatch)    # typing in T3 Code
    assert out(server.type_text("hello world", app="Lightroom"))["ok"]


def test_f1_human_takes_over_target_right_after_the_action_is_left_alone(desk, isolated_home, monkeypatch):
    real_type = inputs.type_text

    def type_then_user(text, backend=None, **k):
        real_type(text, backend=backend, **k)
        desk["front"], desk["idle"] = LR, 0.0
    monkeypatch.setattr(inputs, "type_text", type_then_user)
    res = out(server.type_text("hi", app="Lightroom"))
    assert desk["activated"] == []
    assert "human started using" in res["focus_left_alone"]["note"]


def test_f1_foreground_any_human_input_stops_the_burst_and_keeps_his_focus_and_cursor(desk, isolated_home,
                                                                                    monkeypatch):
    real_stop = safety.check_stop

    def moves_before_the_next_event():  # a real key/mouse event, after the 6th post has finished
        monkeypatch.setattr(safety, "check_stop", real_stop)
        monkeypatch.setattr(inputs, "idle_seconds", lambda h=time.monotonic(): time.monotonic() - h)
        return real_stop()

    def user_moves_mouse():
        monkeypatch.setattr(safety, "check_stop", moves_before_the_next_event)
    _hook_after(isolated_home, 6, user_moves_mouse, monkeypatch)
    with pytest.raises(RuntimeError, match=r"STOPPED after 6 events.*input seen \(idle-clock fallback"):
        server.type_text("hello world", app="Lightroom", mode="foreground")
    assert desk["activated"] == [LR["pid"]]                   # activated once, never thrown back
    assert isolated_home.shared["warps"] == []


def test_f1_foreground_unreadable_idle_clock_mid_burst_stops(desk, isolated_home, monkeypatch):
    def clock_breaks():
        def boom():
            raise OSError("no session")
        monkeypatch.setattr(inputs, "idle_seconds", boom)
    _hook_after(isolated_home, 2, clock_breaks, monkeypatch)
    with pytest.raises(RuntimeError, match="STOPPED after 2 events.*idle clock can't be read"):
        server.type_text("hello", app="Lightroom", mode="foreground")


def test_f1_slack_is_a_config_value(desk, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_INPUT_SLACK", "1000")             # a reset smaller than the slack is ignored
    _hook_after(isolated_home, 6, lambda: desk.update(idle=0.0), monkeypatch)
    assert out(server.type_text("hello world", app="Lightroom", mode="foreground"))["ok"]


def test_f1_app_switching_its_own_document_mid_typing_stops(te, isolated_home, monkeypatch):
    """R5-2: keys were aimed at document A; the app moves its focused window to B part-way."""
    state = {"fw": DOC_A}
    monkeypatch.setattr(ax, "focused_window_id", lambda pid, **k: state["fw"])
    _hook_after(isolated_home, 4, lambda: state.update(fw=DOC_B), monkeypatch)
    with pytest.raises(RuntimeError, match="STOPPED after 4 events.*moved its focused window"):
        server.type_text("hello world", app="TextEdit", window="t3cu-A")


# --- F5: select-all reads the length after the idle wait --------------------------------------------

def test_f5_select_all_reads_length_after_the_wait(te, isolated_home, monkeypatch):
    te["front"] = TE                                           # the human's app: the server waits
    f = _Field("abc", (0, 0))
    monkeypatch.setattr(ax, "focused_element", lambda pid: "el")
    monkeypatch.setattr(ax, "element_app", lambda el: TE)
    monkeypatch.setattr(ax, "get", lambda el, a: {"AXValue": f.value}.get(a))
    monkeypatch.setattr(ax, "_range_of", lambda v: None)
    sel = []
    monkeypatch.setattr(ax, "set_selection", lambda el, s, n: sel.append((s, n)) or (True, "ok"))

    def wait(**k):
        f.value = "abc plus what they typed meanwhile"
        return {"idle": True, "waited": 3.0, "idle_seconds": 3.0}
    monkeypatch.setattr(inputs, "wait_for_idle", wait)
    server.select_text(0, -1, app="TextEdit")
    assert sel == [(0, len("abc plus what they typed meanwhile"))]


# --- keyboard target by window id (skill: two documents can share a title) -------------------------

def test_window_by_id_must_belong_to_the_app(monkeypatch):
    from test_round2 import W
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True:
                        [W(DOC_A, (0, 0, 500, 400), name="Untitled"), W(DOC_B, (50, 50, 500, 400), name="Untitled")])
    assert REAL.get("window_id_by_title", ax.window_id_by_title)(500, str(DOC_B)) == DOC_B
    with pytest.raises(ValueError, match="not a window of this app"):
        ax.window_id_by_title(500, "12345")
    with pytest.raises(ValueError, match="Several windows"):
        ax.window_id_by_title(500, "Untitled")
