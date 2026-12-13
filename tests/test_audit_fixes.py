"""Fixes from the audit of the hardening round against real macOS data: the Dock's full-display
backdrop (B1), XPC services and app extensions behind a known pid (B2), guarded apps leaking
through lookups that ran before the guard (B3), forged lock files (B4), and the smaller ones:
a SIGTERM inside the lock, release isolation, redaction polish, shortcut and menu gaps, the
model lookup's backoff and precedence, and audit hygiene. All mocked: fake pids, no live
events, no live accessibility."""
import base64
import fcntl
import io
import json
import os
import subprocess
import threading
import time

import pytest
from PIL import Image

from conftest import FOREIGN_PID
from t3cu import ax, safety, screen, server, t3link
from test_background import LR, T3, desk, out  # noqa: F401
from test_hardening import DOCK, ONEPW, TERM, _w, apps, log_rows  # noqa: F401

REAL_APP_AT_POINT = ax.app_at_point   # captured before any fixture replaces it

# --- B1. the Dock's full-display backdrop -------------------------------------------------------

BIG = (0.0, 0.0, 2560.0, 1440.0)
STRIP = (800.0, 1360.0, 960.0, 76.0)    # the real tile strip: bottom centre


def dock_desk(monkeypatch, strips=(STRIP,), extra=()):
    """A 2560x1440 display as macOS really lists it: the menu bar, the Dock's 2560x1440 layer-20
    window over the whole display, and Lightroom's window under both."""
    monkeypatch.setattr(ax, "display_rects", lambda: [BIG])
    menubar = dict(_w(3, (0, 0, 2560, 25), 88, layer=24), owner="Window Server", name="Menubar")
    backdrop = dict(_w(1, BIG, DOCK["pid"], layer=20), owner="Dock", name="Dock")
    lr = _w(2, (0, 25, 2560, 1415), LR["pid"])
    wins = [menubar, *extra, backdrop, lr]
    table = {LR["pid"]: LR, DOCK["pid"]: DOCK, ONEPW["pid"]: ONEPW, T3["pid"]: T3}
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: wins)
    monkeypatch.setattr(ax, "_app_info", lambda pid: table.get(pid))
    monkeypatch.setattr(ax, "app_info", lambda pid: table.get(pid))
    monkeypatch.setattr(ax, "_IGNORED_PIDS_FN", lambda: set())
    monkeypatch.setattr(ax, "dock_strip_rects", lambda pid: list(strips) if strips is not None else None)
    monkeypatch.setattr(ax, "app_at_point", REAL_APP_AT_POINT)
    return wins


def test_the_backdrop_is_recognised_by_bundle_id_layer_and_size():
    bd = _w(1, BIG, DOCK["pid"], layer=20)
    assert ax.is_dock_backdrop(bd, DOCK, [BIG])
    assert not ax.is_dock_backdrop(_w(1, STRIP, DOCK["pid"], layer=20), DOCK, [BIG])      # a strip-sized window
    assert not ax.is_dock_backdrop(_w(1, BIG, DOCK["pid"], layer=18), DOCK, [BIG])        # another layer
    fake = {"pid": 990500, "name": "Dock", "bundle_id": "com.example.dock"}
    assert not ax.is_dock_backdrop(dict(bd, owner="Dock"), fake, [BIG])                  # named Dock, isn't
    assert ax.is_dock_backdrop(bd, DOCK, [])                                               # no layout: by size


