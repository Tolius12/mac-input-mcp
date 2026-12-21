"""Background batch tool tests.

All tests run completely offline (no live input, no ~/.t3-computer-use, no live_*.py).
"""
from __future__ import annotations

import json
import time

import pytest
from PIL import Image, ImageDraw

from conftest import FOREIGN_PID, FakeProc, fp, install_vclock
from t3cu import ax, ghost, inputs, safety, screen, server, status
from t3cu.coords import Space
from test_background import LR, T3, desk, out  # noqa: F401

SAFARI = {"pid": 903111, "name": "Safari", "bundle_id": "com.apple.Safari"}
TERMINAL = {"pid": 904222, "name": "Terminal", "bundle_id": "com.apple.Terminal"}
_REAL_SLEEP = time.sleep


def _img(color=(32, 34, 38), box=None):
    im = Image.new("RGB", (400, 300), color)
    if box is not None:
        ImageDraw.Draw(im).rectangle(box, fill=(220, 220, 230))
    return im


def _audit_rows() -> list[dict]:
    p = safety.home() / "actions.log"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


def _make_batch_env(desk, monkeypatch, *, real_sleep: bool = False, settle: str = "0"):
    """Rich offline Lightroom+T3+Safari environment for `act` batch tests."""
    vc = install_vclock(monkeypatch)
    monkeypatch.setenv("T3CU_SETTLE", settle)

    btn = {
        "AXRole": "AXButton", "AXSubrole": "", "AXTitle": "Export",
        "AXDescription": "Export photo", "AXIdentifier": "ExportButton",
        "AXEnabled": True, "AXChildren": [], "_frame": (-900.0, -900.0, 96.0, 28.0),
        "_actions": ["AXPress"], "_pid": LR["pid"], "_wid": 5358,
    }
    disabled_btn = {
        "AXRole": "AXButton", "AXSubrole": "", "AXTitle": "DisabledBtn",
        "AXIdentifier": "DisabledBtn", "AXEnabled": False, "AXChildren": [],
        "_frame": (-850.0, -850.0, 96.0, 28.0), "_actions": ["AXPress"],
        "_pid": LR["pid"], "_wid": 5358,
    }
    txt = {
        "AXRole": "AXTextField", "AXSubrole": "", "AXTitle": "Caption",
        "AXIdentifier": "CaptionField", "AXValue": "initial",
        "AXSelectedTextRange": (0, 0), "AXEnabled": True, "AXChildren": [],
        "_frame": (-700.0, -800.0, 240.0, 24.0), "_actions": [],
        "_pid": LR["pid"], "_wid": 5358,
    }
    status_lbl = {
        "AXRole": "AXStaticText", "AXSubrole": "", "AXTitle": "",
        "AXValue": "", "AXIdentifier": "StatusLabel", "AXEnabled": True,
        "AXChildren": [], "_frame": (-500.0, -200.0, 180.0, 20.0),
        "_actions": [], "_pid": LR["pid"], "_wid": 5358,
    }
    safari_btn = {
        "AXRole": "AXButton", "AXSubrole": "", "AXTitle": "Reload",
        "AXEnabled": True, "AXChildren": [], "_frame": (100.0, 100.0, 80.0, 24.0),
        "_actions": ["AXPress"], "_pid": SAFARI["pid"], "_wid": 8800,
    }
    main_win = {
        "AXRole": "AXWindow", "AXSubrole": "AXStandardWindow",
        "AXTitle": "Lightroom Classic - Library", "AXModal": False,
        "AXMain": True, "AXFocused": True,
        "AXChildren": [btn, disabled_btn, txt, status_lbl],
        "_frame": (-1187.0, -1042.0, 1904.0, 1034.0), "_actions": ["AXRaise"],
        "_pid": LR["pid"], "_wid": 5358,
    }
    app_el = {
        "AXRole": "AXApplication", "AXTitle": LR["name"],
        "AXWindows": [main_win], "AXFocusedWindow": main_win,
        "AXFocusedUIElement": txt, "AXChildren": [main_win],
        "_pid": LR["pid"],
    }
    apps = {LR["pid"]: LR, T3["pid"]: T3, SAFARI["pid"]: SAFARI, TERMINAL["pid"]: TERMINAL}
    img_a = _img()
    img_b = _img(box=[40, 40, 160, 120])

    env = {
        "vclock": vc,
        "apps": apps,
        "app_el": app_el,
        "main_win": main_win,
        "btn": btn,
        "disabled_btn": disabled_btn,
        "txt": txt,
        "status_lbl": status_lbl,
        "safari_btn": safari_btn,
        "img_a": img_a,
        "img_b": img_b,
        "fp_flip": 0,
        "mutate": True,
        "win_at_point": 5358,
        "focused_wid": 5358,
        "cg_wins": [
            {"window_id": 5358, "pid": LR["pid"], "owner": LR["name"],
             "name": main_win["AXTitle"], "layer": 0,
             "frame": [-1187.0, -1042.0, 1904.0, 1034.0], "on_screen": True, "alpha": 1.0},
            {"window_id": 7701, "pid": T3["pid"], "owner": T3["name"],
             "name": "T3 Code", "layer": 0,
             "frame": [0.0, 0.0, 1200.0, 800.0], "on_screen": True, "alpha": 1.0},
        ],
    }

    monkeypatch.setattr(ax, "app_info", lambda pid: env["apps"].get(pid))
    monkeypatch.setattr(ax, "_app_info", lambda pid: env["apps"].get(pid))

    def _find_app(name):
        nl = name.lower()
        for a in env["apps"].values():
            if nl in a["name"].lower():
                return a
        raise ValueError(f"App '{name}' is not running")

    monkeypatch.setattr(ax, "find_app", _find_app)
    monkeypatch.setattr(ax, "app_element", lambda pid: app_el if pid == LR["pid"] else {"AXWindows": []})
    monkeypatch.setattr(ax, "get", lambda el, attr: el.get(attr) if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "frame", lambda el: el.get("_frame") if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "actions", lambda el: list(el.get("_actions") or []) if isinstance(el, dict) else [])
    monkeypatch.setattr(ax, "caret_rect", lambda el, rng: None)
    monkeypatch.setattr(ax, "_range_of", lambda v: v if isinstance(v, tuple) and len(v) == 2 else None)
    monkeypatch.setattr(ax, "element_app", lambda el: env["apps"].get(el.get("_pid")) if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "element_window_id", lambda el, pid: el.get("_wid") if isinstance(el, dict) else None)
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [
        w for w in env["cg_wins"] if pid is None or w["pid"] == pid
    ])
    monkeypatch.setattr(ax, "window_at_point", lambda pid, x, y: env["win_at_point"] if pid == LR["pid"] else 7701)
    monkeypatch.setattr(ax, "main_window_id", lambda pid: 5358 if pid == LR["pid"] else 7701)
    monkeypatch.setattr(ax, "focused_window_id", lambda pid, **k: env["focused_wid"] if pid == LR["pid"] else 7701)
    monkeypatch.setattr(ax, "window_title", lambda pid, wid: main_win["AXTitle"] if wid == 5358 else f"Win {wid}")
    monkeypatch.setattr(ax, "window_frame", lambda pid, wid: tuple(main_win["_frame"]) if wid == 5358 else None)
    monkeypatch.setattr(ax, "window_snapshot", ax._DEFAULT_WINDOW_SNAPSHOT)
    monkeypatch.setattr(ax, "text_state", lambda pid: ax.text_state_of(app_el.get("AXFocusedUIElement"))
                        if pid == LR["pid"] else None)

    def _capture_win(wid, nominal=False):
        return env["img_b"] if env["fp_flip"] else env["img_a"]

    monkeypatch.setattr(screen, "capture_window", _capture_win)
    monkeypatch.setattr(screen, "window_fingerprint",
                        lambda wid, frame=None: fp(_capture_win(wid)) if wid else None)
    monkeypatch.setattr(screen, "window_fingerprint_quarter",
                        lambda wid, frame=None: screen.downscale_fingerprint(fp(_capture_win(wid))) if wid else None)

    orig_click = inputs.click
    orig_move = inputs.move
    orig_scroll = inputs.scroll
    orig_drag = inputs.drag
    orig_key = inputs.key
    orig_type = inputs.type_text

    def _flip():
        if env["mutate"]:
            env["fp_flip"] ^= 1

    monkeypatch.setattr(inputs, "click", lambda *a, **k: (_flip(), orig_click(*a, **k))[1])
    monkeypatch.setattr(inputs, "move", lambda *a, **k: (_flip(), orig_move(*a, **k))[1])
    monkeypatch.setattr(inputs, "scroll", lambda *a, **k: (_flip(), orig_scroll(*a, **k))[1])
    monkeypatch.setattr(inputs, "drag", lambda *a, **k: (_flip(), orig_drag(*a, **k))[1])
    monkeypatch.setattr(inputs, "key", lambda *a, **k: (_flip(), orig_key(*a, **k))[1])

    def _fake_type(text, **k):
        res = orig_type(text, **k)
        if env["mutate"]:
            txt["AXValue"] = str(txt.get("AXValue") or "") + text
            _flip()
        return res

    monkeypatch.setattr(inputs, "type_text", _fake_type)
    monkeypatch.setattr(ax, "press", lambda el: (_flip(), (True, "AXPress ok"))[1])

    def _fake_set_val(el, v):
        if env["mutate"]:
            el["AXValue"] = str(v)
            _flip()
        return True, "AXValue set ok"

    monkeypatch.setattr(ax, "set_value", _fake_set_val)

    def _fake_insert(el, text):
        if env["mutate"]:
            el["AXValue"] = str(el.get("AXValue") or "") + text
            _flip()
        return True, "AXSelectedText ok"

    monkeypatch.setattr(ax, "insert_text", _fake_insert)

    def _fake_sel(el, s, n):
        if env["mutate"]:
            el["AXSelectedTextRange"] = (s, n)
        return True, "AXSelectedTextRange set ok"

    monkeypatch.setattr(ax, "set_selection", _fake_sel)

    menu_item = {
        "AXRole": "AXMenuItem", "AXTitle": "Develop", "AXEnabled": True,
        "_pid": LR["pid"], "_wid": 5358,
    }
    env["menu_item"] = menu_item
    monkeypatch.setattr(ax, "find_menu_item", lambda info, path: (menu_item, info, ax.split_menu_path(path)))

    server.REFS = ax.RefStore()
    server.ORIGINALS.clear()
    env["btn_ref"] = server.REFS.put(btn)
    env["disabled_ref"] = server.REFS.put(disabled_btn)
    env["txt_ref"] = server.REFS.put(txt)
    env["safari_ref"] = server.REFS.put(safari_btn)
    return env


# =============================================================================================
# 1. Batch-entry validation, guard-before-window-lookup, mixed-app, bounds, schema
# =============================================================================================

def test_act_guarded_app_refused_before_any_window_lookup(desk, isolated_home, monkeypatch):
    _make_batch_env(desk, monkeypatch)
    forbidden_calls = []
    for name in ("window_id_by_title", "main_window_id", "window_at_point",
                 "cg_windows", "window_snapshot", "list_windows", "find_elements"):
        monkeypatch.setattr(ax, name, lambda *a, _n=name, **k: forbidden_calls.append(_n))

    with pytest.raises(RuntimeError, match="REFUSED: App guard"):
        server.act(app="T3 Code", window="SecretDoc", steps=[{"do": "key", "combo": "a"}])

    assert forbidden_calls == [], f"window/AX lookup ran on guarded app: {forbidden_calls}"
    assert isolated_home.events == []
    assert _audit_rows()[-1]["result"].startswith("refused")


def test_act_mixed_app_batch_refused_by_step_app(desk, isolated_home, monkeypatch):
    _make_batch_env(desk, monkeypatch)
    with pytest.raises(RuntimeError, match=r"(?i)REFUSED:.*(mixed|one target app|second app|different app)"):
        server.act(
            app="Lightroom",
            steps=[
                {"do": "click", "x": 800, "y": 434.5},
                {"do": "key", "combo": "return", "app": "Safari"},
            ],
        )
    assert isolated_home.events == []


def test_act_mixed_app_batch_refused_by_ref_owner(desk, isolated_home, monkeypatch):
    env = _make_batch_env(desk, monkeypatch)
    with pytest.raises(RuntimeError, match=r"(?i)REFUSED:.*(mixed|one target app|belongs to|different app)"):
        server.act(
            app="Lightroom",
            steps=[
                {"do": "click", "x": 800, "y": 434.5},
                {"do": "press", "ref": env["safari_ref"]},
            ],
        )
    assert isolated_home.events == []


def test_act_mixed_app_batch_refused_by_space_owner(desk, isolated_home, monkeypatch):
    _make_batch_env(desk, monkeypatch)
    server.SPACES.add(Space(
        id="s_saf", target="window:Safari", kind="window_capture",
        origin_x=0, origin_y=0, width_pts=800, height_pts=600,
        img_w=800, img_h=600, window_id=8800, pid=SAFARI["pid"],
    ))
    with pytest.raises(RuntimeError, match=r"(?i)REFUSED:.*(mixed|another app|space)"):
        server.act(
            app="Lightroom",
            steps=[{"do": "click", "x": 100, "y": 100, "space": "s_saf"}],
        )
    assert isolated_home.events == []


def test_act_refuses_foreground_mode_and_disallowed_ops(desk, isolated_home, monkeypatch):
    _make_batch_env(desk, monkeypatch)
    with pytest.raises(RuntimeError, match="REFUSED:.*background"):
        server.act(app="Lightroom", mode="foreground", steps=[{"do": "key", "combo": "return"}])
    with pytest.raises(RuntimeError, match="REFUSED:.*background"):
        server.act(app="Lightroom", steps=[{"do": "click", "x": 800, "y": 434.5, "mode": "foreground"}])
    for bad_op in ("activate_app", "lock", "unlock"):
        with pytest.raises(RuntimeError, match="REFUSED:"):
            server.act(app="Lightroom", steps=[{"do": bad_op}])
    assert isolated_home.events == []


def test_act_step_count_bounds(desk, isolated_home, monkeypatch):
    _make_batch_env(desk, monkeypatch)
    with pytest.raises(ValueError, match="1.*25|empty|steps"):
        server.act(app="Lightroom", steps=[])
    with pytest.raises(ValueError, match="25"):
        server.act(app="Lightroom", steps=[{"do": "key", "combo": "right"} for _ in range(26)])
    assert isolated_home.events == []


def test_act_stop_at_entry_refuses_before_anything(desk, isolated_home, monkeypatch):
    _make_batch_env(desk, monkeypatch)
    safety.stop_path().write_text("stop")
    with pytest.raises(RuntimeError, match="REFUSED: Kill switch"):
        server.act(app="Lightroom", steps=[{"do": "key", "combo": "right"}])
    assert isolated_home.events == []


