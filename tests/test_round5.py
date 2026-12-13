"""Round 5 (Fable's closed list from the round-4 audit). Each of Fable's / Neon's round-4 probes
(fable-r4-probes.py: N4-*, F4-*) is here inverted: it asserts the SAFE behaviour. All mocked:
no real events, no real app pids."""
import json
import re
from pathlib import Path

import pytest

from t3cu import ax, inputs, safety, server
from t3cu.coords import Space
from test_background import LR, LR_WIN, T3, desk, out  # noqa: F401
from test_round2 import DOC_A, DOC_B, TE, te  # noqa: F401

SAFARI = {"pid": 900100, "name": "Safari", "bundle_id": "com.apple.Safari"}
NOTES = {"pid": 900300, "name": "Notes", "bundle_id": "com.apple.Notes"}
ROOT = Path(__file__).resolve().parents[1]


def log_lines():
    p = safety.home() / "actions.log"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def _apps(monkeypatch, te, *extra):
    apps = {a["pid"]: a for a in (TE, T3, *extra)}
    monkeypatch.setattr(ax, "app_info", lambda pid: apps.get(pid))
    monkeypatch.setattr(ax, "find_app", lambda n: next(a for a in apps.values() if n.lower() in a["name"].lower()))

    def activate(pid):
        te["activated"].append(pid)
        te["front"] = apps[pid]
        return True
    monkeypatch.setattr(ax, "activate_pid", activate)


# --- 1. after the idle wait, `front` and the frontmost-target gate follow the human (N4-1) ----

def test_N4_1a_human_moves_safari_to_notes_during_wait_focus_goes_back_to_notes(te, isolated_home, monkeypatch):
    _apps(monkeypatch, te, SAFARI, NOTES)
    te["front"] = SAFARI

    def wait(**k):
        te["front"] = NOTES
        return {"idle": True, "waited": 6.0, "idle_seconds": 3.0}
    monkeypatch.setattr(inputs, "wait_for_idle", wait)
    res = out(server.type_text("hi", app="TextEdit", window="t3cu-A", mode="foreground"))
    assert te["activated"] == [TE["pid"], NOTES["pid"]]
    assert res["frontmost_after"] == "Notes"


def test_N4_1b_human_moves_into_target_during_wait_is_refused_and_untouched(te, isolated_home, monkeypatch):
    _apps(monkeypatch, te, SAFARI)
    te["front"] = SAFARI

    def wait(**k):                      # they switch INTO TextEdit (doc B) during the wait
        te["front"] = TE
        return {"idle": True, "waited": 6.0, "idle_seconds": 3.0}
    monkeypatch.setattr(inputs, "wait_for_idle", wait)
    monkeypatch.setattr(ax, "focused_window_id", lambda pid, **k: DOC_B)
    with pytest.raises(RuntimeError, match="REFUSED: .*human's frontmost app"):
        server.type_text("hi", app="TextEdit", window="t3cu-A", mode="foreground")
    assert ("focus", DOC_A) not in te["events"]           # their key window was not switched
    assert te["activated"] == []                          # and they were not thrown back to Safari
    assert isolated_home.events == []


def test_N4_1c_human_leaves_target_during_wait_gate_drops(te, isolated_home, monkeypatch):
    """Frontmost target before the wait, gone after: the server may then act and gives focus
    back to where the human is now (not to TextEdit)."""
    _apps(monkeypatch, te, NOTES)
    te["front"] = TE

    def wait(**k):
        te["front"] = NOTES
        return {"idle": True, "waited": 6.0, "idle_seconds": 3.0}
    monkeypatch.setattr(inputs, "wait_for_idle", wait)
    res = out(server.type_text("hi", app="TextEdit", window="t3cu-A"))
    assert res["ok"] and "target_was_frontmost" not in res
    assert res["frontmost_after"] == "Notes"


# --- 2. sibling-window cover: start AND end point, before AND after the wait (N4-2) ----------

def _te_space():
    server.SPACES.__init__()
    server.SPACES.add(Space(id="s1", target="window:TextEdit", kind="window_capture", origin_x=0, origin_y=0,
                            width_pts=600, height_pts=400, img_w=600, img_h=400, window_id=DOC_A, pid=TE["pid"]))


