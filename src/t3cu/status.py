"""Status channel: what each server is doing, for the menu-bar indicator (statusbar.py).

Every server process writes one small JSON file, `<T3CU_HOME>/status/<owner>-<pid>.json`,
replaced atomically (temp file in the same folder, then os.replace) so a reader never sees half
a file. Fields:

  schema                       1 (docs/status-contract.md is the stable contract)
  owner, pid, state            idle | working | waiting | stopped | refused
  t3_thread_id, t3_host_scope, t3_environment_id
                               the T3 Code thread that launched this server (absent outside T3)
  t3_provider, t3_model        that thread's provider instance and model as T3's CLI reports
                               them (absent when unknown); follow a mid-thread model switch
  detail                       "<tool> <safe summary> · <app>"; built from the same args the audit
                               log gets, through an allowlist (never typed text or set values)
  target_app, tool
  wait_reason                  when waiting: human_active | element | timer
  reason                       when stopped/refused: why (short)
  started_at                   when the current state began
  updated_at                   heartbeat: refreshed every HEARTBEAT_S by a thread while working
                               or waiting (the process is alive)
  progress_at                  last real progress (an event posted, an idle-wait poll, a wait
                               poll); a hung action stops moving it even while the thread beats
  server_started_at, lock_held, lock_acquired_at
  actions                      last 5: {tool, app, result, time}

The file is removed on clean exit. Status never breaks input: every write swallows errors.
T3CU_STATUS=0 turns it off.
"""
from __future__ import annotations

import atexit
import contextlib
import json
import os
import re
import threading
import time
from pathlib import Path

from . import safety, t3link

SCHEMA = 1  # docs/status-contract.md; bump only for a breaking change

STATES = ("idle", "working", "waiting", "stopped", "refused")
HEARTBEAT_S = 1.0
MAX_ACTIONS = 5
DETAIL_MAX = 80

# The server redacts keystrokes before passing a combo. Omit free-form UI labels.
_SHOW_KEYS = ("combo", "button")


def enabled() -> bool:
    return os.environ.get("T3CU_STATUS", "1").strip().lower() not in ("0", "false", "off", "no")


def status_dir() -> Path:
    return safety.private_dir(safety.home() / "status")


def _safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", s or "unknown")[:40] or "unknown"


def _short(s, n: int = DETAIL_MAX) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def describe(tool: str, args: dict | None, app: str | None) -> str:
    """Short human-readable action, e.g. 'set_value · Lightroom Classic'. Only
    allowlisted arg keys are shown; text is shown by length only."""
    args = args or {}
    bits = [tool]
    for k in _SHOW_KEYS:
        v = args.get(k)
        if v not in (None, "", 0):
            bits.append(_short(v, 32))
    if tool == "type_text" and args.get("length") not in (None, ""):
        bits.append(f"{args['length']} chars")
    if args.get("repeat") and int(args.get("repeat") or 1) > 1:
        bits.append(f"×{args['repeat']}")
    s = " ".join(b for b in bits if b)
    if app:
        s += f" · {app}"
    return _short(s)


