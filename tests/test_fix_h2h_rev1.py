"""Mocked tests for the pointer overlay, window detection and app controls."""
import json

import pytest
from PIL import Image

from t3cu import ax, safety, screen, server
from t3cu.coords import SpaceRegistry
from test_fix_h2h import LRAPP, TE, _call, _indicator_app, _Node, _Slider, _w, out, slider, te  # noqa: F401


# --- finding 1: unlock on a pointer-free session never starts the ghost helper ------------------

def test_unlock_without_any_pointer_action_does_not_spawn_the_ghost(monkeypatch, isolated_home):
    from t3cu import ghost
    monkeypatch.setenv("T3CU_GHOST", "1")
    spawned = []
    server.GHOST = ghost.GhostClient(owner="neon", popen=lambda *a, **k: spawned.append(a) or None)
    assert out(server.lock_status())["ghost"] == "idle (starts on first pointer action)"
    server.unlock()
    assert spawned == [] and server.GHOST.proc is None
    assert out(server.lock_status())["ghost"] == "idle (starts on first pointer action)"


def test_hide_on_a_running_helper_still_sends_hide(monkeypatch, isolated_home):
    from conftest import FakeProc
    from t3cu import ghost
    monkeypatch.setenv("T3CU_GHOST", "1")
    proc = FakeProc()
    g = ghost.GhostClient(owner="neon", popen=lambda *a, **k: proc)
    g.move(1, 1)
    assert g.hide() and proc.lines()[-1] == {"op": "hide"}


# --- finding 2: set_value reports text and logs identifiers only by length ------------------

def test_set_value_does_not_echo_pre_edit_text_and_logs_only_identifier_length(slider, monkeypatch):
    slider.v = "private note"
    monkeypatch.setattr(ax, "set_value", lambda e, v: (setattr(e, "v", v), (True, "ok"))[1])
    r = out(_call("set_value", {"value": "secret two", "app": "TextEdit", "identifier": "First Text View"}))
    dumped = json.dumps(r)
    assert "private" not in dumped and "secret" not in dumped
    assert r["previous_value_len"] == 12 and r["new_value_len"] == 10 and "value" not in r["element"]
    log = [json.loads(line) for line in (safety.home() / "actions.log").read_text().splitlines()]
    entry = next(e for e in log if e.get("tool") == "set_value")
    assert entry["args"]["identifier_len"] == len("First Text View")
    assert "First Text View" not in json.dumps(entry)


def test_set_value_on_a_number_still_shows_the_numbers(slider):
    r = out(_call("set_value", {"value": 0.1, "ref": "e3"}))
    assert r["element"]["value"] == "0.0" and r["new_value"] == "0.1" and r["previous_value"] == 0.0


# --- finding 3: a small untitled warning with text or a real button is still a dialog -----------

def _small_dialog(monkeypatch, children):
    bubble = _Node("AXWindow", children, AXSubrole="AXDialog", AXTitle="")
    app = _Node("AXApplication", AXWindows=[bubble])
    monkeypatch.setattr(ax, "find_app", lambda name: TE)
    monkeypatch.setattr(ax, "app_element", lambda pid: app)
    monkeypatch.setattr(ax, "get", lambda el, a: el.attrs.get(a))
    monkeypatch.setattr(ax, "frame", lambda el: (0.0, 0.0, 300.0, 120.0))
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])


@pytest.mark.parametrize("children", [
    [_Node("AXStaticText", AXValue="The disk is almost full.")],
    [_Node("AXButton", AXTitle="", AXDescription="close")],
    [_Node("AXGroup", [_Node("AXStaticText", AXValue="Export failed"),
                       _Node("AXButton", AXTitle="", AXDescription="")])],
], ids=["static-text", "described-close-button", "text-and-blank-button"])
def test_small_untitled_warning_with_text_or_a_button_is_reported(monkeypatch, children):
    _small_dialog(monkeypatch, children)
    lw = ax.list_windows("TextEdit", include_cg=False)
    win = lw["windows"][0]
    assert win["is_dialog"] is True and not win.get("input_indicator")
    assert any(v.get("is_dialog") for v in ax.window_snapshot(TE["pid"]).values())


def test_the_dictation_orb_is_still_suppressed(monkeypatch):
    _indicator_app(monkeypatch)
    assert ax.list_windows("TextEdit", include_cg=False)["windows"][0]["input_indicator"] is True


def test_looks_like_input_indicator_with_text_and_descriptions():
    rec = {"subrole": "AXDialog", "modal": False, "title": "", "frame": [0, 0, 280, 168]}
    assert ax.looks_like_input_indicator(rec, [("AXButton", "", "Siri Waveform Orb", "siri")])
    assert not ax.looks_like_input_indicator(rec, [("AXButton", "", "", "")])  # Rev2: needs the orb
    assert not ax.looks_like_input_indicator(rec, [("AXStaticText", "Low battery", "", "")])
    assert not ax.looks_like_input_indicator(rec, [("AXButton", "", "close", "")])
    assert ax.looks_like_input_indicator(rec, [("AXStaticText", "", "", "")])  # empty text draws nothing


