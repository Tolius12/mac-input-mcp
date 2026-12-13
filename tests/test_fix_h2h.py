"""Fix round after the head-to-head (dev/head-to-head-result.md). Mocked: no test reads or
drives the live desktop."""
import asyncio
import json

import pytest
from PIL import Image

from t3cu import ax, screen, server
from t3cu.coords import SpaceRegistry
from test_round2 import TE, out, te  # noqa: F401  (te is a fixture)


def _call(tool, args):
    """Call a tool the way an MCP client does, through FastMCP's argument validation."""
    return asyncio.run(server.mcp.call_tool(tool, args))


def _schema(tool):
    tools = asyncio.run(server.mcp.list_tools())
    return next(t for t in tools if t.name == tool).inputSchema["properties"]


# --- fix 4: numbers for set_value, window ids and refs -------------------------------------------

def test_set_value_accepts_a_number_and_the_schema_stays_a_plain_string(te, isolated_home, monkeypatch):
    el = object()
    monkeypatch.setattr(server, "_element", lambda *a: el)
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXSlider", "value": "0"})
    monkeypatch.setattr(ax, "get", lambda e, a: 0.0 if a == "AXValue" else None)
    sent = []
    monkeypatch.setattr(ax, "set_value", lambda e, v: sent.append(v) or (True, "ok"))
    _call("set_value", {"value": 0.1, "ref": 17})
    assert sent == ["0.1"]
    props = _schema("set_value")
    assert props["value"]["type"] == "string" and props["ref"]["type"] == "string"
    assert _schema("key")["window"]["type"] == "string"


def test_window_id_given_as_a_number_reaches_the_tool_as_text(monkeypatch):
    seen = {}
    monkeypatch.setattr(server, "_act", lambda tool, args, do, **k: seen.update(args) or [server._text({})])
    monkeypatch.setattr(server, "_key_target", lambda app, mode, window: "")
    _call("key", {"combo": "left", "app": "TextEdit", "window": 5358})
    assert seen["window"] == "5358"


def test_ax_set_value_coerces_numeric_text_for_a_numeric_element(monkeypatch):
    got = []
    monkeypatch.setattr(ax, "get", lambda e, a: 0.0)
    monkeypatch.setattr(ax, "AXUIElementSetAttributeValue", lambda e, a, v: got.append(v) or 0)
    monkeypatch.setattr(ax, "AXUIElementPerformAction", lambda e, a: 0)
    for text in ("0.1", "5", "-0.35", "1e-2"):
        assert ax.set_value(object(), text)[0]
    assert got == [0.1, 5, -0.35, 0.01]
    assert all(isinstance(v, (int, float)) for v in got)


# --- fix 5: grid=true no longer paints the image magenta -----------------------------------------

@pytest.mark.parametrize("given,px", [(True, 100), (1, 100), (False, 0), (0, 0), (5, 20), (80, 80), ("true", 100)])
def test_grid_values(given, px):
    assert server._grid_px(given) == px


def test_grid_true_through_the_tool_draws_lines_not_a_solid_image(monkeypatch):
    seen = {}
    monkeypatch.setattr(server, "_shot", lambda target, max_size=1600, grid=0, fmt="jpeg":
                        seen.update(grid=grid) or (_FakeSpace(), server._text({})))
    monkeypatch.setattr(ax, "app_info", lambda pid: None)
    monkeypatch.setattr(ax, "frontmost_app", lambda: None)
    _call("screenshot", {"target": "1", "grid": True})
    assert seen["grid"] == 100


def test_annotate_never_draws_a_grid_finer_than_20px():
    img = Image.new("RGB", (200, 120), (255, 255, 255))
    reg = SpaceRegistry()
    from t3cu.coords import Space
    sp = Space(id="s1", target="1", kind="display", origin_x=0, origin_y=0, width_pts=200, height_pts=120,
               img_w=200, img_h=120)
    screen.annotate(img, sp, None, 1)
    magenta = sum(n for n, color in img.getcolors(200 * 120) if color == (255, 0, 255))
    assert magenta < 0.2 * 200 * 120  # a 1-px grid would make it ~100%


class _FakeSpace:
    pid = None

    def describe(self):
        return "Screenshot id 's1'."


# --- fix 1: target a button by AXIdentifier (TextEdit's DontSaveButton is titled "Delete") --------

