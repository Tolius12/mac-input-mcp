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
        cgw = (next((w for w in cg if w["layer"] == 0 and ax._frame_match(w["frame"], a["frame"])), None)
               or next((w for w in cg if w["layer"] == 0 and a["title"] and w["name"] == a["title"]), None))
        out[a["title"]] = (a, area, cgw and cgw["window_id"])
    return out


def value(area) -> str:
    from t3cu import ax
    v = ax.get(area, "AXValue")
    return v if isinstance(v, str) else ""


@contextlib.contextmanager
def scratch_textedit(mark: str, bounds=(140, 180, 740, 580)):
    """A new TextEdit document holding `mark`, made through AppleScript (no activation).
    Yields (title, text area, CG window id); tracks ONLY the exact document created by this
    helper (by its window id and unique marker text) and closes ONLY that document unsaved
    afterwards, leaving every pre-existing or user-opened document untouched."""
    owned_wid: int | None = None
    owned_title = ""
    bounds_set = False
    bounds_s = ", ".join(str(b) for b in bounds)
    create_script = (
        'tell application "TextEdit"\n'
        f'  set d to make new document with properties {{text:{json.dumps(mark + " ")}}}\n'
        '  set docName to name of d\n'
        '  set winId to ""\n'
        '  repeat with w in windows\n'
        '    try\n'
        f'      if (name of (document of w) is docName) and ((text of (document of w) as text) contains {json.dumps(mark)}) then\n'
        '        set winId to (id of w as text)\n'
        f'        set bounds of w to {{{bounds_s}}}\n'
        '        exit repeat\n'
        '      end if\n'
        '    end try\n'
        '  end repeat\n'
        '  return "id:" & winId & tab & "name:" & docName\n'
        'end tell'
    )
    try:
        created_out = osa(create_script)
        if created_out and "\t" in created_out:
            wid_part, name_part = created_out.split("\t", 1)
            wid_s = wid_part.removeprefix("id:").strip()
            if wid_s.isdigit():
                owned_wid = int(wid_s)
                bounds_set = True
            name_s = name_part.removeprefix("name:").strip()
            if name_s:
                owned_title = name_s
        time.sleep(0.8)
        docs = te_docs()
        match = None
        if owned_wid is not None:
            match = next(((t, rec) for t, rec in docs.items() if rec[2] == owned_wid), None)
        if match is None and owned_title:
            rec = docs.get(owned_title)
            if rec is not None and rec[1] is not None and mark in value(rec[1]):
                match = (owned_title, rec)
        if match is None:
            match = next(
                ((t, rec) for t, rec in docs.items() if rec[1] is not None and mark in value(rec[1])),
                None,
            )
        if match is None:
            raise RuntimeError(f"scratch TextEdit document holding {mark!r} was not found")
        title, (_a, area, wid) = match
        owned_title = title
        if owned_wid is None and wid is not None:
            owned_wid = wid
        if not bounds_set:
            if owned_wid is not None:
                osa(f'tell application "TextEdit" to set bounds of (first window whose id is {owned_wid}) '
                    f'to {{{bounds_s}}}')
            else:
                osa(f'tell application "TextEdit" to set bounds of (first window whose name is {json.dumps(title)}) '
                    f'to {{{bounds_s}}}')
            time.sleep(0.15)
            docs = te_docs()
            if owned_wid is not None:
                refreshed = next(((t, rec) for t, rec in docs.items() if rec[2] == owned_wid), None)
            else:
                refreshed = (title, docs[title]) if title in docs else None
            if refreshed is not None:
                title, (_a, area, wid) = refreshed
                owned_title = title
                if owned_wid is None and wid is not None:
                    owned_wid = wid
        yield title, area, wid if wid is not None else owned_wid
    finally:
        closed: list = []
        leaked: list = []
        if _textedit_running():
            cur = te_docs()
            if owned_wid is not None:
                osa(f'tell application "TextEdit" to close (every window whose id is {owned_wid}) saving no')
                closed.append(owned_title or f"id:{owned_wid}")
                remaining = te_docs()
                if any(rec[2] == owned_wid for rec in remaining.values()):
                    leaked.append(owned_title or f"id:{owned_wid}")
            else:
                target_titles = [
                    t for t, (_a, a_el, _w) in cur.items()
                    if a_el is not None and mark in value(a_el)  # marker text only: a title alone is not proof
                ]
                for t in target_titles:
                    osa(f'tell application "TextEdit" to close (every window whose name is {json.dumps(t)}) saving no')
                    closed.append(t)
                remaining = te_docs()
                leaked = [t for t in target_titles if t in remaining]
        log("cleanup_scratch_doc", not leaked, doc=owned_title, wid=owned_wid, closed=closed, leaked=leaked)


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
