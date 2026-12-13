"""Shared helpers for the live proofs (tests/live_*.py). Not collected by pytest.

Every live script:
  - exits 3 without touching anything unless its flag is set to 1;
  - exits 2 when the Mac is locked, the kill switch is on, or another agent holds the driver lock;
  - may change real application state. Use disposable documents and a test catalog only;
  - writes one JSON evidence file to dev/evidence/<name>-<UTC time>.json and prints each check.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("T3CU_GHOST", "0")

RESULTS: list[dict] = []


def gate(flag: str, what: str) -> None:
    """Exit 3 unless `flag`=1; exit 2 unless the session is unlocked, STOP is absent and the
    driver lock is free (or this process's)."""
    if os.environ.get(flag) != "1":
        print(json.dumps({"skipped": f"set {flag}=1 to run. {what} Run only with the Mac unlocked and "
                                     f"the user away from it (or saying yes)."}))
        sys.exit(3)
    from t3cu import ax, safety
    if ax.screen_is_locked():
        print(json.dumps({"abort": "the Mac is locked"}))
        sys.exit(2)
    st = safety.lock_status()
    if st["kill_switch"]:
        print(json.dumps({"abort": "kill switch is on"}))
        sys.exit(2)
    if st["locked"] and not st.get("mine"):
        print(json.dumps({"abort": f"driver lock held by {st.get('holder')} (pid {st.get('holder_pid')})"}))
        sys.exit(2)


@contextlib.contextmanager
def simulate_stop_after(seconds: float):
    """Exercise interruption without creating or removing the user's real STOP file."""
    from unittest.mock import patch
    from t3cu import safety

    original = safety.check_stop
    deadline = time.monotonic() + seconds

    def check():
        original()
        if time.monotonic() >= deadline:
            raise safety.Refused("Kill switch is on (simulated STOP)")

    with patch.object(safety, "check_stop", check):
        yield


def log(check: str, ok: bool | None, **kw) -> dict:
    rec = {"check": check, "pass": ok, **kw}
    RESULTS.append(rec)
    print(json.dumps(rec, default=str), flush=True)
    return rec


def write_evidence(name: str) -> Path:
    out = ROOT / "dev" / "evidence"
    out.mkdir(parents=True, exist_ok=True)
    p = out / f"{name}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.json"
    p.write_text(json.dumps({"script": name, "owner": os.environ.get("T3CU_OWNER"), "results": RESULTS},
                            indent=1, default=str))
    print(json.dumps({"evidence": str(p)}))
    return p


def passed() -> bool:
    return all(r["pass"] is not False for r in RESULTS)


def osa(script: str) -> str:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=20).stdout.strip()


def cursor() -> tuple[float, float]:
    import Quartz
    loc = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return round(loc.x, 1), round(loc.y, 1)


def call(fn, *a, **k) -> dict:
    """Call a server tool in-process; return its JSON payload (raises on REFUSED/STOPPED)."""
    return json.loads(fn(*a, **k)[0].text)


def try_call(fn, *a, **k) -> dict:
    try:
        return call(fn, *a, **k)
    except Exception as e:  # REFUSED / STOPPED arrive as RuntimeError
        return {"error": str(e)}


def te_docs() -> dict:
    """{title: (AX window record, text area element, CG window id)} for TextEdit, read-only."""
    from t3cu import ax
    pid = ax.find_app("TextEdit")["pid"]
    cg = ax.cg_windows(pid, on_screen_only=False)
    out = {}
    for a in ax.ax_windows(pid):
        area, stack = None, [a["el"]]
        while stack and area is None:
            el = stack.pop()
            if ax.text(ax.get(el, "AXRole")) == "AXTextArea":
                area = el
            else:
                stack.extend(ax.get(el, "AXChildren") or [])
        cgw = next((w for w in cg if w["layer"] == 0 and ax._frame_match(w["frame"], a["frame"])), None)
        out[a["title"]] = (a, area, cgw and cgw["window_id"])
    return out


def value(area) -> str:
    from t3cu import ax
    v = ax.get(area, "AXValue")
    return v if isinstance(v, str) else ""


@contextlib.contextmanager
def scratch_textedit(mark: str, bounds=(140, 180, 740, 580)):
    """A new TextEdit document holding `mark`, made through AppleScript (no activation).
    Yields (title, text area, CG window id); closes it unsaved afterwards."""
    before = set(te_docs()) if _textedit_running() else set()
    osa(f'tell application "TextEdit" to make new document with properties {{text:"{mark} "}}')
    time.sleep(0.8)
    names = ", ".join(json.dumps(t) for t in before) or '""'
    osa(f'tell application "TextEdit" to set bounds of (first window whose name is not in {{{names}}}) '
        f'to {{{", ".join(str(b) for b in bounds)}}}')
    docs = te_docs()
    title = next(t for t in docs if t not in before)
    try:
        yield title, docs[title][1], docs[title][2]
    finally:
        osa(f'tell application "TextEdit" to close (every window whose name is {json.dumps(title)}) saving no')
        log("cleanup_scratch_doc", title not in te_docs(), doc=title)


def _textedit_running() -> bool:
    from t3cu import ax
    try:
        ax.find_app("TextEdit")
        return True
    except ValueError:
        return False


@contextlib.contextmanager
def driver_lock(ttl: float = 900):
    """Take the driver lock for this run (never breaks another holder's); release at the end."""
    from t3cu import safety
    safety.acquire(ttl=ttl)
    try:
        yield
    finally:
        safety.release()
        log("lock_released", not safety.lock_status()["locked"])
