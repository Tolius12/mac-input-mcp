"""Offline speed benchmark for t3-computer-use (not collected by pytest).

Drives the real MCP server tool functions (key, type_text, click, press_element,
set_value, screenshot, find_elements, list_windows, wait) against offline fakes
(conftest.py / test_background.py `desk` pattern + RecordingBackend) with REAL
time.sleep left in place, so it measures the server's own per-call overhead and
built-in waits without touching ~/.t3-computer-use or posting any live input.

Run:
    python3 tests/bench_speed.py [--runs 5] [--task-runs 3] [--no-write]

Outputs a readable summary table to stdout and writes JSON evidence to:
    dev/evidence/bench-speed-<UTC>.json
"""
from __future__ import annotations

import argparse
import functools
import io
import json
import linecache
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

# Belt and braces: never post real events, never touch ~/.t3-computer-use, never spawn real ghost.
os.environ["T3CU_DRY_RUN"] = "1"
os.environ["T3CU_OWNER"] = "bench"
os.environ["T3CU_GHOST"] = "1"
for _var in (
    "T3CU_SETTLE", "T3CU_ALLOWLIST", "T3CU_ALLOW_APPS", "T3CU_BLOCK_APPS",
    "T3CU_AUTO_LOCK", "T3CU_IDLE_MIN", "T3CU_IDLE_MAX",
    "T3CU_CLICK_SLEEP", "T3CU_CLICK_MOVE_SLEEP", "T3CU_CLICK_HOLD", "T3CU_KEY_SLEEP",
    "T3CODE_THREAD_ID", "T3CODE_DESKTOP_HOST_SCOPE", "T3CODE_CLI_PATH",
    "T3CODE_MODEL", "T3CODE_PROVIDER_INSTANCE_ID",
):
    os.environ.pop(_var, None)

from PIL import Image, ImageDraw  # noqa: E402

from t3cu import ax, ghost, inputs, safety, screen, server, status, t3link  # noqa: E402
from t3cu.coords import Space  # noqa: E402

LR = {"pid": 902659, "name": "Lightroom Classic", "bundle_id": "com.adobe.LightroomClassicCC7"}
T3 = {"pid": 900111, "name": "T3 Code (Beta)", "bundle_id": "com.t3tools.t3code"}
LR_WIN = 5358
T3_WIN = 7701
LR_FRAME = [-1187.0, -1042.0, 1904.0, 1034.0]
T3_FRAME = [0.0, 0.0, 1200.0, 800.0]

BUCKETS = (
    "settle_sleep",
    "ghost_glide",
    "input_sleep",
    "fg_restore_sleep",
    "wait_poll_sleep",
    "other_sleep",
    "snapshots",
    "fingerprints",
    "audit_writes",
    "status_writes",
    "lock_ops",
    "guard_checks",
    "screenshot_io",
    "ax_lookup",
    "other",
)


class FakeProc:
    """In-memory stand-in for the ghost helper subprocess (no real overlay spawned)."""

    def __init__(self, *a, **k):
        self.args = a[0] if a else k.get("args")
        self.stdin = io.BytesIO()
        self.returncode = None
        self.pid = 999888

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.returncode = -9


class SleepingRecordingBackend(inputs.RecordingBackend):
    """RecordingBackend that executes real time.sleep so inputs.py pacing waits are measured."""

    def __init__(self, *a, on_event=None, **k):
        super().__init__(*a, **k)
        self._on_event = on_event

    def to_pid(self, pid: int, window_id: int | None = None) -> "SleepingRecordingBackend":
        self.shared["bound"].append((pid, window_id))
        return SleepingRecordingBackend(pid, window_id, self.events, self.routes, self.shared,
                                        on_event=self._on_event)

    def _rec(self, ev):
        super()._rec(ev)
        if self._on_event is not None:
            self._on_event(ev)

    def sleep(self, s: float):
        if s and s > 0:
            _TRACKER.sleep("input_sleep", s)


class _BreakdownTracker:
    """Exclusive-time stack tracker so nested instrumentation never double-counts."""

    def __init__(self):
        self.active = False
        self._owner_tid = 0
        self.totals: dict[str, float] = {}
        self.counts: dict[str, int] = {}
        self._stack: list[list] = []  # [bucket, start_pc, child_ms]
        self.real_sleep = time.sleep

    def reset(self):
        self.totals = {b: 0.0 for b in BUCKETS}
        self.counts = {b: 0 for b in BUCKETS}
        self._stack.clear()

    def start(self):
        self.reset()
        self._owner_tid = threading.get_ident()
        self.active = True

    def stop(self, total_ms: float) -> dict[str, float]:
        self.active = False
        self._owner_tid = 0
        self._stack.clear()
        known = sum(v for k, v in self.totals.items() if k != "other")
        self.totals["other"] = max(0.0, total_ms - known)
        return {k: round(v, 3) for k, v in self.totals.items()}

    def _mine(self) -> bool:
        return self.active and threading.get_ident() == self._owner_tid

    def enter(self, bucket: str):
        if not self._mine():
            return
        self._stack.append([bucket, time.perf_counter(), 0.0])

    def exit(self, bucket: str):
        if not self._mine() or not self._stack:
            return
        b, t0, child_ms = self._stack.pop()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        excl_ms = max(0.0, elapsed_ms - child_ms)
        self.totals[b] = self.totals.get(b, 0.0) + excl_ms
        self.counts[b] = self.counts.get(b, 0) + 1
        if self._stack:
            self._stack[-1][2] += elapsed_ms

    def sleep(self, bucket: str, seconds: float):
        if not self._mine():
            self.real_sleep(seconds)
            return
        self.enter(bucket)
        try:
            self.real_sleep(seconds)
        finally:
            self.exit(bucket)


_TRACKER = _BreakdownTracker()


def _wrap(obj, attr: str, bucket: str):
    orig = getattr(obj, attr)

    @functools.wraps(orig)
    def wrapped(*a, **k):
        if not _TRACKER.active:
            return orig(*a, **k)
        _TRACKER.enter(bucket)
        try:
            return orig(*a, **k)
        finally:
            _TRACKER.exit(bucket)

    setattr(obj, attr, wrapped)
    return orig