class _Node:
    def __init__(self, role, children=(), **attrs):
        self.attrs = {"AXRole": role, "AXChildren": list(children), **attrs}


def _tree(monkeypatch):
    dont = _Node("AXButton", AXTitle="Delete", AXIdentifier="DontSaveButton")
    save = _Node("AXButton", AXTitle="Save", AXIdentifier="SaveButton")
    sheet = _Node("AXSheet", [save, dont])
    win = _Node("AXWindow", [sheet], AXTitle="Untitled 3")
    app = _Node("AXApplication", AXWindows=[win])
    monkeypatch.setattr(ax, "find_app", lambda name: TE)
    monkeypatch.setattr(ax, "app_element", lambda pid: app)
    monkeypatch.setattr(ax, "get", lambda el, a: el.attrs.get(a))
    monkeypatch.setattr(ax, "frame", lambda el: None)
    monkeypatch.setattr(ax, "actions", lambda el: [])
    return dont


def test_find_elements_by_exact_identifier(monkeypatch):
    dont = _tree(monkeypatch)
    refs = ax.RefStore()
    res = ax.find_elements("TextEdit", identifier="DontSaveButton", refs=refs)
    assert [m["title"] for m in res["matches"]] == ["Delete"]
    assert refs.get(res["matches"][0]["ref"]) is dont
    assert ax.find_elements("TextEdit", identifier="DontSave")["matches"] == []  # exact, not substring
    assert ax.find_elements("TextEdit", text_q="Don't Save")["matches"] == []    # why the title missed


def test_press_element_by_identifier_presses_dont_save(te, isolated_home, monkeypatch):
    dont = _tree(monkeypatch)
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    pressed = []
    monkeypatch.setattr(ax, "press", lambda e: pressed.append(e) or (True, "AXPress ok"))
    res = out(_call("press_element", {"app": "TextEdit", "identifier": "DontSaveButton"}))
    assert pressed == [dont] and res["method"] == "AXPress"
    with pytest.raises(Exception, match="identifier 'Nope'"):
        _call("press_element", {"app": "TextEdit", "identifier": "Nope"})


# --- fix 8: a locked Mac is named as the cause, not "no window titled ..." -----------------------

def test_window_refusal_while_the_mac_is_locked_says_so(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "screen_is_locked", lambda: True)
    monkeypatch.setattr(ax, "window_id_by_title", lambda pid, q: (_ for _ in ()).throw(
        ValueError(f"No window titled like '{q}'. Windows: []")))
    for _ in range(2):  # the retry used to give the same generic refusal
        with pytest.raises(RuntimeError) as e:
            server.type_text("x", app="TextEdit", window="H2H-D")
        msg = str(e.value)
        assert msg.startswith("REFUSED: the Mac's screen is locked") and "No window titled like" in msg
    assert isolated_home.events == []
    status = out(server.lock_status())
    assert status["screen_locked"] is True


def test_window_refusal_while_unlocked_keeps_its_own_message(te, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "window_id_by_title", lambda pid, q: (_ for _ in ()).throw(
        ValueError(f"No window titled like '{q}'. Windows: []")))
    with pytest.raises(RuntimeError, match=r"^REFUSED: No window titled like"):
        server.type_text("x", app="TextEdit", window="H2H-D")


def test_kill_switch_message_wins_over_the_locked_note(te, isolated_home, monkeypatch):
    from t3cu import safety
    (safety.home() / "STOP").write_text("x")
    monkeypatch.setattr(ax, "screen_is_locked", lambda: True)
    with pytest.raises(RuntimeError, match=r"^REFUSED: Kill switch"):
        server.type_text("x", app="TextEdit")


# --- fix 9: ghost status follows what is on screen, not whether the helper process lives --------

def test_ghost_status_after_unlock_and_after_idle_fade(monkeypatch, isolated_home):
    from conftest import FakeProc
    from t3cu import ghost
    monkeypatch.setenv("T3CU_GHOST", "1")
    now = [1000.0]
    proc = FakeProc()
    g = ghost.GhostClient(owner="sol", popen=lambda *a, **k: proc, clock=lambda: now[0])
    server.GHOST = g
    g.move(5, 5)
    assert g.status() == "on (sol)"
    server.unlock()  # unlock hides the pointer; the helper process keeps running
    assert proc.poll() is None and proc.lines()[-1] == {"op": "hide"}
    assert out(server.lock_status())["ghost"].startswith("hidden (sol;")
    g.click(6, 6)
    assert g.status() == "on (sol)"
    now[0] += ghost.IDLE_FADE_S + ghost.FADE_S + 0.1
    assert g.status().startswith("faded after idle (sol;")