# --- finding 4: pre-_act lookups name the locked screen -----------------------------------------

@pytest.fixture
def locked_no_windows(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "screen_is_locked", lambda: True)
    monkeypatch.setattr(ax, "find_elements", lambda app, refs=None, **q: {"matches": []})

    def no_menu(app, path):
        raise ValueError("Menu item 'Window' not found under menu bar. Available: []")
    monkeypatch.setattr(ax, "find_menu_item", no_menu)


@pytest.mark.parametrize("tool,args", [
    ("press_element", {"app": "TextEdit", "identifier": "DontSaveButton"}),
    ("set_value", {"value": "x", "app": "TextEdit", "title": "Body"}),
    ("menu", {"app": "TextEdit", "path": "Window > Zoom"}),
])
def test_lookups_while_locked_name_the_locked_screen(locked_no_windows, isolated_home, tool, args):
    with pytest.raises(Exception) as e:
        _call(tool, args)
    assert "REFUSED: the Mac's screen is locked" in str(e.value)
    assert isolated_home.events == []


def test_lookup_miss_while_unlocked_keeps_its_own_message(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "screen_is_locked", lambda: False)
    monkeypatch.setattr(ax, "find_elements", lambda app, refs=None, **q: {"matches": []})
    with pytest.raises(Exception, match="No element in 'TextEdit' matching identifier 'Nope'") as e:
        _call("press_element", {"app": "TextEdit", "identifier": "Nope"})
    assert "locked" not in str(e.value)


# --- finding 5: nits ----------------------------------------------------------------------------

def test_revert_value_takes_settle_and_screenshot_after_and_uses_originals_first(slider, monkeypatch):
    r1 = out(_call("set_value", {"value": 0.3, "ref": "e5"}))

    def evicted(ref):
        raise ValueError(f"Unknown or expired element ref '{ref}'. Call find_elements again.")
    monkeypatch.setattr(server.REFS, "get", evicted)
    seen = {}
    real = server._act

    def spy(tool, args, do, **k):
        seen.update(k)
        return real(tool, args, do, **k)
    monkeypatch.setattr(server, "_act", spy)
    back = out(_call("revert_value", {"ref": r1["ref"], "settle": 0, "screenshot_after": False}))
    assert back["restored"] is True and slider.v == 0.0 and seen["settle"] == 0


def test_find_elements_window_accepts_a_numeric_window_id(te, monkeypatch):
    a = _Node("AXWindow", [_Node("AXButton", AXTitle="Go")], AXTitle="Alpha")
    b = _Node("AXWindow", [_Node("AXButton", AXTitle="Go")], AXTitle="Beta")
    app = _Node("AXApplication", AXWindows=[a, b])
    monkeypatch.setattr(ax, "find_app", lambda name: TE)
    monkeypatch.setattr(ax, "app_element", lambda pid: app)
    monkeypatch.setattr(ax, "get", lambda el, k: el.attrs.get(k))
    monkeypatch.setattr(ax, "frame", lambda el: (0, 0, 10, 10) if el is a else (50, 50, 10, 10)
                        if el is b else None)
    monkeypatch.setattr(ax, "element_window_id_of_window", lambda w, pid: 111 if w is a else 222)
    res = out(_call("find_elements", {"app": "TextEdit", "role": "button", "window": 222}))
    assert [m["window"] for m in res["matches"]] == ["Beta"]


def test_all_children_skipped_does_not_claim_any_were_composited():
    main, panel = _w(5358, (0, 0, 400, 200)), _w(5771, (0, 20, 100, 150))
    _img, sp = screen.take(SpaceRegistry(), "window:5358", max_size=10000,
                           window_fn=lambda t: {"window_id": 5358, "pid": 902659, "app": LRAPP,
                                                "frame": main["frame"], "layer": 0, "title": "",
                                                "parts": [main, panel]},
                           window_capture_fn=lambda wid: Image.new(
                               "RGB", (400, 200) if wid == 5358 else (100, 150),
                               (90, 90, 90) if wid == 5358 else (0, 0, 0)))
    assert "composited" not in sp.label and "skipped 1 solid-black panel window(s) [5771]" in sp.label


def test_apps_md_names_window_develop_once():
    from pathlib import Path
    apps = (Path(__file__).parent.parent / "skill" / "t3-computer-use" / "APPS.md").read_text()
    assert apps.count("Window > Develop") + apps.count("Window › Develop") == 1
    assert "max_results=80" in apps