def test_display_screenshot_is_not_blacked_out_by_the_dock_backdrop(apps, monkeypatch):
    wins = dock_desk(monkeypatch, extra=[_w(5, (100, 100, 200, 200), ONEPW["pid"])])
    disp = [dict(index=1, x=0, y=0, w=2560, h=1440)]
    real_take = screen.take
    monkeypatch.setattr(screen, "take", lambda reg, target, **k: real_take(
        reg, target, capture_fn=lambda x, y, w, h: Image.new("RGB", (int(w / 2), int(h / 2)), (255, 255, 255)),
        displays_fn=lambda: disp, **k))
    monkeypatch.setattr(ax, "list_windows", lambda *a, **k: {"windows": []})
    img_c, txt = server.screenshot(target="1", max_size=1280, format="png")
    im = Image.open(io.BytesIO(base64.b64decode(img_c.data)))
    assert im.getpixel((640, 360)) == (255, 255, 255)        # the display shows
    assert im.getpixel((75, 75)) == (0, 0, 0)                # the guarded window is still blacked out
    assert "1 window(s) of guarded apps blacked out" in txt.text
    assert server.blocked_window_rects((0, 0, 2560, 1440), [w for w in wins if w["pid"] != ONEPW["pid"]],
                                       ax.app_info) == []


def test_app_at_point_looks_through_the_backdrop_but_not_the_strip(monkeypatch):
    dock_desk(monkeypatch)
    assert ax.app_at_point(1280, 700)["name"] == "Lightroom Classic"
    assert ax.app_at_point(100, 1400)["name"] == "Lightroom Classic"     # beside the strip
    assert ax.app_at_point(1280, 1400)["bundle_id"] == "com.apple.dock"  # on the strip
    assert ax.app_at_point(1280, 10)["name"] == "Window Server"


def test_foreground_checks_pass_on_the_app_and_refuse_the_strip_and_menu_bar(monkeypatch):
    dock_desk(monkeypatch)
    server._check_under_point(1280, 700, LR)
    server._check_under_point(100, 1400, LR)
    with pytest.raises(safety.Refused, match="system host"):
        server._check_under_point(1280, 1400, LR)
    with pytest.raises(safety.Refused, match="the menu bar is at"):
        server._check_under_point(1280, 10, LR)


def test_unreadable_strip_falls_back_to_the_edge_band(monkeypatch):
    dock_desk(monkeypatch, strips=None)
    server._check_under_point(1280, 700, LR)
    for pt in ((1280, 1400), (40, 700), (2540, 700)):        # bottom, left, right: where a Dock can be
        with pytest.raises(safety.Refused, match="system host"):
            server._check_under_point(*pt, LR)


def test_a_dock_menu_or_folder_stack_is_still_the_dock(monkeypatch):
    menu = dict(_w(7, (1200, 900, 300, 400), DOCK["pid"], layer=20), owner="Dock")
    dock_desk(monkeypatch, extra=[menu])
    with pytest.raises(safety.Refused, match="system host"):
        server._check_under_point(1300, 1000, LR)


def test_menu_bar_band_is_refused_even_when_no_menu_bar_window_is_listed(monkeypatch):
    """A full-screen app hides the menu bar window, but it slides in under the pointer."""
    wins = dock_desk(monkeypatch)
    wins.pop(0)                                              # no Window Server menu bar window
    wins[-1] = _w(2, BIG, LR["pid"])                         # Lightroom full screen, up to y = 0
    assert ax.app_at_point(1280, 10)["name"] == "Lightroom Classic"
    with pytest.raises(safety.Refused, match="the menu bar is at"):
        server._check_under_point(1280, 10, LR)
    server._check_under_point(1280, 30, LR)


def test_menu_bar_band_is_refused_on_every_display_and_fails_closed():
    two = [(0.0, 0.0, 1600.0, 1000.0), (-1920.0, -1080.0, 1920.0, 1080.0)]
    assert ax.in_menu_bar(800, 10, two, 24) and ax.in_menu_bar(-900, -1070, two, 24)
    assert not ax.in_menu_bar(800, 30, two, 24) and not ax.in_menu_bar(-900, -1000, two, 24)
    assert ax.in_menu_bar(800, 500, [], 24)                       # layout unreadable: refuse