# --- fix 6: solid-black panel windows (Lightroom's left panel) ----------------------------------

LRAPP = {"pid": 902659, "name": "Lightroom Classic", "bundle_id": "com.adobe.LightroomClassicCC7"}


def _w(wid, frame, layer=0):
    return {"window_id": wid, "frame": frame, "layer": layer, "name": "", "pid": 902659}


def _take(main_id, parts, colors):
    frames = {p["window_id"]: p for p in parts}

    def window_fn(target):
        m = frames[main_id]
        return {"window_id": main_id, "pid": 902659, "app": LRAPP, "frame": m["frame"], "layer": 0,
                "title": "", "parts": parts}

    def cap(wid):
        f = frames[wid]["frame"]
        return Image.new("RGB", (int(f[2]), int(f[3])), colors[wid])
    return screen.take(SpaceRegistry(), f"window:{main_id}", max_size=10000, window_fn=window_fn,
                       window_capture_fn=cap)


def test_solid_black_child_panel_is_skipped_not_painted_over_the_main_window():
    main, panel = _w(5358, (0, 0, 400, 200)), _w(5771, (0, 20, 100, 150))
    img, sp = _take(5358, [main, panel], {5358: (90, 90, 90), 5771: (0, 0, 0)})
    assert img.getpixel((50, 100)) == (90, 90, 90)  # the main window's own panel pixels survive
    assert "skipped 1 solid-black panel window(s) [5771]" in sp.label and "WARNING" not in sp.label


def test_targeting_a_solid_black_panel_window_warns_in_the_response():
    panel = _w(5771, (0, 20, 100, 150))
    img, sp = _take(5771, [panel], {5771: (0, 0, 0)})
    assert "WARNING: window 5771 captures as solid black" in sp.describe()
    assert "window:Lightroom Classic" in sp.describe()


def test_is_solid_black():
    assert screen.is_solid_black(Image.new("RGB", (4, 4), (3, 3, 3)))
    dark = Image.new("RGB", (4, 4), (0, 0, 0))
    dark.putpixel((1, 1), (40, 40, 40))  # a dark photo is not blank
    assert not screen.is_solid_black(dark) and not screen.is_solid_black(None)


# --- fix 7: TextEdit's input-indicator bubble is not a popup -------------------------------------

def _indicator_app(monkeypatch, bubble_title="", bubble_button=""):
    orb = _Node("AXButton", AXTitle=bubble_button, AXDescription="Siri Waveform Orb", AXIdentifier="siri")
    bubble = _Node("AXWindow", [_Node("AXGroup", [orb], AXSubrole="AXHostingView")],
                   AXSubrole="AXDialog", AXTitle=bubble_title)
    doc = _Node("AXWindow", [], AXSubrole="AXStandardWindow", AXTitle="Untitled 29")
    app = _Node("AXApplication", AXWindows=[bubble, doc])
    frames = {id(bubble): (-1162.0, -932.0, 280.0, 168.0), id(doc): (-982.0, -1003.0, 586.0, 488.0)}
    monkeypatch.setattr(ax, "find_app", lambda name: TE)
    monkeypatch.setattr(ax, "app_element", lambda pid: app)
    monkeypatch.setattr(ax, "get", lambda el, a: el.attrs.get(a))
    monkeypatch.setattr(ax, "frame", lambda el: frames.get(id(el)))
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [
        {"window_id": 10805, "layer": 0, "name": "", "frame": [-1162.0, -932.0, 280.0, 168.0], "pid": TE["pid"]},
        {"window_id": 10803, "layer": 0, "name": "Untitled 29", "frame": [-982.0, -1003.0, 586.0, 488.0],
         "pid": TE["pid"]}])


