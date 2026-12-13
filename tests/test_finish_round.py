"""Finish round (2026-11-29): Fable's rev-3 follow-ups, adopted from her probes
(fable-rev3-probes.py B1, C4, E1, E2, F1) plus Secure Input and the fallback wording. Mocked."""
import threading
import time

import pytest

from t3cu import ax, inputs, screen, server
from test_background import LR, T3, desk, out  # noqa: F401  (desk is a fixture)
from test_fix_h2h_rev3 import tap  # noqa: F401  (tap is a fixture)


# --- 5. every post carries the tag, scroll included (probe B1) --------------------------------

class FakeQ:
    kCGHIDEventTap = 0
    kCGEventSourceUserData = 42
    kCGMouseEventClickState = 1
    kCGScrollEventUnitLine = 1
    kCGEventSourceStatePrivate = -1

    def __init__(self):
        self.n = 0
        self.tagged, self.posted = set(), []

    def __getattr__(self, name):
        if name.startswith("kCG"):
            return 7
        raise AttributeError(name)

    def _new(self, *a):
        self.n += 1
        return ("ev", self.n)

    CGEventCreateMouseEvent = CGEventCreateKeyboardEvent = CGEventCreateScrollWheelEvent = _new

    def CGEventSourceCreate(self, *a):
        return "src"

    def CGEventSetIntegerValueField(self, ev, field, value):
        if field == 42 and value == inputs.OWN_EVENT_TAG:
            self.tagged.add(ev)

    def CGEventSetFlags(self, ev, f): pass
    def CGEventSetLocation(self, ev, p): pass
    def CGEventKeyboardSetUnicodeString(self, *a): pass

    def CGEventPost(self, tap_, ev):
        self.posted.append(ev)

    def CGEventPostToPid(self, pid, ev):
        self.posted.append(ev)


@pytest.mark.parametrize("bg", [False, True])
def test_every_action_posts_only_tagged_events_including_scroll(bg):
    q = FakeQ()
    b = inputs.PidBackend(123, 9, Quartz=q) if bg else inputs.QuartzBackend(Quartz=q)
    b.sleep = lambda s: None
    inputs.scroll(5, 5, -3, 1, backend=b)
    n_scroll = len(q.posted)
    inputs.click(1, 2, count=2, modifiers="cmd+shift", backend=b)
    inputs.drag(1, 2, 30, 40, steps=5, hold=0, modifiers="alt", backend=b)
    inputs.key("cmd+shift+z", repeat=2, backend=b)
    inputs.type_text("a\n\tZ", backend=b)
    assert n_scroll >= 1 and len(q.posted) >= 25
    assert all(ev in q.tagged for ev in q.posted)


# --- 5. start() never waits out the timeout on a dead tap thread (probe C4) --------------------

class TapQ:
    kCGSessionEventTap = 1
    kCGHeadInsertEventTap = 0
    kCGEventTapOptionListenOnly = 1
    kCFRunLoopCommonModes = "common"
    kCGEventSourceUserData = 42

    def __init__(self, boom=False, boom_enable=False):
        self.boom, self.boom_enable = boom, boom_enable
        self.enabled, self.tap_at_enable = [], []
        self.m = None

    def CGPreflightListenEventAccess(self):
        return True

    def CGEventTapCreate(self, *a):
        if self.boom:
            raise RuntimeError("boom")
        return "TAP"

    def CFMachPortCreateRunLoopSource(self, *a): return "src"
    def CFRunLoopGetCurrent(self): return "rl"
    def CFRunLoopAddSource(self, *a): pass

    def CGEventTapEnable(self, tap_, on):
        self.tap_at_enable.append(self.m._tap if self.m else None)
        if self.boom_enable:
            raise RuntimeError("enable failed")
        self.enabled.append((tap_, on))

    def CFRunLoopRun(self):
        pass


@pytest.mark.parametrize("kw", [{"boom": True}, {"boom_enable": True}])
def test_start_returns_at_once_when_the_tap_thread_raises(kw):
    q = TapQ(**kw)
    m = inputs.QuartzInputMonitor(Quartz=q)
    q.m = m
    t0 = time.monotonic()
    assert m.start(timeout=1.0) is False
    assert time.monotonic() - t0 < 0.5 and m._tap is None


def test_tap_is_assigned_before_it_is_enabled():
    q = TapQ()
    m = inputs.QuartzInputMonitor(Quartz=q)
    q.m = m
    assert m.start() is True and q.tap_at_enable == ["TAP"]


# --- 1. the window before the first foreground event (probes E1, E2) --------------------------

def test_foreground_key_during_the_before_snapshot_stops_before_any_event(tap, desk, isolated_home, monkeypatch):
    real = screen.window_fingerprint
    clock = {"last": time.monotonic() - 10.0}
    monkeypatch.setattr(inputs, "idle_seconds", lambda: time.monotonic() - clock["last"])

    def fingerprint(wid, frame=None):
        tap["mon"].observe(10, 0)  # The user presses a key while the 'before' picture is taken
        clock["last"] = time.monotonic()
        return real(wid, frame)
    monkeypatch.setattr(screen, "window_fingerprint", fingerprint)
    with pytest.raises(RuntimeError, match="STOPPED|REFUSED"):
        server.click(800, 434.5, mode="foreground")
    assert isolated_home.events == []


