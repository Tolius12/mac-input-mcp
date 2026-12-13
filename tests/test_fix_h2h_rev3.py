"""Revision 3 of the H2H fix round: Neon's rev-2 check (dev/check-neon-fix-round.md, "Revision 2").

Finding 1: the time-window rule for the server's own events masked the user's input for whole
foreground bursts. Now our events are told apart by SOURCE: each carries OWN_EVENT_TAG and a
listen-only tap counts the untagged ones. These tests feed a HumanInputMonitor the way the live
tap would (every posted event observed as tagged; human events untagged), with the real
inter-event sleeps of inputs.py (no busy-waits), and inject human events in the gaps.

Finding 2: set_value captured the original before _act's idle wait and stamped "left" on refusal.

Mocked: nothing reads or drives the live desktop."""
import time

import pytest

from t3cu import ax, inputs, safety, server
from test_background import LR, desk, out  # noqa: F401
from test_fix_h2h import _call, slider, te  # noqa: F401

_real_sleep = time.sleep  # the desk fixture stubs time.sleep; inter-event gaps stay real here

TYPE_OF = {("mouse", "move"): 5, ("mouse", "down"): 1, ("mouse", "up"): 2, ("mouse", "drag"): 6}


def _etype(ev):
    if ev[0] == "mouse":
        return TYPE_OF[("mouse", ev[1])]
    if ev[0] in ("key", "unicode"):
        return 10 if ev[2] else 11
    return 22


@pytest.fixture
def tap(desk, isolated_home, monkeypatch):
    """A live-like tap: every event we post is observed tagged, right after it is posted; the
    idle clock resets on our posts too (as macOS's combined clock does) to show it is not used.
    `tap["after"][n] = fn` runs fn during the real sleep that follows the n-th post."""
    mon = inputs.HumanInputMonitor()
    inputs.set_input_monitor(mon)
    monkeypatch.setattr(inputs, "_monitor", mon)
    clock = {"last": time.monotonic() - 10.0}
    monkeypatch.setattr(inputs, "idle_seconds", lambda: time.monotonic() - clock["last"])
    state = {"mon": mon, "after": {}, "slept": []}
    real_rec = inputs.RecordingBackend._rec

    def rec(self, ev):
        real_rec(self, ev)
        mon.observe(_etype(ev), inputs.OWN_EVENT_TAG)
        clock["last"] = time.monotonic()
        fn = state["after"].pop(len(self.events), None)
        if fn:
            state["pending"] = fn
    monkeypatch.setattr(inputs.RecordingBackend, "_rec", rec)

    def sleep(self, s):
        state["slept"].append(s)
        if state.get("pending"):  # a human event lands in the middle of this gap
            _real_sleep(s / 2)
            state.pop("pending")()
            _real_sleep(s / 2)
        else:
            _real_sleep(s)
    monkeypatch.setattr(inputs.RecordingBackend, "sleep", sleep)
    desk["front"] = desk["under"] = LR
    return state


def _human(state, etype=5):
    return lambda: state["mon"].observe(etype, 0)  # untagged: hardware


def _kinds(rec):
    return [e[1] for e in rec.events if e[0] == "mouse"]


# --- our own events never stop us ------------------------------------------------------------

def test_foreground_click_completes(tap, isolated_home):
    assert out(server.click(800, 434.5, mode="foreground"))["ok"]
    assert _kinds(isolated_home) == ["move", "down", "up"]
    assert tap["mon"].human == 0 and tap["mon"].own == 3
    assert 0.03 in tap["slept"] and 0.05 in tap["slept"]  # the real click timings ran


def test_foreground_drag_completes_with_real_step_timing(tap, isolated_home):
    assert out(server.drag(700, 400, 900, 450, steps=12, hold=0.0, mode="foreground"))["ok"]
    k = _kinds(isolated_home)
    assert k.count("drag") == 12 and k[-1] == "up"
    assert tap["slept"].count(0.015) == 12


def test_foreground_typing_completes(tap, isolated_home):
    assert out(server.type_text("hello world", app="Lightroom", mode="foreground"))["ok"]
    assert len([e for e in isolated_home.events if e[0] == "unicode"]) == 22
    assert tap["slept"].count(0.01) == 11


def test_foreground_key_completes(tap, isolated_home):
    assert out(server.key("cmd+z", app="Lightroom", mode="foreground"))["ok"]
    assert tap["mon"].human == 0


# --- any human event between two of ours stops the action before the next one ------------------

@pytest.mark.parametrize("n", [3, 5, 10])
def test_human_mouse_mid_drag_stops_before_the_next_event(tap, isolated_home, n):
    tap["after"][n] = _human(tap)  # 7.5 ms after post n: well inside the old 50 ms window
    with pytest.raises(RuntimeError, match=f"STOPPED after {n} events.*human used the Mac"):
        server.drag(700, 400, 900, 450, steps=12, hold=0.0, mode="foreground")
    k = _kinds(isolated_home)
    assert k[-1] == "up" and len(k) == n + 1  # n posts, then only the release of the held button