class Status:
    """This process's status file. Thread-safe; never raises into the caller."""

    def __init__(self, owner: str | None = None, pid: int | None = None, clock=time.time,
                 heartbeat_s: float = HEARTBEAT_S, start_thread: bool = True):
        self.owner = owner
        self.pid = pid or os.getpid()
        self.clock = clock
        self.heartbeat_s = heartbeat_s
        self._start_thread = start_thread
        self._lock = threading.RLock()
        self._thread = None
        self._stop = threading.Event()
        self._closed = False  # set by close(): no write may recreate the deleted file
        self.path: Path | None = None
        self.server_started_at = clock()
        self.data: dict = {}
        self._args: dict | None = None
        self._last_write = 0.0
        self.actions: list[dict] = []
        self.state = "idle"
        self._t3cache: dict | None = None

    # -- file ---------------------------------------------------------------------------
    def _path(self) -> Path:
        owner = self.owner or safety.owner()
        return status_dir() / f"{_safe_name(owner)}-{self.pid}.json"

    def _lock_info(self) -> dict:
        try:
            lk = safety.read_lock()
            held = bool(lk) and lk.get("pid") == self.pid and safety.lock_is_live(lk)
            if held and self.pid == os.getpid():
                held = safety.is_mine(lk)
            return {"lock_held": held, "lock_acquired_at": (lk or {}).get("acquired_at") if held else None}
        except Exception:
            return {"lock_held": None, "lock_acquired_at": None}

    def _t3(self) -> dict:
        if self._t3cache is None:
            f = safety.t3_fields()
            if f:
                env_id = t3link.environment_id()
                if env_id:
                    f["t3_environment_id"] = env_id
            self._t3cache = f
        if not self._t3cache:
            return {}
        return {**self._t3cache, **safety.t3_model_fields()}  # the model can change mid-thread

    def _write(self) -> None:
        if not enabled():
            return
        try:
            with self._lock:
                if self._closed:
                    return
                self.path = self.path or self._path()
                now = self.clock()
                self._last_write = now
                rec = {"schema": SCHEMA, "owner": self.owner or safety.owner(), "pid": self.pid,
                       "state": self.state, **self._t3(),
                       "server_started_at": self.server_started_at, "updated_at": now,
                       **self.data, **self._lock_info(), "actions": list(self.actions)}
                d = self.path.parent
                d.mkdir(parents=True, exist_ok=True)
                safety.atomic_write_text(self.path, json.dumps(rec, default=str), ".st.")
        except Exception:
            pass

    def _set(self, state: str, **data) -> None:
        with self._lock:
            now = self.clock()
            keep = {k: self.data.get(k) for k in ("tool", "target_app", "detail")}
            if state != self.state or "started_at" not in self.data:
                self.data = {"started_at": now}
            else:
                self.data = {"started_at": self.data["started_at"]}
            self.data.update({k: v for k, v in keep.items() if v is not None})
            self.data.update({k: v for k, v in data.items()})
            self.data["progress_at"] = now
            self.state = state
            self._write()
            if state in ("working", "waiting"):
                self._ensure_thread()

    # -- heartbeat ---------------------------------------------------------------------
    def _ensure_thread(self) -> None:
        if not self._start_thread or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._beat, name="t3cu-status", daemon=True)
        self._thread.start()

    def _beat(self) -> None:
        while not self._stop.wait(self.heartbeat_s):
            with self._lock:
                if self.state in ("working", "waiting"):
                    self._write()

    def heartbeat(self) -> None:
        """Refresh updated_at now (tests; the thread calls _write directly)."""
        with self._lock:
            self._write()

    # -- transitions --------------------------------------------------------------------
    def begin(self, tool: str, args: dict | None = None, app: str | None = None) -> None:
        with self._lock:
            self._args = args
            self.data.pop("target_app", None)
            self._set("working", tool=tool, target_app=app, detail=describe(tool, args, app))

    def target(self, app: str | None) -> None:
        """The target app became known: refresh the detail with it."""
        if not app:
            return
        with self._lock:
            if self.data.get("target_app") == app:
                return
            self.data["target_app"] = app
            self.data["detail"] = describe(self.data.get("tool") or "", self._args, app)
            self.data["progress_at"] = self.clock()
            self._write()

    def waiting(self, reason: str, note: str = "") -> None:
        self._set("waiting", wait_reason=reason, **({"note": _short(note)} if note else {}))

    def working(self) -> None:
        self._set("working")

    def progress(self, detail: str | None = None) -> None:
        with self._lock:
            if self.state in ("working", "waiting"):
                if detail:
                    self.data["detail"] = _short(detail)
                self.data["progress_at"] = self.clock()
                if self.data["progress_at"] - self._last_write >= self.heartbeat_s:
                    self._write()

    def _record(self, result: str) -> None:
        self.actions.append({"tool": self.data.get("tool"), "app": self.data.get("target_app"),
                             "result": _short(result, 60), "time": self.clock()})
        del self.actions[:-MAX_ACTIONS]

    def finish(self, result: str = "ok") -> None:
        with self._lock:
            self._record(result)
            self._set("idle")

    def refused(self, reason: str, state: str = "refused") -> None:
        """A refusal (state 'refused') or a stop part-way (state 'stopped')."""
        with self._lock:
            reason = safety.scrub_result(reason)
            self._record(f"{state}: {reason}")
            self._set(state, reason=_short(reason, 120))

    def touch(self) -> None:
        """Rewrite without a state change (lock taken or released)."""
        self._write()

    def close(self) -> None:
        """Stop the heartbeat and delete the file. A heartbeat already past its wait (blocked on
        the lock) finds _closed and writes nothing. No thread join: SIGTERM can land while the
        heartbeat waits on the lock the main thread holds."""
        self._stop.set()
        with self._lock:
            self._closed = True
            path = self.path
            self.path = None
        if path is not None:
            with contextlib.suppress(OSError):
                path.unlink()


_STATUS: Status | None = None
_G = threading.RLock()  # reentrant: SIGTERM can land while the main thread is inside get()


def get() -> Status:
    global _STATUS
    st = _STATUS
    if st is not None:
        return st
    with _G:
        if _STATUS is None:
            _STATUS = Status()
            atexit.register(_STATUS.close)
        return _STATUS


def reset() -> None:
    """Tests: drop this process's status object (removing its file)."""
    global _STATUS
    with _G:
        if _STATUS is not None:
            _STATUS.close()
        _STATUS = None


# --- reading (the indicator) ---------------------------------------------------------------

def read_all(d: Path | None = None) -> list[dict]:
    """Every parseable status file, with `_path` added. Half-written files can't exist (atomic
    replace); unparseable ones are skipped."""
    d = d or status_dir()
    out = []
    for p in sorted(d.glob("*.json")):
        try:
            rec = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and isinstance(rec.get("pid"), int):
            rec["_path"] = str(p)
            out.append(rec)
    return out