def test_foreground_key_during_activation_stops_before_any_event(tap, desk, isolated_home, monkeypatch):
    desk["front"] = desk["under"] = T3
    real_activate = ax.activate_pid
    clock = {"last": time.monotonic() - 10.0}
    monkeypatch.setattr(inputs, "idle_seconds", lambda: time.monotonic() - clock["last"])

    def activate(pid):
        tap["mon"].observe(10, 0)
        clock["last"] = time.monotonic()
        desk["under"] = LR
        return real_activate(pid)
    monkeypatch.setattr(ax, "activate_pid", activate)
    with pytest.raises(RuntimeError, match="REFUSED: after activation the human used the Mac"):
        server.click(800, 434.5, mode="foreground")
    assert isolated_home.events == []


def test_foreground_key_during_activation_is_seen_by_the_tap_alone(tap, desk, isolated_home, monkeypatch):
    """Idle clock stays high: only the tap started BEFORE activation can catch this key."""
    desk["front"] = desk["under"] = T3
    real_activate = ax.activate_pid

    def activate(pid):
        tap["mon"].observe(10, 0)
        desk["under"] = LR
        return real_activate(pid)
    monkeypatch.setattr(ax, "activate_pid", activate)
    with pytest.raises(RuntimeError, match="STOPPED after 0 events.*human used the Mac"):
        server.click(800, 434.5, mode="foreground")
    assert isolated_home.events == []


def test_fallback_key_during_the_before_snapshot_also_stops(desk, isolated_home, monkeypatch):
    """No tap (idle-clock fallback): the earlier clock closes the same window."""
    real = screen.window_fingerprint
    clock = {"last": time.monotonic() - 10.0}
    monkeypatch.setattr(inputs, "idle_seconds", lambda: time.monotonic() - clock["last"])

    def fingerprint(wid, frame=None):
        clock["last"] = time.monotonic()
        return real(wid, frame)
    monkeypatch.setattr(screen, "window_fingerprint", fingerprint)
    with pytest.raises(RuntimeError, match="STOPPED|REFUSED"):
        server.click(800, 434.5, mode="foreground")
    assert [e for e in isolated_home.events if e[0] == "mouse" and e[1] == "down"] == []


# --- 3. background: a tap gap while the user is in the target stops (probe F1) --------------------

def test_background_tap_gap_while_user_is_in_the_target_stops(tap, desk, isolated_home):
    desk["front"] = desk["under"] = T3

    def gap_and_user_arrives():
        tap["mon"].observe(inputs.TAP_DISABLED_TYPES[0], 0)
        desk["front"] = LR
    tap["after"][4] = gap_and_user_arrives
    with pytest.raises(RuntimeError, match="STOPPED after 4 events.*could not be checked"):
        server.type_text("hello", app="Lightroom")


def test_background_tap_gap_with_user_elsewhere_carries_on(tap, desk, isolated_home):
    desk["front"] = desk["under"] = T3
    tap["after"][4] = lambda: tap["mon"].observe(inputs.TAP_DISABLED_TYPES[0], 0)
    server.type_text("hello", app="Lightroom")  # no raise: they are not in the target


# --- 2. wording names the signal ---------------------------------------------------------------

def test_input_why_names_tap_fallback_and_unknown():
    assert server._input_why(True, {"mark": {}}) == "the human used the Mac"
    fb = server._input_why(True, {"idle": 5.0})
    assert "idle-clock fallback" in fb and "own event" in fb and "human_input_monitor" in fb
    assert "Secure Input" in server._input_why(True, {"idle": 5.0, "secure_input": True})
    assert "event tap off" in server._input_why(None, {"mark": {}})
    assert "can't be read" in server._input_why(None, {"idle": 5.0})


# --- 4. Secure Input: skip the tap mark, use the idle clock --------------------------------------

def test_secure_input_falls_back_to_the_idle_clock(isolated_home, monkeypatch):
    mon = inputs.HumanInputMonitor()
    inputs.set_input_monitor(mon)
    try:
        monkeypatch.setattr(inputs, "idle_seconds", lambda: 30.0)
        monkeypatch.setattr(inputs, "secure_input_on", lambda: True)
        st = server._start_clock()
        assert "mark" not in st and st["secure_input"] is True and st["idle"] == 30.0
        monkeypatch.setattr(inputs, "secure_input_on", lambda: False)
        assert "mark" in server._start_clock()
    finally:
        inputs.set_input_monitor(None)


def test_secure_input_is_shown_in_lock_status(isolated_home, monkeypatch):
    inputs.set_input_monitor(inputs.HumanInputMonitor())
    try:
        monkeypatch.setattr(inputs, "secure_input_on", lambda: True)
        st = out(server.lock_status())
        assert "Secure Input on" in st["human_input_monitor"]
    finally:
        inputs.set_input_monitor(None)


def test_secure_input_is_off_in_dry_run():
    assert inputs.secure_input_on() is False


# --- live proofs stay gated: without their flag they exit 3 and touch nothing ------------------

@pytest.mark.parametrize("script,flag", [("live_foreground.py", "T3CU_LIVE_FOREGROUND"),
                                         ("live_lightroom_revert.py", "T3CU_LIVE_LR_REVERT")])
def test_live_scripts_are_gated(script, flag, monkeypatch):
    import os
    import subprocess
    import sys
    from pathlib import Path
    env = {k: v for k, v in os.environ.items() if k != flag}
    d = Path(__file__).parent
    r = subprocess.run([sys.executable, str(d / script)], cwd=d, env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 3 and f"set {flag}=1" in r.stdout