def test_N4_2a_sibling_covers_point_during_wait_click_refused(te, isolated_home, monkeypatch):
    _te_space()
    top = {"wid": DOC_A}
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: top["wid"])

    def wait(**k):
        top["wid"] = DOC_B
        return {"idle": True, "waited": 5.0, "idle_seconds": 3.0}
    monkeypatch.setattr(inputs, "wait_for_idle", wait)
    with pytest.raises(RuntimeError, match="covered by another window"):
        server.click(100, 100, space="s1", mode="foreground")
    assert isolated_home.events == []
    assert "covered by another window" in log_lines()[-1]["result"]


def test_N4_2b_drag_end_point_covered_by_sibling_refused(te, isolated_home, monkeypatch):
    _te_space()
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: DOC_A if x < 300 else DOC_B)
    with pytest.raises(RuntimeError, match=r"\(500,100\) is covered by another window"):
        server.drag(100, 100, 500, 100, space="s1")
    with pytest.raises(RuntimeError, match="covered by another window"):
        server.drag(500, 100, 100, 100, space="s1")
    assert isolated_home.events == []


def test_N4_2c_sibling_slides_over_mid_drag_foreground_stops(te, isolated_home, monkeypatch):
    """Per-event check in foreground: the sibling arrives after the first events went out."""
    _te_space()
    te["front"] = TE
    monkeypatch.setattr(ax, "focused_window_id", lambda pid, **k: DOC_A)
    monkeypatch.setattr(inputs, "wait_for_idle", lambda **k: {"idle": True, "waited": 0, "idle_seconds": 9})
    n = {"c": 0}

    def at(pid, x, y):
        n["c"] += 1
        return DOC_A if n["c"] <= 10 else DOC_B   # clear through activation, covered mid-drag
    monkeypatch.setattr(ax, "window_at_point", at)
    with pytest.raises(RuntimeError, match="STOPPED .*covered by another window"):
        server.drag(100, 100, 200, 100, space="s1", mode="foreground")
    downs = [e for e in isolated_home.events if e[0] == "mouse" and e[1] == "down"]
    ups = [e for e in isolated_home.events if e[0] == "mouse" and e[1] == "up"]
    assert len(downs) == len(ups)                        # held button released


def test_window_cover_check_passes_on_the_screenshotted_window(te, isolated_home):
    _te_space()                                         # fixture: DOC_A under every point
    assert out(server.drag(100, 100, 500, 100, space="s1"))["ok"]


# --- 3. accessibility tools on the human's frontmost app wait for idle (F4-1) -----------------

class _El:
    pass


def _busy(monkeypatch, waits, idle=False):
    monkeypatch.setattr(inputs, "wait_for_idle", lambda **k: waits.append(k) or
                        {"idle": idle, "waited": 30.0 if not idle else 3.0, "idle_seconds": 0.0 if not idle else 3.0})


def test_F4_1_select_text_in_the_document_the_human_is_typing_in_is_refused(te, isolated_home, monkeypatch):
    te["front"] = TE
    waits, sel = [], []
    _busy(monkeypatch, waits)
    el = _El()
    monkeypatch.setattr(ax, "focused_element", lambda pid: el)
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    monkeypatch.setattr(ax, "get", lambda e, attr: "A 500-word draft" if attr == "AXValue" else None)
    monkeypatch.setattr(ax, "set_selection", lambda e, s, n: sel.append((s, n)) or (True, "ok"))
    with pytest.raises(RuntimeError, match="REFUSED: 'TextEdit' is the app the human is using"):
        server.select_text(0, -1, app="TextEdit")
    assert sel == [] and len(waits) == 1
    assert log_lines()[-1]["tool"] == "select_text" and log_lines()[-1]["result"].startswith("refused")


