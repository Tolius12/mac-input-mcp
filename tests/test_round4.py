"""Round 4 (Fable's audit of round 3 + Neon's round-3 nits). Each of Fable's probes P1-P8 is
here inverted: it now asserts the SAFE behaviour. All mocked: no real events."""
import json
import os
import re
import time
from pathlib import Path

import pytest

from conftest import FOREIGN_PID, REAL
from t3cu import ax, inputs, safety, server
from t3cu.coords import Space
from test_background import LR, LR_WIN, T3, desk, out  # noqa: F401
from test_round2 import DOC_A, DOC_B, TE, te  # noqa: F401

TERM = {"pid": 904242, "name": "Terminal", "bundle_id": "com.apple.Terminal"}
NOTES = {"pid": 900777, "name": "Notes", "bundle_id": "com.apple.Notes"}
ROOT = Path(__file__).resolve().parents[1]


def log_lines():
    p = safety.home() / "actions.log"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


# --- 1. app guard on bundle id / category / what the app opens; fail closed ----------------

FABLE_TABLE = [("cmux", "com.cmuxterm.app"), ("Rex", "com.superlogical.rex"),
               ("Cursor", "com.todesktop.230313mzl4w4u92"), ("Code", "com.microsoft.VSCode"),
               ("Script Editor", "com.apple.ScriptEditor2"), ("Passwords", "com.apple.Passwords"),
               ("Antigravity IDE", "com.google.antigravity-ide"), ("Herdr", "dev.herdr.app"),
               ("T3 Code (Beta)", "com.t3tools.t3code"), ("ChatGPT", "com.openai.codex"),
               ("Claude", "com.anthropic.claudefordesktop"), ("Ghostty", "com.mitchellh.ghostty"),
               ("Terminal", "com.apple.Terminal"), ("System Settings", "com.apple.systempreferences"),
               ("Keychain Access", "com.apple.keychainaccess"), ("Warp", "dev.warp.Warp-Stable"),
               ("iTerm2", "com.googlecode.iterm2"), ("Automator", "com.apple.Automator")]


@pytest.mark.parametrize("name,bid", FABLE_TABLE)
def test_P6_guard_blocks_every_row_of_fables_table(name, bid):
    with pytest.raises(safety.Refused, match="App guard"):
        safety.check_app(name, bid)


@pytest.mark.parametrize("name,bid", FABLE_TABLE)
def test_guard_blocks_by_bundle_id_even_under_an_innocent_name(name, bid):
    with pytest.raises(safety.Refused, match="App guard"):
        safety.check_app("Photo Helper", bid)


def test_guard_ignores_category_and_blocks_by_terminal_document_types(monkeypatch):
    """The developer-tools category alone is not a refusal (it also marks
    photo and audio apps); shell-handler declarations still are."""
    plists = {"com.example.newterm": {"LSApplicationCategoryType": "public.app-category.developer-tools"},
              "com.example.sh-host": {"CFBundleDocumentTypes": [
                  {"LSItemContentTypes": ["public.unix-executable"]}]},
              "com.example.notes": {"LSApplicationCategoryType": "public.app-category.productivity"}}
    monkeypatch.setattr(safety, "bundle_plist", lambda bid: plists.get(bid))
    safety.check_app("Fresh Term", "com.example.newterm")
    with pytest.raises(safety.Refused, match="terminal or shell host"):
        safety.check_app("Shelly", "com.example.sh-host")
    safety.check_app("Notes Pro", "com.example.notes")


def test_guard_fails_closed_when_unidentified(monkeypatch):
    with pytest.raises(safety.Refused, match="can't identify"):
        safety.check_app("Some App", "")
    with pytest.raises(safety.Refused, match="can't identify"):
        safety.check_app(None, None)
    monkeypatch.setattr(safety, "bundle_plist", lambda bid: None)  # bundle can't be read
    with pytest.raises(safety.Refused, match="fail closed"):
        safety.check_app("Mystery", "com.example.mystery")


def test_guard_override_by_name_or_bundle_id(monkeypatch):
    monkeypatch.setenv("T3CU_ALLOW_APPS", "com.superlogical.rex")
    safety.check_app("Rex", "com.superlogical.rex")


def test_guard_on_the_real_installed_bundles():
    """Read-only: the real Info.plists on this Mac (skips apps that are not installed)."""
    real = REAL["bundle_plist"]
    checked = 0
    for name, bid in FABLE_TABLE:
        if real(bid) is None:
            continue
        checked += 1
        with pytest.raises(safety.Refused):
            safety.check_app(name, bid)
    for name, bid in [("TextEdit", "com.apple.TextEdit"), ("Preview", "com.apple.Preview")]:
        if real(bid) is not None:
            os.environ.pop("T3CU_ALLOW_APPS", None)
            info = real(bid)
            assert safety.app_kind(bid, info) is None, name
    if not checked:
        pytest.skip("none of the guarded apps is installed here")