def test_act_lock_held_by_other_at_entry_refuses(desk, isolated_home, monkeypatch):
    _make_batch_env(desk, monkeypatch)
    now = time.time()
    safety._write_lock({"owner": "other", "pid": FOREIGN_PID, "session": "other-sess",
                        "acquired_at": now, "refreshed_at": now, "ttl": 600})
    with pytest.raises(RuntimeError, match="REFUSED:.*locked by 'other'"):
        server.act(app="Lightroom", steps=[{"do": "key", "combo": "right"}])
    assert isolated_home.events == []


def test_act_schema_is_plain_json_schema():
    tools = {t.name: t for t in server.mcp._tool_manager.list_tools()}
    assert "act" in tools
    schema = tools["act"].parameters
    assert schema["properties"]["steps"]["type"] == "array"
    assert schema["properties"]["steps"]["items"]["type"] == "object"
    raw = json.dumps(schema)
    assert "$defs" not in raw and "oneOf" not in raw


# =============================================================================================
# 2. Mid-batch safety checks (each target of mutation testing!)
# =============================================================================================

def test_stop_written_at_step_3_of_10_halts_before_step_3_event(desk, isolated_home, monkeypatch):
    """STOP written before step 3 (index 2) halts before step 3's event; steps 4-10 skipped."""
    _make_batch_env(desk, monkeypatch)
    orig_key = inputs.key
    key_calls = [0]

    def key_and_stop_after_2(*a, **k):
        key_calls[0] += 1
        res = orig_key(*a, **k)
        if key_calls[0] == 2:
            safety.stop_path().write_text("human pressed Stop\n")
        return res

    monkeypatch.setattr(inputs, "key", key_and_stop_after_2)

    steps = [{"do": "key", "combo": "right"} for _ in range(10)]
    res = out(server.act(app="Lightroom", steps=steps))

    assert res["ok"] is False
    assert res["completed"] == 2
    assert res["of"] == 10
    assert res["stopped_at"] == 2
    assert "kill switch" in res["reason"].lower() or "stop" in res["reason"].lower()
    assert not res["reason"].startswith("STOPPED after"), "must halt at top-of-step check_stop before entering do()"
    assert key_calls[0] == 2  # step 3 NEVER even entered inputs.key
    statuses = [s["status"] for s in res["steps"]]
    assert statuses == ["done", "done", "stopped"] + ["skipped"] * 7
    # Audit log: 1 batch header + 3 step rows (2 done + 1 stopped); 0 rows for skipped steps
    rows = _audit_rows()
    header_rows = [r for r in rows if r["tool"] == "act"]
    step_rows = [r for r in rows if r["tool"] != "act"]
    assert len(header_rows) == 1
    assert len(step_rows) == 3
    assert step_rows[0]["result"] == "ok"
    assert step_rows[1]["result"] == "ok"
    assert "refused" in step_rows[2]["result"] or "stopped" in step_rows[2]["result"]


def test_stop_written_mid_event_on_step_3_releases_keys_and_skips_rest(desk, isolated_home, monkeypatch):
    """STOP written mid-typing on step 3 releases held keys and skips steps 4-10."""
    _make_batch_env(desk, monkeypatch)
    real_unicode = inputs.RecordingBackend.unicode
    chars_sent = [0]

    def unicode_and_stop(self, ch, down):
        real_unicode(self, ch, down)
        if down:
            chars_sent[0] += 1
            if chars_sent[0] == 2:
                safety.stop_path().write_text("stop mid-step\n")

    monkeypatch.setattr(inputs.RecordingBackend, "unicode", unicode_and_stop)
    steps = (
        [{"do": "key", "combo": "right"}, {"do": "key", "combo": "right"}]
        + [{"do": "type", "text": "abcdefghij"}]
        + [{"do": "key", "combo": "right"} for _ in range(7)]
    )
    res = out(server.act(app="Lightroom", steps=steps))

    assert res["ok"] is False
    assert res["completed"] == 2
    assert res["stopped_at"] == 2
    assert res["steps"][2]["status"] == "stopped"
    assert all(s["status"] == "skipped" for s in res["steps"][3:])
    downs = [e for e in isolated_home.events if e[0] == "unicode" and e[2]]
    ups = [e for e in isolated_home.events if e[0] == "unicode" and not e[2]]
    assert len(downs) == len(ups)  # nothing left held down


def test_guard_refusal_mid_batch(desk, isolated_home, monkeypatch):
    """App guard runs before EVERY step: blocking the app after step 1 stops before step 2's event."""
    _make_batch_env(desk, monkeypatch)
    orig_key = inputs.key
    key_calls = [0]

    def key_then_block(*a, **k):
        res = orig_key(*a, **k)
        key_calls[0] += 1
        if key_calls[0] == 1:
            monkeypatch.setenv("T3CU_BLOCK_APPS", "Lightroom Classic")
        return res

    monkeypatch.setattr(inputs, "key", key_then_block)
    res = out(server.act(app="Lightroom", steps=[{"do": "key", "combo": "right"} for _ in range(4)]))

    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "refused"
    assert "app guard" in res["reason"].lower()
    assert key_calls[0] == 1  # step 2 NEVER fired
    assert [s["status"] for s in res["steps"]] == ["done", "refused", "skipped", "skipped"]
    assert res["final_obs"] is None  # no obs from a guarded app


def test_step_precheck_refusal_mid_batch(desk, isolated_home, monkeypatch):
    """Step-specific precheck (e.g. refused menu path / disabled element) stops before its event."""
    env = _make_batch_env(desk, monkeypatch)
    res = out(server.act(
        app="Lightroom",
        steps=[
            {"do": "press", "ref": env["btn_ref"]},
            {"do": "menu", "path": "Apple > System Settings"},
            {"do": "press", "ref": env["btn_ref"]},
        ],
    ))
    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "refused"
    assert res["steps"][2]["status"] == "skipped"

    # Disabled element exercises `_act_inner`'s `precheck(target_app)` directly
    res2 = out(server.act(
        app="Lightroom",
        steps=[
            {"do": "press", "ref": env["btn_ref"]},
            {"do": "press", "ref": env["disabled_ref"]},
            {"do": "press", "ref": env["btn_ref"]},
        ],
    ))
    assert res2["ok"] is False
    assert res2["completed"] == 1
    assert res2["stopped_at"] == 1
    assert res2["steps"][1]["status"] == "refused"
    assert "disabled" in res2["reason"].lower()
    assert res2["steps"][2]["status"] == "skipped"


def test_step_fronting_guarded_app_stops_batch(desk, isolated_home, monkeypatch):
    """If a step causes a guarded app (other than prior frontmost) to become frontmost, stop."""
    _make_batch_env(desk, monkeypatch)
    orig_key = inputs.key

    def key_fronts_terminal(*a, **k):
        r = orig_key(*a, **k)
        desk["front"] = TERMINAL
        return r

    monkeypatch.setattr(inputs, "key", key_fronts_terminal)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "key", "combo": "right"},
        {"do": "key", "combo": "right"},
    ]))
    assert res["ok"] is False
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "surprise"
    assert res["steps"][1]["status"] == "skipped"


def test_lock_stolen_mid_batch(desk, isolated_home, monkeypatch):
    """Another live process taking lock.json after step 1 stops step 2 before any event."""
    _make_batch_env(desk, monkeypatch)
    orig_key = inputs.key
    key_calls = [0]

    def key_then_steal_lock(*a, **k):
        res = orig_key(*a, **k)
        key_calls[0] += 1
        if key_calls[0] == 1:
            now = time.time()
            safety._write_lock({"owner": "rival", "pid": FOREIGN_PID, "session": "rival-sess",
                                "acquired_at": now, "refreshed_at": now, "ttl": 600})
        return res

    monkeypatch.setattr(inputs, "key", key_then_steal_lock)
    res = out(server.act(app="Lightroom", steps=[{"do": "key", "combo": "right"} for _ in range(4)]))

    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "refused"
    assert "rival" in res["reason"] or "lock" in res["reason"].lower()
    assert key_calls[0] == 1
    assert [s["status"] for s in res["steps"]] == ["done", "refused", "skipped", "skipped"]


def test_human_takeover_mid_batch_stops_immediately_without_idle_wait(desk, isolated_home, monkeypatch):
    """If the user enters the target app mid-batch, stop AT ONCE; never call wait_for_idle, never steal focus."""
    _make_batch_env(desk, monkeypatch)
    idle_waited = []
    monkeypatch.setattr(inputs, "wait_for_idle", lambda **k: idle_waited.append(k) or {"idle": True, "waited": 3.0})

    orig_key = inputs.key
    key_calls = [0]
    orig_act_inner = server._act_inner
    steps_finished = [0]

    def key_counter(*a, **k):
        key_calls[0] += 1
        return orig_key(*a, **k)

    def after_step0_human_clicks_target(*a, **k):
        res = orig_act_inner(*a, **k)
        steps_finished[0] += 1
        if steps_finished[0] == 1:
            desk["front"] = LR  # the user switches into Lightroom right after step 0 finishes!
        return res

    monkeypatch.setattr(inputs, "key", key_counter)
    monkeypatch.setattr(server, "_act_inner", after_step0_human_clicks_target)
    shots = []
    monkeypatch.setattr(server, "_shot", lambda *a, **kw: shots.append(a))
    content = server.act(
        app="Lightroom",
        steps=[{"do": "key", "combo": "right"} for _ in range(4)],
        screenshot_end=True,
    )
    assert not shots
    assert not any(item.type == "image" for item in content)
    res = out(content)
    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "stopped"
    assert "human" in res["reason"].lower() or "frontmost" in res["reason"].lower()
    assert idle_waited == [], "batch MUST NOT wait for idle on human takeover"
    assert desk["activated"] == [], "focus must be left with the human"
    assert key_calls[0] == 1
    assert [s["status"] for s in res["steps"]] == ["done", "stopped", "skipped", "skipped"]


def test_human_takeover_mid_event_releases_keys_and_skips_rest(desk, isolated_home, monkeypatch):
    """Human hardware input into target mid-step stops the step via _GuardedBackend and skips rest."""
    _make_batch_env(desk, monkeypatch)

    class _FakeMonitor:
        def __init__(self):
            self.n = 0

        def mark(self):
            return self.n

        def since(self, m):
            return self.n > m

    mon = _FakeMonitor()
    monkeypatch.setattr(inputs, "input_monitor", lambda: mon)
    monkeypatch.setattr(inputs, "secure_input_on", lambda: False)

    real_unicode = inputs.RecordingBackend.unicode
    count = [0]

    def unicode_then_human(self, ch, down):
        real_unicode(self, ch, down)
        if down:
            count[0] += 1
            if count[0] == 2:
                mon.n += 1
                desk["front"] = LR  # the user clicked/typed in target

    monkeypatch.setattr(inputs.RecordingBackend, "unicode", unicode_then_human)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "type", "text": "hello world"},
        {"do": "key", "combo": "return"},
    ]))

    assert res["ok"] is False
    assert res["completed"] == 0
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "stopped"
    assert res["steps"][1]["status"] == "skipped"
    assert count[0] == 2, f"typing must stop mid-event after char 2, sent {count[0]} chars"
    assert desk["activated"] == []  # focus left with human
    downs = [e for e in isolated_home.events if e[0] == "unicode" and e[2]]
    ups = [e for e in isolated_home.events if e[0] == "unicode" and not e[2]]
    assert len(downs) == len(ups)


def test_session_check_runs_per_step(desk, isolated_home, monkeypatch):
    """_check_session runs before EVERY step (not just once at batch entry)."""
    _make_batch_env(desk, monkeypatch)
    seen = []
    real_check = server._check_session

    def spy_session(mode, wait_idle=False, tool=""):
        seen.append(tool)
        if len(seen) >= 3:  # 1=batch entry, 2=step 0, 3=step 1 -> refuse step 1!
            raise safety.Refused("the Mac is locked (simulated mid-batch)")
        return real_check(mode, wait_idle, tool)

    monkeypatch.setattr(server, "_check_session", spy_session)
    res = out(server.act(app="Lightroom", steps=[{"do": "key", "combo": "right"} for _ in range(4)]))

    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "refused"
    assert "locked" in res["reason"].lower()
    assert len(seen) == 3
    assert [s["status"] for s in res["steps"]] == ["done", "refused", "skipped", "skipped"]


def test_cover_check_runs_per_pointer_step(desk, isolated_home, monkeypatch):
    """Another window of the same app covering the point before step 1 refuses step 1 before its event."""
    env = _make_batch_env(desk, monkeypatch)
    orig_click = inputs.click
    clicks = [0]

    def click_then_cover(*a, **k):
        res = orig_click(*a, **k)
        clicks[0] += 1
        if clicks[0] == 1:
            env["win_at_point"] = 9999  # another window of Lightroom now covers the point
        return res

    monkeypatch.setattr(inputs, "click", click_then_cover)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "click", "x": 820, "y": 454.5},
        {"do": "click", "x": 840, "y": 474.5},
    ]))

    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "refused"
    assert "covered" in res["reason"].lower()
    assert clicks[0] == 1
    assert [s["status"] for s in res["steps"]] == ["done", "refused", "skipped"]


def test_target_quit_mid_batch_stops_before_next_event(desk, isolated_home, monkeypatch):
    """If the target app quits (or pid is reused by another bundle) mid-batch, stop before next event."""
    env = _make_batch_env(desk, monkeypatch)
    orig_key = inputs.key
    calls = [0]

    def key_then_quit(*a, **k):
        res = orig_key(*a, **k)
        calls[0] += 1
        if calls[0] == 1:
            env["apps"].pop(LR["pid"])
        return res

    monkeypatch.setattr(inputs, "key", key_then_quit)
    res = out(server.act(app="Lightroom", steps=[{"do": "key", "combo": "right"} for _ in range(3)]))

    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "surprise"
    assert "quit" in res["reason"].lower()
    assert calls[0] == 1
    assert res["steps"][2]["status"] == "skipped"
    assert res["final_obs"] is None


