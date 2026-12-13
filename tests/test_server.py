"""Server-level tests. AX lookups are mocked; input goes to the RecordingBackend (conftest).
The screenshot test does a real capture (read-only; nothing moves)."""
import base64
import io
import json

import pytest
from PIL import Image

from t3cu import ax, safety, screen, server
from t3cu.coords import Space
from conftest import FOREIGN_PID

LR = {"pid": 902659, "name": "Lightroom Classic", "bundle_id": "com.adobe.LightroomClassicCC7"}
T3 = {"pid": 900111, "name": "T3 Code (Beta)", "bundle_id": "com.t3tools.t3code"}


@pytest.fixture
def desk(monkeypatch):
    """Fake desktop: Lightroom frontmost; a dialog appears after an action if `state['dialog']`."""
    state = {"front": LR, "under": LR, "dialog": False, "acted": False}
    monkeypatch.setattr(ax, "frontmost_app", lambda: state["front"])
    monkeypatch.setattr(ax, "app_at_point", lambda x, y: state["under"])

    def snap(pid):
        s = {"ax|main": {"role": "AXWindow", "subrole": "AXStandardWindow", "title": "Library",
                         "frame": [0, 0, 100, 100], "is_dialog": False}}
        if state["dialog"] and state["acted"]:
            s["ax|dlg"] = {"role": "AXWindow", "subrole": "AXDialog", "title": "No subject detected",
                           "frame": [10, 10, 50, 20], "is_dialog": True}
        return s
    monkeypatch.setattr(ax, "window_snapshot", snap)
    apps = {a["pid"]: a for a in (LR, T3)}
    monkeypatch.setattr(ax, "app_info", lambda pid: apps.get(pid))
    monkeypatch.setattr(ax, "find_app", lambda name: next(a for a in apps.values() if name.lower() in a["name"].lower()))
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: 5358 if pid == LR["pid"] else 77)
    monkeypatch.setattr(ax, "main_window_id", lambda pid: 5358 if pid == LR["pid"] else 77)
    monkeypatch.setattr(ax, "activate_pid", lambda pid: state.setdefault("activated", []).append(pid) or True)
    monkeypatch.setattr(server.screen, "window_fingerprint", lambda wid, frame=None: None)
    monkeypatch.setenv("T3CU_SETTLE", "0")
    server.SPACES.__init__()
    server.SPACES.add(Space(id="s1", target="3", kind="display", origin_x=-1195, origin_y=-1080,
                            width_pts=1920, height_pts=1080, img_w=1600, img_h=900))
    return state


def payload(content):
    return json.loads(content[0].text)


def test_click_converts_from_last_screenshot_and_reports_dialog(desk, isolated_home):
    desk["dialog"] = True
    orig = server.inputs.click

    def click_and_mark(*a, **k):
        desk["acted"] = True
        return orig(*a, **k)
    server.inputs.click = click_and_mark
    try:
        out = payload(server.click(800, 450))
    finally:
        server.inputs.click = orig
    assert out["ok"] and out["global"] == [-235.0, -540.0]
    downs = [e for e in isolated_home.events if e[0] == "mouse" and e[1] == "down"]
    assert downs[0][2:4] == (-235.0, -540.0)
    assert out["new_dialogs"][0]["title"] == "No subject detected"
    assert "ATTENTION" in out
    log = (safety.home() / "actions.log").read_text().splitlines()
    assert json.loads(log[-1])["tool"] == "click"
    assert safety.read_lock()["owner"] == "tester"  # auto-locked


def test_global_space(desk, isolated_home):
    out = payload(server.click(12, 34, space="global"))
    assert out["global"] == [12.0, 34.0]