def test_background_type_into_cmux_refused(desk, isolated_home, monkeypatch):
    cmux = {"pid": 909090, "name": "cmux", "bundle_id": "com.cmuxterm.app"}
    monkeypatch.setattr(ax, "find_app", lambda n: cmux)
    with pytest.raises(RuntimeError, match="App guard"):
        server.type_text("rm -rf ~\n", app="cmux")
    assert isolated_home.events == []


# --- 2. target is the user's frontmost app -------------------------------------------------------

def test_P5_frontmost_target_never_switches_its_key_window(te, isolated_home, monkeypatch):
    te["front"] = TE                      # The user is IN TextEdit, typing in doc B
    calls = []
    monkeypatch.setattr(inputs, "wait_for_idle",
                        lambda **k: calls.append("idle") or {"idle": True, "waited": 4.0, "idle_seconds": 3.1})
    monkeypatch.setattr(ax, "focused_window_id", lambda pid, **k: DOC_B)
    with pytest.raises(RuntimeError, match="switching it would move the human's typing"):
        server.type_text("Z", app="TextEdit", window="t3cu-A")
    assert calls == ["idle"]                              # waited for idle first
    assert ("focus", DOC_A) not in te["events"]           # key window never switched
    assert isolated_home.events == []


def test_frontmost_target_waits_for_idle_and_says_so(te, isolated_home, monkeypatch):
    te["front"] = TE
    calls = []
    monkeypatch.setattr(inputs, "wait_for_idle",
                        lambda **k: calls.append("idle") or {"idle": True, "waited": 4.0, "idle_seconds": 3.1})
    monkeypatch.setattr(ax, "focused_window_id", lambda pid, **k: DOC_B)
    res = out(server.type_text("Z", app="TextEdit", window="t3cu-B"))
    assert calls == ["idle"] and res["ok"]
    assert "target_was_frontmost" in res and res["keyboard_window"]["frontmost_target"] is True
    assert ("focus", DOC_B) not in te["events"]


def test_frontmost_target_refused_while_human_active(te, isolated_home, monkeypatch):
    te["front"] = TE
    monkeypatch.setattr(inputs, "wait_for_idle",
                        lambda **k: {"idle": False, "waited": 30.0, "idle_seconds": 0.2})
    with pytest.raises(RuntimeError, match="the app the human is using"):
        server.type_text("Z", app="TextEdit", window="t3cu-B")
    assert isolated_home.events == []
    assert log_lines()[-1]["result"].startswith("refused")


def test_frontmost_target_pointer_also_waits(desk, isolated_home, monkeypatch):
    desk["front"] = LR
    calls = []
    monkeypatch.setattr(inputs, "wait_for_idle",
                        lambda **k: calls.append("idle") or {"idle": True, "waited": 0.0, "idle_seconds": 9})
    out(server.click(10, 10))
    assert calls == ["idle"]


def test_background_target_not_frontmost_does_not_wait(desk, isolated_home, monkeypatch):
    monkeypatch.setattr(inputs, "wait_for_idle", lambda **k: pytest.fail("must not wait"))
    out(server.type_text("x", app="Lightroom"))


# --- 3. foreground pointer guard runs AFTER the idle wait, at every point ------------------

def test_P1_terminal_arriving_during_idle_wait_gets_no_click(desk, isolated_home, monkeypatch):
    desk["under"] = LR

    def waiting(**k):
        desk["under"] = TERM              # The user moved a Terminal window there while active
        return {"idle": True, "waited": 12.0, "idle_seconds": 3.0}
    monkeypatch.setattr(inputs, "wait_for_idle", waiting)
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.click(10, 10, mode="foreground")
    assert isolated_home.events == []


def test_P8_foreground_drag_end_point_is_guarded(desk, isolated_home, monkeypatch):
    looked = []

    def under(x, y):
        looked.append((round(x), round(y)))
        return TERM if x > 0 else LR      # the end point lies over a Terminal window
    monkeypatch.setattr(ax, "app_at_point", under)
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.drag(10, 10, 1500, 500, mode="foreground")
    assert len(set(looked)) >= 2 and isolated_home.events == []


def test_foreground_drag_stops_when_a_window_slides_under_it_midway(desk, isolated_home, monkeypatch):
    desk["under"] = LR
    n = {"c": 0}

    def under(x, y):
        n["c"] += 1
        return TERM if n["c"] > 8 else LR
    monkeypatch.setattr(ax, "app_at_point", under)
    with pytest.raises(RuntimeError, match="STOPPED"):
        server.drag(10, 10, 20, 20, steps=20, mode="foreground")
    kinds = [e[1] for e in isolated_home.events if e[0] == "mouse"]
    assert kinds[-1] == "up"                       # the pressed button was released
    assert kinds.count("drag") < 20


