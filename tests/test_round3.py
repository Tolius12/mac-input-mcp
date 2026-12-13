"""Round-3 fixes (Neon's re-score): focus restore only undoes the TARGET's steals, ref-based
set_value/select_text read the referenced element and its window, disabled-item refusals go
through the safety path and the audit log, attached_windows with an off-screen main. Mocked."""
import json

import pytest

from conftest import REAL
from t3cu import ax, safety, server
from test_round2 import DOC_A, DOC_B, T3, TE, W, out, te, ts  # noqa: F401  (te is a fixture)

NOTES = {"pid": 900777, "name": "Notes", "bundle_id": "com.apple.Notes"}
PANEL = {"pid": 900888, "name": "Open and Save Panel Service",
         "bundle_id": "com.apple.appkit.xpc.openAndSavePanelService"}


def _log():
    p = safety.home() / "actions.log"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


# --- R2-1: never yank the human back from an app they switched to --------------------------------

def test_human_switch_during_settle_is_left_alone(te, isolated_home, monkeypatch):
    def sleep(s):
        te["events"].append(("sleep", s))
        if s == 0.5:
            te["front"] = NOTES  # The user clicks over to Notes while the action settles
    monkeypatch.setattr(server.time, "sleep", sleep)
    res = out(server.key("left", app="TextEdit", settle=0.5))
    assert ("activate", T3["pid"]) not in te["events"]  # nothing pulled them back
    assert te["front"] == NOTES and res["frontmost_after"] == "Notes"
    assert "focus_restored" not in res and "ATTENTION" not in res
    assert res["focus_left_alone"]["frontmost"] == "Notes"


def test_human_switch_right_after_action_is_left_alone(te, isolated_home, monkeypatch):
    from t3cu import inputs
    orig = inputs.type_text

    def switching(text, backend=None):
        te["front"] = NOTES
        return orig(text, backend=backend)
    monkeypatch.setattr(inputs, "type_text", switching)
    res = out(server.type_text("x", app="TextEdit", settle=0.5))
    assert te["activated"] == [] and te["front"] == NOTES
    assert res["focus_left_alone"]["when"] == "right after the action"


def test_target_dialog_or_its_panel_taking_front_is_still_restored(te, isolated_home, monkeypatch):
    def sleep(s):
        if s == 0.5:
            te["front"] = PANEL  # the target's out-of-process save panel came forward
    monkeypatch.setattr(server.time, "sleep", sleep)
    real_activate = ax.activate_pid
    monkeypatch.setattr(ax, "activate_pid", lambda pid: te.__setitem__("front", T3) or True
                        if pid == T3["pid"] else real_activate(pid))
    res = out(server.key("left", app="TextEdit", settle=0.5))
    assert res["focus_restored"][-1]["from"] == PANEL["name"] and te["front"] == T3


def test_caused_by_action_pure():
    assert server._caused_by_action(TE, TE["pid"])
    assert server._caused_by_action(PANEL, TE["pid"])
    assert not server._caused_by_action(NOTES, TE["pid"])
    assert not server._caused_by_action(None, TE["pid"])


def test_no_attention_when_human_moved_focus(te, isolated_home, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda s: te.__setitem__("front", NOTES) if s == 0.5 else None)
    res = out(server.key("left", app="TextEdit", settle=0.5))
    assert "ATTENTION" not in res


def test_attention_when_target_keeps_front_after_restore(te, isolated_home, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda s: te.__setitem__("front", TE) if s == 0.5 else None)
    monkeypatch.setattr(ax, "activate_pid", lambda pid: False)  # restore fails: TextEdit stays front
    res = out(server.key("left", app="TextEdit", settle=0.5))
    assert "ATTENTION" in res and res["focus_restored"][-1]["ok"] is False


# --- R2-2: ref-based edits read the referenced element and ITS window ----------------------------

def _ref_element(te, monkeypatch):
    el = object()
    monkeypatch.setattr(server.REFS, "get", lambda r: el)
    monkeypatch.setattr(server, "_element", lambda *a: el)
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXTextArea", "value": "v"})
    monkeypatch.setattr(ax, "text_state", lambda pid: pytest.fail("must read the ref, not the focused element"))
    te["el_wid"] = DOC_A  # the ref lives in A; B is the focused document
    assert te["focused_doc"] == DOC_B
    return el


def test_set_value_by_ref_on_unfocused_window_reports_that_window(te, isolated_home, monkeypatch):
    el = _ref_element(te, monkeypatch)
    seen = []
    monkeypatch.setattr(ax, "set_value", lambda e, v: seen.append(e) or (True, "ok"))
    te["set_text"](ts(digest="a", n=5), ts(digest="b", n=12))
    res = out(server.set_value("hello world!", ref="e1"))
    assert seen == [el]
    assert res["target_window_id"] == DOC_A and res["target_window_title"] == "t3cu-A"
    assert res["changed"] is True and "ax_value" in res["change_evidence"] and "WARNING" not in res