def test_late_sheet_after_step_k_stops_before_step_k_plus_1_event(desk, isolated_home, monkeypatch):
    """Two-stage late sheet: step 0 settles on immediate pixel change, sheet lands right after step 0;
    step 1's carry-over dialog guard catches it BEFORE step 1's event and skips steps 2+."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0.6")
    late_sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Export Options",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    orig_click = inputs.click
    clicks = [0]

    def click_spy(*a, **k):
        clicks[0] += 1
        return orig_click(*a, **k)

    monkeypatch.setattr(inputs, "click", click_spy)

    # Inject the late sheet right after step 0 returns (simulating a sheet arriving in the gap
    # after step 0 settled early on an immediate pixel highlight and before step 1's event).
    orig_act_inner = server._act_inner
    done_steps = [0]

    def inject_late_sheet_after_step0(*a, **k):
        res = orig_act_inner(*a, **k)
        done_steps[0] += 1
        if done_steps[0] == 1:
            env["main_win"]["AXChildren"].append(late_sheet)
        return res

    monkeypatch.setattr(server, "_act_inner", inject_late_sheet_after_step0)

    res = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "click", "x": 820, "y": 454.5},
        {"do": "click", "x": 840, "y": 474.5},
    ]))

    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert clicks[0] == 1, "step 1 MUST NOT post its click event after late sheet"
    assert res["steps"][1]["status"] in ("surprise", "refused")
    assert "Export Options" in res["reason"]
    assert "ATTENTION" in res["reason"]
    assert res["steps"][1]["new_dialogs"]
    assert res["steps"][2]["status"] == "skipped"


def test_new_dialog_during_step_stops_batch(desk, isolated_home, monkeypatch):
    """A dialog opening during step 0 stops the batch after step 0 and skips steps 1+."""
    env = _make_batch_env(desk, monkeypatch)
    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Save Changes?",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    orig_press = ax.press

    def press_opens_sheet(el):
        env["main_win"]["AXChildren"].append(sheet)
        return orig_press(el)

    monkeypatch.setattr(ax, "press", press_opens_sheet)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "press", "ref": env["btn_ref"]},
        {"do": "key", "combo": "return"},
    ]))

    assert res["ok"] is False
    assert res["completed"] == 0
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "surprise"
    assert res["steps"][0]["new_dialogs"][0]["title"] == "Save Changes?"
    assert "ATTENTION" in res["reason"]
    assert res["steps"][1]["status"] == "skipped"
    assert isolated_home.events == []  # step 1 key never fired


def test_keyboard_window_raised_once_verified_per_step_and_restored_once(desk, isolated_home, monkeypatch):
    """_target_keyboard_window runs ONCE per window; focused_window_id verified per step;
    _put_back_prior_main runs ONCE at batch end."""
    env = _make_batch_env(desk, monkeypatch)
    focus_calls = []
    restore_calls = []
    fw_checks = []
    prior_el = {"_prior": True}

    def fake_focus(pid, wid, **k):
        focus_calls.append((pid, wid))
        return {"focused": True, "tried": True, "was_focused": False, "prior": {"el": prior_el}}

    monkeypatch.setattr(ax, "focus_window_in_app", fake_focus)
    monkeypatch.setattr(ax, "restore_main_window", lambda el: restore_calls.append(el) or True)
    monkeypatch.setattr(ax, "focused_window_id", lambda pid, **k: (fw_checks.append(pid), env["focused_wid"])[1])

    res = out(server.act(app="Lightroom", steps=[
        {"do": "key", "combo": "a"},
        {"do": "key", "combo": "b"},
        {"do": "key", "combo": "c"},
    ]))

    assert res["ok"] is True
    assert res["completed"] == 3
    assert len(focus_calls) == 1, f"expected 1 window raise, got {len(focus_calls)}"
    assert len(restore_calls) == 1, f"expected 1 prior-main restore at end, got {len(restore_calls)}"
    assert len(fw_checks) >= 2, "subsequent keyboard steps must verify focused window"

    # Now verify that if focused window changes before step 2, step 2 stops BEFORE its event!
    orig_key = inputs.key
    kcount = [0]

    def key_switches_win(*a, **k):
        kcount[0] += 1
        r = orig_key(*a, **k)
        if kcount[0] == 1:
            env["focused_wid"] = 9999
        return r

    monkeypatch.setattr(inputs, "key", key_switches_win)
    res2 = out(server.act(app="Lightroom", steps=[
        {"do": "key", "combo": "a"},
        {"do": "key", "combo": "b"},
        {"do": "key", "combo": "c"},
    ]))
    assert res2["ok"] is False
    assert res2["completed"] == 1
    assert res2["stopped_at"] == 1
    assert kcount[0] == 1, "step 1 must stop at pre-step focused-window check before entering inputs.key"
    assert not res2["reason"].startswith("STOPPED after")
    assert res2["steps"][2]["status"] == "skipped"


def test_unrestorable_focus_change_stops_batch(desk, isolated_home, monkeypatch):
    """If target grabs focus and restore cannot put the human's app back, stop the batch."""
    _make_batch_env(desk, monkeypatch)
    orig_key = inputs.key

    def key_grabs_focus(*a, **k):
        r = orig_key(*a, **k)
        desk["front"] = LR
        return r

    monkeypatch.setattr(inputs, "key", key_grabs_focus)
    monkeypatch.setattr(ax, "activate_pid", lambda pid: False)  # restore fails

    res = out(server.act(app="Lightroom", steps=[
        {"do": "key", "combo": "right"},
        {"do": "key", "combo": "right"},
    ]))
    assert res["ok"] is False
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "surprise"
    assert res["steps"][1]["status"] == "skipped"


# =============================================================================================
# 3. expect, wait_for, changed=false, max_seconds
# =============================================================================================

def test_failed_expect_stops_batch_and_skips_rest(desk, isolated_home, monkeypatch):
    env = _make_batch_env(desk, monkeypatch)
    # 1. Failed element expect
    res = out(server.act(app="Lightroom", steps=[
        {"do": "press", "ref": env["btn_ref"], "expect": {"element": "Export"}},
        {"do": "press", "ref": env["btn_ref"], "expect": {"element": "NonExistentButton"}},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][0]["status"] == "done"
    assert res["steps"][1]["status"] == "expect_failed"
    assert res["steps"][2]["status"] == "skipped"
    assert isolated_home.events == []  # step 2 key never ran

    # 2. Failed window_title expect
    res2 = out(server.act(app="Lightroom", steps=[
        {"do": "press", "ref": env["btn_ref"], "expect": {"window_title": "Develop Module"}},
        {"do": "key", "combo": "return"},
    ]))
    assert res2["ok"] is False
    assert res2["stopped_at"] == 0
    assert res2["steps"][0]["status"] == "expect_failed"
    assert "Develop Module" in res2["reason"]
    assert status.get().actions[-1]["result"] == "stopped at 0: expect_failed"
    assert res2["steps"][1]["status"] == "skipped"

    # 3. Failed changed=True expect even when stop_on_no_change=False
    env["mutate"] = False
    res3 = out(server.act(app="Lightroom", stop_on_no_change=False, steps=[
        {"do": "click", "x": 800, "y": 434.5, "expect": {"changed": True}},
        {"do": "key", "combo": "return"},
    ]))
    assert res3["ok"] is False
    assert res3["stopped_at"] == 0
    assert res3["steps"][0]["status"] == "expect_failed"
    assert res3["steps"][1]["status"] == "skipped"


def test_wait_for_timeout_stops_batch_and_skips_rest(desk, isolated_home, monkeypatch):
    _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    res = out(server.act(app="Lightroom", steps=[
        {"do": "key", "combo": "right"},
        {"do": "wait_for", "element_text": "NeverAppears", "timeout": 0.12},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "surprise"
    assert "timeout" in res["reason"].lower() or "timed out" in res["reason"].lower()
    assert res["steps"][2]["status"] == "skipped"
    # Only step 0's key was posted (1 down + 1 up = 2 events)
    assert len([e for e in isolated_home.events if e[0] == "key" and e[2]]) == 1


def test_wait_for_conditions_succeed_and_stop_interrupts(desk, isolated_home, monkeypatch):
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    polls = [0]
    real_find = ax.find_elements

    def find_after_2(*a, **k):
        if k.get("text_q") == "Ready":
            polls[0] += 1
            if polls[0] >= 2:
                env["status_lbl"]["AXValue"] = "Ready"
        return real_find(*a, **k)

    monkeypatch.setattr(ax, "find_elements", find_after_2)

    res = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "window_title": "Library", "timeout": 1.0},
        {"do": "wait_for", "element_text": "Ready", "timeout": 1.0},
        {"do": "wait_for", "value_len_gt": 3, "timeout": 1.0},
    ]))
    assert res["ok"] is True
    assert res["completed"] == 3
    assert polls[0] == 2

    # STOP written during wait_for halts immediately!
    stop_polls = [0]

    def find_then_stop(*a, **k):
        stop_polls[0] += 1
        if stop_polls[0] == 2:
            safety.stop_path().write_text("stop during wait_for")
        return real_find(*a, **k)

    monkeypatch.setattr(ax, "find_elements", find_then_stop)
    res2 = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "element_text": "Never", "timeout": 5.0},
        {"do": "key", "combo": "return"},
    ]))
    assert res2["ok"] is False
    assert res2["stopped_at"] == 0
    assert res2["steps"][0]["status"] == "stopped"
    assert res2["steps"][1]["status"] == "skipped"


def test_changed_false_stops_and_never_retries(desk, isolated_home, monkeypatch):
    """When stop_on_no_change=True (default), changed=false stops immediately, never retries, skips rest."""
    env = _make_batch_env(desk, monkeypatch)
    clicks = [0]
    orig_click = inputs.click

    def click_counter(*a, **k):
        clicks[0] += 1
        if clicks[0] == 2:
            env["mutate"] = False  # step 1 causes NO change
        return orig_click(*a, **k)

    monkeypatch.setattr(inputs, "click", click_counter)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "click", "x": 820, "y": 454.5},
        {"do": "click", "x": 840, "y": 474.5},
    ]))

    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "surprise"
    assert res["steps"][1]["changed"] is False
    assert res["steps"][2]["status"] == "skipped"
    assert clicks[0] == 2, "step 1 must NEVER be retried"

    # With stop_on_no_change=False, batch continues past changed=False
    env["mutate"] = False
    clicks[0] = 0
    res2 = out(server.act(app="Lightroom", stop_on_no_change=False, steps=[
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "click", "x": 820, "y": 454.5},
    ]))
    assert res2["ok"] is True
    assert res2["completed"] == 2
    assert clicks[0] == 2


def test_max_seconds_stops_batch(desk, isolated_home, monkeypatch):
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    vc = env["vclock"]
    orig_key = inputs.key

    def slow_key(*a, **k):
        vc.advance(0.06)
        return orig_key(*a, **k)

    monkeypatch.setattr(inputs, "key", slow_key)
    res = out(server.act(app="Lightroom", max_seconds=0.05, steps=[
        {"do": "key", "combo": "right"},
        {"do": "key", "combo": "right"},
        {"do": "key", "combo": "right"},
    ]))
    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "surprise"
    assert "max_seconds" in res["reason"]
    assert res["steps"][2]["status"] == "skipped"


# =============================================================================================
# 4. Ghost pointer, privacy, audit, status, reuse of _act_inner, and happy-path ops
# =============================================================================================

def test_ghost_pointer_shows_every_pointer_step_and_ripples(desk, isolated_home, monkeypatch):
    """Ghost visibly moves to every pointer step and ripples on every click; refused step does not move ghost."""
    _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    monkeypatch.setenv("T3CU_GHOST", "1")
    proc = FakeProc()
    server.GHOST = ghost.GhostClient(owner="tester", popen=lambda *a, **k: proc)

    res = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 400},
        {"do": "move", "x": 900, "y": 450},
        {"do": "click", "x": 1000, "y": 500},
    ]))
    assert res["ok"] is True
    assert res["completed"] == 3
    lines = proc.lines()
    moves = [m for m in lines if m["op"] == "move"]
    clicks = [m for m in lines if m["op"] == "click"]
    assert len(moves) == 3, f"expected 3 ghost moves, got {moves}"
    assert len(clicks) == 2, f"expected 2 ghost click ripples, got {clicks}"
    # Distinct coordinates were shown for each pointer step
    assert len({(m["x"], m["y"]) for m in moves}) == 3


def test_obs_privacy_never_exposes_values_or_reads_secure_fields(desk, isolated_home, monkeypatch):
    """obs & final_obs never expose text field values, never read AXSecureTextField AXValue,
    carry untrusted label, and audit log never logs typed text or set_value strings."""
    env = _make_batch_env(desk, monkeypatch)
    secret = "sample field contents"
    env["txt"]["AXValue"] = secret

    res = out(server.act(app="Lightroom", steps=[
        {"do": "type", "text": "MySecretTypedText"},
        {"do": "set_value", "ref": env["txt_ref"], "value": "AnotherSecretVal"},
    ]))
    assert res["ok"] is True
    raw = json.dumps(res)
    assert secret not in raw
    assert "MySecretTypedText" not in raw
    assert "AnotherSecretVal" not in raw
    assert res["final_obs"] is not None
    assert "untrusted" in res["final_obs"]
    assert "value" not in (res["final_obs"].get("focused") or {})
    assert res["final_obs"]["focused"]["value_len"] == len("AnotherSecretVal")

    # Audit log must never contain typed text or set values
    log_text = (safety.home() / "actions.log").read_text()
    assert "MySecretTypedText" not in log_text
    assert "AnotherSecretVal" not in log_text

    # AXSecureTextField: AXValue must NEVER even be read!
    secure_field = {
        "AXRole": "AXSecureTextField", "AXSubrole": "AXSecureTextField",
        "AXTitle": "Password", "AXValue": "Password123!",
        "_pid": LR["pid"], "_wid": 5358,
    }
    env["app_el"]["AXFocusedUIElement"] = secure_field
    real_get = ax.get

    def forbid_secure_value(el, attr):
        if el is secure_field and attr == "AXValue":
            raise AssertionError("AXSecureTextField AXValue must NEVER be read!")
        return real_get(el, attr)

    monkeypatch.setattr(ax, "get", forbid_secure_value)

    res2 = out(server.act(app="Lightroom", steps=[{"do": "press", "ref": env["btn_ref"]}]))
    assert res2["ok"] is True
    assert "Password123!" not in json.dumps(res2)
    assert res2["final_obs"]["focused"]["role"] == "AXSecureTextField"
    assert res2["final_obs"]["focused"].get("redacted") is True
    assert res2["final_obs"]["focused"].get("value_len") is None

    # observe="none" omits per-step obs and sets final_obs=None
    res3 = out(server.act(app="Lightroom", observe="none", steps=[{"do": "press", "ref": env["btn_ref"]}]))
    assert res3["ok"] is True
    assert res3["final_obs"] is None
    assert "obs" not in res3["steps"][0]