# --- 4. kill switch before every event ----------------------------------------------------------

def test_P2_stop_created_during_idle_wait_is_honoured(desk, isolated_home, monkeypatch):
    desk["under"] = LR

    def waiting(**k):
        safety.stop_path().touch()
        return {"idle": True, "waited": 20.0, "idle_seconds": 3.0}
    monkeypatch.setattr(inputs, "wait_for_idle", waiting)
    with pytest.raises(RuntimeError, match="Kill switch"):
        server.click(10, 10, mode="foreground")
    assert isolated_home.events == []


def test_P2b_stop_interrupts_long_typing(desk, isolated_home, monkeypatch):
    n = {"c": 0}
    orig = type(isolated_home).unicode

    def uni(self, ch, down):
        n["c"] += 1
        if n["c"] == 3:
            safety.stop_path().touch()
        return orig(self, ch, down)
    monkeypatch.setattr(type(isolated_home), "unicode", uni)
    with pytest.raises(RuntimeError, match="STOPPED after 3 events"):
        server.type_text("x" * 200, app="Lightroom")
    uni_events = [e for e in isolated_home.events if e[0] == "unicode"]
    assert len(uni_events) == 4                     # 3 posted + the release of the held char
    assert uni_events[-1][2] is False               # nothing left held down
    assert log_lines()[-1]["result"].startswith("stopped after 3 events")


def test_stop_interrupts_key_repeat_and_releases(desk, isolated_home, monkeypatch):
    n = {"c": 0}
    orig = type(isolated_home).key

    def key(self, code, down, flags=0):
        n["c"] += 1
        if n["c"] == 5:
            safety.stop_path().touch()
        return orig(self, code, down, flags)
    monkeypatch.setattr(type(isolated_home), "key", key)
    with pytest.raises(RuntimeError, match="STOPPED"):
        server.key("right", repeat=100, app="Lightroom")
    keys = [e for e in isolated_home.events if e[0] == "key"]
    assert len(keys) == 6 and keys[-1][2] is False  # 5 posted, then the held key released


def test_stop_interrupts_background_drag_and_releases_button(desk, isolated_home, monkeypatch):
    n = {"c": 0}
    orig = type(isolated_home).mouse

    def mouse(self, kind, *a, **k):
        n["c"] += 1
        if n["c"] == 6:
            safety.stop_path().touch()
        return orig(self, kind, *a, **k)
    monkeypatch.setattr(type(isolated_home), "mouse", mouse)
    with pytest.raises(RuntimeError, match="STOPPED"):
        server.drag(10, 10, 300, 300, steps=500)
    kinds = [e[1] for e in isolated_home.events if e[0] == "mouse"]
    assert kinds[-1] == "up" and len(kinds) < 10


def test_stop_checked_right_before_an_accessibility_action(desk, isolated_home, monkeypatch):
    """set_value/menu post one AX call: STOP appearing after the first checks still stops it."""
    el = object()
    monkeypatch.setattr(server.REFS, "get", lambda r: el)
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXTextField"})
    monkeypatch.setattr(ax, "element_app", lambda e: LR)
    called = []
    monkeypatch.setattr(ax, "set_value", lambda e, v: called.append(v) or (True, "ok"))
    real_lock = safety.check_lock

    def lock_then_stop(**k):
        r = real_lock(**k)
        safety.stop_path().touch()
        return r
    monkeypatch.setattr(safety, "check_lock", lock_then_stop)
    with pytest.raises(RuntimeError, match="Kill switch"):
        server.set_value("1", ref="e1")
    assert called == []


# --- 5. keyboard needs an explicit target -------------------------------------------------------

def test_P3_key_without_app_never_reaches_the_humans_frontmost_app(desk, isolated_home):
    server.SPACES.__init__()
    desk["front"] = NOTES
    for call in (lambda: server.type_text("hello"), lambda: server.key("return"),
                 lambda: server.type_text("hello", mode="foreground")):
        with pytest.raises(RuntimeError, match="explicit target"):
            call()
    assert isolated_home.events == []
    assert all(l["result"].startswith("refused") for l in log_lines())


