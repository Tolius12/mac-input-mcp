"""Tests for findings from Gemini 4 Neon's final independent review.
Each test fails without its corresponding fix and passes with it. All mocked: no real input."""
import signal

import pytest

from conftest import FakeProc
from t3cu import ax, ghost, inputs, safety, server, status
from test_background import LR, LR_WIN, T3, desk, out  # noqa: F401
from test_hardening import TERM, apps, log_rows  # noqa: F401
from test_round2 import TE, te  # noqa: F401


# --- 1. _guarded_window must stay bound to the guard-approved app pid ---------------------------

def test_guarded_window_stays_on_the_approved_pid_and_never_re_resolves_by_name(apps, monkeypatch):
    """screenshot(target='window:a') guards find_app('a') -> LR, then passes LR directly to
    ax.resolve_window so a second find_app('a') can never land on a guarded app (Terminal) and
    query its AX/CG windows or leak a 'no capturable window' ValueError."""
    lookups = []
    monkeypatch.setattr(ax, "find_app", lambda n: lookups.append(n) or (LR if len(lookups) == 1 else TERM))
    touched_pids = []
    monkeypatch.setattr(ax, "focused_frame", lambda pid: touched_pids.append(("focused_frame", pid)) or None)
    monkeypatch.setattr(ax, "ax_windows", lambda pid: touched_pids.append(("ax_windows", pid)) or [])

    def fake_cg(pid=None, on_screen_only=True):
        touched_pids.append(("cg_windows", pid))
        if pid == LR["pid"]:
            return [{"window_id": LR_WIN, "pid": LR["pid"], "owner": LR["name"], "name": "Photo",
                     "layer": 0, "frame": [0.0, 0.0, 800.0, 600.0], "alpha": 1.0}]
        return []  # Terminal has no capturable window: a second lookup would leak ValueError

    monkeypatch.setattr(ax, "cg_windows", fake_cg)
    win = server._guarded_window("window:a")
    assert win["pid"] == LR["pid"] and win["window_id"] == LR_WIN
    assert lookups == ["a"]  # never looked up by name a second time
    assert all(pid == LR["pid"] for _, pid in touched_pids)


# --- 2. human switching into target during AX 'before' snapshots stops the write ---------------

class _El:
    pass


def _bg_ax_write(te, monkeypatch, during_snapshots):
    el = _El()
    server.REFS._els["e1"] = el
    te["front"] = T3  # human starts in T3 Code, NOT TextEdit (frontmost_target is False)
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXTextField", "value": "x"})
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    sets = []
    monkeypatch.setattr(ax, "set_value", lambda e, v: sets.append(v) or (True, "ok"))

    def snapshots(pids):
        during_snapshots()
        return {}
    monkeypatch.setattr(server, "_snapshots", snapshots)
    return sets


def test_human_switching_into_target_during_ax_snapshots_stops_the_write(te, isolated_home, monkeypatch):
    """The human starts in T3 Code, then clicks into TextEdit and types while the 'before'
    snapshots run: the AX write must be refused rather than overwrite under their fingers."""
    sets = _bg_ax_write(te, monkeypatch, lambda: te.update(front=TE, idle=0.0))
    with pytest.raises(RuntimeError, match="REFUSED: the human started using 'TextEdit'"):
        server.set_value("agent", ref="e1")
    assert sets == []
    assert log_rows()[-1]["result"].startswith("refused: the human started using")


def test_human_typing_in_another_app_during_ax_snapshots_does_not_stop_the_write(te, isolated_home, monkeypatch):
    """If the human keeps typing in T3 Code (not TextEdit), the background AX write still proceeds."""
    sets = _bg_ax_write(te, monkeypatch, lambda: te.update(idle=0.0))
    out(server.set_value("agent", ref="e1"))
    assert sets == ["agent"]


# --- 3. _GuardedBackend records held keys/chars/buttons before posting (SIGTERM micro-race) -----