def _classify_sleep_caller() -> str:
    """Attribute a time.sleep() call by inspecting the calling frame's function & source line."""
    try:
        frame = sys._getframe(2)
    except ValueError:
        return "other_sleep"
    co_name = frame.f_code.co_name
    filename = frame.f_code.co_filename
    lineno = frame.f_lineno
    src = linecache.getline(filename, lineno)
    if "GLIDE_S" in src or "let the human see the pointer" in src:
        return "ghost_glide"
    if co_name in ("_event_driven_settle", "_dialog_only_quiet_settle") or "_settle_default" in src or "min(float(settle)" in src:
        return "settle_sleep"
    if co_name == "_act_inner" and "0.15" in src:
        return "fg_restore_sleep"
    if co_name == "_restore_front":
        return "fg_restore_sleep"
    if co_name in ("_wait_for_text", "_batch_wait_for"):
        return "wait_poll_sleep"
    if co_name == "sleep" and "RecordingBackend" in type(frame.f_locals.get("self")).__name__:
        return "input_sleep"
    return "other_sleep"


def _instrumented_sleep(seconds: float):
    bucket = _classify_sleep_caller() if _TRACKER.active else "other_sleep"
    _TRACKER.sleep(bucket, seconds)


def _forbid(name: str):
    def boom(*a, **k):
        raise AssertionError(f"offline bench must never make live call to {name}{a!r}")
    return boom


def _build_fake_ax_tree():
    """Realistic ~50-node AX tree for Lightroom Classic (window + 4 panels + controls)."""
    btn_export = {
        "AXRole": "AXButton", "AXSubrole": "", "AXTitle": "Export",
        "AXDescription": "Export selected photo", "AXIdentifier": "ExportButton",
        "AXEnabled": True, "AXChildren": [], "_frame": (-900.0, -900.0, 96.0, 28.0),
        "_actions": ["AXPress"], "_pid": LR["pid"], "_wid": LR_WIN,
    }
    txt_field = {
        "AXRole": "AXTextField", "AXSubrole": "", "AXTitle": "Caption",
        "AXDescription": "Photo caption", "AXIdentifier": "CaptionField",
        "AXValue": "initial caption", "AXSelectedTextRange": (0, 0),
        "AXEnabled": True, "AXChildren": [], "_frame": (-700.0, -800.0, 240.0, 24.0),
        "_actions": ["AXConfirm"], "_pid": LR["pid"], "_wid": LR_WIN,
    }
    ready_label = {
        "AXRole": "AXStaticText", "AXSubrole": "", "AXTitle": "",
        "AXValue": "", "AXIdentifier": "StatusLabel",
        "AXEnabled": True, "AXChildren": [], "_frame": (-500.0, -200.0, 180.0, 20.0),
        "_actions": [], "_pid": LR["pid"], "_wid": LR_WIN,
    }
    groups = []
    for g in range(4):
        kids = []
        for i in range(11):
            role = "AXButton" if i % 3 == 0 else ("AXSlider" if i % 3 == 1 else "AXStaticText")
            kids.append({
                "AXRole": role, "AXSubrole": "", "AXTitle": f"Control {g}-{i}",
                "AXDescription": f"Panel {g} item {i}", "AXValue": str(i * 10) if role != "AXButton" else "",
                "AXIdentifier": f"ctrl_{g}_{i}", "AXEnabled": True, "AXChildren": [],
                "_frame": (-1100.0 + g * 350.0, -950.0 + i * 35.0, 120.0, 24.0),
                "_actions": ["AXPress"] if role == "AXButton" else [],
                "_pid": LR["pid"], "_wid": LR_WIN,
            })
        if g == 0:
            kids.insert(0, btn_export)
            kids.insert(1, txt_field)
        if g == 3:
            kids.append(ready_label)
        groups.append({
            "AXRole": "AXGroup", "AXSubrole": "", "AXTitle": f"Panel {g}",
            "AXEnabled": True, "AXChildren": kids,
            "_frame": (-1150.0 + g * 400.0, -1000.0, 380.0, 900.0),
            "_actions": [], "_pid": LR["pid"], "_wid": LR_WIN,
        })
    main_win = {
        "AXRole": "AXWindow", "AXSubrole": "AXStandardWindow",
        "AXTitle": "Lightroom Classic - Library", "AXModal": False,
        "AXMain": True, "AXFocused": True, "AXChildren": groups,
        "_frame": tuple(LR_FRAME), "_actions": ["AXRaise"],
        "_pid": LR["pid"], "_wid": LR_WIN,
    }
    app_el = {
        "AXRole": "AXApplication", "AXTitle": LR["name"],
        "AXWindows": [main_win], "AXFocusedWindow": main_win,
        "AXFocusedUIElement": txt_field, "AXChildren": [main_win],
        "_pid": LR["pid"],
    }
    return app_el, main_win, btn_export, txt_field, ready_label


def _make_images():
    """Pre-built PIL images matching the 1904x1034 desk window (nominal 1x and Retina 2x)."""
    nom_a = Image.new("RGB", (1904, 1034), (32, 34, 38))
    dr = ImageDraw.Draw(nom_a)
    dr.rectangle([40, 40, 1860, 990], outline=(90, 95, 105), width=2)
    nom_b = nom_a.copy()
    ImageDraw.Draw(nom_b).rectangle([200, 200, 340, 260], fill=(210, 210, 220))

    retina = Image.new("RGB", (3808, 2068), (32, 34, 38))
    ImageDraw.Draw(retina).rectangle([80, 80, 3720, 1980], outline=(100, 110, 120), width=4)
    return nom_a, nom_b, retina