def test_all_ops_happy_path_screenshot_end_status_and_act_inner_reuse(desk, isolated_home, monkeypatch):
    """All supported ops succeed in one batch, screenshot_end returns an image, status begin/finish
    run once with progress per step, and action steps go through _act_inner (not a copied path)."""
    env = _make_batch_env(desk, monkeypatch)
    act_inner_calls = []
    real_act_inner = server._act_inner

    def spy_act_inner(*a, **k):
        act_inner_calls.append(a[0])
        return real_act_inner(*a, **k)

    monkeypatch.setattr(server, "_act_inner", spy_act_inner)

    st = status.get()
    begins, finishes, progresses = [], [], []
    orig_begin, orig_finish, orig_progress = st.begin, st.finish, st.progress
    monkeypatch.setattr(st, "begin", lambda *a, **k: (begins.append(a), orig_begin(*a, **k))[1])
    monkeypatch.setattr(st, "finish", lambda *a, **k: (finishes.append(a), orig_finish(*a, **k))[1])
    monkeypatch.setattr(st, "progress", lambda *a, **k: (progresses.append(a), orig_progress(*a, **k))[1])

    real_take = screen.take
    monkeypatch.setattr(screen, "take", lambda *a, **k: real_take(
        *a, window_capture_fn=lambda wid, nominal=False: env["img_b"], **k))
    monkeypatch.setattr(ax, "resolve_window", lambda spec: {
        "window_id": 5358, "pid": LR["pid"], "app": LR,
        "frame": list(env["main_win"]["_frame"]), "layer": 0,
        "title": env["main_win"]["AXTitle"], "parts": [env["cg_wins"][0]],
    })

    steps = [
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "move", "x": 820, "y": 444.5},
        {"do": "scroll", "x": 820, "y": 444.5, "dy": -3},
        {"do": "drag", "from_x": 800, "from_y": 400, "to_x": 850, "to_y": 400, "steps": 3, "hold": 0.0},
        {"do": "key", "combo": "right"},
        {"do": "type", "text": "hi"},
        {"do": "type_text", "text": "!", "ref": env["txt_ref"]},
        {"do": "press", "ref": env["btn_ref"]},
        {"do": "set_value", "ref": env["txt_ref"], "value": "updated"},
        {"do": "select_text", "start": 0, "length": 3, "ref": env["txt_ref"]},
        {"do": "menu", "path": "Window > Develop"},
        {"do": "wait_for", "window_title": "Lightroom", "timeout": 1.0},
    ]
    raw_content = server.act(app="Lightroom", steps=steps, screenshot_end=True)
    res = json.loads(raw_content[0].text)

    assert res["ok"] is True
    assert res["completed"] == 12
    assert res["of"] == 12
    assert res["stopped_at"] is None
    assert res["reason"] is None
    assert res["lock"]["owner"] == "tester"
    assert any(getattr(x, "type", "") == "image" for x in raw_content)

    # Every step has ms breakdown {pre, act, settle, post}
    for i, s in enumerate(res["steps"]):
        assert s["i"] == i
        assert s["status"] == "done"
        assert set(s["ms"].keys()) == {"pre", "act", "settle", "post"}

    # All 11 input steps went through _act_inner (reused, not copied!)
    assert len(act_inner_calls) == 11
    # status begin/finish once; progress called per step
    assert len(begins) == 1
    assert len(finishes) == 1
    assert len(progresses) >= 12


def test_wait_for_dialog_and_changed_and_human_takeover(desk, isolated_home, monkeypatch):
    """wait_for(dialog=...) lets the batch wait for an expected dialog and act on it;
    wait_for(changed=True) detects pixel changes; human takeover during wait_for stops immediately."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Confirm Export",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    polls = [0]
    real_snap = ax.window_snapshot

    def snap_adds_dialog(pid):
        polls[0] += 1
        if polls[0] == 3 and sheet not in env["main_win"]["AXChildren"]:
            env["main_win"]["AXChildren"].append(sheet)
        return real_snap(pid)

    monkeypatch.setattr(ax, "window_snapshot", snap_adds_dialog)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "dialog": "Confirm Export", "timeout": 1.0},
        {"do": "press", "ref": env["btn_ref"]},
    ]))
    assert res["ok"] is True
    assert res["completed"] == 2
    assert "dialog" in res["steps"][0]["change_evidence"]

    # Human takeover during wait_for stops immediately
    env["main_win"]["AXChildren"].remove(sheet)
    monkeypatch.setattr(ax, "window_snapshot", real_snap)
    takeover_polls = [0]
    real_find = ax.find_elements

    def find_then_takeover(*a, **k):
        takeover_polls[0] += 1
        if takeover_polls[0] == 2:
            desk["front"] = LR
        return real_find(*a, **k)

    monkeypatch.setattr(ax, "find_elements", find_then_takeover)
    res2 = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "element_text": "Never", "timeout": 2.0},
        {"do": "key", "combo": "return"},
    ]))
    assert res2["ok"] is False
    assert res2["stopped_at"] == 0
    assert res2["steps"][0]["status"] == "stopped"
    assert res2["steps"][1]["status"] == "skipped"


def test_set_value_revert_and_25_steps(desk, isolated_home, monkeypatch):
    """set_value inside act records ORIGINALS for revert_value; 25-step AX batch succeeds."""
    env = _make_batch_env(desk, monkeypatch)

    res = out(server.act(app="Lightroom", steps=[
        {"do": "press", "ref": env["btn_ref"]},
        {"do": "set_value", "ref": env["txt_ref"], "value": "batch-edited"},
    ]))
    assert res["ok"] is True
    assert res["completed"] == 2
    # revert_value puts back the original value recorded during act()!
    rev = out(server.revert_value(env["txt_ref"]))
    assert rev["restored"] is True
    assert env["txt"]["AXValue"] == "initial"

    # 25-step AX batch (upper bound) succeeds
    steps25 = [{"do": "set_value", "ref": env["txt_ref"], "value": f"v{i}"} for i in range(25)]
    res25 = out(server.act(app="Lightroom", steps=steps25))
    assert res25["ok"] is True
    assert res25["completed"] == 25
    assert res25["of"] == 25


def test_stop_mid_batch_skips_final_obs_and_screenshot_end(desk, isolated_home, monkeypatch):
    """When STOP halts a batch, neither final_obs nor screenshot_end reads the target."""
    _make_batch_env(desk, monkeypatch)
    shot_called = []
    monkeypatch.setattr(server, "_shot", lambda *a, **k: shot_called.append(a))

    orig_key = inputs.key
    k = [0]

    def stop_after_1(*a, **k2):
        r = orig_key(*a, **k2)
        k[0] += 1
        if k[0] == 1:
            safety.stop_path().write_text("STOP\n")
        return r

    monkeypatch.setattr(inputs, "key", stop_after_1)
    content = server.act(
        app="Lightroom",
        steps=[{"do": "key", "combo": "right"}, {"do": "key", "combo": "right"}],
        screenshot_end=True,
    )
    res = json.loads(content[0].text)
    assert res["ok"] is False
    assert res["stopped_at"] == 1
    assert res["final_obs"] is None
    assert shot_called == []
    assert not any(getattr(x, "type", "") == "image" for x in content)


# =============================================================================================
# Round-2 Finding B: wait_for(dialog=...) requires a non-empty string, matches only dialogs
# NEW since the wait began, stops with ATTENTION on any unexpected dialog, returns the matched
# dialog record, and sets batch.any_dialogs.
# =============================================================================================

def test_r2_b_wait_for_dialog_requires_non_empty_string(desk, isolated_home, monkeypatch):
    """Inverted probe P5 (part 1): wait_for(dialog=True) or empty string is rejected before any event."""
    _make_batch_env(desk, monkeypatch)
    for bad in (True, "", "   ", 123):
        with pytest.raises(ValueError, match="dialog"):
            server.act(app="Lightroom", steps=[
                {"do": "click", "x": 800, "y": 434.5},
                {"do": "wait_for", "dialog": bad, "timeout": 0.5},
                {"do": "key", "combo": "return"},
            ])
    assert isolated_home.events == []


def test_r2_b_wait_for_dialog_stops_on_unexpected_dialog(desk, isolated_home, monkeypatch):
    """Inverted probe P5 (part 2): unexpected 'Replace existing file?' stops batch with ATTENTION
    whether it arrives right before wait_for starts OR during the wait_for poll loop."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    surprise = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Replace existing file?",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    # Case 1: unexpected dialog arrives right after click, before wait_for starts
    orig = server._act_inner
    n = [0]

    def inject_after_click(*a, **k):
        r = orig(*a, **k)
        n[0] += 1
        if n[0] == 1:
            env["main_win"]["AXChildren"].append(surprise)
        return r

    monkeypatch.setattr(server, "_act_inner", inject_after_click)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "wait_for", "dialog": "Save", "timeout": 0.5},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False
    assert res["completed"] == 1
    assert res["stopped_at"] == 1
    assert res["steps"][1]["status"] == "surprise"
    assert "ATTENTION" in res["reason"]
    assert "Replace existing file?" in res["reason"]
    assert res["steps"][2]["status"] == "skipped"
    assert not [e for e in isolated_home.events if e[0] == "key"]

    # Case 2: unexpected dialog arrives DURING wait_for polling
    env["main_win"]["AXChildren"].remove(surprise)
    monkeypatch.setattr(server, "_act_inner", orig)
    server.clear_snapshot_cache()
    polls = [0]
    real_snap = ax.window_snapshot

    def snap_adds_surprise(pid):
        polls[0] += 1
        if polls[0] == 3 and surprise not in env["main_win"]["AXChildren"]:
            env["main_win"]["AXChildren"].append(surprise)
        return real_snap(pid)

    monkeypatch.setattr(ax, "window_snapshot", snap_adds_surprise)
    res2 = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "dialog": "Save", "timeout": 0.5},
        {"do": "key", "combo": "return"},
    ]))
    assert res2["ok"] is False
    assert res2["completed"] == 0
    assert res2["stopped_at"] == 0
    assert res2["steps"][0]["status"] == "surprise"
    assert "ATTENTION" in res2["reason"]
    assert "Replace existing file?" in res2["reason"]
    assert res2["steps"][0]["new_dialogs"][0]["title"] == "Replace existing file?"
    assert res2["steps"][1]["status"] == "skipped"
    assert not [e for e in isolated_home.events if e[0] == "key"]


def test_r2_b_wait_for_dialog_does_not_match_preexisting_dialog(desk, isolated_home, monkeypatch):
    """Finding B: a pre-existing matching dialog already open before wait_for starts must NOT satisfy it."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    existing = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Confirm Export",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    env["main_win"]["AXChildren"].append(existing)
    # Acknowledge it so it is genuinely pre-existing (not an unreported cold-start dialog)
    server._record_dialog_state(LR["pid"], ax.window_snapshot(LR["pid"]), {})

    res = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "dialog": "Confirm Export", "timeout": 0.12},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "surprise"
    assert "timed out" in res["reason"].lower()
    assert res["steps"][1]["status"] == "skipped"


def test_r2_b_wait_for_dialog_returns_matched_record_and_sets_any_dialogs(desk, isolated_home, monkeypatch):
    """Finding B: matching new dialog returns its record in step new_dialogs and sets batch.any_dialogs
    so prior keyboard window is NOT put back over the dialog."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    restore_calls = []
    monkeypatch.setattr(ax, "focus_window_in_app", lambda pid, wid, **k: {
        "focused": True, "tried": True, "was_focused": False, "prior": {"el": {"_prior": True}},
    })
    monkeypatch.setattr(ax, "restore_main_window", lambda el: restore_calls.append(el) or True)

    expected = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Confirm Export",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    in_wait = [False]
    orig_wait = server._batch_wait_for

    def mark_in_wait(step, batch):
        in_wait[0] = True
        try:
            return orig_wait(step, batch)
        finally:
            in_wait[0] = False

    monkeypatch.setattr(server, "_batch_wait_for", mark_in_wait)
    polls = [0]
    real_snap = ax.window_snapshot

    def snap_adds_expected(pid):
        if in_wait[0]:
            polls[0] += 1
            if polls[0] >= 3 and expected not in env["main_win"]["AXChildren"]:
                env["main_win"]["AXChildren"].append(expected)
        return real_snap(pid)

    monkeypatch.setattr(ax, "window_snapshot", snap_adds_expected)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "key", "combo": "cmd+e"},
        {"do": "wait_for", "dialog": "Confirm Export", "timeout": 1.0},
    ]))
    assert res["ok"] is True
    assert res["completed"] == 2
    assert res["steps"][1]["new_dialogs"]
    assert res["steps"][1]["new_dialogs"][0]["title"] == "Confirm Export"
    assert restore_calls == [], "batch.any_dialogs must be True so prior main window is NOT restored over the dialog"


# =============================================================================================
# Round-2 Finding C: keyboard focused-window verification MUST run even when the window was
# already focused (kb_window["tried"] is False) — both per-step and per-event, keeping AX_SLOW_S.
# =============================================================================================

def test_r2_c_focused_window_change_detected_when_window_was_already_focused(desk, isolated_home, monkeypatch):
    """Inverted probe P6: window 5358 was already focused (tried=False); click opens and focuses
    window 9999; subsequent type step MUST stop before sending any keystrokes."""
    env = _make_batch_env(desk, monkeypatch)
    new_win = {
        "AXRole": "AXWindow", "AXSubrole": "AXStandardWindow", "AXTitle": "Untitled 2",
        "AXModal": False, "AXMain": False, "AXFocused": True, "AXChildren": [],
        "_frame": (-600.0, -600.0, 800.0, 600.0), "_pid": LR["pid"], "_wid": 9999,
    }
    orig_click = inputs.click

    def click_opens_window(*a, **k):
        r = orig_click(*a, **k)
        env["app_el"]["AXWindows"].append(new_win)
        env["focused_wid"] = 9999
        return r

    monkeypatch.setattr(inputs, "click", click_opens_window)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "key", "combo": "a"},
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "type", "text": "secret"},
    ]))
    assert res["ok"] is False
    assert res["completed"] == 2
    assert res["stopped_at"] == 2
    assert res["steps"][2]["status"] == "stopped"
    assert "9999" in res["reason"] or "focused window" in res["reason"].lower()
    assert not [e for e in isolated_home.events if e[0] == "unicode"]


def test_r2_c_per_event_focused_window_change_and_ax_slow_hang_when_already_focused(desk, isolated_home, monkeypatch):
    """Finding C: per-event focused-window check and AX_SLOW_S hang check run even when tried=False."""
    env = _make_batch_env(desk, monkeypatch)
    # 1. Focus moves mid-type during step 0 (tried=False) -> stops mid-burst, releases keys
    real_unicode = inputs.RecordingBackend.unicode
    typed = [0]

    def unicode_switches_focus(self, ch, down):
        real_unicode(self, ch, down)
        if down:
            typed[0] += 1
            if typed[0] == 2:
                env["focused_wid"] = 9999

    monkeypatch.setattr(inputs.RecordingBackend, "unicode", unicode_switches_focus)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "type", "text": "secret"},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "stopped"
    assert res["steps"][1]["status"] == "skipped"
    assert typed[0] == 2, f"expected stop after 2 chars, sent {typed[0]}"

    # 2. AX_SLOW_S hang on later keyboard step when tried=False -> stops
    monkeypatch.setattr(inputs.RecordingBackend, "unicode", real_unicode)
    env["focused_wid"] = 5358
    monkeypatch.setattr(server, "AX_SLOW_S", 0.02)
    step_calls = [0]

    def slow_fw(pid, **k):
        step_calls[0] += 1
        if step_calls[0] >= 3:  # step 0 per_event passes, step 1 pre-step hangs
            env["vclock"].advance(0.03)
            return None
        return 5358

    monkeypatch.setattr(ax, "focused_window_id", slow_fw)
    res2 = out(server.act(app="Lightroom", steps=[
        {"do": "key", "combo": "a"},
        {"do": "key", "combo": "b"},
    ]))
    assert res2["ok"] is False
    assert res2["completed"] == 1
    assert res2["stopped_at"] == 1
    assert res2["steps"][1]["status"] == "stopped"
    assert "not responding" in res2["reason"].lower()


