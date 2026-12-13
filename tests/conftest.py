import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Belt and braces: no test may ever post a real event or show the real ghost overlay.
os.environ["T3CU_DRY_RUN"] = "1"
os.environ["T3CU_GHOST"] = "0"


class FakeProc:
    """Stands in for the ghost helper process: collects what the server writes to it."""

    def __init__(self, *a, **k):
        import io
        self.args = a[0] if a else k.get("args")
        self.stdin = io.BytesIO()
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.returncode = -9

    def lines(self):
        import json
        return [json.loads(l) for l in self.stdin.getvalue().decode().splitlines()]


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Each test gets its own T3CU_HOME and a recording input backend."""
    monkeypatch.setenv("T3CU_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("T3CU_OWNER", "tester")
    monkeypatch.setenv("T3CU_GHOST", "0")
    for var in ("T3CU_ALLOWLIST", "T3CU_ALLOW_APPS", "T3CU_BLOCK_APPS", "T3CU_AUTO_LOCK",
                "T3CU_IDLE_MIN", "T3CU_IDLE_MAX", "T3CODE_THREAD_ID", "T3CODE_DESKTOP_HOST_SCOPE",
                "T3CODE_CLI_PATH", "T3CODE_MODEL", "T3CODE_PROVIDER_INSTANCE_ID"):
        monkeypatch.delenv(var, raising=False)
    from t3cu import t3link
    monkeypatch.setattr(t3link, "ENV_FILE", tmp_path / "no-t3-environment-id")
    # Never run the real T3 CLI (tests running inside T3 inherit its path): a test that needs a
    # thread model passes its own runner, or replaces _RUNNER.
    monkeypatch.setattr(t3link, "_RUNNER", _forbid("the T3 CLI"))
    monkeypatch.setattr(t3link.shutil, "which", lambda name, *a, **k: None)
    t3link.clear_model_cache()
    from t3cu import inputs, server, status
    rec = inputs.RecordingBackend()
    inputs.set_backend(rec)
    server.GHOST = None
    status.reset()
    yield rec
    status.reset()
    inputs.set_backend(None)
    server.GHOST = None


REAL = {}  # unpatched originals, for tests of the real implementations


def _forbid(name):
    def boom(*a, **k):
        raise AssertionError(f"unit test made a live call to {name}{a!r}; give it a fake")
    return boom


@pytest.fixture(autouse=True)
def forbid_live_ax_writes_and_activation(monkeypatch):
    """No unit test may write to accessibility, press, open a live app handle or activate a
    real app. A test that needs one of these supplies its own fake."""
    from t3cu import ax
    for name in ("AXUIElementSetAttributeValue", "AXUIElementPerformAction", "AXUIElementCreateApplication",
                 "AXUIElementIsAttributeSettable"):
        monkeypatch.setattr(ax, name, _forbid(name))
    REAL.setdefault("activate_pid", ax.activate_pid)
    monkeypatch.setattr(ax, "activate_pid", _forbid("activate_pid"))


@pytest.fixture(autouse=True)
def no_real_ax_reads(monkeypatch):
    """v2 helpers that would read the real accessibility tree: neutral stand-ins. Tests that
    exercise them override these."""
    from t3cu import ax
    REAL.setdefault("focus_window_in_app", ax.focus_window_in_app)
    monkeypatch.setattr(ax, "window_frame", lambda pid, wid: None)
    monkeypatch.setattr(ax, "window_title", lambda pid, wid: None)
    monkeypatch.setattr(ax, "text_state", lambda pid: None)
    REAL.setdefault("element_window_id", ax.element_window_id)
    monkeypatch.setattr(ax, "element_window_id", lambda el, pid: None)
    monkeypatch.setattr(ax, "focus_window_in_app", lambda pid, wid, **k: {"focused": True, "tried": False, "was_focused": True})
    monkeypatch.setattr(ax, "normal_window_count", lambda pid: 1)
    REAL.setdefault("focused_window_id", ax.focused_window_id)
    monkeypatch.setattr(ax, "focused_window_id", lambda pid, **k: None)
    # The session is unlocked and the human idle, unless a test says otherwise.
    REAL.setdefault("external_popup_snapshot", ax.external_popup_snapshot)
    monkeypatch.setattr(ax, "external_popup_snapshot", lambda **k: {})
    REAL.setdefault("screen_is_locked", ax.screen_is_locked)
    monkeypatch.setattr(ax, "screen_is_locked", lambda: False)
    # A fixed display layout (main 1600x1000, a 1920x1080 display above-left) and menu bar, not the
    # real Mac's: the menu-bar band and the Dock's backdrop are judged against these.
    REAL.setdefault("display_rects", ax.display_rects)
    monkeypatch.setattr(ax, "display_rects", lambda: [(0.0, 0.0, 1600.0, 1000.0), (-1920.0, -1080.0, 1920.0, 1080.0)])
    REAL.setdefault("menu_bar_height", ax.menu_bar_height)
    monkeypatch.setattr(ax, "menu_bar_height", lambda: 24.0)
    REAL.setdefault("dock_strip_rects", ax.dock_strip_rects)
    monkeypatch.setattr(ax, "dock_strip_rects", lambda pid: None)
    from t3cu import inputs
    REAL.setdefault("idle_seconds", inputs.idle_seconds)
    t0 = __import__("time").monotonic()  # a real idle clock advances with time
    monkeypatch.setattr(inputs, "idle_seconds", lambda: 100.0 + __import__("time").monotonic() - t0)
    # No live event tap in unit tests: the human-input check uses the (mocked) idle clock unless a
    # test installs a HumanInputMonitor that it feeds itself.
    monkeypatch.setattr(inputs, "_monitor", None)
    monkeypatch.setattr(inputs, "_monitor_tried", True)
    # The app guard reads each target's Info.plist; tests use a neutral, readable stand-in
    # (bundle-id rules still apply). Tests of categories/UTIs override this.
    from t3cu import safety
    REAL.setdefault("bundle_plist", safety.bundle_plist)
    monkeypatch.setattr(safety, "bundle_plist", lambda bid: {"CFBundleIdentifier": bid})
    # A running process is an .app whose Info.plist is whatever bundle_plist (as patched by the
    # test) says; tests of XPC services, app extensions and unreadable bundles override this.
    REAL.setdefault("running_bundle", safety.running_bundle)
    monkeypatch.setattr(safety, "running_bundle",
                        lambda pid, bid="": (f"/Applications/{bid or pid}.app", safety.bundle_plist(bid)))


def fp(img):
    """A window_fingerprint()-shaped value from a PIL image."""
    return {"img": img.convert("L"), "frame": (0, 0, img.width, img.height)}


# --- independence from the live desktop ---------------------------------------------------
#
# Every pid in a unit test is above macOS's PID_MAX (99999), so no test can name a real
# running app or process. "Another live lock holder" uses FOREIGN_PID, reported alive here.

FOREIGN_PID = 990001


@pytest.fixture(autouse=True)
def foreign_pid_is_alive(monkeypatch):
    from t3cu import safety
    real_alive = safety._pid_alive
    monkeypatch.setattr(safety, "_pid_alive", lambda pid: True if pid == FOREIGN_PID else real_alive(pid))


def desktop_unavailable() -> str | None:
    """Why a real screen capture can't run here (screen locked, no console session, no
    display), or None when it can."""
    try:
        import Quartz
    except Exception:
        return "no Quartz (not macOS)"
    try:
        d = Quartz.CGSessionCopyCurrentDictionary()
        if not d:
            return "no console session"
        if d.get("CGSSessionScreenIsLocked"):
            return "the screen is locked"
        if not d.get("kCGSSessionOnConsoleKey", True):
            return "session is not on the console"
        err, ids, n = Quartz.CGGetActiveDisplayList(8, None, None)
        if err or not n:
            return "no active display"
    except Exception as e:
        return f"can't read the session ({e})"
    return None


def pytest_configure(config):
    config.addinivalue_line("markers", "desktop: needs an unlocked, live display (skipped otherwise)")


def pytest_collection_modifyitems(config, items):
    why = None if os.environ.get("T3CU_TEST_SCREEN") == "1" else "set T3CU_TEST_SCREEN=1 for real capture"
    for item in items:
        if "desktop" in item.keywords:
            why = why or desktop_unavailable() or ""
            if why:
                item.add_marker(pytest.mark.skip(reason=f"desktop test skipped: {why}"))