def test_foreground_click_end_to_end_passes_on_the_app_and_is_refused_on_the_strip(desk, isolated_home,
                                                                                 monkeypatch):
    dock_desk(monkeypatch)
    assert out(server.click(1280, 700, space="global", app="Lightroom", mode="foreground"))["ok"]
    n = len([e for e in isolated_home.events if e[0] == "mouse"])
    assert n >= 2
    for x, y in ((1280, 1400), (1280, 10)):
        with pytest.raises(RuntimeError, match="REFUSED"):
            server.click(x, y, space="global", app="Lightroom", mode="foreground")
    assert len([e for e in isolated_home.events if e[0] == "mouse"]) == n   # nothing more was sent


# --- B3. guarded apps never answer a lookup ---------------------------------------------------------

def _no_lookups(monkeypatch):
    for name in ("find_menu_item", "find_elements", "focused_element", "element_record", "press", "set_value"):
        monkeypatch.setattr(ax, name, lambda *a, _n=name, **k: pytest.fail(f"{_n} ran on a guarded app"))


def test_menu_guards_the_app_before_walking_its_menus(apps, monkeypatch):
    _no_lookups(monkeypatch)
    with pytest.raises(RuntimeError) as ei:
        server.menu("Terminal", "Window > zzz")
    msg = str(ei.value)
    assert msg.startswith("REFUSED: App guard") and "Available" not in msg and "zzz" not in msg
    assert log_rows()[-1]["tool"] == "menu" and log_rows()[-1]["result"].startswith("refused: App guard")


@pytest.mark.parametrize("call", [
    lambda t: server.press_element(app="1Password", title=t),
    lambda t: server.set_value("x", app="1Password", title=t),
    lambda t: server.press_element(app="1Password", identifier=t),
], ids=["press_element", "set_value", "press_by_identifier"])
def test_element_lookups_in_a_guarded_app_are_no_oracle(call, apps, monkeypatch):
    _no_lookups(monkeypatch)
    answers = set()
    for guess in ("Bank PIN", "no-such-thing"):
        with pytest.raises(RuntimeError) as ei:
            call(guess)
        answers.add(str(ei.value))
    assert len(answers) == 1 and next(iter(answers)).startswith("REFUSED: App guard")
    assert "Bank PIN" not in json.dumps(log_rows()[-1]["result"])


def test_select_text_guards_the_app_before_reading_its_focus(apps, monkeypatch):
    _no_lookups(monkeypatch)
    with pytest.raises(RuntimeError, match="REFUSED: App guard"):
        server.select_text(0, 5, app="1Password")


@pytest.mark.parametrize("call", [lambda r: server.press_element(ref=r), lambda r: server.set_value("x", ref=r),
                                  lambda r: server.select_text(0, 1, ref=r)],
                         ids=["press_element", "set_value", "select_text"])
def test_a_ref_into_a_guarded_app_is_refused_before_it_is_read(call, apps, monkeypatch):
    _no_lookups(monkeypatch)
    ref = server.REFS.put("SECRET_FIELD")
    monkeypatch.setattr(ax, "element_app", lambda el: ONEPW)
    with pytest.raises(RuntimeError, match="REFUSED: App guard"):
        call(ref)
    monkeypatch.setattr(ax, "element_app", lambda el: None)
    with pytest.raises(RuntimeError, match="REFUSED: can't tell which app owns"):
        call(ref)


def test_the_kill_switch_stops_lookups_before_they_run(apps, monkeypatch):
    _no_lookups(monkeypatch)
    safety.stop_path().write_text("")
    for call in (lambda: server.menu("Lightroom Classic", "File > Export…"),
                 lambda: server.press_element(app="Lightroom Classic", title="Export"),
                 lambda: server.select_text(0, 1, app="Lightroom Classic")):
        with pytest.raises(RuntimeError, match="REFUSED: Kill switch"):
            call()


def _no_window_lookups(monkeypatch):
    for name in ("window_id_by_title", "main_window_id", "window_at_point", "resolve_window", "window_title"):
        monkeypatch.setattr(ax, name, lambda *a, _n=name, **k: pytest.fail(f"{_n} ran on a guarded app"))