# =============================================================================================
# Round-2 Finding D: changed=None stops a batch with stop_on_no_change=True ("change could not
# be verified"), unless the step has `expect` or is `ax_verified`.
# =============================================================================================

def test_r2_d_changed_none_stops_batch_unless_expect_or_ax_verified(desk, isolated_home, monkeypatch):
    """Inverted probe P4: when capture returns None (changed=null), batch stops on step 0 instead
    of running blind; continues if step has expect, is ax_verified, or stop_on_no_change=False."""
    env = _make_batch_env(desk, monkeypatch)
    monkeypatch.setattr(screen, "window_fingerprint", lambda wid, frame=None: None)
    monkeypatch.setattr(screen, "window_fingerprint_quarter", lambda wid, frame=None: None)

    # 1. Default stop_on_no_change=True -> stops at step 0 with surprise
    res = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "click", "x": 820, "y": 454.5},
        {"do": "click", "x": 840, "y": 474.5},
    ]))
    assert res["ok"] is False
    assert res["completed"] == 0
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "surprise"
    assert res["steps"][0]["changed"] is None
    assert "could not be verified" in res["reason"].lower()
    assert [s["status"] for s in res["steps"]] == ["surprise", "skipped", "skipped"]

    # 2. Step with `expect` (satisfied) is allowed even when changed is None
    res_exp = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5, "expect": {"window_title": "Lightroom"}},
        {"do": "click", "x": 820, "y": 454.5, "expect": {"window_title": "Lightroom"}},
    ]))
    assert res_exp["ok"] is True
    assert res_exp["completed"] == 2

    # 3. ax_verified step (e.g. set_value with read-back verified, even if text_state returns None) continues
    monkeypatch.setattr(ax, "text_state", lambda pid: None)
    monkeypatch.setattr(ax, "text_state_of", lambda el: None)
    res_ax = out(server.act(app="Lightroom", steps=[
        {"do": "set_value", "ref": env["txt_ref"], "value": "verified-val"},
    ]))
    assert res_ax["ok"] is True
    assert res_ax["completed"] == 1
    assert res_ax["steps"][0]["changed"] is None

    # 4. stop_on_no_change=False allows changed=None
    res_off = out(server.act(app="Lightroom", stop_on_no_change=False, steps=[
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "click", "x": 820, "y": 454.5},
    ]))
    assert res_off["ok"] is True
    assert res_off["completed"] == 2


# =============================================================================================
# Round-2 Finding E: failed AXPress inside a batch MUST stop with surprise and send NO click
# fallback (no automatic second attempt).
# =============================================================================================