def test_F4_1b_set_value_and_menu_on_the_humans_frontmost_app_refused_while_active(te, isolated_home, monkeypatch):
    te["front"] = TE
    waits = []
    _busy(monkeypatch, waits)
    el = _El()
    server.REFS._els["e1"] = el
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXTextArea", "value": "x"})
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    sets, pressed = [], []
    monkeypatch.setattr(ax, "set_value", lambda e, v: sets.append(v) or (True, "ok"))
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.set_value("agent text", ref="e1")
    monkeypatch.setattr(ax, "find_menu_item", lambda app, path: (el, TE, ["File", "Close"]))
    monkeypatch.setattr(ax, "get", lambda e, attr: True)
    monkeypatch.setattr(ax, "press", lambda e: pressed.append(e) or (True, "AXPress ok"))
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.menu("TextEdit", "File > Close")
    assert sets == [] and pressed == [] and len(waits) == 2


def test_F4_1c_ax_tool_on_frontmost_app_runs_once_the_human_is_idle(te, isolated_home, monkeypatch):
    te["front"] = TE
    waits = []
    _busy(monkeypatch, waits, idle=True)
    el = _El()
    server.REFS._els["e1"] = el
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXTextArea", "value": "x"})
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    sets = []
    monkeypatch.setattr(ax, "set_value", lambda e, v: sets.append(v) or (True, "ok"))
    res = out(server.set_value("agent text", ref="e1"))
    assert res["ok"] and sets == ["agent text"] and len(waits) == 1 and "target_was_frontmost" in res


def test_ax_tool_on_a_background_app_does_not_wait(te, isolated_home, monkeypatch):
    waits = []
    _busy(monkeypatch, waits)                           # would refuse if it were consulted
    el = _El()
    server.REFS._els["e1"] = el
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXTextArea", "value": "x"})
    monkeypatch.setattr(ax, "element_app", lambda e: TE)   # T3 Code is frontmost (fixture)
    monkeypatch.setattr(ax, "set_value", lambda e, v: (True, "ok"))
    assert out(server.set_value("agent text", ref="e1"))["ok"] and waits == []


# --- 4. app guard: no crash on malformed bundles; system prompt hosts blocked (F4-4) ----------

def test_F4_4a_malformed_document_types_do_not_crash():
    assert safety.app_kind("com.adobe.ame.application.27", {"CFBundleDocumentTypes": [""]}) is None
    assert safety.app_kind("x.y", {"CFBundleDocumentTypes": [{"LSItemContentTypes": "public.shell-script"}]})


@pytest.mark.parametrize("plist", [lambda bid: (_ for _ in ()).throw(OSError("unreadable")),
                                   lambda bid: ["not", "a", "dict"],
                                   lambda bid: {"CFBundleDocumentTypes": 5}])
def test_F4_4a_any_bundle_read_error_is_a_refusal(plist, monkeypatch):
    monkeypatch.setattr(safety, "bundle_plist", plist)
    with pytest.raises(safety.Refused, match="fail closed"):
        safety.check_app("Odd App", "com.example.odd")


def test_F4_4a_bundle_error_through_a_tool_is_audited(desk, isolated_home, monkeypatch):
    monkeypatch.setattr(safety, "bundle_plist", lambda bid: {"CFBundleDocumentTypes": 5})
    with pytest.raises(RuntimeError, match="REFUSED: App guard"):
        server.type_text("x", app="Lightroom")
    assert isolated_home.events == [] and log_lines()[-1]["result"].startswith("refused")


@pytest.mark.parametrize("name,bid", [("loginwindow", "com.apple.loginwindow"),
                                      ("SecurityAgent", "com.apple.SecurityAgent"),
                                      ("AuthorizationPromptService", "com.apple.tcc.AuthorizationPromptService"),
                                      ("UserNotificationCenter", "com.apple.UserNotificationCenter"),
                                      ("CoreServicesUIAgent", "com.apple.coreservices.uiagent"),
                                      ("Screen Sharing", "com.apple.ScreenSharing"),
                                      ("iPhone Mirroring", "com.apple.ScreenContinuity")])
def test_F4_4b_login_window_permission_prompts_and_remote_screens_blocked(name, bid):
    with pytest.raises(safety.Refused, match="blocked"):
        safety.check_app(name, bid)


