"""Revision 2 of the H2H fix round: Fable's closed list (fable-review-fixround.md). Each of
Fable's nine mocked probes is a test here; all failed at 6dbfdb6. Mocked: no test reads or
drives the live desktop."""
import pytest

from t3cu import ax, server
from test_fix_h2h import TE, _call, _Node, out, slider, te  # noqa: F401
from test_fix_h2h_rev1 import _small_dialog


# --- item 1: revert_value never writes a stale original -----------------------------------------

def test_probe_another_photo_selected_then_set_again_reverts_to_that_photos_value(slider):
    r1 = out(_call("set_value", {"value": 0.1, "ref": "e1"}))
    assert r1["original_value"] == 0.0
    slider.v = 0.5  # the same Develop slider now shows another photo
    r2 = out(_call("set_value", {"value": 0.7, "ref": "e1"}))
    assert r2["previous_value"] == 0.5 and r2["original_value"] == 0.5 and "original_reset" in r2
    back = out(_call("revert_value", {"ref": "e1"}))
    assert slider.v == 0.5 and back["restored"] is True  # not photo A's 0.0


def test_probe_human_dragged_the_slider_revert_refuses_and_writes_nothing(slider, monkeypatch):
    out(_call("set_value", {"value": 0.1, "ref": "e1"}))
    slider.v = 0.9  # The user drags it manually
    writes = []
    monkeypatch.setattr(ax, "set_value", lambda e, v: writes.append(v) or (True, "ok"))
    with pytest.raises(Exception, match="changed since your last set_value.*Nothing was written"):
        _call("revert_value", {"ref": "e1"})
    assert writes == [] and slider.v == 0.9
    assert "e1" in server.ORIGINALS  # kept: a later set_value restarts it from the value found then


def test_revert_rechecks_after_the_idle_wait(slider, monkeypatch):
    """The user may move the slider while _act waits for them to go idle: the guard runs again just
    before the write, not only before the wait."""
    from t3cu import safety
    out(_call("set_value", {"value": 0.1, "ref": "e1"}))
    real_lock = safety.check_lock

    def user_moves_it_during_the_wait(*a, **k):  # runs after precheck, before the write
        slider.v = 0.9
        return real_lock(*a, **k)
    monkeypatch.setattr(safety, "check_lock", user_moves_it_during_the_wait)
    writes = []
    monkeypatch.setattr(ax, "set_value", lambda e, v: writes.append(v) or (True, "ok"))
    with pytest.raises(Exception, match="changed since your last set_value"):
        _call("revert_value", {"ref": "e1"})
    assert writes == [] and slider.v == 0.9


def test_set_set_revert_on_the_same_photo_still_restores_the_first_value(slider):
    out(_call("set_value", {"value": 0.1, "ref": "e1"}))
    r2 = out(_call("set_value", {"value": 0.25, "ref": "e1"}))
    assert r2["original_value"] == 0.0 and "original_reset" not in r2
    back = out(_call("revert_value", {"ref": "e1"}))
    assert slider.v == 0.0 and back["restored"] is True and server.ORIGINALS == {}


# --- item 2: the input-indicator rule needs the orb, or a truly empty window ---------------------

def _deep(node, levels):
    for _ in range(levels):
        node = _Node("AXGroup", [node])
    return [node]


@pytest.mark.parametrize("children", [
    [_Node("AXImage")],
    [_Node("AXSlider", AXValue=0.5)],
    _deep(_Node("AXStaticText", AXValue="No subject detected"), 4),  # depth 5
    _deep(_Node("AXButton", AXTitle="OK"), 4),                         # depth 5
    [_Node("AXButton", AXTitle="", AXIdentifier="CloseButton")],
    [_Node("AXLink", AXTitle="")],
    _deep(_Node("AXImage"), 6),  # content beyond the old 4-level reach
], ids=["image-only", "slider-only", "text-depth5", "ok-depth5", "close-identifier", "link", "deep-content"])
def test_probe_small_untitled_windows_without_the_orb_stay_dialogs(monkeypatch, children):
    _small_dialog(monkeypatch, children)
    win = ax.list_windows("TextEdit", include_cg=False)["windows"][0]
    assert win["is_dialog"] is True and not win.get("input_indicator")
    assert any(v.get("is_dialog") for v in ax.window_snapshot(TE["pid"]).values())


@pytest.mark.parametrize("children", [
    [_Node("AXGroup", [_Node("AXButton", AXTitle="", AXDescription="Siri Waveform Orb", AXIdentifier="siri")],
           AXSubrole="AXHostingView")],
    [],
    [_Node("AXGroup", [_Node("AXStaticText", AXValue="")])],
], ids=["live-orb-bubble", "empty", "only-empty-text"])
def test_orb_bubble_and_truly_empty_windows_are_suppressed(monkeypatch, children):
    _small_dialog(monkeypatch, children)
    win = ax.list_windows("TextEdit", include_cg=False)["windows"][0]
    assert win["input_indicator"] is True and win["is_dialog"] is False


def test_a_window_too_big_to_read_is_reported(monkeypatch):
    _small_dialog(monkeypatch, [_Node("AXGroup") for _ in range(300)])
    assert ax.list_windows("TextEdit", include_cg=False)["windows"][0]["is_dialog"] is True


def test_orb_plus_anything_meaningful_is_reported():
    rec = {"subrole": "AXDialog", "modal": False, "title": "", "frame": [0, 0, 280, 168]}
    orb = ("AXButton", "", "Siri Waveform Orb", "siri")
    assert ax.looks_like_input_indicator(rec, [orb, ("AXButton", "", "", "")])
    assert not ax.looks_like_input_indicator(rec, [orb, ("AXButton", "", "", "CloseButton")])
    assert not ax.looks_like_input_indicator(rec, [orb, ("AXImage", "", "", "")])
    assert not ax.looks_like_input_indicator(rec, None)


# --- item 3: select_text's lookup names the locked screen ---------------------------------------

def test_select_text_while_locked_names_the_locked_screen(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "screen_is_locked", lambda: True)
    monkeypatch.setattr(ax, "focused_element", lambda pid: None)
    with pytest.raises(Exception) as e:
        _call("select_text", {"start": 0, "length": 1, "app": "TextEdit"})
    assert "REFUSED: the Mac's screen is locked" in str(e.value)
    assert isolated_home.events == []


# --- item 5 moved to test_fix_h2h_rev3.py: Revision 3 replaced the time-window own-event rule
# (it masked the user's input for whole bursts, Neon rev-2 finding 1) with a source-tagged event tap.