def test_human_key_mid_drag_stops_too(tap, isolated_home):
    tap["after"][4] = _human(tap, etype=10)
    with pytest.raises(RuntimeError, match="STOPPED after 4 events"):
        server.drag(700, 400, 900, 450, steps=12, hold=0.0, mode="foreground")


def test_human_mouse_between_click_down_and_up_stops_and_releases(tap, isolated_home):
    tap["after"][2] = _human(tap)  # move, down, [The user moves] ...
    with pytest.raises(RuntimeError, match="STOPPED after 2 events"):
        server.click(800, 434.5, mode="foreground")
    assert _kinds(isolated_home) == ["move", "down", "up"]  # the up is the release, not the click


@pytest.mark.parametrize("n", [2, 6, 16])  # typing's gaps follow each key-up (even posts)
def test_human_key_mid_typing_stops_before_the_next_character(tap, isolated_home, n):
    tap["after"][n] = _human(tap, etype=10)
    with pytest.raises(RuntimeError, match=f"STOPPED after {n} events.*human used the Mac"):
        server.type_text("hello world", app="Lightroom", mode="foreground")


def test_many_human_events_mid_burst_are_never_ignored(tap, isolated_home):
    """Neon's probe: 8 human events, each 8 ms after one of posts 3..10. The first one stops it."""
    for n in range(3, 11):
        tap["after"][n] = _human(tap)
    with pytest.raises(RuntimeError, match="STOPPED after 3 events"):
        server.drag(700, 400, 900, 450, steps=12, hold=0.0, mode="foreground")


def test_tap_disabled_mid_burst_stops_foreground(tap, isolated_home):
    tap["after"][4] = lambda: tap["mon"].observe(inputs.TAP_DISABLED_TYPES[0], 0)
    with pytest.raises(RuntimeError, match="STOPPED after 4 events.*event tap off.*may have been missed"):
        server.drag(700, 400, 900, 450, steps=12, hold=0.0, mode="foreground")


def test_background_human_input_elsewhere_does_not_stop_but_in_the_target_does(tap, desk, isolated_home):
    from test_background import T3
    desk["front"] = desk["under"] = T3       # The user works in T3 Code
    tap["after"][3] = _human(tap)
    assert out(server.type_text("hello", app="Lightroom"))["ok"]

    def user_clicks_lightroom():
        tap["mon"].observe(1, 0)
        desk["front"] = LR
    tap["after"][len(isolated_home.events) + 4] = user_clicks_lightroom
    with pytest.raises(RuntimeError, match="STOPPED after 4 events.*human started using"):
        server.type_text("hello", app="Lightroom")


# --- the monitor, the tag, the fallback --------------------------------------------------------

def test_monitor_counts_only_untagged_input_events():
    m = inputs.HumanInputMonitor()
    mark = m.mark()
    m.observe(5, inputs.OWN_EVENT_TAG)
    m.observe(10, inputs.OWN_EVENT_TAG)
    m.observe(29, 0)                          # not an input type (e.g. gesture/tablet): ignored
    assert m.since(mark) is False and m.own == 2
    m.observe(5, 12345)                       # someone else's tag: not ours, so it counts
    assert m.since(mark) is True
    mark = m.mark()
    m.observe(inputs.TAP_DISABLED_TYPES[0], 0)
    assert m.since(mark) is None


class _FakeQ:
    """Just enough Quartz for QuartzBackend/PidBackend: records fields set and posts."""
    kCGHIDEventTap = 0
    kCGEventSourceUserData = 42
    kCGMouseEventClickState = 1
    kCGScrollEventUnitLine = 1
    kCGEventSourceStatePrivate = -1

    def __init__(self):
        self.fields, self.posted = [], []

    def __getattr__(self, name):
        if name.startswith("kCG"):
            return 7
        raise AttributeError(name)

    def CGEventCreateMouseEvent(self, *a):
        return {"ev": len(self.posted)}

    CGEventCreateKeyboardEvent = CGEventCreateMouseEvent

    def CGEventSourceCreate(self, *a):
        return "src"

    def CGEventSetIntegerValueField(self, ev, field, value):
        self.fields.append((field, value))

    def CGEventSetFlags(self, ev, f):
        pass

    def CGEventKeyboardSetUnicodeString(self, *a):
        pass

    def CGEventPost(self, tap, ev):
        self.posted.append(("hid", ev))

    def CGEventPostToPid(self, pid, ev):
        self.posted.append(("pid", ev))