@pytest.mark.parametrize("call", [
    lambda w: server.key("cmd+a", app="Terminal", window=w),
    lambda w: server.type_text("x", app="Terminal", window=w),
    lambda w: server.key("a", app="1Password", window=w),
], ids=["key", "type_text", "key_1password"])
def test_keys_to_a_guarded_app_never_list_its_window_titles(call, apps, monkeypatch):
    """F1 (final audit): `window=` was resolved before the guard, so a miss listed every title."""
    _no_window_lookups(monkeypatch)
    answers = set()
    for guess in ("Bank PIN", "zzz"):
        with pytest.raises(RuntimeError) as ei:
            call(guess)
        answers.add(str(ei.value))
    assert len(answers) == 1 and next(iter(answers)).startswith("REFUSED: App guard")
    assert "Windows:" not in next(iter(answers))


def test_a_window_screenshot_of_a_guarded_app_is_refused_before_its_windows_are_read(apps, monkeypatch):
    """F2 (final audit): no 'has no capturable window' oracle for a refused app."""
    _no_window_lookups(monkeypatch)
    for spec in ("window:Terminal", "1Password"):
        with pytest.raises(safety.Refused, match="App guard"):
            server._guarded_window(spec)


def test_allowed_apps_still_get_their_not_found_errors(apps, monkeypatch):
    monkeypatch.setattr(ax, "find_elements", lambda *a, **k: {"matches": []})
    with pytest.raises(ValueError, match="No element in 'Lightroom Classic'"):
        server.press_element(app="Lightroom Classic", title="nope")


# --- B4. forged and broken lock files -------------------------------------------------------------

NOW = time.time()
BAD = [
    '{"pid": 1e999, "refreshed_at": %f}' % NOW,
    '{"pid": Infinity, "refreshed_at": %f}' % NOW,
    '{"pid": -Infinity, "refreshed_at": %f}' % NOW,
    '{"pid": NaN, "refreshed_at": %f}' % NOW,
    '{"pid": %d, "refreshed_at": %f}' % (10 ** 30, NOW),
    '{"pid": 2147483648, "refreshed_at": %f}' % NOW,
    '{"pid": -5, "refreshed_at": %f}' % NOW,
    '{"pid": true, "refreshed_at": %f}' % NOW,
    '{"pid": 1.5, "refreshed_at": %f}' % NOW,
    '{"pid": [1], "refreshed_at": %f}' % NOW,
    '{"pid": %d, "ttl": %d, "refreshed_at": %f}' % (FOREIGN_PID, 10 ** 400, NOW - 4000),
    '{"pid": %d, "ttl": 1e999, "refreshed_at": %f}' % (FOREIGN_PID, NOW - 4000),
    '{"pid": %d, "ttl": Infinity, "refreshed_at": %f}' % (FOREIGN_PID, NOW - 4000),
    '{"pid": %d, "refreshed_at": %d}' % (FOREIGN_PID, 10 ** 400),
    '{"pid": %d, "refreshed_at": Infinity}' % FOREIGN_PID,
    '{"pid": %d, "refreshed_at": 1e999}' % FOREIGN_PID,
    '{"pid": %d, "refreshed_at": %f, "acquired_at": %d}' % (FOREIGN_PID, NOW - 4000, 10 ** 400),
    '{"pid": %d, "refreshed_at": %f, "ttl": 1}' % (FOREIGN_PID, NOW + 10 * 365 * 86400),
    '{"pid": %d, "refreshed_at": %f, "ttl": 3600}' % (FOREIGN_PID, NOW + 3600),
    '{"pid": %d, "refreshed_at": %f, "ttl": 600}' % (FOREIGN_PID, NOW + 60),
]


