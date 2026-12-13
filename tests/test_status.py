"""Status channel (status.py), the menu-bar indicator's model (statusbar.py) and the ghost
state label. Mocked: no real events, no AppKit, no real app pids."""
import json
import os
import threading
import time

import pytest

from conftest import FOREIGN_PID
from t3cu import ax, ghost, inputs, safety, server, status, statusbar
from test_background import LR, desk, out  # noqa: F401  (desk is a fixture)
from test_fix_h2h_rev3 import _human, tap  # noqa: F401  (tap is a fixture)
from test_round2 import TE, te  # noqa: F401  (te is a fixture)
from test_round3 import _ref_element

DEAD_PID = 990777  # above PID_MAX: never a live process


def _files():
    return sorted(status.status_dir().glob("*"))


def _mine():
    p = status.status_dir() / f"tester-{os.getpid()}.json"
    return json.loads(p.read_text()) if p.exists() else None


# --- 1. file lifecycle, atomic write, redaction -----------------------------------------------

def test_file_appears_idle_and_is_removed_on_close(isolated_home):
    st = status.get()
    st.touch()
    rec = _mine()
    assert rec["owner"] == "tester" and rec["pid"] == os.getpid() and rec["state"] == "idle"
    assert rec["actions"] == [] and rec["lock_held"] is False
    assert [p.name for p in _files()] == [f"tester-{os.getpid()}.json"]  # no temp files left
    st.close()
    assert _files() == []


def test_every_write_is_a_temp_file_in_the_same_folder_then_os_replace(isolated_home, monkeypatch):
    seen = []
    real = os.replace

    def spy(src, dst):
        seen.append((os.path.dirname(src), os.path.basename(src), str(dst)))
        assert json.loads(open(src).read())["owner"] == "tester"  # complete before it is visible
        return real(src, dst)
    monkeypatch.setattr(status.os, "replace", spy)
    st = status.Status(start_thread=False)
    st.begin("click", {}, "TextEdit")
    st.finish()
    assert len(seen) >= 2
    for d, name, dst in seen:
        assert d == str(status.status_dir()) and name.startswith(".st.") and dst.endswith(f"-{os.getpid()}.json")