def setup_offline_env(tmp_dir: Path) -> dict:
    """Configure the offline fakes mirroring tests/conftest.py + tests/test_background.py `desk`."""
    os.environ["T3CU_HOME"] = str(tmp_dir / "home")
    t3link.ENV_FILE = tmp_dir / "no-t3-environment-id"
    t3link._RUNNER = _forbid("the T3 CLI")
    t3link.shutil.which = lambda name, *a, **k: None
    t3link.clear_model_cache()

    # Forbid live AX/AppKit calls.
    for name in ("AXUIElementSetAttributeValue", "AXUIElementPerformAction",
                 "AXUIElementCreateApplication", "AXUIElementIsAttributeSettable"):
        setattr(ax, name, _forbid(name))

    fake_ghost_proc = FakeProc()
    app_el, main_win, btn_export, txt_field, ready_label = _build_fake_ax_tree()
    nom_a, nom_b, retina = _make_images()

    apps = {LR["pid"]: LR, T3["pid"]: T3}
    cg_lr = {"window_id": LR_WIN, "pid": LR["pid"], "owner": LR["name"],
             "name": main_win["AXTitle"], "layer": 0, "frame": list(LR_FRAME),
             "on_screen": True, "alpha": 1.0}
    cg_t3 = {"window_id": T3_WIN, "pid": T3["pid"], "owner": T3["name"],
             "name": "T3 Code", "layer": 0, "frame": list(T3_FRAME),
             "on_screen": True, "alpha": 1.0}

    state = {
        "front": T3,
        "under": T3,
        "activated": [],
        "fp_toggle": 0,
        "mutate_on_action": True,
        "late_dialog_delay_s": 0.0,
        "late_dialog_t0": None,
        "late_dialog_added": False,
        "wait_polls_left": 0,
        "ready_label": ready_label,
        "btn_export": btn_export,
        "txt_field": txt_field,
        "main_win": main_win,
        "ghost_proc": fake_ghost_proc,
    }
    late_sheet = {
        "AXRole": "AXSheet", "AXSubrole": "AXDialog", "AXTitle": "Export Options",
        "AXModal": True, "AXMain": False, "AXFocused": False, "AXChildren": [],
        "_frame": (-900.0, -900.0, 420.0, 180.0), "_pid": LR["pid"],
    }
    state["late_sheet"] = late_sheet

    def _on_input_event(ev):
        if state["late_dialog_delay_s"] > 0 and state["late_dialog_t0"] is None:
            if ev[0] == "mouse" and ev[1] == "up":
                state["late_dialog_t0"] = time.monotonic()
        if not state["mutate_on_action"]:
            return
        if ev[0] == "mouse" and ev[1] == "up":
            state["fp_toggle"] ^= 1
        elif ev[0] == "key" and ev[2] is False:
            state["fp_toggle"] ^= 1
        elif ev[0] == "unicode" and ev[2] is False:
            txt_field["AXValue"] = str(txt_field.get("AXValue") or "") + ev[1]

    rec = SleepingRecordingBackend(on_event=_on_input_event)
    state["rec"] = rec
    inputs.set_backend(rec)
    inputs._monitor = None
    inputs._monitor_tried = True
    t0 = time.monotonic()
    inputs.idle_seconds = lambda: 100.0 + (time.monotonic() - t0)

    status.reset()
    server.SPACES.__init__()
    server.REFS = ax.RefStore()
    server.ORIGINALS.clear()
    server.clear_snapshot_cache()

    # Ghost enabled against FakeProc so ghost.GLIDE_S (0.2s) fires without spawning a real process.
    server.GHOST = ghost.GhostClient(owner="bench", popen=lambda *a, **k: fake_ghost_proc)

    # Patch ax primitives so higher-level ax.* functions run their real Python implementations.
    ax.screen_is_locked = lambda *a, **k: False
    ax.display_rects = lambda: [(0.0, 0.0, 1600.0, 1000.0), (-1920.0, -1080.0, 1920.0, 1080.0)]
    ax.menu_bar_height = lambda: 24.0
    ax.dock_strip_rects = lambda pid: None
    ax.frontmost_app = lambda: state["front"]
    ax.app_at_point = lambda x, y: state["under"]
    ax._app_info = lambda pid: apps.get(pid)
    ax.app_info = lambda pid: apps.get(pid)
    ax.find_app = lambda n: next(a for a in apps.values() if n.lower() in a["name"].lower())
    ax.cg_windows = lambda pid=None, on_screen_only=True: [
        w for w in (cg_t3, cg_lr) if pid is None or w["pid"] == pid
    ]
    ax.app_element = lambda pid: app_el if pid == LR["pid"] else {"AXWindows": []}
    def fake_get(el, attr):
        if (state["late_dialog_t0"] is not None and not state["late_dialog_added"]
                and (time.monotonic() - state["late_dialog_t0"]) >= state["late_dialog_delay_s"]):
            state["late_dialog_added"] = True
            main_win["AXChildren"].append(late_sheet)
        return el.get(attr) if isinstance(el, dict) else None

    ax.get = fake_get
    ax.frame = lambda el: el.get("_frame") if isinstance(el, dict) else None
    ax.actions = lambda el: list(el.get("_actions") or []) if isinstance(el, dict) else []
    ax.caret_rect = lambda el, rng: None
    ax._range_of = lambda v: v if isinstance(v, tuple) and len(v) == 2 else None
    ax.element_app = lambda el: apps.get(el.get("_pid")) if isinstance(el, dict) else None
    ax.element_window_id = lambda el, pid: el.get("_wid") if isinstance(el, dict) else None
    ax.window_at_point = lambda pid, x, y: LR_WIN if pid == LR["pid"] else T3_WIN
    ax.main_window_id = lambda pid: LR_WIN if pid == LR["pid"] else T3_WIN
    ax.focused_window_id = lambda pid, **k: LR_WIN if pid == LR["pid"] else T3_WIN
    ax.normal_window_count = lambda pid: 1
    ax.focus_window_in_app = lambda pid, wid, **k: {"focused": True, "tried": False, "was_focused": True}

    def fake_activate(pid):
        state["activated"].append(pid)
        state["front"] = apps[pid]
        return True

    ax.activate_pid = fake_activate

    def fake_press(el):
        if state["late_dialog_delay_s"] > 0:
            state["late_dialog_t0"] = time.monotonic()
        elif state["mutate_on_action"]:
            state["fp_toggle"] ^= 1
        return True, "ok"

    def fake_set_value(el, val):
        el["AXValue"] = str(val)
        if state["mutate_on_action"]:
            state["fp_toggle"] ^= 1
        return True, "ok"

    def fake_insert_text(el, text):
        cur = str(el.get("AXValue") or "")
        sel = el.get("AXSelectedTextRange") or (len(cur), 0)
        s, n = int(sel[0]), int(sel[1])
        el["AXValue"] = cur[:s] + text + cur[s + n:]
        el["AXSelectedTextRange"] = (s + len(text), 0)
        if state["mutate_on_action"]:
            state["fp_toggle"] ^= 1
        return True, "ok"

    def fake_set_selection(el, s, n):
        el["AXSelectedTextRange"] = (int(s), int(n))
        return True, "ok"

    ax.press = fake_press
    ax.set_value = fake_set_value
    ax.insert_text = fake_insert_text
    ax.set_selection = fake_set_selection

    def fake_resolve_window(spec):
        return {
            "window_id": LR_WIN, "pid": LR["pid"], "app": LR,
            "frame": list(LR_FRAME), "layer": 0, "title": main_win["AXTitle"],
            "parts": [cg_lr],
        }

    ax.resolve_window = fake_resolve_window

    # Safety bundle stand-ins (same as conftest.py).
    safety.bundle_plist = lambda bid: {"CFBundleIdentifier": bid}
    safety.running_bundle = lambda pid, bid="": (f"/Applications/{bid or pid}.app", safety.bundle_plist(bid))

    # Screen capture fake: returns realistic PIL RGB images; flips on action, not on read.
    def fake_capture_window(wid: int, nominal: bool = False):
        if nominal:
            return nom_a if state["fp_toggle"] else nom_b
        return retina

    screen.capture_window = fake_capture_window
    real_take = screen.take

    @functools.wraps(real_take)
    def fake_take(*a, **k):
        k.setdefault("window_capture_fn", fake_capture_window)
        return real_take(*a, **k)

    screen.take = fake_take

    # Hook ax.find_elements to flip ready_label after N polls for wait(poll 2) benchmark.
    real_find_elements = ax.find_elements

    @functools.wraps(real_find_elements)
    def poll_aware_find_elements(*a, **k):
        if state["wait_polls_left"] > 0:
            state["wait_polls_left"] -= 1
            if state["wait_polls_left"] == 0:
                ready_label["AXValue"] = "Ready"
        return real_find_elements(*a, **k)

    ax.find_elements = poll_aware_find_elements

    # Register initial window capture space (same geometry as test_background.py `desk`).
    server.SPACES.add(Space(
        id="s1", target="window:Lightroom Classic", kind="window_capture",
        origin_x=LR_FRAME[0], origin_y=LR_FRAME[1],
        width_pts=LR_FRAME[2], height_pts=LR_FRAME[3],
        img_w=1600, img_h=869, window_id=LR_WIN, pid=LR["pid"],
    ))

    # Install non-overlapping breakdown instrumentation.
    time.sleep = _instrumented_sleep
    server.time.sleep = _instrumented_sleep

    # Guard checks
    _wrap(safety, "check_stop", "guard_checks")
    _wrap(safety, "check_app", "guard_checks")
    _wrap(server, "_check_session", "guard_checks")
    _wrap(server, "_check_window_cover", "guard_checks")
    _wrap(server, "_check_under_point", "guard_checks")
    _wrap(server, "_check_frontmost_is", "guard_checks")
    _wrap(server, "_human_input_since", "guard_checks")
    _wrap(server, "_start_clock", "guard_checks")

    # Snapshots (before/after windows, external popups, text state)
    _wrap(server, "_snapshots", "snapshots")
    _wrap(server, "_external", "snapshots")
    _wrap(server, "_text_state", "snapshots")
    _wrap(ax, "diff_new_windows", "snapshots")
    _wrap(ax, "window_sheet_count", "snapshots")

    # Fingerprints (before/after capture + grayscale + diff + fast settle poll)
    _wrap(screen, "window_fingerprint", "fingerprints")
    _wrap(screen, "window_fingerprint_quarter", "fingerprints")
    _wrap(screen, "downscale_fingerprint", "fingerprints")
    _wrap(screen, "compare_fingerprints", "fingerprints")
    _wrap(screen, "compare_fingerprints_fast", "fingerprints")

    # Audit, status, lock
    _wrap(safety, "audit", "audit_writes")
    _wrap(status.Status, "_write", "status_writes")
    _wrap(safety, "check_lock", "lock_ops")
    _wrap(safety, "refresh_mine", "lock_ops")
    _wrap(safety, "acquire", "lock_ops")
    _wrap(safety, "release", "lock_ops")

    # Ghost IPC (non-sleep send/status overhead; GLIDE_S sleep is also attributed to ghost_glide)
    _wrap(ghost.GhostClient, "move", "ghost_glide")
    _wrap(ghost.GhostClient, "click", "ghost_glide")
    _wrap(ghost.GhostClient, "status", "ghost_glide")

    # Screenshot capture/resize/encode
    _wrap(screen, "take", "screenshot_io")
    _wrap(screen, "encode", "screenshot_io")

    # AX lookups (find_elements, list_windows, element_record, window metadata)
    _wrap(ax, "find_elements", "ax_lookup")
    _wrap(ax, "list_windows", "ax_lookup")
    _wrap(ax, "find_app", "ax_lookup")
    _wrap(ax, "element_record", "ax_lookup")
    _wrap(ax, "window_frame", "ax_lookup")
    _wrap(ax, "window_title", "ax_lookup")

    # Seed refs for press_element and set_value.
    state["btn_ref"] = server.REFS.put(btn_export)
    state["txt_ref"] = server.REFS.put(txt_field)
    return state