@pytest.mark.parametrize("raw", BAD, ids=[f"bad{i}" for i in range(len(BAD))])
def test_a_malformed_or_forged_lock_never_raises_and_never_holds_the_screen(raw, isolated_home):
    safety.lock_path().write_text(raw)
    lk = safety.read_lock()
    assert lk is not None and isinstance(lk["pid"], int) and 0 <= lk["pid"] <= safety.PID_MAX
    assert lk["refreshed_at"] <= time.time() and lk["acquired_at"] <= time.time()
    assert safety.lock_is_live(lk) is False
    st = safety.lock_status()
    assert st["locked"] is False and st.get("expires_in", 0) <= safety.MAX_TTL
    assert safety.check_lock()["pid"] == os.getpid()            # input keeps working


def test_raw_dicts_with_huge_numbers_dont_raise():
    assert safety._pid_alive(10 ** 30) is False and safety._pid_alive(float("inf")) is False
    assert safety.lock_is_live({"pid": 10 ** 30, "refreshed_at": time.time(), "ttl": 10 ** 400}) is False
    assert safety.lock_is_live({"pid": FOREIGN_PID, "refreshed_at": time.time() + 3600, "ttl": 600}) is False


def test_a_lock_within_clock_skew_still_counts_and_its_time_left_is_capped(isolated_home):
    now = time.time()
    safety.lock_path().write_text(json.dumps({"owner": "other", "pid": FOREIGN_PID, "session": "s",
                                              "refreshed_at": now + 3, "acquired_at": now + 3, "ttl": 10 ** 6}))
    lk = safety.read_lock()
    assert safety.lock_is_live(lk) and lk["refreshed_at"] <= time.time()
    assert safety.lock_status()["expires_in"] <= safety.MAX_TTL
    with pytest.raises(safety.Refused, match="locked by 'other'"):
        safety.check_lock()


@pytest.mark.parametrize("v,want", [(4242, 4242), ("4242", 4242), (4242.0, 4242), (True, 0), (0, 0),
                                    (10 ** 30, 0), (float("nan"), 0), ("x", 0), (None, 0), ({}, 0)])
def test_pid_coercion(v, want):
    assert safety._pid(v) == want


# --- SIGTERM inside the lock -----------------------------------------------------------------------

def test_sigterm_inside_our_own_lock_section_bails_instead_of_deadlocking(isolated_home):
    safety.acquire()
    t0 = time.monotonic()
    with safety._locked():                       # the signal lands while this frame holds the flock
        assert safety.release_if_mine() is False
    assert time.monotonic() - t0 < 1.0 and safety.lock_path().exists()