def test_P4_global_click_without_app_on_humans_app_waits_for_idle(desk, isolated_home, monkeypatch):
    """A click with no window screenshot targets the app under the point; when that is the user's
    frontmost app it is focus-taking work: it waits for idle (and refuses while they are active)."""
    server.SPACES.__init__()
    desk["front"] = NOTES
    desk["under"] = NOTES
    monkeypatch.setattr(ax, "find_app", lambda n: NOTES)
    monkeypatch.setattr(inputs, "wait_for_idle", lambda **k: {"idle": False, "waited": 30, "idle_seconds": 0.1})
    with pytest.raises(RuntimeError, match="the app the human is using"):
        server.click(10, 10, space="global")
    assert isolated_home.events == []


# --- 6. sibling window covering the point --------------------------------------------------------

def _shot_of_doc_a():
    server.SPACES.__init__()
    server.SPACES.add(Space(id="s1", target=f"window:{DOC_A}", kind="window_capture", origin_x=0, origin_y=0,
                            width_pts=800, height_pts=600, img_w=800, img_h=600, window_id=DOC_A,
                            pid=TE["pid"], part_ids=(DOC_A, 9100)))


def test_click_on_window_shot_refused_when_a_sibling_covers_the_point(te, isolated_home, monkeypatch):
    _shot_of_doc_a()
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: DOC_B)
    for m in ("background", "foreground"):
        with pytest.raises(RuntimeError, match="covered by another window"):
            server.click(100, 100, mode=m)
    assert isolated_home.events == []


def test_click_on_window_shot_allowed_on_its_own_window_or_composited_panel(te, isolated_home, monkeypatch):
    _shot_of_doc_a()
    for wid in (DOC_A, 9100):
        monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y, w=wid: w)
        res = out(server.click(100, 100))
        assert res["ok"]


# --- 7. docs honesty: moved to tests/test_docs.py (one skill, step 5) ---------------------------


# --- P7 + Neon's round-3 nits ---------------------------------------------------------------------

def test_P7_unlock_force_never_breaks_a_live_foreign_lock(isolated_home):
    safety._write_lock({"owner": "other", "pid": FOREIGN_PID, "session": "x", "acquired_at": 0,
                        "refreshed_at": time.time(), "ttl": 600.0})
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.unlock()
    assert safety.lock_status()["locked"]
    with pytest.raises(RuntimeError, match="^REFUSED"):
        server.lock()
    assert safety.read_lock()["owner"] == "other"


def test_R3_1_press_element_screenshot_targets_the_refs_window(desk, isolated_home, monkeypatch):
    el = object()
    monkeypatch.setattr(server.REFS, "get", lambda r: el)
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXButton", "center": [5, 5]})
    monkeypatch.setattr(ax, "element_app", lambda e: LR)
    monkeypatch.setattr(ax, "element_window_id", lambda e, pid: 4321)
    monkeypatch.setattr(ax, "press", lambda e: (True, "ok"))
    seen = {}
    monkeypatch.setattr(server, "_act", lambda *a, **k: seen.update(k) or [])
    server.press_element(ref="e1", screenshot_after=True)
    assert seen["shot_target"] == "window:4321"


def test_R3_2_element_window_id_finds_a_floating_panel(monkeypatch):
    el, win = object(), object()
    monkeypatch.setattr(ax, "get", lambda e, a: win if a == "AXWindow" else "Inspector")
    monkeypatch.setattr(ax, "frame", lambda w: (10.0, 10.0, 200.0, 300.0))
    monkeypatch.setattr(ax, "text", lambda v: v)
    monkeypatch.setattr(ax, "cg_windows", lambda pid, on_screen_only=True: [
        {"window_id": 1, "layer": 0, "frame": [0, 0, 900, 700], "name": "Main"},
        {"window_id": 2, "layer": 3, "frame": [10, 10, 200, 300], "name": "Inspector"}])
    assert REAL["element_window_id"](el, 42) == 2


def test_R3_4_precheck_refuses_before_taking_the_lock_and_unowned_is_audited(desk, isolated_home, monkeypatch):
    el = object()
    monkeypatch.setattr(server.REFS, "get", lambda r: el)
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXButton", "enabled": False})
    monkeypatch.setattr(ax, "element_app", lambda e: LR)
    with pytest.raises(RuntimeError, match="disabled"):
        server.press_element(ref="e1")
    assert not safety.lock_status()["locked"]       # refused without auto-taking the lock
    monkeypatch.setattr(ax, "element_app", lambda e: None)
    with pytest.raises(RuntimeError, match="owns this element"):
        server.set_value("x", ref="e1")
    assert log_lines()[-1]["tool"] == "set_value" and log_lines()[-1]["result"].startswith("refused")


def test_live_foreground_script_is_gated(monkeypatch):
    import subprocess, sys
    env = {k: v for k, v in os.environ.items() if k != "T3CU_LIVE_FOREGROUND"}
    p = subprocess.run([sys.executable, str(ROOT / "tests/live_foreground.py")], env=env,
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 3 and "skipped" in p.stdout