@pytest.mark.parametrize("kind", ["key", "unicode", "mouse"])
def test_sigterm_right_after_posting_down_still_releases_the_held_input(desk, isolated_home, monkeypatch, kind):
    """If SIGTERM arrives right after the inner backend posts a down event (before _GuardedBackend
    returns from _posting), _on_sigterm -> release() must still post the matching up event."""
    class Died(BaseException):
        pass

    at_kill = []

    def fake_kill(pid, sig):
        at_kill.append(list(isolated_home.events))
        raise Died()

    monkeypatch.setattr(signal, "signal", lambda *a: None)
    monkeypatch.setattr(server.os, "kill", fake_kill)

    if kind == "key":
        orig = inputs.RecordingBackend.key

        def spy(self, code, down, flags=0):
            orig(self, code, down, flags)
            if down:
                server._on_sigterm(signal.SIGTERM, None)
        monkeypatch.setattr(inputs.RecordingBackend, "key", spy)
        with pytest.raises(Died):
            server.key("a", app="Lightroom")
        evs = at_kill[0]
        assert any(e[0] == "key" and e[2] is True for e in evs)
        assert any(e[0] == "key" and e[2] is False for e in evs)
    elif kind == "unicode":
        orig = inputs.RecordingBackend.unicode

        def spy(self, ch, down):
            orig(self, ch, down)
            if down:
                server._on_sigterm(signal.SIGTERM, None)
        monkeypatch.setattr(inputs.RecordingBackend, "unicode", spy)
        with pytest.raises(Died):
            server.type_text("x", app="Lightroom")
        evs = at_kill[0]
        assert ("unicode", "x", True) in evs and ("unicode", "x", False) in evs
    else:
        orig = inputs.RecordingBackend.mouse

        def spy(self, mkind, x, y, button="left", clicks=1, flags=0):
            orig(self, mkind, x, y, button, clicks, flags)
            if mkind == "down":
                server._on_sigterm(signal.SIGTERM, None)
        monkeypatch.setattr(inputs.RecordingBackend, "mouse", spy)
        desk["under"] = LR
        with pytest.raises(Died):
            server.click(10, 10, app="Lightroom")
        evs = at_kill[0]
        assert any(e[0] == "mouse" and e[1] == "down" for e in evs)
        assert any(e[0] == "mouse" and e[1] == "up" for e in evs)


# --- 4. status.get() must be reentrant so SIGTERM inside it cannot deadlock ---------------------

def test_status_get_is_reentrant_under_sigterm(isolated_home, monkeypatch):
    """per_event calls status.get().progress() on every event. If SIGTERM arrives while the main
    thread holds status._G, _on_sigterm -> status.get().close() must not deadlock."""
    status.get().touch()
    safety.acquire()
    killed = []
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    monkeypatch.setattr(server.os, "kill", lambda p, s: killed.append((p, s)))
    with status._G:
        acquired = status._G.acquire(blocking=False)
        assert acquired, "status._G is not reentrant: SIGTERM while inside status.get() would deadlock"
        status._G.release()
        server._on_sigterm(signal.SIGTERM, None)
    assert killed and not safety.lock_path().exists()


# --- 5. GhostClient.status() after exit and broken-pipe DISPLAY_CHANGED_EXIT --------------------

def test_ghost_status_reports_exited_helper_before_next_pointer_action(monkeypatch):
    """If the helper exits (e.g. display change or crash) before the next pointer action,
    status() must report 'helper exited', not falsely claim 'idle (starts on first pointer action)'."""
    monkeypatch.setenv("T3CU_GHOST", "1")
    procs = []
    g = ghost.GhostClient(owner="tester", popen=lambda *a, **k: procs.append(FakeProc(*a, **k)) or procs[-1])
    assert g.move(1, 1) is True
    procs[-1].returncode = ghost.GhostClient.DISPLAY_CHANGED_EXIT
    st = g.status()
    assert st.startswith("helper exited (code 75)")


def test_ghost_broken_pipe_after_display_change_exit_does_not_burn_restart_budget(monkeypatch):
    """If the helper exits with DISPLAY_CHANGED_EXIT right between poll() and stdin.write(),
    BrokenPipeError must still inspect proc.poll() so display changes never burn MAX_RESTARTS."""
    monkeypatch.setenv("T3CU_GHOST", "1")
    t = [100.0]
    procs = []

    class ExitOnWrite(FakeProc):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._writes = 0
            orig_stdin = self.stdin

            class Pipe:
                def write(pself, b):
                    self._writes += 1
                    if self._writes >= 2:
                        self.returncode = ghost.GhostClient.DISPLAY_CHANGED_EXIT
                        raise BrokenPipeError("gone")
                    return orig_stdin.write(b)

                def flush(pself):
                    return orig_stdin.flush()

                def close(pself):
                    return orig_stdin.close()

            self.stdin = Pipe()

    g = ghost.GhostClient(owner="tester",
                          popen=lambda *a, **k: procs.append(ExitOnWrite(*a, **k)) or procs[-1],
                          clock=lambda: t[0])
    for _ in range(ghost.GhostClient.MAX_RESTARTS + 2):
        assert g.move(1, 1) is True
        assert g.move(2, 2) is False
        t[0] += ghost.GhostClient.RESTART_BACKOFF_S + 0.1
    assert g.off_reason is None
    assert g.move(3, 3) is True