def test_status_off_writes_nothing(isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_STATUS", "0")
    status.get().begin("click", {}, "TextEdit")
    assert _files() == []


def test_write_errors_never_reach_the_caller(isolated_home, monkeypatch):
    monkeypatch.setattr(safety.tempfile, "mkstemp", lambda **k: (_ for _ in ()).throw(OSError("disk full")))
    st = status.Status(start_thread=False)
    st.begin("click", {}, "TextEdit")  # no exception
    st.finish()


def test_typed_text_never_reaches_the_status_file(te, isolated_home):
    server.type_text("hunter2-secret", app="TextEdit", window="t3cu-A")
    raw = (status.status_dir() / f"tester-{os.getpid()}.json").read_text()
    assert "hunter2" not in raw
    rec = json.loads(raw)
    assert rec["state"] == "idle"
    assert rec["actions"][-1]["tool"] == "type_text" and rec["actions"][-1]["app"] == "TextEdit"
    assert rec["detail"] == "type_text 14 chars · TextEdit"


def test_set_value_text_never_reaches_the_status_file(te, isolated_home, monkeypatch):
    _ref_element(te, monkeypatch)
    monkeypatch.setattr(ax, "set_value", lambda e, v: (True, "ok"))
    server.set_value("my-password-123", ref="e1")
    raw = (status.status_dir() / f"tester-{os.getpid()}.json").read_text()
    assert "my-password" not in raw
    assert json.loads(raw)["actions"][-1]["tool"] == "set_value"


def test_describe_uses_only_allowlisted_args():
    assert status.describe("set_value", {"title": "Exposure", "value": "SECRET", "length": 6},
                           "Lightroom Classic") == "set_value · Lightroom Classic"
    assert status.describe("key", {"combo": "cmd+z", "repeat": 3}, "Lightroom Classic") == \
        "key cmd+z ×3 · Lightroom Classic"
    assert status.describe("menu", {"path": "File > Export…"}, "Lightroom Classic") == \
        "menu · Lightroom Classic"
    assert "SECRET" not in status.describe("type_text", {"text": "SECRET", "length": 6}, None)
    assert len(status.describe("click", {"title": "x" * 300}, "A" * 300)) <= status.DETAIL_MAX


def test_private_arguments_are_omitted_from_status_and_audit(isolated_home):
    args = {key: "private-marker" for key in ("title", "identifier", "window", "path", "text", "value")}
    st = status.get()
    st.begin("set_value", args, "TextEdit")
    assert "private-marker" not in json.dumps(_mine())
    safety.audit("set_value", args, "TextEdit")
    row = json.loads((safety.home() / "actions.log").read_text())
    assert "private-marker" not in json.dumps(row)
    assert row["args"] == {key + "_len": len("private-marker") for key in args}
    assert args["title"] == "private-marker"  # the caller's arguments are unchanged


def test_menu_refusal_keeps_path_out_of_both_files(desk, isolated_home):
    with pytest.raises(RuntimeError, match="private-marker"):
        server.menu("TextEdit", "File > Open With > private-marker")
    assert "private-marker" not in (safety.home() / "actions.log").read_text()
    assert "private-marker" not in json.dumps(_mine())
    assert _mine()["state"] == "refused"


def test_short_locked_screen_refusal_omits_underlying_details(isolated_home):
    # A short prefix ensures truncation alone cannot hide a private lookup.
    message = "Screen locked. (Underlying check: missing title 'private-marker\nsecond line')"
    safety.audit("set_value", {}, "TextEdit", result=message)
    status.get().refused(message)
    assert json.loads((safety.home() / "actions.log").read_text())["result"] == "Screen locked."
    assert _mine()["reason"] == "Screen locked."
    assert _mine()["actions"][-1]["result"] == "refused: Screen locked."


def test_window_and_stop_details_stay_out_of_status(isolated_home):
    st = status.get()
    for message in ("No window titled like 'private-marker'. Windows: ['other']",
                    "Kill switch is on (/private-marker/STOP exists). Input is disabled."):
        st.refused(message)
        assert "private-marker" not in json.dumps(_mine())
        assert "private-marker" not in safety.scrub_result(message)


def test_last_five_actions_kept(isolated_home):
    st = status.Status(start_thread=False)
    for i in range(8):
        st.begin(f"t{i}", {}, "TextEdit")
        st.finish()
    rec = _mine()
    assert [a["tool"] for a in rec["actions"]] == ["t3", "t4", "t5", "t6", "t7"]
    assert all(set(a) == {"tool", "app", "result", "time"} for a in rec["actions"])


def test_lock_held_and_acquired_time_follow_the_lock(isolated_home):
    st = status.Status(start_thread=False)
    st.touch()
    assert _mine()["lock_held"] is False
    data = safety.acquire()
    st.touch()
    rec = _mine()
    assert rec["lock_held"] is True and rec["lock_acquired_at"] == data["acquired_at"]
    safety.release()
    st.touch()
    assert _mine()["lock_held"] is False


def test_lock_and_unlock_tools_update_lock_held(isolated_home):
    server.lock()
    assert _mine()["lock_held"] is True
    server.unlock()
    assert _mine()["lock_held"] is False


# --- 2. heartbeat during long waits ---------------------------------------------------------

def test_heartbeat_thread_refreshes_updated_at_while_waiting_and_stops_when_idle(isolated_home):
    st = status.Status(heartbeat_s=0.03)
    st.begin("click", {}, "TextEdit")
    st.waiting("human_active")
    t0 = _mine()["updated_at"]
    time.sleep(0.2)
    t1 = _mine()["updated_at"]
    assert t1 > t0 and _mine()["state"] == "waiting"
    st.finish()
    t2 = _mine()["updated_at"]
    time.sleep(0.15)
    assert _mine()["updated_at"] == t2  # idle: no heartbeat needed
    st.close()


def test_idle_wait_marks_progress_every_poll(te, isolated_home, monkeypatch):
    """The server passes a progress-marking sleep into wait_for_idle: a 30 s wait never looks
    stalled. Fake clock: the status clock advances with each poll."""
    clock = {"t": 1000.0}
    st = status.get()
    st.clock = lambda: clock["t"]
    seen = []

    def wait(min_idle, max_wait, sleep_fn, **k):
        for _ in range(30):  # 30 polls of 1 s
            clock["t"] += 1.0
            sleep_fn(0)
            rec = _mine()
            seen.append((rec["state"], rec["wait_reason"], clock["t"] - rec["progress_at"],
                         clock["t"] - rec["updated_at"]))
        return {"idle": True, "waited": 30.0, "idle_seconds": 3.0}
    monkeypatch.setattr(inputs, "wait_for_idle", wait)
    te["front"] = TE  # the human is in TextEdit: the action waits for idle
    monkeypatch.setattr(ax, "focused_window_id", lambda pid, **k: te["focused_doc"])
    server.key("left", app="TextEdit")
    assert len(seen) == 30
    assert {(s, r) for s, r, _p, _u in seen} == {("waiting", "human_active")}
    assert max(p for _s, _r, p, _u in seen) == 0
    assert max(u for _s, _r, _p, u in seen) <= 1.0
    assert _mine()["state"] == "idle"


def test_wait_tool_polls_mark_progress_and_report_element(isolated_home, monkeypatch):
    calls = {"n": 0}
    states = []

    def windows(app, refs=None, include_cg=False):
        calls["n"] += 1
        states.append((_mine()["state"], _mine()["wait_reason"], _mine()["detail"]))
        return {"windows": [{"title": "Export done"}] if calls["n"] >= 3 else []}
    monkeypatch.setattr(ax, "list_windows", windows)
    monkeypatch.setattr(ax, "find_elements", lambda *a, **k: {"matches": []})
    lr = {"pid": 990777, "name": "Lightroom Classic", "bundle_id": "com.adobe.LightroomClassicCC7"}
    monkeypatch.setattr(ax, "find_app", lambda name: lr)
    monkeypatch.setattr(ax, "app_info", lambda pid: lr if pid == lr["pid"] else None)  # wait re-reads the pid
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    res = out(server.wait(app="Lightroom Classic", text="Export done", timeout=5))
    assert res["found"] is True
    assert states[0] == ("waiting", "element", "wait · Lightroom Classic")
    rec = _mine()
    assert rec["state"] == "idle" and rec["actions"][-1]["result"] == "found"


def test_wait_seconds_is_a_timer_wait_with_progress(isolated_home, monkeypatch):
    seen = []
    monkeypatch.setattr(server.time, "sleep", lambda s: seen.append(_mine()["wait_reason"]))
    server.wait(seconds=0.1)
    assert seen and set(seen) == {"timer"}
    assert _mine()["state"] == "idle"


# --- 3. state transitions per code path -------------------------------------------------------

def test_successful_action_goes_working_then_idle_with_the_action_recorded(te, isolated_home, monkeypatch):
    during = []
    real = inputs.type_text

    def spy(text, backend=None):
        during.append(_mine())
        return real(text, backend=backend)
    monkeypatch.setattr(inputs, "type_text", spy)
    server.type_text("hi", app="TextEdit", window="t3cu-A")
    assert during[0]["state"] == "working" and during[0]["target_app"] == "TextEdit"
    assert during[0]["detail"] == "type_text 2 chars · TextEdit"
    rec = _mine()
    assert rec["state"] == "idle" and rec["actions"][-1]["result"] == "ok"
    assert rec["lock_held"] is True  # auto-lock


def test_events_mark_progress(te, isolated_home, monkeypatch):
    clock = {"t": 0.0}
    st = status.get()
    st.clock = lambda: clock["t"]
    marks = []
    real = st.progress

    def progress():
        clock["t"] += 1
        real()
        marks.append(st.data.get("progress_at"))
    monkeypatch.setattr(st, "progress", progress)
    server.type_text("abcd", app="TextEdit", window="t3cu-A")
    assert len(marks) >= 8  # one per posted key event (down + up per character)


def test_kill_switch_refusal(te, isolated_home):
    safety.stop_path().touch()
    with pytest.raises(RuntimeError, match="REFUSED: Kill switch"):
        server.type_text("hi", app="TextEdit")
    rec = _mine()
    assert rec["state"] == "refused" and "Kill switch" in rec["reason"]
    assert rec["actions"][-1]["result"].startswith("refused: Kill switch")


def test_lock_held_by_another_agent_is_refused(te, isolated_home):
    now = time.time()
    safety.lock_path().write_text(json.dumps({"owner": "sol", "pid": FOREIGN_PID, "session": "x",
                                              "acquired_at": now, "refreshed_at": now, "ttl": 600}))
    with pytest.raises(RuntimeError, match="REFUSED: Screen is locked by 'sol'"):
        server.type_text("hi", app="TextEdit")
    rec = _mine()
    assert rec["state"] == "refused" and "locked by 'sol'" in rec["reason"] and rec["lock_held"] is False


def test_app_guard_refusal(te, isolated_home, monkeypatch):
    monkeypatch.setenv("T3CU_BLOCK_APPS", "TextEdit")
    with pytest.raises(RuntimeError, match="REFUSED"):
        server.type_text("hi", app="TextEdit")
    assert _mine()["state"] == "refused"


def test_idle_wait_that_times_out_is_refused_after_waiting(te, isolated_home, monkeypatch):
    seen = []

    def wait(**k):
        seen.append(_mine()["state"])
        return {"idle": False, "waited": 30.0, "idle_seconds": 0.4}
    monkeypatch.setattr(inputs, "wait_for_idle", wait)
    with pytest.raises(RuntimeError, match="REFUSED: Foreground mode waits"):
        server.type_text("hi", app="TextEdit", mode="foreground")
    assert seen == ["waiting"]
    assert _mine()["state"] == "refused"


def test_human_input_mid_action_is_stopped_and_reads_you_used_the_mac(tap, isolated_home):
    tap["after"][3] = _human(tap)
    with pytest.raises(RuntimeError, match="STOPPED after 3 events.*human used the Mac"):
        server.drag(700, 400, 900, 450, steps=12, hold=0.0, mode="foreground")
    rec = _mine()
    assert rec["state"] == "stopped" and "human used the Mac" in rec["reason"]
    v = statusbar.agent_view({**rec, "_path": "x"}, time.time(), alive=lambda p: True)
    assert v["display"] == "stopped" and v["short"] == "stopped — you used the Mac"


def test_background_stop_labels_the_ghost(desk, isolated_home, monkeypatch):
    sent = []

    class G:
        owner = "tester"

        def move(self, x, y, label=""):
            sent.append(("move", label))
            return False

        def label(self, text):
            sent.append(("label", text))

        def status(self):
            return "on"

        def click(self, *a, **k):
            pass
    monkeypatch.setattr(server, "_ghost", lambda: G())
    monkeypatch.setattr(server, "_human_input_since", lambda c: c is not None)  # human input at once
    desk["front"] = LR  # and the human is in the target
    monkeypatch.setattr(inputs, "wait_for_idle", lambda **k: {"idle": True, "waited": 2.0, "idle_seconds": 3})
    with pytest.raises(RuntimeError, match="STOPPED"):
        server.click(100, 100)
    assert ("move", "waiting for you to go idle…") in sent       # during the idle wait
    assert sent[-1] == ("label", "stopped — you used the Mac")


def test_error_inside_an_action_returns_to_idle_with_error_recorded(te, isolated_home, monkeypatch):
    monkeypatch.setattr(inputs, "type_text", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom")))
    with pytest.raises(ValueError):
        server.type_text("hi", app="TextEdit", window="t3cu-A")
    rec = _mine()
    assert rec["state"] == "idle" and rec["actions"][-1]["result"] == "error: ValueError"
    assert "boom" not in json.dumps(rec)


# --- 4. stalled detection and cleanup -------------------------------------------------------

def _rec(**kw):
    now = time.time()
    base = {"owner": "sol", "pid": 990500, "state": "working", "detail": "click · Finder",
            "target_app": "Finder", "started_at": now - 5, "updated_at": now, "progress_at": now,
            "actions": [], "lock_held": True, "lock_acquired_at": now - 70, "_path": "/x/sol-990500.json"}
    base.update(kw)
    return base


ALIVE = lambda pid: pid != DEAD_PID  # noqa: E731


def test_fresh_working_agent_is_working():
    v = statusbar.agent_view(_rec(), time.time(), ALIVE)
    assert v["display"] == "working" and 69 <= v["held_for"] <= 71


def test_old_heartbeat_is_stalled():
    now = time.time()
    v = statusbar.agent_view(_rec(updated_at=now - 25, progress_at=now - 25), now, ALIVE)
    assert v["display"] == "stalled" and "no heartbeat for 25s" in v["reason"]


def test_heartbeat_but_no_progress_is_stalled():
    now = time.time()
    v = statusbar.agent_view(_rec(state="waiting", updated_at=now, progress_at=now - 40), now, ALIVE)
    assert v["display"] == "stalled" and "no progress for 40s (waiting)" in v["reason"]


def test_idle_agent_never_stalls_on_an_old_heartbeat():
    now = time.time()
    v = statusbar.agent_view(_rec(state="idle", updated_at=now - 3600, progress_at=now - 3600), now, ALIVE)
    assert v["display"] == "idle"


def test_dead_pid_mid_action_is_stalled_then_cleaned():
    now = time.time()
    rec = _rec(pid=DEAD_PID, updated_at=now - 5)
    v = statusbar.agent_view(rec, now, ALIVE)
    assert v["display"] == "stalled" and "died" in v["reason"]
    assert statusbar.stale_paths([rec], now, ALIVE) == []
    assert statusbar.stale_paths([rec], now + statusbar.CRASH_KEEP_S, ALIVE) == [rec["_path"]]


def test_dead_idle_server_is_ignored_and_cleaned_at_once():
    now = time.time()
    rec = _rec(pid=DEAD_PID, state="idle", lock_held=False)
    assert statusbar.agent_view(rec, now, ALIVE) is None
    assert statusbar.stale_paths([rec], now, ALIVE) == [rec["_path"]]


def test_snapshot_deletes_dead_files_and_keeps_live_ones(isolated_home):
    d = status.status_dir()
    now = time.time()
    (d / "dead-990777.json").write_text(json.dumps(_rec(pid=DEAD_PID, state="idle", lock_held=False)))
    (d / "bad.json").write_text("{not json")
    st = status.Status(start_thread=False)
    st.touch()
    m = statusbar.snapshot(now=now)
    assert not (d / "dead-990777.json").exists()
    assert [a["owner"] for a in m["agents"]] == ["tester"]


def test_stop_and_refusal_flash_for_ten_seconds():
    now = time.time()
    v = statusbar.agent_view(_rec(state="refused", started_at=now - 3, reason="Kill switch"), now, ALIVE)
    assert v["display"] == "refused"
    v = statusbar.agent_view(_rec(state="refused", started_at=now - 11, reason="Kill switch"), now, ALIVE)
    assert v["display"] == "idle"


# --- 5. menu model ---------------------------------------------------------------------------

def test_model_with_no_server_is_dim_and_hideable():
    m = statusbar.build_model([], None, False, time.time())
    assert m["icon"] == "idle" and m["tint"] == "dim" and m["visible"] and m["title"] == ""
    assert m["stop_item"] == "Stop all agents"
    assert statusbar.build_model([], None, False, time.time(), hide_idle=True)["visible"] is False


def test_model_title_and_priority_across_agents():
    now = time.time()
    recs = [_rec(owner="sol", pid=990501),
            _rec(owner="claude", pid=990502, state="waiting", wait_reason="human_active"),
            _rec(owner="codex", pid=990503, state="idle")]
    m = statusbar.build_model(recs, None, False, now, ALIVE)
    assert m["icon"] == "waiting" and m["symbol"] == "pause.circle" and m["tint"] == "amber"
    assert m["title"] == "claude +1 · waiting"
    assert [a["owner"] for a in m["agents"]] == ["claude", "sol", "codex"]
    assert m["agents"][0]["short"] == "waiting for you to go idle"
    assert statusbar.build_model(recs, None, False, now, ALIVE, hide_idle=True)["visible"]


def test_model_working_pulses_and_stalled_is_red():
    now = time.time()
    m = statusbar.build_model([_rec()], None, False, now, ALIVE)
    assert (m["icon"], m["symbol"], m["pulse"], m["title"]) == \
        ("working", "cursorarrow.motionlines", True, "sol · working")
    m = statusbar.build_model([_rec(updated_at=now - 30)], None, False, now, ALIVE)
    assert (m["icon"], m["tint"], m["symbol"]) == ("stalled", "red", "exclamationmark.triangle")


def test_model_stopped_uses_the_hand():
    now = time.time()
    m = statusbar.build_model([_rec(state="stopped", started_at=now - 1, reason="the human used the Mac")],
                              None, False, now, ALIVE)
    assert m["icon"] == "stopped" and m["symbol"] == "hand.raised" and m["fallback"] == "✋"


def test_model_kill_switch_on():
    m = statusbar.build_model([_rec()], None, True, time.time(), ALIVE)
    assert m["icon"] == "killswitch" and m["title"] == "agents stopped" and m["stop_item"] == "Resume agents"


def test_model_shows_a_lock_holder_without_a_status_file():
    now = time.time()
    lock = {"owner": "old", "pid": 990600, "acquired_at": now - 30, "refreshed_at": now, "ttl": 600}
    m = statusbar.build_model([], lock, False, now, ALIVE)
    assert m["agents"][0]["owner"] == "old" and m["agents"][0]["short"] == "holds the screen lock"
    dead = {**lock, "pid": DEAD_PID}
    m = statusbar.build_model([], dead, False, now, ALIVE)
    assert m["icon"] == "stalled" and "dead process" in m["agents"][0]["reason"]


def test_dead_process_lock_shows_stalled_only_for_the_crash_window():
    """A dead pid's lock frees itself, so after CRASH_KEEP_S it stops raising a red alarm."""
    now = time.time()
    lock = {"owner": "old", "pid": DEAD_PID, "acquired_at": now - 300, "ttl": 600}
    m = statusbar.build_model([], {**lock, "refreshed_at": now}, False, now, ALIVE)
    assert m["icon"] == "stalled"
    m = statusbar.build_model([], {**lock, "refreshed_at": now - statusbar.CRASH_KEEP_S - 1}, False, now, ALIVE)
    assert m["icon"] == "idle" and m["agents"] == []


def test_menu_lines_show_detail_app_held_time_and_last_actions():
    now = time.time()
    acts = [{"tool": f"t{i}", "app": "Finder", "result": "ok", "time": now - i} for i in range(5)]
    v = statusbar.agent_view(_rec(actions=acts), now, ALIVE)
    rows = statusbar.menu_lines(v)
    assert rows[0] == "sol (pid 990500) — working"
    assert "    click · Finder" in rows and "    App: Finder" in rows
    assert any(r.startswith("    Lock held for 1m ") for r in rows)
    assert len([r for r in rows if " — ok" in r]) == 5


# --- 6. STOP toggle and settings ---------------------------------------------------------------

def test_stop_toggle_creates_and_removes_the_kill_switch(isolated_home):
    assert statusbar.toggle_stop() is True and safety.stop_path().exists()
    with pytest.raises(safety.Refused, match="Kill switch"):
        safety.check_stop()
    assert statusbar.snapshot()["stop_item"] == "Resume agents"
    assert statusbar.toggle_stop() is False and not safety.stop_path().exists()
    safety.check_stop()


def test_hide_setting_round_trips(isolated_home):
    assert statusbar.load_settings() == {}
    statusbar.save_settings({"hide_when_idle": True})
    assert statusbar.snapshot()["visible"] is False


def test_check_flag_prints_the_model(isolated_home, capsys):
    assert statusbar.main(["--check"]) == 0
    m = json.loads(capsys.readouterr().out)
    assert m["icon"] == "idle" and m["agents"] == []


# --- 7. ghost label ------------------------------------------------------------------------------

def test_ghost_label_message_and_state():
    m = ghost.parse_message('{"op":"label","text":"waiting for you\\n to go idle"}')
    assert m["text"] == "waiting for you to go idle"
    assert len(ghost.parse_message(json.dumps({"op": "label", "text": "x" * 500}))["text"]) == ghost.LABEL_MAX
    s = ghost.GhostState()
    assert s.handle({"op": "move", "x": 1, "y": 2, "label": "waiting for you to go idle…"}, 0.0)
    assert s.label == "waiting for you to go idle…"
    s.handle({"op": "label", "text": "stopped — you used the Mac"}, 1.0)
    assert s.label == "stopped — you used the Mac" and s.alpha == 1.0
    s.handle({"op": "move", "x": 3, "y": 4}, 2.0)
    assert s.label == ""  # the next move clears it


def test_ghost_client_label_never_starts_the_helper(monkeypatch):
    from conftest import FakeProc
    monkeypatch.setenv("T3CU_GHOST", "1")
    procs = []
    g = ghost.GhostClient(owner="sol", popen=lambda *a, **k: procs.append(FakeProc(*a, **k)) or procs[-1])
    assert g.label("waiting") is False and procs == []
    g.move(1, 2, label="waiting for you to go idle…")
    assert g.label("stopped — you used the Mac") is True
    assert procs[0].lines()[-2:] == [{"op": "move", "x": 1.0, "y": 2.0, "label": "waiting for you to go idle…"},
                                     {"op": "label", "text": "stopped — you used the Mac"}]


def test_close_stops_the_heartbeat_thread(isolated_home):
    st = status.Status(heartbeat_s=0.02)
    st.begin("click", {}, "Finder")
    th = st._thread
    assert th is not None and th.is_alive()
    st.close()
    th.join(1.0)
    assert not th.is_alive() and _files() == []


# --- 8. model colors, the pill, which agent it shows (2026-11-29 follow-up) --------------------

from t3cu import colors  # noqa: E402


@pytest.mark.parametrize("owner,hex_", [
    ("claude", "#D97757"), ("Opus-review", "#D97757"), ("SONNET", "#D97757"), ("fable", "#D97757"),
    ("my-haiku", "#D97757"), ("codex", "#10A37F"), ("sol-edit", "#10A37F"), ("Astra", "#10A37F"),
    ("GPT-6", "#10A37F"), ("openai-bot", "#10A37F"), ("antigravity", "#4285F4"),
    ("Neon-Check", "#4285F4"), ("gemini", "#4285F4"), ("google-x", "#4285F4"),
    ("demo", "#8E8E93"), ("", "#8E8E93"), (None, "#8E8E93"), ("tester", "#8E8E93")])
def test_model_color_by_owner_word_any_case(owner, hex_):
    assert colors.model_color(owner) == hex_


def test_stalled_overrides_the_family_color_and_others_keep_it():
    for owner in ("claude", "sol", "neon", "demo"):
        assert colors.pill_color(owner, "stalled") == "#FF3B30"
        assert colors.pill_color(owner, "working") == colors.model_color(owner)
        assert colors.pill_color(owner, "waiting") == colors.model_color(owner)


def test_ghost_pointer_uses_the_same_color_as_the_pill():
    for owner in ("claude", "sol-edit", "neon-check", "demo", "Codex"):
        assert ghost.color_for(owner) == colors.rgb(colors.model_color(owner))
    assert colors.rgb("#FF0080") == (1.0, 0.0, 128 / 255)


def _m(recs, lock=None, stop=False, now=None):
    return statusbar.build_model(recs, lock, stop, now or time.time(), ALIVE)


def test_idle_has_no_pill_just_the_dim_icon():
    m = _m([_rec(state="idle")])
    assert m["pill"] == {"show": False, "fill": None, "ring": None, "pulse": False}
    assert m["tint"] == "dim" and m["title"] == ""
    assert _m([])["pill"]["show"] is False


def test_pill_per_state():
    now = time.time()
    w = _m([_rec(owner="claude")], now=now)["pill"]
    assert w == {"show": True, "fill": "#D97757", "ring": None, "pulse": True}
    wt = _m([_rec(owner="claude", state="waiting", wait_reason="human_active")], now=now)["pill"]
    assert wt == {"show": True, "fill": "#D97757", "ring": "#FF9F0A", "pulse": False}
    st = _m([_rec(owner="claude", updated_at=now - 30)], now=now)
    assert st["pill"] == {"show": True, "fill": "#FF3B30", "ring": None, "pulse": False}
    sp = _m([_rec(owner="sol", state="stopped", started_at=now - 1)], now=now)
    assert sp["pill"]["fill"] == "#10A37F" and sp["symbol"] == "hand.raised" and not sp["pill"]["pulse"]
    rf = _m([_rec(owner="neon", state="refused", started_at=now - 1)], now=now)
    assert rf["pill"]["fill"] == "#4285F4" and rf["symbol"] == "hand.raised"
    gone = _m([_rec(owner="neon", state="refused", started_at=now - 11)], now=now)
    assert gone["pill"]["show"] is False  # the hand shows ~10 s, then idle
    ks = _m([_rec()], stop=True)["pill"]
    assert ks["show"] and ks["ring"] == "#FF3B30"


def test_pulse_alpha_breathes_between_055_and_1():
    vals = [statusbar.pulse_alpha(i / 10) for i in range(0, 41)]
    assert min(vals) == pytest.approx(0.55) and max(vals) == pytest.approx(1.0)
    assert statusbar.pulse_alpha(0.5) == pytest.approx(statusbar.pulse_alpha(1.5))


def test_pill_shows_the_lock_holder_over_a_more_recent_agent():
    now = time.time()
    recs = [_rec(owner="claude", pid=990701, lock_held=True, started_at=now - 30),
            _rec(owner="sol-edit", pid=990702, lock_held=False, started_at=now - 1)]
    m = _m(recs, now=now)
    assert m["top"]["owner"] == "claude" and m["pill"]["fill"] == "#D97757"
    assert m["title"] == "claude +1 · working"
    # holder known only from lock.json (its status file says lock_held false)
    recs[0]["lock_held"] = False
    lock = {"owner": "claude", "pid": 990701, "acquired_at": now - 30, "refreshed_at": now, "ttl": 600}
    assert _m(recs, lock=lock, now=now)["top"]["owner"] == "claude"


def test_pill_shows_the_most_recent_when_nobody_holds_the_lock():
    now = time.time()
    recs = [_rec(owner="claude", pid=990701, lock_held=False, started_at=now - 30),
            _rec(owner="neon-check", pid=990702, lock_held=False, started_at=now - 2),
            _rec(owner="demo", pid=990703, state="idle", lock_held=False)]
    m = _m(recs, now=now)
    assert m["top"]["owner"] == "neon-check" and m["pill"]["fill"] == "#4285F4"
    assert m["title"] == "neon-check +1 · working"


def test_a_stalled_agent_takes_the_pill_even_from_the_lock_holder():
    now = time.time()
    recs = [_rec(owner="claude", pid=990701, lock_held=True),
            _rec(owner="sol", pid=DEAD_PID, lock_held=False, updated_at=now - 5)]
    m = _m(recs, now=now)
    assert m["top"]["owner"] == "sol" and m["pill"]["fill"] == "#FF3B30" and m["icon"] == "stalled"


def test_menu_gives_every_agent_its_colored_dot():
    now = time.time()
    recs = [_rec(owner="claude", pid=990701), _rec(owner="sol-edit", pid=990702, state="idle"),
            _rec(owner="Neon-check", pid=990703, updated_at=now - 30), _rec(owner="demo", pid=990704)]
    got = {a["owner"]: a["color"] for a in _m(recs, now=now)["agents"]}
    assert got == {"claude": "#D97757", "sol-edit": "#10A37F", "Neon-check": "#FF3B30", "demo": "#8E8E93"}


def test_menu_bar_title_caps_a_long_owner():
    rec = {"owner": "x" * 80, "pid": 1, "state": "working", "updated_at": 100.0,
           "progress_at": 100.0, "started_at": 100.0}
    m = statusbar.build_model([rec], None, False, 101.0, alive=lambda p: True)
    assert m["title"] == "x" * 32 + "… · working"
    assert "x" * 80 in m["tooltip"]
    assert "x" * 80 in statusbar.menu_lines(m["agents"][0])[0]
    assert statusbar.title_owner("Llama 3.1 70b Instruct…·00000000") == "Llama 3.1 70b Instruct…·00000000"


@pytest.mark.parametrize("v", ["OFF", "False", "No"])
def test_off_switches_ignore_case(v, monkeypatch):
    monkeypatch.setenv("T3CU_STATUS", v)
    monkeypatch.setenv("T3CU_GHOST", v)
    assert status.enabled() is False and ghost.enabled_by_env() is False