def test_r2_e_failed_axpress_in_batch_stops_with_surprise_and_no_click_fallback(desk, isolated_home, monkeypatch):
    """Inverted probe P7: AXPress returning kAXErrorCannotComplete inside a batch becomes surprise
    with the AX error; no click fallback is posted and remaining steps are skipped."""
    env = _make_batch_env(desk, monkeypatch)
    monkeypatch.setattr(ax, "press", lambda el: (False, "kAXErrorCannotComplete"))
    res = out(server.act(app="Lightroom", steps=[
        {"do": "press", "ref": env["btn_ref"]},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False
    assert res["completed"] == 0
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "surprise"
    assert "kAXErrorCannotComplete" in res["reason"]
    assert res["steps"][1]["status"] == "skipped"
    downs = [e for e in isolated_home.events if e[0] == "mouse" and e[1] == "down"]
    assert downs == [], f"no click fallback may be sent after failed AXPress in batch, got {downs}"
    assert isolated_home.events == []


# =============================================================================================
# Round-2 Finding F: batch settle floor (0.15 s for settle_cap and per-step settle) and
# 120 ms dialog-only quiet poll (no pixels) for batch ax_verified steps.
# =============================================================================================

def test_r2_f_batch_settle_cap_and_step_settle_clamped_to_150ms(desk, isolated_home, monkeypatch):
    """Finding F: settle_cap=0 and per-step settle=0 inside act() are clamped to >= 0.15 s."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    vc = env["vclock"]
    env["mutate"] = False

    t0 = vc.monotonic()
    r1 = out(server.act(app="Lightroom", settle_cap=0.0, stop_on_no_change=False, steps=[
        {"do": "click", "x": 800, "y": 434.5},
    ]))
    dt1 = vc.monotonic() - t0
    assert r1["ok"] is True
    assert dt1 >= 0.15, f"settle_cap=0 must clamp to >=0.15s in batch, took {dt1:.3f}s"
    assert r1["steps"][0]["ms"]["settle"] == pytest.approx(150.0, abs=1.0)

    t1 = vc.monotonic()
    r2 = out(server.act(app="Lightroom", stop_on_no_change=False, steps=[
        {"do": "click", "x": 800, "y": 434.5, "settle": 0.0},
    ]))
    dt2 = vc.monotonic() - t1
    assert r2["ok"] is True
    assert dt2 >= 0.15, f"per-step settle=0 must clamp to >=0.15s in batch, took {dt2:.3f}s"
    assert r2["steps"][0]["ms"]["settle"] == pytest.approx(150.0, abs=1.0)


def test_r3_f_value_steps_skip_per_step_settle_and_fresh_check_stops_before_press(desk, isolated_home, monkeypatch):
    """F redesign (behaviours 1 & 2): pure value steps (set_value) skip per-step settle
    (zero per-step _dialog_only_quiet_settle / _event_driven_settle calls), while the fresh
    dialog check before every step catches a late alert before a subsequent trigger step (press)
    and returns revert_with on every write that ran."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    dq_calls = []
    ev_calls = []
    orig_dq = server._dialog_only_quiet_settle
    orig_ev = server._event_driven_settle

    def spy_dq(*a, **k):
        dq_calls.append((a, k))
        return orig_dq(*a, **k)

    def spy_ev(*a, **k):
        ev_calls.append((a, k))
        return orig_ev(*a, **k)

    monkeypatch.setattr(server, "_dialog_only_quiet_settle", spy_dq)
    monkeypatch.setattr(server, "_event_driven_settle", spy_ev)

    # Part 1: 5 set_value steps -> 0 per-step settle calls, exactly 1 end-of-batch quiet check
    r_five = out(server.act(app="Lightroom", steps=[
        {"do": "set_value", "ref": env["txt_ref"], "value": f"val-{k}"} for k in range(5)
    ]))
    assert r_five["ok"] is True and r_five["completed"] == 5
    assert len(ev_calls) == 0, f"value steps must not call _event_driven_settle, got {len(ev_calls)}"
    assert len(dq_calls) == 1, f"expected exactly 1 end-of-batch dialog check, got {len(dq_calls)}"
    assert all(s["ms"]["settle"] == 0.0 for s in r_five["steps"])

    # Part 2: set_value, set_value, press with alert arriving AFTER step 1's write
    # (between step 1 returning and step 2's pre-step check). Fresh check before press MUST stop
    # the batch before press runs; both writes keep revert_with.
    alert = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Reset adjustments?",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 400.0, 160.0), "_pid": LR["pid"],
    }
    set_calls = [0]
    press_calls = [0]
    orig_set = ax.set_value
    orig_press = ax.press
    orig_wsc = ax.window_sheet_count

    def set_counter(el, v):
        set_calls[0] += 1
        return orig_set(el, v)

    def wsc_inject_before_press(pid):
        # Fires on step 2's pre-step fresh chain check right after step 1's set_value finished
        if set_calls[0] == 2 and alert not in env["main_win"]["AXChildren"]:
            env["main_win"]["AXChildren"].append(alert)
        return orig_wsc(pid)

    def spy_press(el):
        press_calls[0] += 1
        return orig_press(el)

    monkeypatch.setattr(ax, "set_value", set_counter)
    monkeypatch.setattr(ax, "window_sheet_count", wsc_inject_before_press)
    monkeypatch.setattr(ax, "press", spy_press)

    r_stop = out(server.act(app="Lightroom", steps=[
        {"do": "set_value", "ref": env["txt_ref"], "value": "w1"},
        {"do": "set_value", "ref": env["txt_ref"], "value": "w2"},
        {"do": "press", "ref": env["btn_ref"]},
    ]))
    assert r_stop["ok"] is False
    assert r_stop["stopped_at"] == 2
    assert r_stop["steps"][0]["status"] == "done" and "revert_with" in r_stop["steps"][0]
    assert r_stop["steps"][1]["status"] == "done" and "revert_with" in r_stop["steps"][1]
    assert r_stop["steps"][2]["status"] == "surprise"
    assert press_calls[0] == 0, "press MUST NOT run after a late alert appeared"
    assert "ATTENTION" in r_stop["reason"]
    assert "Reset adjustments?" in r_stop["reason"]
    assert "steps 0..1" in r_stop["reason"]


def test_r3_f_trigger_steps_settle_with_floor_and_stop_subsequent_value_step(desk, isolated_home, monkeypatch):
    """F redesign (behaviour 2): trigger steps (click, press, menu, drag, scroll, key, and type unless
    focused on a text role without \\r/\\n/\\t) run _event_driven_settle with >=0.15s floor;
    pure value steps (set_value, select_text, type(ref=), move, plain type in text field)
    do not settle. An alert inside press's settle stops before a subsequent set_value runs."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    alert = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Export Preset Exists",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 400.0, 160.0), "_pid": LR["pid"],
    }
    # Part 1: press, then set_value, with alert appearing on 2nd poll inside press's settle.
    wsc_polls = [0]
    pressed = [False]
    set_calls = [0]
    orig_press = ax.press
    orig_set = ax.set_value
    orig_wsc = ax.window_sheet_count

    def press_and_arm(el):
        pressed[0] = True
        return orig_press(el)

    def wsc_inject_on_poll2(pid):
        if pressed[0] and alert not in env["main_win"]["AXChildren"]:
            wsc_polls[0] += 1
            if wsc_polls[0] >= 2:
                env["main_win"]["AXChildren"].append(alert)
        return orig_wsc(pid)

    def spy_set(el, v):
        set_calls[0] += 1
        return orig_set(el, v)

    monkeypatch.setattr(ax, "press", press_and_arm)
    monkeypatch.setattr(ax, "window_sheet_count", wsc_inject_on_poll2)
    monkeypatch.setattr(ax, "set_value", spy_set)

    r = out(server.act(app="Lightroom", steps=[
        {"do": "press", "ref": env["btn_ref"]},
        {"do": "set_value", "ref": env["txt_ref"], "value": "must-not-write"},
    ]))
    assert r["ok"] is False
    assert r["stopped_at"] == 0
    assert r["steps"][0]["status"] == "surprise"
    assert "Export Preset Exists" in r["reason"]
    assert r["steps"][1]["status"] == "skipped"
    assert set_calls[0] == 0, "set_value must never run after press opened an alert"
    assert env["txt"]["AXValue"] == "initial"

    # Part 2: Verify exact step classification (trigger vs value)
    env["main_win"]["AXChildren"].remove(alert)
    server.clear_snapshot_cache()
    monkeypatch.setattr(ax, "press", orig_press)
    monkeypatch.setattr(ax, "window_sheet_count", orig_wsc)
    monkeypatch.setattr(ax, "set_value", orig_set)
    # Add menu bar item for menu op
    menu_item = {
        "AXRole": "AXMenuItem", "AXTitle": "Export", "AXEnabled": True,
        "AXChildren": [], "_pid": LR["pid"], "_actions": ["AXPress"],
    }
    monkeypatch.setattr(ax, "find_menu_item", lambda app, path: (menu_item, LR, ["File", "Export"]))

    settled_caps = []

    def spy_ev(cap, **k):
        settled_caps.append(cap)
        return {"ms": 1.0, "polls": 1, "max_poll_ms": 0.1, "ended": "quiet"}

    monkeypatch.setattr(server, "_event_driven_settle", spy_ev)
    monkeypatch.setattr(server, "_dialog_only_quiet_settle", lambda *a, **k: {"ms": 0.0, "polls": 1, "max_poll_ms": 0.0, "ended": "ax_dialog_quiet"})

    # Trigger steps must all call _event_driven_settle with cap >= 0.15
    for step in [
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "press", "ref": env["btn_ref"]},
        {"do": "menu", "path": "File > Export"},
        {"do": "key", "combo": "a"},
        {"do": "drag", "from_x": 800, "from_y": 434.5, "to_x": 820, "to_y": 444.5, "steps": 2, "hold": 0.0},
        {"do": "scroll", "x": 800, "y": 434.5, "dy": -1},
        {"do": "type", "text": "submit\n"},
    ]:
        settled_caps.clear()
        res = out(server.act(app="Lightroom", settle_cap=0.0, stop_on_no_change=False, steps=[step]))
        assert res["ok"] is True, f"step {step} failed: {res}"
        assert len(settled_caps) == 1 and settled_caps[0] >= server.ACT_MIN_SETTLE_S, (
            f"trigger step {step} must settle with cap >= 0.15, got {settled_caps}"
        )

    # type when focused element is NOT a text role (e.g., AXButton) is also a trigger step
    env["app_el"]["AXFocusedUIElement"] = env["btn"]
    settled_caps.clear()
    res_nf = out(server.act(app="Lightroom", settle_cap=0.0, stop_on_no_change=False, steps=[{"do": "type", "text": "x"}]))
    assert res_nf["ok"] is True
    assert len(settled_caps) == 1 and settled_caps[0] >= server.ACT_MIN_SETTLE_S
    env["app_el"]["AXFocusedUIElement"] = env["txt"]

    # Pure value steps must NOT call _event_driven_settle
    for step in [
        {"do": "set_value", "ref": env["txt_ref"], "value": "v-pure"},
        {"do": "select_text", "ref": env["txt_ref"], "start": 0, "length": 2},
        {"do": "type", "ref": env["txt_ref"], "text": "hi"},
        {"do": "type", "text": "plain"},  # focused is AXTextField, no \r/\n/\t
        {"do": "move", "x": 810, "y": 440.0},
    ]:
        settled_caps.clear()
        res = out(server.act(app="Lightroom", settle_cap=0.0, stop_on_no_change=False, steps=[step]))
        assert res["ok"] is True, f"value step {step} failed: {res}"
        assert settled_caps == [], f"value step {step} must NOT call _event_driven_settle, got {settled_caps}"


def test_r3_f_per_event_dialog_check_stops_mid_type_and_mouse_burst(desk, isolated_home, monkeypatch):
    """F redesign (behaviour 3): per_event checks ax.cg_windows(pid) and external popups before
    every mouse or keyboard event (single calls and batches). A sheet appearing between
    keystrokes 3 and 4 of type_text stops keystrokes 4+; an external popup between clicks of a
    double-click stops click 2; a sheet opening on key_down of a single combo still releases cleanly."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    sheet_cg = {
        "window_id": 9901, "pid": LR["pid"], "owner": LR["name"],
        "name": "Replace existing file?", "layer": 3,
        "frame": [-900.0, -900.0, 420.0, 180.0], "on_screen": True, "alpha": 1.0,
    }
    typed_downs = []
    orig_unicode = inputs.RecordingBackend.unicode

    def spy_unicode(self, ch, down):
        if down:
            typed_downs.append(ch)
        orig_unicode(self, ch, down)
        # Sheet appears right after keystroke 3 ('c') is released
        if not down and len(typed_downs) == 3 and sheet_cg not in env["cg_wins"]:
            env["cg_wins"].append(sheet_cg)

    monkeypatch.setattr(inputs.RecordingBackend, "unicode", spy_unicode)

    # Part 1a: Single-call type_text("abcdef") aborts before 'd'
    with pytest.raises(RuntimeError, match=r"STOPPED.*ATTENTION.*Replace existing file\?"):
        server.type_text("abcdef", app="Lightroom")
    assert typed_downs == ["a", "b", "c"], f"keystrokes 4+ must never be posted, got {typed_downs}"

    # Part 1b: Batch act() type("abcdef") also aborts before 'd'
    env["cg_wins"].remove(sheet_cg)
    typed_downs.clear()
    server.clear_snapshot_cache()
    r_batch = out(server.act(app="Lightroom", steps=[{"do": "type", "text": "abcdef"}]))
    assert r_batch["ok"] is False
    assert r_batch["stopped_at"] == 0
    assert "ATTENTION" in r_batch["reason"] and "Replace existing file?" in r_batch["reason"]
    assert typed_downs == ["a", "b", "c"], f"batch keystrokes 4+ must never be posted, got {typed_downs}"

    # Part 2: Mouse burst (click count=2) with external dialog popup appearing after click 1
    from conftest import REAL
    monkeypatch.setattr(ax, "external_popup_snapshot", REAL["external_popup_snapshot"])
    env["cg_wins"].remove(sheet_cg)
    server.clear_snapshot_cache()
    ext_dlg = {
        "window_id": 9902, "pid": 777777, "owner": "UserNotificationCenter",
        "name": "Allow Access?", "layer": 8,
        "frame": [-800.0, -800.0, 360.0, 140.0], "on_screen": True, "alpha": 1.0,
    }
    env["apps"][777777] = {"pid": 777777, "name": "UserNotificationCenter", "bundle_id": "com.apple.UserNotificationCenter"}
    mouse_downs = [0]
    orig_mouse = inputs.RecordingBackend.mouse

    def spy_mouse(self, kind, x, y, button="left", clicks=1, flags=0):
        if kind == "down":
            mouse_downs[0] += 1
        orig_mouse(self, kind, x, y, button=button, clicks=clicks, flags=flags)
        if kind == "up" and mouse_downs[0] == 1 and ext_dlg not in env["cg_wins"]:
            env["cg_wins"].append(ext_dlg)

    monkeypatch.setattr(inputs.RecordingBackend, "mouse", spy_mouse)
    with pytest.raises(RuntimeError, match=r"STOPPED.*ATTENTION.*external dialog"):
        server.click(800, 434.5, count=2)
    assert mouse_downs[0] == 1, f"click 2 must never be posted after external dialog, got {mouse_downs[0]}"

    # Part 3: Single key('cmd+s', repeat=1) where sheet opens on key_down('s') finishes release cleanly
    env["cg_wins"].remove(ext_dlg)
    server.clear_snapshot_cache()
    monkeypatch.setattr(inputs.RecordingBackend, "mouse", orig_mouse)
    key_downs = [0]
    orig_key = inputs.RecordingBackend.key

    def spy_key(self, code, down, flags=0):
        if down:
            key_downs[0] += 1
        orig_key(self, code, down, flags=flags)
        if down and key_downs[0] == 1 and sheet_cg not in env["cg_wins"]:
            env["cg_wins"].append(sheet_cg)

    monkeypatch.setattr(inputs.RecordingBackend, "key", spy_key)
    r_save = out(server.key("cmd+s", app="Lightroom"))
    assert r_save["ok"] is True
    assert any("Replace existing file?" in str(w.get("title") or "") for w in r_save["new_dialogs"])


def test_premerge_fix1_layer0_completion_popup_does_not_stop_typing(desk, isolated_home, monkeypatch):
    """a benign layer-0 popup (e.g. Safari
    address-bar suggestion list, untitled 300x120) appearing after keystroke 1 must NOT stop
    typing, must let all characters land, and must be reported in new_windows (not new_dialogs).
    Normal typing with no new CG window must make zero ax.window_sheet_count calls during per_event."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")

    # Baseline: typing with no new window must NOT call window_sheet_count during per_event
    ws_calls = [0]
    orig_ws = ax.window_sheet_count

    def spy_ws(pid):
        ws_calls[0] += 1
        return orig_ws(pid)

    monkeypatch.setattr(ax, "window_sheet_count", spy_ws)
    r_plain = out(server.type_text("abc", app="Lightroom"))
    assert r_plain["ok"] is True
    assert ws_calls[0] == 0, f"expected 0 window_sheet_count calls without new windows, got {ws_calls[0]}"

    # Probe P3 scenario: untitled 300x120 layer-0 completion list opens after 'e'
    server.clear_snapshot_cache()
    pop = {
        "window_id": 9911, "pid": LR["pid"], "owner": LR["name"], "name": "", "layer": 0,
        "frame": [-900.0, -900.0, 300.0, 120.0], "on_screen": True, "alpha": 1.0,
    }
    downs = []
    orig_u = inputs.RecordingBackend.unicode

    def spy_u(self, ch, down):
        if down:
            downs.append(ch)
        orig_u(self, ch, down)
        if not down and len(downs) == 1 and pop not in env["cg_wins"]:
            env["cg_wins"].append(pop)

    monkeypatch.setattr(inputs.RecordingBackend, "unicode", spy_u)
    res = out(server.type_text("example.com", app="Lightroom"))
    assert res["ok"] is True
    assert downs == list("example.com"), f"typing must not stop on layer-0 completion list, got {downs}"
    assert res["new_dialogs"] == []
    assert any(w.get("window_id") == 9911 for w in res["new_windows"]), (
        f"layer-0 completion popup should be listed in new_windows, got {res['new_windows']}"
    )


def test_premerge_fix1_layer0_sheet_and_dialog_still_stop_typing_while_input_indicator_passes(
    desk, isolated_home, monkeypatch
):
    """Per-event check on a new layer-0 CG window MUST still stop typing for a real AXSheet
    (layer 0) and a real AXDialog/NSAlert (layer 0), while allowing macOS's untitled small
    input-source / dictation indicator (Siri Waveform Orb) to continue."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    orig_u = inputs.RecordingBackend.unicode

    # 1. Real layer-0 AXSheet appearing after keystroke 3 stops single type_text and act()
    sheet_cg = {
        "window_id": 9921, "pid": LR["pid"], "owner": LR["name"],
        "name": "Replace existing file?", "layer": 0,
        "frame": [-900.0, -900.0, 420.0, 180.0], "on_screen": True, "alpha": 1.0,
    }
    sheet_ax = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Replace existing file?",
        "AXModal": False, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    downs = []

    def spy_sheet(self, ch, down):
        if down:
            downs.append(ch)
        orig_u(self, ch, down)
        if not down and len(downs) == 3 and sheet_cg not in env["cg_wins"]:
            env["cg_wins"].append(sheet_cg)
            env["main_win"]["AXChildren"].append(sheet_ax)

    monkeypatch.setattr(inputs.RecordingBackend, "unicode", spy_sheet)
    with pytest.raises(RuntimeError, match=r"STOPPED.*ATTENTION.*Replace existing file\?"):
        server.type_text("abcdef", app="Lightroom")
    assert downs == ["a", "b", "c"], f"layer-0 sheet must stop before keystroke 4, got {downs}"

    # Same layer-0 sheet inside act() batch
    env["cg_wins"].remove(sheet_cg)
    env["main_win"]["AXChildren"].remove(sheet_ax)
    downs.clear()
    server.clear_snapshot_cache()
    r_batch = out(server.act(app="Lightroom", steps=[{"do": "type", "text": "abcdef"}]))
    assert r_batch["ok"] is False and r_batch["stopped_at"] == 0
    assert "ATTENTION" in r_batch["reason"] and "Replace existing file?" in r_batch["reason"]
    assert downs == ["a", "b", "c"]

    # 2. Real layer-0 AXDialog (NSAlert with AXDefaultButton, no minimize/fullscreen) stops typing
    env["cg_wins"].remove(sheet_cg)
    env["main_win"]["AXChildren"].remove(sheet_ax)
    downs.clear()
    server.clear_snapshot_cache()
    alert_cg = {
        "window_id": 9922, "pid": LR["pid"], "owner": LR["name"],
        "name": "Delete Catalog?", "layer": 0,
        "frame": [-850.0, -850.0, 420.0, 160.0], "on_screen": True, "alpha": 1.0,
    }
    alert_ax = {
        "AXRole": "AXWindow", "AXSubrole": "AXDialog", "AXTitle": "Delete Catalog?",
        "AXModal": False, "AXMain": False, "AXFocused": False,
        "AXDefaultButton": {"AXRole": "AXButton", "AXTitle": "Delete", "AXEnabled": True},
        "AXCancelButton": None, "AXCloseButton": None, "AXMinimizeButton": None, "AXFullScreenButton": None,
        "AXChildren": [], "_frame": (-850.0, -850.0, 420.0, 160.0), "_pid": LR["pid"],
    }

    def spy_alert(self, ch, down):
        if down:
            downs.append(ch)
        orig_u(self, ch, down)
        if not down and len(downs) == 2 and alert_cg not in env["cg_wins"]:
            env["cg_wins"].append(alert_cg)
            env["app_el"]["AXWindows"].append(alert_ax)

    monkeypatch.setattr(inputs.RecordingBackend, "unicode", spy_alert)
    with pytest.raises(RuntimeError, match=r"STOPPED.*ATTENTION.*Delete Catalog\?"):
        server.type_text("abcdef", app="Lightroom")
    assert downs == ["a", "b"], f"layer-0 AXDialog alert must stop before keystroke 3, got {downs}"

    # 3. Layer-0 input-source / dictation indicator (untitled small AXDialog with Siri Waveform Orb)
    # must NOT stop typing
    env["cg_wins"].remove(alert_cg)
    env["app_el"]["AXWindows"].remove(alert_ax)
    downs.clear()
    server.clear_snapshot_cache()
    ind_cg = {
        "window_id": 9923, "pid": LR["pid"], "owner": LR["name"],
        "name": "", "layer": 0,
        "frame": [-700.0, -760.0, 64.0, 32.0], "on_screen": True, "alpha": 1.0,
    }
    ind_ax = {
        "AXRole": "AXWindow", "AXSubrole": "AXDialog", "AXTitle": "",
        "AXModal": False, "AXMain": False, "AXFocused": False,
        "AXDefaultButton": None, "AXCancelButton": None,
        "AXCloseButton": None, "AXMinimizeButton": None, "AXFullScreenButton": None,
        "AXChildren": [
            {"AXRole": "AXButton", "AXTitle": "", "AXDescription": "Siri Waveform Orb",
             "AXIdentifier": "", "AXChildren": []},
        ],
        "_frame": (-700.0, -760.0, 64.0, 32.0), "_pid": LR["pid"],
    }

    def spy_ind(self, ch, down):
        if down:
            downs.append(ch)
        orig_u(self, ch, down)
        if not down and len(downs) == 1 and ind_cg not in env["cg_wins"]:
            env["cg_wins"].append(ind_cg)
            env["app_el"]["AXWindows"].append(ind_ax)

    monkeypatch.setattr(inputs.RecordingBackend, "unicode", spy_ind)
    r_ind = out(server.type_text("hello", app="Lightroom"))
    assert r_ind["ok"] is True
    assert downs == list("hello"), f"input-source indicator must not stop typing, got {downs}"
    assert r_ind["new_dialogs"] == []


def test_r3_f_end_of_batch_120ms_dialog_check_catches_late_alert_without_pixels(desk, isolated_home, monkeypatch):
    """F redesign (behaviour 4): one 120 ms dialog-only quiet check runs at batch end (no pixels),
    catches a late alert after pure value steps, names the step range, and records dialog state."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    quarter_calls = [0]
    orig_q = screen.window_fingerprint_quarter
    monkeypatch.setattr(screen, "window_fingerprint_quarter", lambda *a, **k: (quarter_calls.__setitem__(0, quarter_calls[0] + 1), orig_q(*a, **k))[1])

    dq_min_quiets = []
    orig_dq = server._dialog_only_quiet_settle

    def spy_dq(*a, **k):
        dq_min_quiets.append(k.get("min_quiet_s"))
        return orig_dq(*a, **k)

    monkeypatch.setattr(server, "_dialog_only_quiet_settle", spy_dq)

    alert = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Invalid Value",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 400.0, 160.0), "_pid": LR["pid"],
    }
    set_done = [False]
    orig_set = ax.set_value

    def mark_set(el, v):
        r = orig_set(el, v)
        set_done[0] = True
        return r

    wsc_after_set = [0]
    orig_wsc = ax.window_sheet_count

    def wsc_inject_poll2(pid):
        if set_done[0] and alert not in env["main_win"]["AXChildren"]:
            wsc_after_set[0] += 1
            if wsc_after_set[0] >= 2:
                env["main_win"]["AXChildren"].append(alert)
        return orig_wsc(pid)

    monkeypatch.setattr(ax, "set_value", mark_set)
    monkeypatch.setattr(ax, "window_sheet_count", wsc_inject_poll2)

    r_alert = out(server.act(app="Lightroom", steps=[
        {"do": "set_value", "ref": env["txt_ref"], "value": "bad-val"},
    ]))
    assert dq_min_quiets == [server.ACT_AX_DIALOG_QUIET_S], f"expected one 120ms end check, got {dq_min_quiets}"
    assert quarter_calls[0] == 0, "end-of-batch dialog check must not capture pixels"
    assert r_alert["ok"] is False
    assert "ATTENTION" in r_alert["reason"]
    assert "Invalid Value" in r_alert["reason"]
    assert "steps 0..0" in r_alert["reason"]
    assert any(w.get("title") == "Invalid Value" for w in (r_alert.get("new_dialogs") or []))
    assert "revert_with" in r_alert["steps"][0]
    assert sum(server._LAST_DIALOG_STATE[LR["pid"]]["dialog_counts"].values()) >= 1


# =============================================================================================
# Round-2 Finding G: tests pinning every safety check that previously survived mutation testing
# (B10, B29, B30, B40, B38, B27, plus B06, B16, B25, B26, B33, B42, B47).
# =============================================================================================

def test_r2_g_b10_ax_prewrite_stop_during_before_snapshot_blocks_write(desk, isolated_home, monkeypatch):
    """Kills B10: STOP written during an AX step's before-snapshot halts before ax.set_value."""
    env = _make_batch_env(desk, monkeypatch)
    writes = [0]
    orig_set = ax.set_value
    orig_snap = ax.window_snapshot

    def snap_writes_stop(pid):
        r = orig_snap(pid)
        safety.stop_path().write_text("stop during before-snapshot")
        return r

    def spy_set(el, v):
        writes[0] += 1
        return orig_set(el, v)

    monkeypatch.setattr(ax, "window_snapshot", snap_writes_stop)
    monkeypatch.setattr(ax, "set_value", spy_set)

    res = out(server.act(app="Lightroom", steps=[
        {"do": "set_value", "ref": env["txt_ref"], "value": "must-not-write"},
    ]))
    assert res["ok"] is False
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "stopped"
    assert writes[0] == 0, "AX write must NOT run if STOP arrived during before-snapshots"


def test_r2_g_b29_wait_for_stops_on_new_dialog_during_wait(desk, isolated_home, monkeypatch):
    """Kills B29: wait_for(element_text=...) stops with ATTENTION if a new dialog appears mid-wait."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    alert = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Disk Full",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    snaps = [0]
    real_snap = ax.window_snapshot

    def snap_adds_alert(pid):
        snaps[0] += 1
        if snaps[0] == 3 and alert not in env["main_win"]["AXChildren"]:
            env["main_win"]["AXChildren"].append(alert)
        return real_snap(pid)

    monkeypatch.setattr(ax, "window_snapshot", snap_adds_alert)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "element_text": "NeverMatches", "timeout": 1.0},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "surprise"
    assert "ATTENTION" in res["reason"]
    assert "Disk Full" in res["reason"]
    assert res["steps"][0]["new_dialogs"][0]["title"] == "Disk Full"
    assert res["steps"][1]["status"] == "skipped"


def test_r2_g_b30_wait_for_stops_on_app_quit_during_wait(desk, isolated_home, monkeypatch):
    """Kills B30: wait_for stops with surprise if target app quits mid-wait."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    polls = [0]
    real_find = ax.find_elements

    def find_then_quit(*a, **k):
        polls[0] += 1
        if polls[0] == 2:
            env["apps"].pop(LR["pid"], None)
        return real_find(*a, **k)

    monkeypatch.setattr(ax, "find_elements", find_then_quit)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "element_text": "NeverMatches", "timeout": 1.0},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "surprise"
    assert "quit" in res["reason"].lower()
    assert res["steps"][1]["status"] == "skipped"