def test_stop_file_refuses_input_and_sends_nothing(desk, isolated_home):
    safety.stop_path().write_text("")
    for call in (lambda: server.click(1, 1), lambda: server.key("cmd+z"),
                 lambda: server.type_text("secret"), lambda: server.drag(0, 0, 5, 5),
                 lambda: server.scroll(1, 1), lambda: server.move(1, 1)):
        with pytest.raises(RuntimeError, match="REFUSED: Kill switch"):
            call()
    assert isolated_home.events == []
    log = [json.loads(l) for l in (safety.home() / "actions.log").read_text().splitlines()]
    assert all(r["result"].startswith("refused") for r in log)
    assert all("secret" not in json.dumps(r) for r in log)


def test_app_guard_refuses_click_on_t3_window(desk, isolated_home):
    desk["under"] = T3
    with pytest.raises(RuntimeError, match="App guard"):
        server.click(10, 10)
    assert isolated_home.events == []


def test_app_guard_refuses_typing_into_frontmost_t3(desk, isolated_home):
    desk["front"] = T3
    with pytest.raises(RuntimeError, match="explicit target"):
        server.type_text("hello")
    with pytest.raises(RuntimeError, match="App guard"):
        server.type_text("hello", app="T3 Code")
    assert isolated_home.events == []


def test_lock_held_by_other_refuses(desk, isolated_home, monkeypatch):
    import os, time
    now = time.time()  # another live server process (our parent pid) holds it
    safety._write_lock({"owner": "neon", "pid": FOREIGN_PID, "session": "other", "acquired_at": now,
                        "refreshed_at": now, "ttl": 600})
    with pytest.raises(RuntimeError, match="locked by 'neon'"):
        server.click(1, 1)
    assert isolated_home.events == []
    st = payload(server.lock_status())
    assert st["holder"] == "neon" and st["locked"]


def test_type_text_logs_length_only(desk, isolated_home):
    server.type_text("hunter2", app="Lightroom")
    rec = json.loads((safety.home() / "actions.log").read_text().splitlines()[-1])
    assert rec["args"] == {"length": 7, "app": "Lightroom", "window": ""}
    assert rec["mode"] == "background"
    assert "hunter2" not in json.dumps(rec)


def test_no_screenshot_yet_errors(desk):
    server.SPACES.__init__()
    with pytest.raises(ValueError, match="No screenshot"):
        server.click(1, 1)


@pytest.mark.desktop
def test_screenshot_display_real_capture_aspect():
    """Real capture of display 1 (read-only). Image aspect must match the display's point aspect."""
    reg_before = server.SPACES.last_id
    content = server.screenshot(target="1", max_size=800)
    img_c, txt = content[0], content[1]
    im = Image.open(io.BytesIO(base64.b64decode(img_c.data)))
    d = [d for d in screen.list_displays() if d["index"] == 1][0]
    assert max(im.size) == 800
    assert im.size[0] / im.size[1] == pytest.approx(d["w"] / d["h"], rel=0.01)
    assert server.SPACES.last_id != reg_before
    assert server.SPACES.last_id in txt.text and "global" in txt.text


def test_panorama_from_fake_grabs():
    """Panorama stitching with fake grabs (no capture): layout and mapping are right."""
    from t3cu.coords import SpaceRegistry
    disp = [dict(index=1, x=0, y=0, w=1496, h=967), dict(index=2, x=725, y=-1440, w=2560, h=1440),
            dict(index=3, x=-1195, y=-1080, w=1920, h=1080)]
    colors = {1496: (255, 0, 0), 2560: (0, 255, 0), 1920: (0, 0, 255)}

    def fake_capture(x, y, w, h):
        return Image.new("RGB", (int(w * 2), int(h * 2)), colors[int(w)])
    reg = SpaceRegistry()
    img, sp = screen.take(reg, "all", max_size=1600, capture_fn=fake_capture, displays_fn=lambda: disp)
    assert sp.kind == "panorama" and max(img.size) == 1600
    assert img.size[0] / img.size[1] == pytest.approx(4480 / 2407, rel=0.01)
    # sample the middle of each display through the space mapping
    for d in disp:
        px, py = sp.from_global(d["x"] + d["w"] / 2, d["y"] + d["h"] / 2)
        assert img.getpixel((int(px), int(py))) == colors[int(d["w"])]