@pytest.mark.parametrize("bg", [False, True])
def test_every_posted_event_carries_our_tag(bg):
    q = _FakeQ()
    b = inputs.PidBackend(123, Quartz=q) if bg else inputs.QuartzBackend(Quartz=q)
    b.mouse("move", 1, 2)
    b.key(0, True)
    b.unicode("x", True)
    tags = [v for f, v in q.fields if f == 42]
    assert len(q.posted) == 3 and tags == [inputs.OWN_EVENT_TAG] * 3


def test_without_a_tap_the_idle_clock_is_used_and_never_masks_a_reset(desk, isolated_home, monkeypatch):
    """Fallback (no Input Monitoring): an idle-clock reset always counts as the human, even one
    the server's own post caused. Foreground may stop early; the user's input is never ignored."""
    desk["front"] = desk["under"] = LR
    clock = {"last": time.monotonic() - 10.0}
    monkeypatch.setattr(inputs, "idle_seconds", lambda: time.monotonic() - clock["last"])
    real_rec = inputs.RecordingBackend._rec

    def rec(self, ev):
        real_rec(self, ev)
        clock["last"] = time.monotonic()
    monkeypatch.setattr(inputs.RecordingBackend, "_rec", rec)
    with pytest.raises(RuntimeError, match="STOPPED after 1 events"):
        server.click(800, 434.5, mode="foreground")
    assert "own" not in (server._start_clock() or {})


def test_lock_status_names_the_input_check(isolated_home):
    assert out(server.lock_status())["human_input_monitor"] == "idle clock (fallback)"
    inputs.set_input_monitor(inputs.HumanInputMonitor())
    try:
        assert out(server.lock_status())["human_input_monitor"] == "event tap"
    finally:
        inputs.set_input_monitor(None)


# --- finding 2: set_value captures the original right before the write ------------------------

def test_probe_2a_refusal_during_idle_wait_leaves_the_record_and_revert_refuses(slider, monkeypatch):
    out(_call("set_value", {"value": 0.1, "ref": "e1"}))
    assert server.ORIGINALS["e1"]["value"] == 0.0 and server.ORIGINALS["e1"]["left"] == 0.1
    real_lock = safety.check_lock

    def user_drags_and_stays_active(*a, **k):  # during set_value(0.2)'s idle wait
        slider.v = 0.9
        raise safety.Refused("the human is still active")
    monkeypatch.setattr(safety, "check_lock", user_drags_and_stays_active)
    with pytest.raises(Exception, match="REFUSED"):
        _call("set_value", {"value": 0.2, "ref": "e1"})
    monkeypatch.setattr(safety, "check_lock", real_lock)
    assert server.ORIGINALS["e1"]["left"] == 0.1 and server.ORIGINALS["e1"]["value"] == 0.0  # untouched
    writes = []
    monkeypatch.setattr(ax, "set_value", lambda e, v: writes.append(v) or (True, "ok"))
    with pytest.raises(Exception, match="changed since your last set_value.*Nothing was written"):
        _call("revert_value", {"ref": "e1"})
    assert writes == [] and slider.v == 0.9  # the user's 0.9 survives


def test_probe_2b_edit_during_idle_wait_becomes_the_original(slider, monkeypatch):
    out(_call("set_value", {"value": 0.1, "ref": "e1"}))
    real_lock = safety.check_lock
    fired = []

    def user_drags_then_goes_idle(*a, **k):  # during the wait; then the write goes ahead
        if not fired:
            fired.append(1)
            slider.v = 0.9
        return real_lock(*a, **k)
    monkeypatch.setattr(safety, "check_lock", user_drags_then_goes_idle)
    r = out(_call("set_value", {"value": 0.2, "ref": "e1"}))
    assert fired and r["previous_value"] == 0.9
    assert r["original_value"] == 0.9 and "original_reset" in r
    back = out(_call("revert_value", {"ref": "e1"}))
    assert slider.v == 0.9 and back["restored"] is True  # the user's 0.9, not the stale 0.0


def test_failed_write_records_nothing(slider, monkeypatch):
    monkeypatch.setattr(ax, "set_value", lambda e, v: (False, "AXError -25200"))
    with pytest.raises(Exception):
        _call("set_value", {"value": 0.3, "ref": "e1"})
    assert server.ORIGINALS == {}
    with pytest.raises(Exception, match="No value recorded"):
        _call("revert_value", {"ref": "e1"})


def test_failed_write_on_an_existing_record_leaves_it_alone(slider, monkeypatch):
    out(_call("set_value", {"value": 0.1, "ref": "e1"}))
    real = ax.set_value
    monkeypatch.setattr(ax, "set_value", lambda e, v: (False, "AXError -25200"))
    with pytest.raises(Exception):
        _call("set_value", {"value": 0.3, "ref": "e1"})
    assert server.ORIGINALS["e1"] == {**server.ORIGINALS["e1"], "value": 0.0, "left": 0.1}
    monkeypatch.setattr(ax, "set_value", real)
    back = out(_call("revert_value", {"ref": "e1"}))
    assert slider.v == 0.0 and back["restored"] is True