def test_input_indicator_bubble_is_neither_a_dialog_nor_a_new_window(monkeypatch):
    _indicator_app(monkeypatch)
    snap = ax.window_snapshot(TE["pid"])
    assert [v["title"] for v in snap.values()] == ["Untitled 29", "Untitled 29"]  # AX + CG of the doc only
    assert ax.diff_new_windows({}, snap) and not any(v.get("is_dialog") for v in snap.values())
    lw = ax.list_windows("TextEdit", include_cg=False)
    bubble = lw["windows"][0]
    assert bubble["input_indicator"] is True and bubble["is_dialog"] is False


@pytest.mark.parametrize("title,button", [("Save changes?", ""), ("", "OK")])
def test_a_titled_or_answerable_small_dialog_is_still_a_dialog(monkeypatch, title, button):
    _indicator_app(monkeypatch, bubble_title=title, bubble_button=button)
    snap = ax.window_snapshot(TE["pid"])
    assert any(v.get("is_dialog") and v.get("subrole") == "AXDialog" for v in snap.values())


def test_looks_like_input_indicator_rules():
    rec = {"subrole": "AXDialog", "modal": False, "title": "", "frame": [0, 0, 280, 168]}
    assert not ax.looks_like_input_indicator(rec, [("AXButton", "")])  # Rev2: a lone blank button is reported
    assert ax.looks_like_input_indicator(rec, [])
    assert not ax.looks_like_input_indicator({**rec, "modal": True}, [])
    assert not ax.looks_like_input_indicator({**rec, "frame": [0, 0, 500, 300]}, [])
    assert not ax.looks_like_input_indicator(rec, [("AXTextField", "")])
    assert not ax.looks_like_input_indicator({**rec, "subrole": "AXStandardWindow"}, [])


# --- fix 10: revert_value, the background route back to the original value ----------------------

class _Slider:
    def __init__(self, v):
        self.v = v


@pytest.fixture
def slider(te, isolated_home, monkeypatch):
    el = _Slider(0.0)
    server.ORIGINALS.clear()
    monkeypatch.setattr(server, "_element", lambda *a: el)
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXSlider", "value": str(e.v)})
    monkeypatch.setattr(ax, "get", lambda e, a: e.v if a == "AXValue" and isinstance(e, _Slider) else None)

    def setv(e, v):
        e.v = float(v)
        return True, "AXValue set ok"
    monkeypatch.setattr(ax, "set_value", setv)
    monkeypatch.setattr(server.REFS, "get", lambda r: el)
    yield el
    server.ORIGINALS.clear()


def test_set_value_reports_previous_and_original_and_revert_restores_exactly(slider):
    r1 = out(_call("set_value", {"value": 0.1, "app": "Lightroom Classic", "identifier": "Exposure2012"}))
    assert r1["previous_value"] == 0.0 and r1["original_value"] == 0.0 and slider.v == 0.1
    r2 = out(_call("set_value", {"value": 0.25, "ref": r1["ref"]}))
    assert r2["previous_value"] == 0.1 and r2["original_value"] == 0.0  # the first value is kept
    back = out(_call("revert_value", {"ref": r1["ref"]}))
    assert slider.v == 0.0 and back["restored"] is True and back["value_now"] == 0.0
    assert server.ORIGINALS == {}
    with pytest.raises(Exception, match="No value recorded"):
        _call("revert_value", {"ref": r1["ref"]})


def test_revert_reports_a_mismatch_and_keeps_the_record(slider, monkeypatch):
    r1 = out(_call("set_value", {"value": 0.1, "ref": "e9"}))
    monkeypatch.setattr(ax, "set_value", lambda e, v: (True, "AXValue set ok"))  # the app ignores it
    back = out(_call("revert_value", {"ref": r1["ref"]}))
    assert back["restored"] is False and back["value_now"] == 0.1 and "e9" in server.ORIGINALS


def test_text_values_are_reported_by_length_only(slider, monkeypatch):
    slider.v = "private note"
    monkeypatch.setattr(ax, "set_value", lambda e, v: (setattr(e, "v", v), (True, "ok"))[1])
    r = out(_call("set_value", {"value": "x", "ref": "e3"}))
    assert "previous_value" not in r and r["previous_value_len"] == 12 and r["original_value_len"] == 12
    back = out(_call("revert_value", {"ref": "e3"}))
    assert slider.v == "private note" and back["restored"] is True and "private" not in json.dumps(back)