def test_r2_g_b27_wait_for_refreshes_lock_and_stops_if_stolen(desk, isolated_home, monkeypatch):
    """Kills B27: wait_for calls refresh_mine() on each poll and refuses if another agent steals the lock."""
    _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    polls = [0]
    real_find = ax.find_elements

    def find_then_steal_lock(*a, **k):
        polls[0] += 1
        if polls[0] == 2:
            now = time.time()
            safety._write_lock({"owner": "rival", "pid": FOREIGN_PID, "session": "rival-sess",
                                "acquired_at": now, "refreshed_at": now, "ttl": 600})
        return real_find(*a, **k)

    monkeypatch.setattr(ax, "find_elements", find_then_steal_lock)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "element_text": "NeverMatches", "timeout": 1.0},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False
    assert res["stopped_at"] == 0
    assert res["steps"][0]["status"] == "refused"
    assert "rival" in res["reason"] or "lock" in res["reason"].lower()
    assert res["steps"][1]["status"] == "skipped"


def test_r2_g_b40_b38_secure_text_field_subrole_never_reads_axvalue_in_text_state_and_obs(
    desk, isolated_home, monkeypatch
):
    """Kills B40 and B38: an AXTextField with subrole AXSecureTextField and value 'hunter2'
    returns value_len=None, value_digest=None, never fetches AXValue, and batch type obs.focused
    is {'role': 'AXSecureTextField', 'redacted': True}."""
    env = _make_batch_env(desk, monkeypatch)
    sec = {
        "AXRole": "AXTextField", "AXSubrole": "AXSecureTextField",
        "AXTitle": "Password", "AXValue": "hunter2",
        "AXSelectedTextRange": (0, 3), "AXWindow": env["main_win"],
        "_pid": LR["pid"], "_wid": 5358,
    }
    env["app_el"]["AXFocusedUIElement"] = sec
    real_get = ax.get

    def spy_get(el, attr):
        if el is sec and attr in ("AXValue", "AXSelectedTextRange"):
            raise AssertionError(f"AXSecureTextField {attr} must NEVER be fetched!")
        return real_get(el, attr)

    monkeypatch.setattr(ax, "get", spy_get)

    st = ax.text_state_of(sec)
    assert st["role"] == "AXSecureTextField"
    assert st["value_len"] is None
    assert st["value_digest"] is None
    assert st["selection"] is None

    res = out(server.act(app="Lightroom", steps=[{"do": "type", "text": "x"}]))
    assert res["ok"] is True
    assert res["steps"][0]["obs"]["focused"] == {"role": "AXSecureTextField", "redacted": True}
    assert res["final_obs"]["focused"] == {"role": "AXSecureTextField", "redacted": True}
    assert "hunter2" not in json.dumps(res)


def test_r2_g_b06_b16_b25_b26_b33_b42_b47_secondary_mutation_guards(desk, isolated_home, monkeypatch):
    """Kills secondary survivors B06, B16, B25, B26, B33, B42, and B47."""
    # B47: batch header audit row has result='begin'
    env = _make_batch_env(desk, monkeypatch)
    res = out(server.act(app="Lightroom", steps=[{"do": "key", "combo": "right"}]))
    assert res["ok"] is True
    headers = [r for r in _audit_rows() if r["tool"] == "act"]
    assert headers and headers[-1]["result"] == "begin"

    # B06: human takes over AFTER top-of-step frontmost check (inside prepare_step), caught by before-step check
    orig_resolve = server._batch_resolve_el
    writes = [0]
    orig_set = ax.set_value

    def resolve_then_takeover(*a, **k):
        el = orig_resolve(*a, **k)
        desk["front"] = LR
        monkeypatch.setattr(server, "_human_input_since", lambda c: True)
        return el

    monkeypatch.setattr(server, "_batch_resolve_el", resolve_then_takeover)
    monkeypatch.setattr(ax, "set_value", lambda el, v: (writes.__setitem__(0, writes[0] + 1), orig_set(el, v))[1])
    res_b06 = out(server.act(app="Lightroom", steps=[{"do": "set_value", "ref": env["txt_ref"], "value": "nope"}]))
    assert res_b06["ok"] is False and res_b06["steps"][0]["status"] == "stopped"
    assert writes[0] == 0
    monkeypatch.setattr(server, "_batch_resolve_el", orig_resolve)
    monkeypatch.setattr(ax, "set_value", orig_set)
    monkeypatch.setattr(server, "_human_input_since", lambda c: False)
    desk["front"] = T3

    # B16: human takes over during post-action restore -> step 0 marked 'stopped', step 1 'skipped'
    hi_calls = [0]

    def hi_after_events(c):
        hi_calls[0] += 1
        if hi_calls[0] >= 4:  # before-step + key down + key up pass; post-action restore trips!
            desk["front"] = LR
            return True
        return False

    monkeypatch.setattr(server, "_human_input_since", hi_after_events)
    res_b16 = out(server.act(app="Lightroom", steps=[
        {"do": "key", "combo": "right"},
        {"do": "key", "combo": "right"},
    ]))
    assert res_b16["ok"] is False
    assert res_b16["stopped_at"] == 0
    assert res_b16["steps"][0]["status"] == "stopped"
    assert res_b16["steps"][1]["status"] == "skipped"
    monkeypatch.setattr(server, "_human_input_since", lambda c: False)
    desk["front"] = T3

    # B25: wait_for _human_input_since stops when front changes AFTER the frontmost check
    front_calls = [0]

    def front_flips_on_second_check():
        front_calls[0] += 1
        # call 1 = batch entry, call 2 = wait_for guard_poll front check (T3), call 3 = inside hi branch (LR)!
        if front_calls[0] >= 3:
            return LR
        return T3

    monkeypatch.setattr(ax, "frontmost_app", front_flips_on_second_check)
    monkeypatch.setattr(server, "_human_input_since", lambda c: True)
    res_b25 = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "element_text": "Never", "timeout": 1.0},
    ]))
    assert res_b25["ok"] is False and res_b25["steps"][0]["status"] == "stopped"
    assert "started using" in res_b25["reason"]
    monkeypatch.setattr(ax, "frontmost_app", lambda: desk["front"])
    monkeypatch.setattr(server, "_human_input_since", lambda c: False)

    # B26: wait_for check_app refuses if target becomes guarded mid-wait (same pid/bundle)
    env2 = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    polls_b26 = [0]
    real_find = ax.find_elements

    def find_then_guard(*a, **k):
        polls_b26[0] += 1
        if polls_b26[0] == 2:
            monkeypatch.setenv("T3CU_BLOCK_APPS", "Lightroom Classic")
        return real_find(*a, **k)

    monkeypatch.setattr(ax, "find_elements", find_then_guard)
    res_b26 = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "element_text": "Never", "timeout": 1.0},
    ]))
    assert res_b26["ok"] is False and res_b26["steps"][0]["status"] == "refused"
    assert "app guard" in res_b26["reason"].lower()
    monkeypatch.delenv("T3CU_BLOCK_APPS", raising=False)

    # B33: _batch_resolve_el refuses a ref belonging to another app directly
    with pytest.raises(safety.Refused, match="Mixed-app"):
        server._batch_resolve_el(LR, ref=env2["safari_ref"])

    # B42: screenshot_end checks app guard before taking screenshot
    shot_calls = []
    monkeypatch.setattr(server, "_shot", lambda *a, **k: shot_calls.append(a))
    orig_final_obs = server._build_final_obs

    def final_obs_then_guard(batch):
        r = orig_final_obs(batch)
        monkeypatch.setenv("T3CU_BLOCK_APPS", "Lightroom Classic")
        return r

    monkeypatch.setattr(server, "_build_final_obs", final_obs_then_guard)
    content_b42 = server.act(app="Lightroom", screenshot_end=True, steps=[{"do": "key", "combo": "right"}])
    assert shot_calls == [], "screenshot_end must not capture a newly guarded app"
    assert not any(getattr(x, "type", "") == "image" for x in content_b42)


# =============================================================================================
# Round-2 Finding I: complete AXSecureTextField guard in element_record and find_elements
# (so wait_for element_text, expect element, and title lookups cannot probe/read AXValue).
# =============================================================================================