def _check_ok(res, expect_image: bool = False, expect_changed: bool | None = None,
              expect_dialog: bool = False):
    assert isinstance(res, list) and res, f"unexpected empty result: {res!r}"
    if expect_image:
        assert any(getattr(x, "type", "") == "image" for x in res), "expected ImageContent"
        return
    payload = json.loads(res[0].text)
    if payload.get("caught_late_dialog") is True:
        assert payload["events_posted"] == 0, f"refused late dialog posted events: {payload}"
        assert "Export Options" in payload.get("refusal", ""), f"refusal did not name dialog: {payload}"
        return
    if "ok" in payload:
        assert payload["ok"] is True, f"tool returned not ok: {payload}"
    if "found" in payload:
        assert payload["found"] is True, f"wait did not find target: {payload}"
    if expect_changed is not None:
        assert payload.get("changed") is expect_changed, f"expected changed={expect_changed}, got {payload}"
    if expect_dialog:
        assert payload.get("new_dialogs") and "ATTENTION" in payload, f"expected late dialog, got {payload}"


def run_benchmark(runs: int, task_runs: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="t3cu-bench-") as td:
        state = setup_offline_env(Path(td))
        counter = [0]
        click_flip = [0]

        def _reset_dialog():
            state["late_dialog_delay_s"] = 0.0
            state["late_dialog_t0"] = None
            state["late_dialog_added"] = False
            if state["late_sheet"] in state["main_win"]["AXChildren"]:
                state["main_win"]["AXChildren"].remove(state["late_sheet"])

        def _prep_bg(clear_chain: bool = True):
            state["front"] = T3
            state["under"] = T3
            state["mutate_on_action"] = True
            _reset_dialog()
            if clear_chain:
                server.clear_snapshot_cache()

        def _prep_no_change():
            _prep_bg(clear_chain=True)
            state["mutate_on_action"] = False

        def _prep_late_dialog():
            _prep_bg(clear_chain=True)
            state["mutate_on_action"] = False
            state["late_dialog_delay_s"] = 0.30

        def _prep_late_dialog_after_early_px():
            # Two-stage scenario: step k clicks -> immediate pixel highlight -> early settle exits
            # (~125ms) -> 400ms later Export Options sheet arrives during the model turn.
            # The timed call is step k+1, which MUST catch the late dialog and refuse before any event.
            _prep_bg(clear_chain=True)
            state["mutate_on_action"] = True
            state["late_dialog_delay_s"] = 0.40
            r1 = json.loads(_do_click_bg()[0].text)
            assert r1["ok"] is True and r1["changed"] is True and r1["new_dialogs"] == []
            rem = 0.43 - (time.monotonic() - state["late_dialog_t0"])
            if rem > 0:
                _TRACKER.real_sleep(rem)
            state["events_before_k1"] = len(state["rec"].events)

        def _do_late_dialog_k1_refusal():
            try:
                _do_click_bg()
            except RuntimeError as e:
                posted = len(state["rec"].events) - state["events_before_k1"]
                return [server._text({
                    "caught_late_dialog": True,
                    "refusal": str(e),
                    "events_posted": posted,
                })]
            raise AssertionError("expected step k+1 to refuse late dialog after early pixel change")

        def _prep_fg():
            _prep_bg(clear_chain=True)
            state["under"] = LR

        def _prep_wait_poll1():
            _prep_bg(clear_chain=True)
            state["wait_polls_left"] = 0
            state["ready_label"]["AXValue"] = ""

        def _prep_wait_poll2(clear_chain: bool = True):
            _prep_bg(clear_chain=clear_chain)
            state["ready_label"]["AXValue"] = ""
            # Poll 1 runs find_elements (wait_polls_left 2 -> 1, still ""), sleeps poll_s,
            # Poll 2 runs find_elements (wait_polls_left 1 -> 0, sets "Ready") -> found!
            state["wait_polls_left"] = 2

        def _do_click_bg():
            # Alternate points so standalone click honestly measures a new-point ghost glide.
            click_flip[0] ^= 1
            x, y = (800.0, 434.5) if click_flip[0] else (820.0, 454.5)
            return server.click(x, y)

        def _do_set_value():
            counter[0] += 1
            return server.set_value(f"bench-val-{counter[0]}", ref=state["txt_ref"])

        cases = [
            ("key", "key('right', app='Lightroom')", _prep_bg,
             lambda: server.key("right", app="Lightroom"), False, None, False),
            ("type_text", "type_text('hello world', app='Lightroom')", _prep_bg,
             lambda: server.type_text("hello world", app="Lightroom"), False, None, False),
            ("click", "click(x, y) [background, new point]", _prep_bg,
             _do_click_bg, False, True, False),
            ("click (foreground)", "click(800, 434.5, mode='foreground')", _prep_fg,
             lambda: server.click(800, 434.5, mode="foreground"), False, True, False),
            ("press_element", "press_element(ref=btn_ref)", _prep_bg,
             lambda: server.press_element(ref=state["btn_ref"]), False, True, False),
            ("set_value", "set_value('bench-val-N', ref=txt_ref)", _prep_bg,
             _do_set_value, False, True, False),
            ("no-change action", "click(x, y) [no UI change]", _prep_no_change,
             _do_click_bg, False, False, False),
            ("late dialog (300ms)", "press_element(ref=btn_ref) [sheet @ 300ms]", _prep_late_dialog,
             lambda: server.press_element(ref=state["btn_ref"]), False, True, True),
            ("late dialog after early pixel change (400 ms)",
             "step k+1 click refused before event [sheet @ 400ms after early px change]",
             _prep_late_dialog_after_early_px, _do_late_dialog_k1_refusal, False, None, False),
            ("screenshot", "screenshot(target='window:Lightroom Classic')", _prep_bg,
             lambda: server.screenshot(target="window:Lightroom Classic"), True, None, False),
            ("find_elements", "find_elements(app='Lightroom', role='button')", _prep_bg,
             lambda: server.find_elements(app="Lightroom", role="button"), False, None, False),
            ("list_windows", "list_windows(app='Lightroom')", _prep_bg,
             lambda: server.list_windows(app="Lightroom"), False, None, False),
            ("wait (poll 1 hit)", "wait(app='Lightroom', text='Export')", _prep_wait_poll1,
             lambda: server.wait(app="Lightroom", text="Export", timeout=5), False, None, False),
            ("wait (poll 2 hit)", "wait(app='Lightroom', text='Ready')", _prep_wait_poll2,
             lambda: server.wait(app="Lightroom", text="Ready", timeout=5), False, None, False),
        ]

        # Warmup once so lazy imports/caches (PIL plugins, lock file creation) are steady-state.
        _prep_bg()
        server.list_windows(app="Lightroom")
        server.screenshot(target="window:Lightroom Classic")

        tool_results = []
        for name, call_desc, prep, fn, expect_img, expect_chg, expect_dlg in cases:
            samples_ms: list[float] = []
            breakdowns: list[dict[str, float]] = []
            for _ in range(runs):
                prep()
                _TRACKER.start()
                t0 = time.perf_counter()
                res = fn()
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                bd = _TRACKER.stop(elapsed_ms)
                _check_ok(res, expect_image=expect_img, expect_changed=expect_chg, expect_dialog=expect_dlg)
                samples_ms.append(round(elapsed_ms, 2))
                breakdowns.append(bd)

            med = round(statistics.median(samples_ms), 2)
            bd_med = {b: round(statistics.median(d[b] for d in breakdowns), 2) for b in BUCKETS}
            tool_results.append({
                "tool": name,
                "call": call_desc,
                "runs": runs,
                "median_ms": med,
                "min_ms": round(min(samples_ms), 2),
                "max_ms": round(max(samples_ms), 2),
                "mean_ms": round(statistics.mean(samples_ms), 2),
                "breakdown_median_ms": bd_med,
                "samples_ms": samples_ms,
            })

        # Scripted 10-step realistic background task (keeps snapshot chain live across steps):
        # 1. list_windows -> 2. screenshot -> 3. find_elements -> 4. click -> 5. press_element
        # -> 6. set_value -> 7. type_text -> 8. key -> 9. wait (poll 2 hit) -> 10. screenshot
        _prep_task_step = lambda: _prep_bg(clear_chain=False)
        _prep_task_wait = lambda: _prep_wait_poll2(clear_chain=False)
        task_steps_spec = [
            ("1. list_windows", _prep_task_step, lambda: server.list_windows(app="Lightroom"), False),
            ("2. screenshot", _prep_task_step, lambda: server.screenshot(target="window:Lightroom Classic"), True),
            ("3. find_elements", _prep_task_step, lambda: server.find_elements(app="Lightroom", role="button"), False),
            ("4. click", _prep_task_step, _do_click_bg, False),
            ("5. press_element", _prep_task_step, lambda: server.press_element(ref=state["btn_ref"]), False),
            ("6. set_value", _prep_task_step, _do_set_value, False),
            ("7. type_text", _prep_task_step, lambda: server.type_text("hello world", app="Lightroom"), False),
            ("8. key", _prep_task_step, lambda: server.key("return", app="Lightroom"), False),
            ("9. wait (poll 2)", _prep_task_wait, lambda: server.wait(app="Lightroom", text="Ready", timeout=5), False),
            ("10. screenshot", _prep_task_step, lambda: server.screenshot(target="window:Lightroom Classic"), True),
        ]

        task_samples_ms: list[float] = []
        task_breakdowns: list[dict[str, float]] = []
        step_samples: dict[str, list[float]] = {s[0]: [] for s in task_steps_spec}

        for _ in range(task_runs):
            server.clear_snapshot_cache()
            run_bd = {b: 0.0 for b in BUCKETS}
            run_total = 0.0
            for sname, prep, fn, expect_img in task_steps_spec:
                prep()
                _TRACKER.start()
                t0 = time.perf_counter()
                res = fn()
                ms = (time.perf_counter() - t0) * 1000.0
                bd = _TRACKER.stop(ms)
                _check_ok(res, expect_image=expect_img)
                step_samples[sname].append(round(ms, 2))
                run_total += ms
                for b in BUCKETS:
                    run_bd[b] += bd[b]
            task_samples_ms.append(round(run_total, 2))
            task_breakdowns.append({b: round(v, 2) for b, v in run_bd.items()})

        task_summary = {
            "runs": task_runs,
            "median_ms": round(statistics.median(task_samples_ms), 2),
            "ms_per_step": round(statistics.median(task_samples_ms) / 10.0, 2),
            "min_ms": round(min(task_samples_ms), 2),
            "max_ms": round(max(task_samples_ms), 2),
            "breakdown_median_ms": {
                b: round(statistics.median(d[b] for d in task_breakdowns), 2) for b in BUCKETS
            },
            "per_step_median_ms": [
                {"step": sname, "median_ms": round(statistics.median(step_samples[sname]), 2)}
                for sname, *_ in task_steps_spec
            ],
            "samples_ms": task_samples_ms,
        }

        # Same 10-step task done with ONE `act(..., screenshot_end=True)` call for steps 4-10
        # (after the 3 read-only discovery calls: list_windows, screenshot, find_elements).
        # We report BOTH the single `act` call alone (steps 4-10) and the full 10-step total.
        task_act_total_samples: list[float] = []
        task_act_call_samples: list[float] = []
        task_act_breakdowns: list[dict[str, float]] = []
        task_act_call_breakdowns: list[dict[str, float]] = []
        for _ in range(task_runs):
            server.clear_snapshot_cache()
            _prep_bg(clear_chain=True)
            state["ready_label"]["AXValue"] = ""
            state["wait_polls_left"] = 2
            run_bd = {b: 0.0 for b in BUCKETS}
            run_total = 0.0

            # Steps 1-3: discovery reads (same as single-call task)
            for fn, exp_img in (
                (lambda: server.list_windows(app="Lightroom"), False),
                (lambda: server.screenshot(target="window:Lightroom Classic"), True),
                (lambda: server.find_elements(app="Lightroom", role="button"), False),
            ):
                _TRACKER.start()
                t0 = time.perf_counter()
                res = fn()
                ms = (time.perf_counter() - t0) * 1000.0
                bd = _TRACKER.stop(ms)
                _check_ok(res, expect_image=exp_img)
                run_total += ms
                for b in BUCKETS:
                    run_bd[b] += bd[b]

            # Steps 4-10 in ONE `act` call (click, press, set_value, type, key, wait_for, screenshot_end)
            click_flip[0] ^= 1
            cx, cy = (800.0, 434.5) if click_flip[0] else (820.0, 454.5)
            counter[0] += 1
            act_steps = [
                {"do": "click", "x": cx, "y": cy},
                {"do": "press", "ref": state["btn_ref"]},
                {"do": "set_value", "ref": state["txt_ref"], "value": f"bench-act-{counter[0]}"},
                {"do": "type", "text": "hello world"},
                {"do": "key", "combo": "return"},
                {"do": "wait_for", "element_text": "Ready", "timeout": 5},
            ]
            _TRACKER.start()
            t0 = time.perf_counter()
            res_act = server.act(app="Lightroom", steps=act_steps, screenshot_end=True)
            act_ms = (time.perf_counter() - t0) * 1000.0
            act_bd = _TRACKER.stop(act_ms)
            payload_act = json.loads(res_act[0].text)
            assert payload_act["ok"] is True and payload_act["completed"] == 6, f"act failed: {payload_act}"
            assert any(getattr(x, "type", "") == "image" for x in res_act), "expected screenshot_end image"

            run_total += act_ms
            for b in BUCKETS:
                run_bd[b] += act_bd[b]
            task_act_call_samples.append(round(act_ms, 2))
            task_act_total_samples.append(round(run_total, 2))
            task_act_call_breakdowns.append({b: round(v, 2) for b, v in act_bd.items()})
            task_act_breakdowns.append({b: round(v, 2) for b, v in run_bd.items()})

        task_act_summary = {
            "runs": task_runs,
            "act_call_only": {
                "steps": 6,
                "includes_screenshot_end": True,
                "median_ms": round(statistics.median(task_act_call_samples), 2),
                "ms_per_step": round(statistics.median(task_act_call_samples) / 7.0, 2),
                "min_ms": round(min(task_act_call_samples), 2),
                "max_ms": round(max(task_act_call_samples), 2),
                "breakdown_median_ms": {
                    b: round(statistics.median(d[b] for d in task_act_call_breakdowns), 2) for b in BUCKETS
                },
                "samples_ms": task_act_call_samples,
            },
            "full_10_step_median_ms": round(statistics.median(task_act_total_samples), 2),
            "full_10_step_ms_per_step": round(statistics.median(task_act_total_samples) / 10.0, 2),
            "full_10_step_min_ms": round(min(task_act_total_samples), 2),
            "full_10_step_max_ms": round(max(task_act_total_samples), 2),
            "tool_calls": 4,
            "breakdown_median_ms": {
                b: round(statistics.median(d[b] for d in task_act_breakdowns), 2) for b in BUCKETS
            },
            "samples_ms": task_act_total_samples,
        }

        # 25-step accessibility-only sequence: 20 set_value + 3 select_text + 2 type(ref=)
        # Measured BOTH as 25 single calls and as ONE `act()` batch call.
        def _make_25_ax_steps(seed: int) -> list[dict]:
            out_steps = []
            for k in range(25):
                if k in (5, 13, 21):
                    out_steps.append({"do": "select_text", "ref": state["txt_ref"], "start": 0, "length": (k % 4) + 1})
                elif k in (6, 14):
                    out_steps.append({"do": "type_text", "ref": state["txt_ref"], "text": f"+{k}"})
                else:
                    out_steps.append({"do": "set_value", "ref": state["txt_ref"], "value": f"slider-{seed}-{k}"})
            return out_steps

        ax25_single_samples: list[float] = []
        ax25_single_bds: list[dict[str, float]] = []
        for r_i in range(task_runs):
            server.clear_snapshot_cache()
            _prep_bg(clear_chain=True)
            state["txt_field"]["AXValue"] = "initial caption"
            state["txt_field"]["AXSelectedTextRange"] = (0, 0)
            steps25 = _make_25_ax_steps(r_i * 100)
            run_bd = {b: 0.0 for b in BUCKETS}
            run_total = 0.0
            for st_item in steps25:
                _TRACKER.start()
                t0 = time.perf_counter()
                if st_item["do"] == "set_value":
                    res = server.set_value(st_item["value"], ref=st_item["ref"])
                elif st_item["do"] == "select_text":
                    res = server.select_text(st_item["start"], st_item["length"], ref=st_item["ref"])
                else:
                    res = server.type_text(st_item["text"], ref=st_item["ref"])
                ms = (time.perf_counter() - t0) * 1000.0
                bd = _TRACKER.stop(ms)
                _check_ok(res)
                run_total += ms
                for b in BUCKETS:
                    run_bd[b] += bd[b]
            ax25_single_samples.append(round(run_total, 2))
            ax25_single_bds.append({b: round(v, 2) for b, v in run_bd.items()})

        ax25_batch_samples: list[float] = []
        ax25_batch_bds: list[dict[str, float]] = []
        for r_i in range(task_runs):
            server.clear_snapshot_cache()
            _prep_bg(clear_chain=True)
            state["txt_field"]["AXValue"] = "initial caption"
            state["txt_field"]["AXSelectedTextRange"] = (0, 0)
            steps25 = _make_25_ax_steps(r_i * 100 + 50)
            _TRACKER.start()
            t0 = time.perf_counter()
            res = server.act(app="Lightroom", steps=steps25)
            ms = (time.perf_counter() - t0) * 1000.0
            bd = _TRACKER.stop(ms)
            payload25 = json.loads(res[0].text)
            assert payload25["ok"] is True and payload25["completed"] == 25, f"25-step act failed: {payload25}"
            ax25_batch_samples.append(round(ms, 2))
            ax25_batch_bds.append({b: round(v, 2) for b, v in bd.items()})

        ax25_summary = {
            "runs": task_runs,
            "steps": 25,
            "composition": "20 set_value + 3 select_text + 2 type_text(ref=)",
            "single_calls": {
                "tool_calls": 25,
                "median_ms": round(statistics.median(ax25_single_samples), 2),
                "ms_per_step": round(statistics.median(ax25_single_samples) / 25.0, 2),
                "min_ms": round(min(ax25_single_samples), 2),
                "max_ms": round(max(ax25_single_samples), 2),
                "breakdown_median_ms": {
                    b: round(statistics.median(d[b] for d in ax25_single_bds), 2) for b in BUCKETS
                },
                "samples_ms": ax25_single_samples,
            },
            "act_batch": {
                "tool_calls": 1,
                "median_ms": round(statistics.median(ax25_batch_samples), 2),
                "ms_per_step": round(statistics.median(ax25_batch_samples) / 25.0, 2),
                "min_ms": round(min(ax25_batch_samples), 2),
                "max_ms": round(max(ax25_batch_samples), 2),
                "breakdown_median_ms": {
                    b: round(statistics.median(d[b] for d in ax25_batch_bds), 2) for b in BUCKETS
                },
                "samples_ms": ax25_batch_samples,
            },
        }

        # Clean up status thread before tempdir disappears.
        status.reset()

    return {
        "script": "bench-speed",
        "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "python": sys.version.split()[0],
        "config": {
            "runs": runs,
            "task_runs": task_runs,
            "settle_default_s": server._settle_default(),
            "ghost_glide_s": ghost.GLIDE_S,
            "batch_ghost_glide_s": ghost.BATCH_GLIDE_S,
            "ghost_enabled": True,
            "dry_run": True,
            "recording_backend_real_sleep": True,
        },
        "tools": tool_results,
        "scripted_10_step_task": task_summary,
        "scripted_10_step_task_act": task_act_summary,
        "ax_25_step": ax25_summary,
    }