def test_sigterm_waits_only_briefly_on_another_holder(isolated_home):
    safety.acquire()
    fd = os.open(safety.home() / "lock.flock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)                # another server is mid-update
    try:
        t0 = time.monotonic()
        assert safety.release_if_mine(timeout=0.1) is False
        assert time.monotonic() - t0 < 1.0
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert safety.release_if_mine() is True and not safety.lock_path().exists()


# --- release isolation ------------------------------------------------------------------------------

class Flaky:
    """An event backend whose key-up for one code fails."""

    def __init__(self, bad_code):
        self.bad, self.events = bad_code, []

    def key(self, code, down, flags=0):
        if code == self.bad and not down:
            raise OSError("event source gone")
        self.events.append(("key", code, down))

    def unicode(self, ch, down):
        self.events.append(("unicode", ch, down))

    def mouse(self, kind, x, y, button="left", clicks=1, flags=0):
        self.events.append(("mouse", kind, button))


def test_one_failed_key_up_never_keeps_other_keys_or_the_button_held():
    inner = Flaky(bad_code=56)
    gb = server._GuardedBackend(inner, lambda *a: None)
    gb.key(56, True)
    gb.key(59, True)
    gb.unicode("a", True)
    gb.mouse("down", 5, 5)
    gb.release()
    assert ("key", 59, False) in inner.events and ("unicode", "a", False) in inner.events
    assert ("mouse", "up", "left") in inner.events
    gb.release()                                   # nothing left: no second round of ups
    assert inner.events.count(("mouse", "up", "left")) == 1


def test_a_stop_part_way_releases_everything_even_if_a_release_fails():
    inner = Flaky(bad_code=56)
    calls = {"n": 0}

    def check(kind, x, y):
        calls["n"] += 1
        if calls["n"] == 3:
            raise safety.Refused("kill switch")
    gb = server._GuardedBackend(inner, check)
    gb.key(56, True)
    gb.mouse("down", 1, 1)
    with pytest.raises(server._Aborted):
        gb.key(0, True)
    assert ("mouse", "up", "left") in inner.events


# --- redaction polish -------------------------------------------------------------------------------

def test_app_capture_redacts_only_guarded_windows_in_front_of_the_target():
    table = {ONEPW["pid"]: ONEPW, LR["pid"]: LR, TERM["pid"]: TERM}
    rect = (0, 0, 1000, 800)
    wins = [_w(1, (10, 10, 50, 50), ONEPW["pid"]),        # in front: blacked out
            _w(2, (0, 0, 1000, 800), LR["pid"]),          # the target's own window, covering the capture
            _w(3, (20, 20, 50, 50), TERM["pid"])]         # behind the target: never shows
    assert server.blocked_window_rects(rect, wins, table.get, front_of_pid=LR["pid"]) == [(10, 10, 50, 50)]
    # a target window that doesn't cover the whole capture (or is see-through) hides nothing
    small = [wins[0], _w(2, (0, 0, 500, 800), LR["pid"]), wins[2]]
    assert len(server.blocked_window_rects(rect, small, table.get, front_of_pid=LR["pid"])) == 2
    clear = [wins[0], dict(wins[1], alpha=0.5), wins[2]]
    assert len(server.blocked_window_rects(rect, clear, table.get, front_of_pid=LR["pid"])) == 2


def test_windows_of_unidentified_processes_are_redacted_but_the_window_server_is_not():
    table = {77: {"pid": 77, "name": "Window Server", "bundle_id": ""}, 78: {"pid": 78, "name": "helper",
                                                                           "bundle_id": ""}}
    wins = [dict(_w(1, (0, 0, 300, 20), 77, layer=24), owner="Window Server"),
            _w(2, (10, 30, 40, 40), 78),                     # a bundle-less helper's window
            _w(3, (60, 30, 40, 40), 79)]                     # a process the app table doesn't know
    assert server.blocked_window_rects((0, 0, 300, 300), wins, table.get) == [(10, 30, 40, 40), (60, 30, 40, 40)]


def test_redact_rounds_fractional_edges_outward():
    im = Image.new("RGB", (10, 10), (255, 255, 255))
    assert screen.redact(im, (0, 0, 10, 10), [(2.2, 2.2, 3.2, 3.2)]) == 1
    assert im.getpixel((2, 2)) == (0, 0, 0) and im.getpixel((5, 5)) == (0, 0, 0)   # 5.4 -> 6, not 5
    assert im.getpixel((6, 6)) == (255, 255, 255) and im.getpixel((1, 1)) == (255, 255, 255)


def test_guarded_windows_are_listed_before_and_after_the_capture_and_both_blacked_out():
    calls = []
    answers = iter([[(0, 0, 10, 10)], [(50, 0, 10, 10)]])   # the window moved during the capture

    def redact_fn(rect, app=None):
        calls.append((rect, app))
        return next(answers)
    reg = server.SpaceRegistry()
    img, sp = screen.take(reg, "1", max_size=1000, capture_fn=lambda x, y, w, h: Image.new("RGB", (100, 50), "white"),
                          displays_fn=lambda: [dict(index=1, x=0, y=0, w=100, h=50)], redact_fn=redact_fn)
    assert len(calls) == 2 and img.getpixel((5, 5)) == (0, 0, 0) and img.getpixel((55, 5)) == (0, 0, 0)
    assert "2 window(s) of guarded apps blacked out" in sp.label


def test_an_app_capture_tells_redaction_which_app_it_shows():
    calls = []
    reg = server.SpaceRegistry()
    screen.take(reg, "Lightroom Classic", window_rect_fn=lambda t: (0, 0, 100, 50, "LR"),
                capture_fn=lambda x, y, w, h: Image.new("RGB", (100, 50), "white"),
                displays_fn=lambda: [], redact_fn=lambda rect, app=None: calls.append(app) or [])
    assert calls == ["Lightroom Classic", "Lightroom Classic"]


def test_redaction_refuses_the_capture_when_the_target_app_cannot_be_found(monkeypatch):
    monkeypatch.setattr(ax, "cg_windows", lambda pid=None, on_screen_only=True: [])

    def gone(name):
        raise ValueError("App not running")
    monkeypatch.setattr(ax, "find_app", gone)
    with pytest.raises(safety.Refused, match="fail closed"):
        server._redact_rects((0, 0, 10, 10), app="Lightroom Classic")


# --- shortcut and menu gaps ---------------------------------------------------------------------

@pytest.mark.parametrize("combo,what", [
    ("ctrl+left", "switch Spaces"), ("ctrl+right", "switch Spaces"), ("ctrl+f2", "move focus to the menu bar"),
    ("ctrl+f3", "move focus to the Dock"), ("ctrl+f8", "move focus to the status menus"),
    ("cmd+shift+3", "take a screenshot"), ("cmd+shift+4", "take a screenshot"), ("cmd+ctrl+shift+4", "take a screenshot"),
    ("cmd+shift+5", "open the screenshot and recording tools"),
])
def test_more_global_shortcuts_are_refused_in_foreground(combo, what):
    assert server.global_shortcut(combo) == what


@pytest.mark.parametrize("combo", ["left", "right", "f2", "cmd+3", "shift+4", "cmd+left", "alt+right"])
def test_neighbouring_combos_stay_ordinary(combo):
    assert server.global_shortcut(combo) is None


@pytest.mark.parametrize("path", ["File > Take Screenshot > Entire Screen", "Finder > Quick Actions > Rotate Left",
                                  "Preview > TAKE SCREENSHOT…"])
def test_screenshot_and_quick_action_menus_are_refused(path):
    assert server.menu_path_refusal([p.strip() for p in path.split(">")]) is not None


def test_menu_path_of_fails_closed_when_the_walk_breaks(monkeypatch):
    tree = {"item": ("AXMenuItem", "Terminal", "menu2"), "menu2": ("AXMenu", "", None)}   # parent unreadable
    idx = {"AXRole": 0, "AXTitle": 1, "AXParent": 2}
    monkeypatch.setattr(ax, "get", lambda el, a: tree[el][idx[a]] if el in tree and a in idx else None)
    with pytest.raises(ValueError, match="couldn't walk"):
        ax.menu_path_of("item")
    loop = {"a": ("AXMenuItem", "A", "b"), "b": ("AXMenu", "", "a")}                     # a cycle
    monkeypatch.setattr(ax, "get", lambda el, a: loop[el][idx[a]] if el in loop and a in idx else None)
    with pytest.raises(ValueError):
        ax.menu_path_of("a", max_depth=6)


def test_press_element_refuses_a_menu_item_whose_menu_cannot_be_read(apps, monkeypatch):
    ref = server.REFS.put("MENU_ITEM")
    monkeypatch.setattr(ax, "element_app", lambda el: LR)
    monkeypatch.setattr(ax, "element_record", lambda el, refs=None: {"role": "AXMenuItem", "title": "x",
                                                                    "center": [5, 5]})

    def broken(el):
        raise ValueError("couldn't walk this menu item's parents up to the menu bar")
    monkeypatch.setattr(ax, "menu_path_of", broken)
    monkeypatch.setattr(ax, "press", lambda el: pytest.fail("pressed an unverified menu item"))
    with pytest.raises(RuntimeError, match="REFUSED: couldn't tell which menu this item is in"):
        server.press_element(ref=ref)


# --- the model lookup ---------------------------------------------------------------------------

TID = "00000000-0000-4000-8000-000000000001"


def test_a_failed_model_lookup_backs_off_instead_of_stalling_every_action(monkeypatch):
    calls = []

    def slow_fail(argv, **kw):
        calls.append(argv)
        raise subprocess.TimeoutExpired("t3", 2.0)
    clock = {"t": 1000.0}
    monkeypatch.setattr(t3link.time, "monotonic", lambda: clock["t"])
    env = {"T3CODE_THREAD_ID": TID, "T3CODE_CLI_PATH": "/opt/fake/t3"}
    for _ in range(5):
        assert t3link.thread_model(env=env, runner=slow_fail, max_age=0) == (None, None)
        clock["t"] += 5
    assert len(calls) == 1
    clock["t"] += t3link.FAIL_BACKOFF
    t3link.thread_model(env=env, runner=slow_fail, max_age=0)
    assert len(calls) == 2


def test_a_successful_lookup_is_not_held_by_the_backoff(monkeypatch):
    calls = []

    def ok(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"thread": {"model": "claude-opus-5-5"}}), stderr="")
    env = {"T3CODE_THREAD_ID": TID, "T3CODE_CLI_PATH": "/opt/fake/t3"}
    t3link.thread_model(env=env, runner=ok, max_age=0)
    t3link.thread_model(env=env, runner=ok, max_age=0)
    assert len(calls) == 2