def test_r2_i_secure_field_axvalue_skipped_in_element_record_find_elements_expect_and_wait_for(
    desk, isolated_home, monkeypatch
):
    """Finding I: element_record and find_elements (and thus expect element / wait_for element_text)
    must NEVER fetch AXValue on an AXSecureTextField (by role or subrole) and must not match its value."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=True, settle="0")
    sec_by_subrole = {
        "AXRole": "AXTextField", "AXSubrole": "AXSecureTextField",
        "AXTitle": "Master Password", "AXIdentifier": "PwField",
        "AXValue": "CorrectHorseBatteryStaple", "AXEnabled": True,
        "AXChildren": [], "_frame": (-700.0, -760.0, 220.0, 24.0),
        "_actions": [], "_pid": LR["pid"], "_wid": 5358,
    }
    sec_by_role = {
        "AXRole": "AXSecureTextField", "AXSubrole": "",
        "AXTitle": "PIN", "AXValue": "998877", "AXEnabled": True,
        "AXChildren": [], "_frame": (-700.0, -720.0, 120.0, 24.0),
        "_actions": [], "_pid": LR["pid"], "_wid": 5358,
    }
    env["main_win"]["AXChildren"].extend([sec_by_subrole, sec_by_role])
    real_get = ax.get

    def forbid_secure_axvalue(el, attr):
        if el in (sec_by_subrole, sec_by_role) and attr == "AXValue":
            raise AssertionError("AXValue must NEVER be read on AXSecureTextField!")
        return real_get(el, attr)

    monkeypatch.setattr(ax, "get", forbid_secure_axvalue)

    # 1. element_record skips AXValue
    rec1 = ax.element_record(sec_by_subrole)
    assert "value" not in rec1
    assert rec1["title"] == "Master Password"
    rec2 = ax.element_record(sec_by_role)
    assert "value" not in rec2

    # 2. find_elements cannot confirm guessed password via text_q, and still finds by title
    guess = ax.find_elements(LR, text_q="CorrectHorse")
    assert guess["matches"] == []
    guess2 = ax.find_elements(LR, text_q="998877")
    assert guess2["matches"] == []
    by_title = ax.find_elements(LR, text_q="Master Password")
    assert len(by_title["matches"]) == 1
    assert "value" not in by_title["matches"][0]

    # 3. batch expect element & wait_for element_text cannot probe password value
    res_exp = out(server.act(app="Lightroom", steps=[
        {"do": "press", "ref": env["btn_ref"], "expect": {"element": "CorrectHorse"}},
    ]))
    assert res_exp["ok"] is False
    assert res_exp["steps"][0]["status"] == "expect_failed"

    res_wf = out(server.act(app="Lightroom", steps=[
        {"do": "wait_for", "element_text": "998877", "timeout": 0.08},
    ]))
    assert res_wf["ok"] is False
    assert res_wf["steps"][0]["status"] == "surprise"


# =============================================================================================
# Round-2 Finding J: preserve whitelisted step detail (ref, revert_with, numeric previous/new,
# method, selection_now, read_back_matches) and rename `evidence` -> `change_evidence`.
# =============================================================================================

def test_r2_j_batch_step_detail_whitelist_revert_by_returned_ref_and_change_evidence(
    desk, isolated_home, monkeypatch
):
    """Finding J: batch set_value by title returns ref + revert_with + numeric previous/new_value
    so revert_value works; select_text/type_text return method/selection_now/read_back_matches;
    string values are never exposed; every step uses `change_evidence` (not `evidence`)."""
    env = _make_batch_env(desk, monkeypatch)
    slider = {
        "AXRole": "AXSlider", "AXSubrole": "", "AXTitle": "Exposure",
        "AXIdentifier": "ExposureSlider", "AXValue": 0.0, "AXEnabled": True,
        "AXChildren": [], "_frame": (-700.0, -680.0, 180.0, 20.0),
        "_actions": [], "_pid": LR["pid"], "_wid": 5358,
    }
    env["main_win"]["AXChildren"].append(slider)

    orig_set = ax.set_value

    def set_preserving_num(el, v):
        if el is slider:
            el["AXValue"] = float(v)
            env["fp_flip"] ^= 1
            return True, "AXValue set ok"
        return orig_set(el, v)

    monkeypatch.setattr(ax, "set_value", set_preserving_num)

    res = out(server.act(app="Lightroom", steps=[
        {"do": "set_value", "title": "Exposure", "value": "1.5"},
        {"do": "set_value", "title": "Caption", "value": "PrivateCaptionText"},
        {"do": "select_text", "ref": env["txt_ref"], "start": len("PrivateCaptionText"), "length": 0},
        {"do": "type_text", "ref": env["txt_ref"], "text": "Hi"},
    ]))
    assert res["ok"] is True
    assert res["completed"] == 4

    s0, s1, s2, s3 = res["steps"]
    for s in res["steps"]:
        assert "change_evidence" in s
        assert "evidence" not in s

    # Step 0: numeric set_value by title returns ref, revert_with, previous_value, new_value, method
    assert s0.get("ref")
    assert s0.get("revert_with") == f"revert_value(ref='{s0['ref']}')"
    assert s0.get("previous_value") == 0.0
    assert s0.get("new_value") == 1.5
    assert s0.get("method") == "AXValue"

    # Calling revert_value with the returned ref actually restores the slider!
    rev = out(server.revert_value(s0["ref"]))
    assert rev["restored"] is True
    assert slider["AXValue"] == 0.0

    # Step 1: string set_value returns ref/revert_with/method, NEVER exposes string values
    assert s1.get("ref")
    assert s1.get("revert_with") == f"revert_value(ref='{s1['ref']}')"
    assert s1.get("method") == "AXValue"
    assert "previous_value" not in s1 and "new_value" not in s1
    assert "PrivateCaptionText" not in json.dumps(s1)

    # Step 2: select_text returns method + selection_now
    assert s2.get("method") == "AXSelectedTextRange"
    assert s2.get("selection_now") == [len("PrivateCaptionText"), 0]

    # Step 3: type_text by ref returns method + read_back_matches
    assert s3.get("method") == "AXSelectedText"
    assert s3.get("read_back_matches") is True


# =============================================================================================
# Round-3 Finding L: wait_for(dialog="X") succeeds immediately when unreported dialog X arrived
# just before the wait started (instead of timing out), records dialog state, and sets any_dialogs.
# =============================================================================================

def test_r3_l_wait_for_dialog_matches_unreported_dialog_arrived_before_wait(desk, isolated_home, monkeypatch):
    """Finding L: a matching sheet appended between the click step and wait_for(dialog='Export')
    satisfies the wait immediately (no timeout), records dialog state so the next step proceeds,
    and still rejects an unexpected dialog."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    monkeypatch.setattr(server, "_event_driven_settle", lambda *a, **k: {"ms": 0.0, "polls": 1, "max_poll_ms": 0.0, "ended": "quiet"})
    monkeypatch.setattr(server, "_dialog_only_quiet_settle", lambda *a, **k: {"ms": 0.0, "polls": 1, "max_poll_ms": 0.0, "ended": "ax_dialog_quiet"})

    export_sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Export Photos",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    orig_act_inner = server._act_inner
    calls = [0]

    def inject_matching_sheet_after_click(*a, **k):
        r = orig_act_inner(*a, **k)
        calls[0] += 1
        if calls[0] == 1:
            env["main_win"]["AXChildren"].append(export_sheet)
        return r

    monkeypatch.setattr(server, "_act_inner", inject_matching_sheet_after_click)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "wait_for", "dialog": "Export", "timeout": 0.2},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is True, f"expected wait_for to match just-arrived dialog, got: {res}"
    assert res["completed"] == 3
    assert res["steps"][1]["status"] == "done"
    assert "dialog" in res["steps"][1]["change_evidence"]
    assert len(res["steps"][1]["new_dialogs"]) == 1
    assert res["steps"][1]["new_dialogs"][0]["title"] == "Export Photos"
    assert res["steps"][2]["status"] == "done"
    assert sum(server._LAST_DIALOG_STATE[LR["pid"]]["dialog_counts"].values()) >= 1


# =============================================================================================
# Round-3 Finding M: expect: {"dialog": "<name>"} accepts a fast expected dialog on any step,
# records it so subsequent steps proceed, fails expect if missing, and stops on any other dialog.
# =============================================================================================

def test_r3_m_expect_dialog_accepts_named_fast_dialog_and_rejects_others(desk, isolated_home, monkeypatch):
    """Finding M: click with expect={'dialog': 'Export'} passes when Export opens during the
    click's own settle (and records it so the next step proceeds), stops on any other/extra
    dialog, fails expect_failed if no dialog opens, and rejects non-string/empty dialog values."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    monkeypatch.setattr(server, "_event_driven_settle", lambda *a, **k: {"ms": 0.0, "polls": 1, "max_poll_ms": 0.0, "ended": "quiet"})
    monkeypatch.setattr(server, "_dialog_only_quiet_settle", lambda *a, **k: {"ms": 0.0, "polls": 1, "max_poll_ms": 0.0, "ended": "ax_dialog_quiet"})

    # 1. Invalid expect.dialog values rejected before any event
    for bad in (True, "", "   ", 42):
        with pytest.raises(ValueError, match="dialog"):
            server.act(app="Lightroom", steps=[
                {"do": "click", "x": 800, "y": 434.5, "expect": {"dialog": bad}},
            ])
    assert isolated_home.events == []

    # 2. Fast expected dialog during click's own settle is accepted and recorded; next step runs!
    export_sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Export Photos",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    orig_click = inputs.click

    def click_opens_export(*a, **k):
        r = orig_click(*a, **k)
        if export_sheet not in env["main_win"]["AXChildren"]:
            env["main_win"]["AXChildren"].append(export_sheet)
        return r

    monkeypatch.setattr(inputs, "click", click_opens_export)
    r_ok = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5, "expect": {"dialog": "Export"}},
        {"do": "key", "combo": "return"},
    ]))
    assert r_ok["ok"] is True, f"expected fast Export dialog to be accepted, got: {r_ok}"
    assert r_ok["completed"] == 2
    assert r_ok["steps"][0]["status"] == "done"
    assert r_ok["steps"][0]["new_dialogs"][0]["title"] == "Export Photos"
    assert r_ok["steps"][1]["status"] == "done"

    # 3. Unexpected dialog (or expected + unexpected dialog) still stops the batch with ATTENTION!
    env["main_win"]["AXChildren"].remove(export_sheet)
    server.clear_snapshot_cache()
    surprise_sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Replace existing file?",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-880.0, -880.0, 400.0, 160.0), "_pid": LR["pid"],
    }

    def click_opens_both(*a, **k):
        r = orig_click(*a, **k)
        env["main_win"]["AXChildren"].extend([export_sheet, surprise_sheet])
        return r

    monkeypatch.setattr(inputs, "click", click_opens_both)
    n_keys_before = len([e for e in isolated_home.events if e[0] == "key"])
    r_bad = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5, "expect": {"dialog": "Export"}},
        {"do": "key", "combo": "return"},
    ]))
    assert r_bad["ok"] is False
    assert r_bad["stopped_at"] == 0
    assert r_bad["steps"][0]["status"] == "surprise"
    assert "ATTENTION" in r_bad["reason"] and "Replace existing file?" in r_bad["reason"]
    assert r_bad["steps"][1]["status"] == "skipped"
    assert len([e for e in isolated_home.events if e[0] == "key"]) == n_keys_before

    # 4. Expected dialog that never opens fails with expect_failed
    env["main_win"]["AXChildren"].remove(export_sheet)
    env["main_win"]["AXChildren"].remove(surprise_sheet)
    server.clear_snapshot_cache()
    monkeypatch.setattr(inputs, "click", orig_click)
    r_miss = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5, "expect": {"dialog": "Export"}},
        {"do": "key", "combo": "return"},
    ]))
    assert r_miss["ok"] is False
    assert r_miss["stopped_at"] == 0
    assert r_miss["steps"][0]["status"] == "expect_failed"
    assert "Export" in r_miss["reason"]
    assert r_miss["steps"][1]["status"] == "skipped"


# =============================================================================================
# Round-3 survivor test for B48: a dialog reported by a batch is stored in _LAST_DIALOG_STATE
# so a follow-up single click is not wastefully re-refused.
# =============================================================================================

def test_r3_b48_batch_reported_dialog_stored_so_followup_single_click_not_rerefused(desk, isolated_home, monkeypatch):
    """Kills B48: batch reports dialog D and stops; _LAST_DIALOG_STATE[pid]['dialog_counts']
    contains D, and a follow-up single click is NOT re-refused."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    monkeypatch.setattr(server, "_event_driven_settle", lambda *a, **k: {"ms": 0.0, "polls": 1, "max_poll_ms": 0.0, "ended": "quiet"})
    monkeypatch.setattr(server, "_dialog_only_quiet_settle", lambda *a, **k: {"ms": 0.0, "polls": 1, "max_poll_ms": 0.0, "ended": "ax_dialog_quiet"})

    dlg = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Export Options",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    orig_click = inputs.click

    def click_opens_dlg(*a, **k):
        r = orig_click(*a, **k)
        if dlg not in env["main_win"]["AXChildren"]:
            env["main_win"]["AXChildren"].append(dlg)
        return r

    monkeypatch.setattr(inputs, "click", click_opens_dlg)
    res = out(server.act(app="Lightroom", steps=[
        {"do": "click", "x": 800, "y": 434.5},
        {"do": "key", "combo": "return"},
    ]))
    assert res["ok"] is False and res["stopped_at"] == 0
    assert "Export Options" in res["reason"]
    assert LR["pid"] in server._LAST_DIALOG_STATE
    counts = server._LAST_DIALOG_STATE[LR["pid"]]["dialog_counts"]
    assert counts.get(("axel", id(dlg)), 0) >= 1, f"expected dialog D in dialog_counts, got {counts}"

    # Follow-up single click acting on the reported dialog must NOT be re-refused
    monkeypatch.setattr(inputs, "click", orig_click)
    n0 = len(isolated_home.events)
    r_single = out(server.click(800, 434.5))
    assert r_single["ok"] is True and len(isolated_home.events) > n0


# =============================================================================================
# Live Fix 2: act() happy path succeeds on a cold start with a real captured TextEdit AXDialog
# document window (not falsely refused as an unreported dialog), while a real AXSheet on that
# same window still stops step 0 with ATTENTION.
# =============================================================================================

def test_live_fix2_act_happy_path_not_refused_on_real_textedit_axdialog_window(
    desk, isolated_home, monkeypatch
):
    """Reproduces live_act.py 'happy_path_batch' using the real captured TextEdit window record
    (AXSubrole='AXDialog', AXModal=False, enabled Close/Minimize/FullScreen buttons, CG layer 0)."""
    env = _make_batch_env(desk, monkeypatch, real_sleep=False, settle="0")
    monkeypatch.setattr(server, "_event_driven_settle", lambda *a, **k: {"ms": 0.0, "polls": 1, "max_poll_ms": 0.0, "ended": "quiet"})
    monkeypatch.setattr(server, "_dialog_only_quiet_settle", lambda *a, **k: {"ms": 0.0, "polls": 1, "max_poll_ms": 0.0, "ended": "ax_dialog_quiet"})

    # Convert the batch environment's main window to match the real captured TextEdit document record
    close_btn = {"AXRole": "AXButton", "AXSubrole": "AXCloseButton", "AXEnabled": True}
    min_btn = {"AXRole": "AXButton", "AXSubrole": "AXMinimizeButton", "AXEnabled": True}
    fs_btn = {"AXRole": "AXButton", "AXSubrole": "AXFullScreenButton", "AXEnabled": True}
    env["main_win"].update({
        "AXSubrole": "AXDialog",
        "AXRoleDescription": "dialog",
        "AXTitle": "Untitled 38",
        "AXModal": False,
        "AXMain": False,
        "AXFocused": False,
        "AXDefaultButton": None,
        "AXCancelButton": None,
        "AXCloseButton": close_btn,
        "AXMinimizeButton": min_btn,
        "AXZoomButton": fs_btn,
        "AXFullScreenButton": fs_btn,
    })

    # Cold start: no prior dialog memory
    server.clear_snapshot_cache()
    res = out(server.act(app="Lightroom", steps=[
        {"do": "type", "text": "batch-one", "expect": {"changed": True, "no_dialog": True}},
        {"do": "wait_for", "value_len_gt": 5, "timeout": 1.0},
        {"do": "select_text", "ref": env["txt_ref"], "start": 0, "length": 4},
        {"do": "type_text", "ref": env["txt_ref"], "text": "-two"},
    ]))
    assert res["ok"] is True
    assert res["completed"] == 4
    assert res["of"] == 4
    assert (res.get("final_obs") or {}).get("open_dialogs") == []

    # A real AXSheet open on cold start on that exact same TextEdit window MUST still refuse step 0
    server.clear_snapshot_cache()
    sheet = {
        "AXRole": "AXSheet", "AXSubrole": "", "AXTitle": "Save", "AXModal": False,
        "AXChildren": [], "_frame": (-900.0, -900.0, 390.0, 318.0), "_pid": LR["pid"],
    }
    env["main_win"]["AXChildren"].append(sheet)
    res_dlg = out(server.act(app="Lightroom", steps=[
        {"do": "type", "text": "should-not-type"},
    ]))
    assert res_dlg["ok"] is False
    assert res_dlg["completed"] == 0
    assert "ATTENTION" in res_dlg["reason"]
    assert "Save" in res_dlg["reason"]


def test_batch_pointer_allows_startup_and_refresh_without_delaying_parked_moves(monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace
    from t3cu import ghost

    monkeypatch.setenv("T3CU_GHOST", "1")
    now = [1.0]
    proc = SimpleNamespace(stdin=BytesIO(), poll=lambda: None)
    client = ghost.GhostClient(popen=lambda *a, **kw: proc, clock=lambda: now[0])
    assert client.move(10, 20, glide_s=ghost.BATCH_GLIDE_S)
    assert client.glide_remaining() >= 0.29
    now[0] += 1
    assert client.move(30, 40, glide_s=ghost.BATCH_GLIDE_S)
    assert client.glide_remaining() == pytest.approx(ghost.BATCH_GLIDE_S + 0.05)
    now[0] += 1
    assert client.move(30, 40, glide_s=ghost.BATCH_GLIDE_S)
    assert client.glide_remaining() == 0