def format_table(report: dict) -> str:
    tool_w = max(20, max((len(t["tool"]) for t in report["tools"]), default=20))
    cols = [
        ("Tool", tool_w, "<"),
        ("Med ms", 8, ">"),
        ("Min ms", 8, ">"),
        ("Max ms", 8, ">"),
        ("Settle", 7, ">"),
        ("Ghost", 7, ">"),
        ("In/OthSlp", 9, ">"),
        ("Snaps", 7, ">"),
        ("FP", 7, ">"),
        ("Aud/St/Lk", 9, ">"),
        ("Guard", 7, ">"),
        ("Other", 7, ">"),
    ]
    hdr = " | ".join(f"{name:{align}{w}}" for name, w, align in cols)
    sep = "-+-".join("-" * w for _, w, _ in cols)
    lines = [
        f"Offline Speed Benchmark (N={report['config']['runs']} runs/tool, "
        f"settle={report['config']['settle_default_s']}s, ghost_glide={report['config']['ghost_glide_s']}s)",
        "",
        hdr,
        sep,
    ]

    def _row(label: str, med: float, mn: float, mx: float, bd: dict[str, float]) -> str:
        in_oth_slp = bd["input_sleep"] + bd["fg_restore_sleep"] + bd["wait_poll_sleep"] + bd["other_sleep"]
        asl = bd["audit_writes"] + bd["status_writes"] + bd["lock_ops"]
        other = bd["screenshot_io"] + bd["ax_lookup"] + bd["other"]
        vals = [
            label,
            f"{med:.1f}",
            f"{mn:.1f}",
            f"{mx:.1f}",
            f"{bd['settle_sleep']:.1f}",
            f"{bd['ghost_glide']:.1f}",
            f"{in_oth_slp:.1f}",
            f"{bd['snapshots']:.1f}",
            f"{bd['fingerprints']:.1f}",
            f"{asl:.1f}",
            f"{bd['guard_checks']:.1f}",
            f"{other:.1f}",
        ]
        return " | ".join(f"{v:{align}{w}}" for v, (_, w, align) in zip(vals, cols))

    for t in report["tools"]:
        lines.append(_row(t["tool"], t["median_ms"], t["min_ms"], t["max_ms"], t["breakdown_median_ms"]))

    lines.append(sep)
    ts = report["scripted_10_step_task"]
    lines.append(_row("10-step task (single calls)", ts["median_ms"], ts["min_ms"], ts["max_ms"], ts["breakdown_median_ms"]))
    ta = report["scripted_10_step_task_act"]
    lines.append(_row("10-step task (1 act + 3 reads)", ta["full_10_step_median_ms"],
                      ta["full_10_step_min_ms"], ta["full_10_step_max_ms"], ta["breakdown_median_ms"]))
    ac = ta["act_call_only"]
    lines.append(_row("  act call alone (steps 4-10)", ac["median_ms"], ac["min_ms"], ac["max_ms"], ac["breakdown_median_ms"]))
    a25 = report["ax_25_step"]
    s25, b25 = a25["single_calls"], a25["act_batch"]
    lines.append(_row("25-step AX (25 single calls)", s25["median_ms"], s25["min_ms"], s25["max_ms"], s25["breakdown_median_ms"]))
    lines.append(_row("25-step AX (1 act batch)", b25["median_ms"], b25["min_ms"], b25["max_ms"], b25["breakdown_median_ms"]))
    lines.append("")
    lines.append("10-step task breakdown (median ms per step, single calls):")
    for st in ts["per_step_median_ms"]:
        lines.append(f"  {st['step']:<20} {st['median_ms']:8.1f} ms")
    lines.append("")
    lines.append("Batch (`act`) vs Single-Call Summary:")
    lines.append(
        f"  10-step task: single={ts['median_ms']:.1f} ms ({ts['ms_per_step']:.1f} ms/step, 10 calls) "
        f"vs act={ta['full_10_step_median_ms']:.1f} ms ({ta['full_10_step_ms_per_step']:.1f} ms/step, 4 calls; "
        f"act-only={ac['median_ms']:.1f} ms, {ac['ms_per_step']:.1f} ms/step)"
    )
    lines.append(
        f"  25-step AX:   single={s25['median_ms']:.1f} ms ({s25['ms_per_step']:.2f} ms/step, 25 calls) "
        f"vs act={b25['median_ms']:.1f} ms ({b25['ms_per_step']:.2f} ms/step, 1 call)"
    )
    return "\n".join(lines)


def write_evidence(report: dict) -> Path:
    out_dir = ROOT / "dev" / "evidence"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    path = out_dir / f"bench-speed-{stamp}.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Offline speed benchmark for t3-computer-use.")
    ap.add_argument("--runs", type=int, default=5, help="Runs per tool (default: 5)")
    ap.add_argument("--task-runs", type=int, default=3, help="Runs of the 10-step task (default: 3)")
    ap.add_argument("--no-write", action="store_true", help="Do not write JSON to dev/evidence/")
    args = ap.parse_args(argv)

    report = run_benchmark(runs=max(1, args.runs), task_runs=max(1, args.task_runs))
    print(format_table(report))
    if not args.no_write:
        path = write_evidence(report)
        print(f"\nEvidence written: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