def test_env_vars_still_answer_while_a_failed_lookup_backs_off():
    calls = []

    def fail(argv, **kw):
        calls.append(argv)
        raise subprocess.TimeoutExpired("t3", 2.0)
    env = {"T3CODE_THREAD_ID": TID, "T3CODE_CLI_PATH": "/opt/fake/t3", "T3CODE_MODEL": "gpt-6-astra"}
    for _ in range(3):
        assert t3link.thread_model(env=env, runner=fail, max_age=0) == (None, "gpt-6-astra")
    assert t3link.cached_thread_model(env=env) == (None, "gpt-6-astra")   # no new subprocess
    assert len(calls) == 1


# --- audit hygiene ------------------------------------------------------------------------------

def test_read_value_logs_the_title_by_length_only(apps, monkeypatch):
    monkeypatch.setattr(ax, "find_elements", lambda *a, **k: {"matches": []})
    with pytest.raises(ValueError):
        server.read_value(app="Lightroom Classic", title="my bank PIN 4417")
    row = log_rows()[-1]
    assert row["args"]["title_len"] == len("my bank PIN 4417") and "4417" not in json.dumps(row)


def test_log_rotation_rechecks_under_its_lock_so_backups_are_never_clobbered(isolated_home, monkeypatch):
    monkeypatch.setattr(safety, "LOG_MAX_BYTES", 10)
    log, old = safety.home() / "actions.log", safety.home() / "actions.log.1"
    log.write_text("FIRST-GENERATION-LOG\n")
    real_flock = fcntl.flock
    state = {"raced": False}

    def flock(fd, op):
        if op == fcntl.LOCK_EX and not state["raced"]:
            state["raced"] = True             # another server rotated while we waited for the lock
            os.replace(log, old)
            log.write_text("x\n")
        return real_flock(fd, op)
    monkeypatch.setattr(safety.fcntl, "flock", flock)
    safety._rotate(log)
    assert old.read_text() == "FIRST-GENERATION-LOG\n" and log.read_text() == "x\n"


def test_concurrent_rotations_keep_one_backup(isolated_home, monkeypatch):
    monkeypatch.setattr(safety, "LOG_MAX_BYTES", 200)
    errs = []

    def writer(n):
        try:
            for i in range(40):
                safety.audit("click", {"t": n, "i": i}, None)
        except Exception as e:      # pragma: no cover - audit never raises
            errs.append(e)
    ts = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and (safety.home() / "actions.log.1").exists()
    assert not (safety.home() / "actions.log.2").exists()