def test_select_text_by_ref_on_unfocused_window_reports_that_window(te, isolated_home, monkeypatch):
    el = _ref_element(te, monkeypatch)
    monkeypatch.setattr(ax, "get", lambda e, a: None)
    monkeypatch.setattr(ax, "_range_of", lambda v: (0, 5))
    monkeypatch.setattr(ax, "set_selection", lambda e, s, n: (e is el, "ok"))
    te["set_text"](ts(sel=(5, 0)), ts(sel=(0, 5)))
    res = out(server.select_text(0, 5, ref="e1"))
    assert res["target_window_id"] == DOC_A and res["target_window_title"] == "t3cu-A"
    assert res["changed"] is True and res["change_evidence"] == ["ax_selection"]


def test_text_state_of_matches_text_state_shape(monkeypatch):
    vals = {"AXValue": "hello", "AXRole": "AXTextArea", "AXWindow": None, "AXSelectedTextRange": "R"}
    monkeypatch.setattr(ax, "get", lambda e, a: vals.get(a))
    monkeypatch.setattr(ax, "_range_of", lambda v: (2, 0))
    monkeypatch.setattr(ax, "caret_rect", lambda e, r: None)
    st = ax.text_state_of("EL")
    assert st["value_len"] == 5 and st["selection"] == [2, 0] and "hello" not in json.dumps(st)
    assert ax.text_state_of(None) is None


def test_element_window_id_matches_frame_then_title(monkeypatch):
    win = object()
    monkeypatch.setattr(ax, "get", lambda e, a: {"AXWindow": win, "AXTitle": "Doc A"}.get(a) if e in ("EL", win) else None)
    monkeypatch.setattr(ax, "frame", lambda e: (0, 0, 500, 400))
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [
        W(10, (0, 0, 500, 400), name="Doc B"), W(11, (0, 0, 500, 400), name="Doc A"), W(12, (9, 9, 50, 50))])
    assert REAL["element_window_id"]("EL", 500) == 11
    monkeypatch.setattr(ax, "get", lambda e, a: None)
    assert REAL["element_window_id"]("EL", 500) is None


# --- R2-3: disabled-item refusals go through the safety path and are audited ---------------------

def test_disabled_menu_refusal_is_audited_and_prefixed(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "find_menu_item", lambda app, path: (object(), TE, ["Edit", "Select All"]))
    monkeypatch.setattr(ax, "get", lambda e, a: False if a == "AXEnabled" else None)
    monkeypatch.setattr(ax, "press", lambda e: pytest.fail("must not press"))
    with pytest.raises(RuntimeError, match=r"^REFUSED: Menu item Edit > Select All is disabled"):
        server.menu("TextEdit", "Edit > Select All")
    rec = _log()[-1]
    assert rec["tool"] == "menu" and rec["result"].startswith("refused: Menu item")


def test_disabled_press_element_refusal_is_audited(te, isolated_home, monkeypatch):
    monkeypatch.setattr(server, "_element", lambda *a: object())
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXButton", "enabled": False,
                                                                     "center": (10, 10)})
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    monkeypatch.setattr(ax, "press", lambda e: pytest.fail("must not press"))
    with pytest.raises(RuntimeError, match=r"^REFUSED: Element is disabled"):
        server.press_element(ref="e1")
    assert _log()[-1]["result"].startswith("refused: Element is disabled")
    assert isolated_home.events == []  # no click fallback either


def test_kill_switch_beats_disabled_check(te, isolated_home, monkeypatch):
    (safety.home() / "STOP").write_text("x")
    monkeypatch.setattr(ax, "find_menu_item", lambda app, path: (object(), TE, ["Edit", "Select All"]))
    monkeypatch.setattr(ax, "get", lambda e, a: False if a == "AXEnabled" else None)
    with pytest.raises(RuntimeError) as e:
        server.menu("TextEdit", "Edit > Select All")
    assert str(e.value).startswith("REFUSED: Kill switch") and "AXEnabled" not in str(e.value)
    assert _log()[-1]["tool"] == "menu"


def test_guarded_app_beats_disabled_check(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "find_menu_item", lambda app, path: (object(), T3, ["Edit", "Select All"]))
    monkeypatch.setattr(ax, "get", lambda e, a: False if a == "AXEnabled" else None)
    with pytest.raises(RuntimeError) as e:
        server.menu("T3 Code", "Edit > Select All")
    assert str(e.value).startswith("REFUSED:") and "AXEnabled" not in str(e.value)


# --- R2-5: off-screen main composites nothing over it --------------------------------------------

def test_attached_windows_offscreen_main_returns_only_main():
    main = W(1, (0, 0, 500, 400), name="Hidden doc")
    others = [W(7, (10, 10, 300, 300), name="Other app"), W(8, (0, 0, 100, 100), layer=101)]
    assert ax.attached_windows(others, main) == [main]