def test_locked_screen_global_click_hits_login_window_and_is_refused(desk, isolated_home, monkeypatch):
    lw = {"pid": 900400, "name": "loginwindow", "bundle_id": "com.apple.loginwindow"}
    monkeypatch.setattr(ax, "app_at_point", lambda x, y: lw)
    server.SPACES.__init__()
    with pytest.raises(RuntimeError, match="REFUSED: App guard"):
        server.click(10, 10, space="global")
    assert isolated_home.events == []


# --- 5. _suppress(Exception) on the stop path; lock() refusals audited (N4-3, N4-4) ------------

def test_N4_3_warp_error_after_stop_still_audits_and_reports_stopped(desk, isolated_home, monkeypatch):
    desk["under"] = LR
    stop = safety.stop_path()
    orig_mouse = inputs.RecordingBackend.mouse

    def mouse(self, kind, *a, **k):
        orig_mouse(self, kind, *a, **k)
        if kind == "down":
            stop.touch()
    monkeypatch.setattr(inputs.RecordingBackend, "mouse", mouse)
    monkeypatch.setattr(inputs.RecordingBackend, "warp",
                        lambda self, x, y: (_ for _ in ()).throw(OSError("warp failed")))
    with pytest.raises(RuntimeError, match="STOPPED after"):
        server.click(800, 434, mode="foreground")
    rows = [r for r in log_lines() if r["tool"] == "click"]
    assert rows and rows[-1]["result"].startswith("stopped")


def test_N4_4_lock_refusals_are_audited_and_prefixed(isolated_home):
    from conftest import FOREIGN_PID
    import time
    safety._write_lock({"owner": "other", "pid": FOREIGN_PID, "session": "x", "acquired_at": 0,
                        "refreshed_at": time.time(), "ttl": 600.0})
    with pytest.raises(RuntimeError, match="^REFUSED: Screen is locked by 'other'"):
        server.lock()
    safety.stop_path().touch()
    with pytest.raises(RuntimeError, match="^REFUSED: Kill switch"):
        server.lock()
    rows = [r for r in log_lines() if r["tool"] == "lock"]
    assert len(rows) == 2 and all(r["result"].startswith("refused") for r in rows)
    assert safety.read_lock()["owner"] == "other"


# --- 6 + 7. docs and tool text every MCP client reads (F4-3, R4-3) ----------------------------

def _flat(t):
    return re.sub(r"\s+", " ", t)


def test_key_and_type_text_docstrings_say_app_is_required():
    k = _flat(server.key.__doc__)
    assert "app (required)" in k and "refused" in k
    assert "else the frontmost app" not in k and "default: the app of the last" not in k
    assert "work as in key" in server.type_text.__doc__
    with pytest.raises(RuntimeError, match="explicit target"):
        server.key("a")


def _ax_menu_error_text():
    src = (ROOT / "src/t3cu/ax.py").read_text()
    return _flat(src.split("Some apps (Lightroom Classic is one)", 1)[1].split("walked.append", 1)[0])


@pytest.mark.parametrize("name", ["README.md", "ax.py menu error", "key docstring"])
def test_no_doc_claims_lightroom_proven_or_sends_its_shortcuts_to_an_inactive_app(name):
    t = {"README.md": lambda: _flat((ROOT / "README.md").read_text()),
         "ax.py menu error": _ax_menu_error_text,
         "key docstring": lambda: _flat(server.key.__doc__)}[name]()
    low = t.lower()
    assert "lightroom classic is proven" not in low and "delivery to lightroom classic is proven" not in low
    assert "use the item's keyboard shortcut with `key(app=...)`" not in low
    assert "use the item's keyboard shortcut with key(app=...)" not in low
    if name == "README.md":
        assert "unproven live" in low and "read the value back first" in low
    if name == "ax.py menu error":
        assert "inactive app ignores menu shortcuts" in low


# --- 8. live_foreground.py: the focus-away bar fits the poll, and it prints the measured time ---

def test_live_foreground_bar_and_activation_poll():
    t = (ROOT / "tests/live_foreground.py").read_text()
    assert "t.away < 1.0" in t and "away_s=" in t
    src = (ROOT / "src/t3cu/server.py").read_text()
    seg = src.split('fg["activated"] = ax.activate_pid(target_app["pid"])', 1)[1][:400]
    assert "time.sleep(0.3)" not in seg and "activation_s" in seg
