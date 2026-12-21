"""Mouse and keyboard input.

All event posting goes through a swappable backend:
- QuartzBackend posts real CGEvents (the only thing in this package that moves the mouse);
- RecordingBackend just records calls (unit tests, and T3CU_DRY_RUN=1).
Coordinates here are always GLOBAL points; conversion happens in coords.py.
"""
from __future__ import annotations

import os
import threading
import time

# Virtual key codes (US layout, from Carbon's HIToolbox/Events.h).
KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11,
    "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21,
    "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31,
    "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
    ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51,
    "escape": 53, "esc": 53, "forwarddelete": 117, "del": 117,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113,
    "keypadenter": 76, "capslock": 57,
}
ALIASES = {
    "minus": "-", "equal": "=", "equals": "=", "comma": ",", "period": ".", "dot": ".",
    "slash": "/", "backslash": "\\", "semicolon": ";", "quote": "'", "backtick": "`",
    "grave": "`", "leftbracket": "[", "rightbracket": "]", "spacebar": "space",
    "ret": "return", "arrowleft": "left", "arrowright": "right", "arrowup": "up",
    "arrowdown": "down", "pgup": "pageup", "pgdn": "pagedown",
}
# Shifted characters -> (base key, needs shift), so "cmd+?" or "cmd+plus" work.
SHIFTED = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9",
    ")": "0", "_": "-", "+": "=", "plus": "=", "{": "[", "}": "]", "|": "\\", ":": ";",
    '"': "'", "<": ",", ">": ".", "?": "/", "~": "`",
}
# Modifier flag masks (values of kCGEventFlagMask*; fixed by the ABI).
MOD_FLAGS = {"cmd": 0x100000, "shift": 0x20000, "alt": 0x80000, "ctrl": 0x40000, "fn": 0x800000}
MOD_ALIASES = {
    "cmd": "cmd", "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd",
    "shift": "shift", "alt": "alt", "option": "alt", "opt": "alt",
    "ctrl": "ctrl", "control": "ctrl", "fn": "fn",
}


def normalize_modifiers(mods) -> list[str]:
    if not mods:
        return []
    if isinstance(mods, str):
        mods = [m for m in mods.replace(",", "+").split("+") if m.strip()]
    out = []
    for m in mods:
        k = MOD_ALIASES.get(str(m).strip().lower())
        if k is None:
            raise ValueError(f"Unknown modifier '{m}'. Use cmd, shift, alt/option, ctrl, fn.")
        if k not in out:
            out.append(k)
    return out


def mod_flags(mods: list[str]) -> int:
    f = 0
    for m in mods:
        f |= MOD_FLAGS[m]
    return f


def parse_combo(combo: str) -> tuple[int, list[str], str]:
    """Parse "cmd+shift+s" -> (keycode, ["cmd","shift"], "s").

    Accepts named keys (return, esc, left, f5, pagedown...), letters, digits, punctuation,
    shifted punctuation ("cmd+?" adds shift), and a literal plus ("cmd++" or "cmd+plus").
    """
    s = (combo or "").strip()
    if not s:
        raise ValueError("Empty key combo.")
    if s.endswith("++"):
        parts, key = s[:-2].split("+") if s[:-2] else [], "+"
        parts = [p for p in parts if p]
    elif s == "+":
        parts, key = [], "+"
    else:
        tokens = s.split("+")
        parts, key = tokens[:-1], tokens[-1]
    mods = normalize_modifiers(parts)
    k = key.strip()
    kl = k.lower()
    kl = ALIASES.get(kl, kl)
    if kl in SHIFTED:
        if "shift" not in mods:
            mods.append("shift")
        kl = SHIFTED[kl]
    if kl not in KEYCODES:
        raise ValueError(f"Unknown key '{key}' in combo '{combo}'.")
    return KEYCODES[kl], mods, kl


BUTTONS = {"left": 0, "right": 1, "middle": 2}


class RecordingBackend:
    """Records events instead of posting them. Used by tests and dry-run mode.

    `to_pid` returns a recorder bound to a pid that shares the same event list; `routes`
    gets one entry per event ("hid" or ("pid", pid, window_id)) so tests can check routing
    without changing the event tuples.
    """

    def __init__(self, pid: int | None = None, window_id: int | None = None,
                 events: list | None = None, routes: list | None = None, shared: dict | None = None):
        self.pid, self.window_id = pid, window_id
        self.events: list[tuple] = [] if events is None else events
        self.routes: list = [] if routes is None else routes
        self.shared = shared if shared is not None else {"cursor": (0.0, 0.0), "warps": [], "bound": []}

    @property
    def route(self):
        return "hid" if self.pid is None else ("pid", self.pid, self.window_id)

    def _rec(self, ev):
        self.events.append(ev)
        self.routes.append(self.route)

    def to_pid(self, pid: int, window_id: int | None = None) -> "RecordingBackend":
        self.shared["bound"].append((pid, window_id))
        return RecordingBackend(pid, window_id, self.events, self.routes, self.shared)

    def mouse(self, kind: str, x: float, y: float, button: str = "left", clicks: int = 1, flags: int = 0):
        self._rec(("mouse", kind, round(x, 2), round(y, 2), button, clicks, flags))

    def key(self, code: int, down: bool, flags: int = 0):
        self._rec(("key", code, down, flags))

    def unicode(self, ch: str, down: bool):
        self._rec(("unicode", ch, down))

    def scroll(self, dy: int, dx: int = 0, x: float | None = None, y: float | None = None):
        self._rec(("scroll", dy, dx))

    def cursor(self) -> tuple[float, float]:
        return self.shared["cursor"]

    def warp(self, x: float, y: float):
        self.shared["warps"].append((x, y))
        self.shared["cursor"] = (x, y)

    def sleep(self, s: float):
        pass


def _mouse_kinds(Quartz) -> dict:
    return {
        ("move", "left"): Quartz.kCGEventMouseMoved,
        ("down", "left"): Quartz.kCGEventLeftMouseDown,
        ("up", "left"): Quartz.kCGEventLeftMouseUp,
        ("drag", "left"): Quartz.kCGEventLeftMouseDragged,
        ("down", "right"): Quartz.kCGEventRightMouseDown,
        ("up", "right"): Quartz.kCGEventRightMouseUp,
        ("drag", "right"): Quartz.kCGEventRightMouseDragged,
        ("down", "middle"): Quartz.kCGEventOtherMouseDown,
        ("up", "middle"): Quartz.kCGEventOtherMouseUp,
        ("drag", "middle"): Quartz.kCGEventOtherMouseDragged,
    }


class QuartzBackend:
    """Foreground: posts real Quartz events at the HID tap (moves the real cursor, goes to
    whatever app has focus). Subclassed by PidBackend for background delivery."""

    pid = None
    window_id = None

    def __init__(self, Quartz=None):
        if Quartz is None:
            import Quartz
        self.Q = Quartz
        self._kinds = _mouse_kinds(Quartz)
        self.source = self._make_source()

    def _make_source(self):
        return None  # v1 behaviour: default (combined session) source

    def _post(self, ev):
        tag_own(ev, self.Q)
        self.Q.CGEventPost(self.Q.kCGHIDEventTap, ev)

    def to_pid(self, pid: int, window_id: int | None = None) -> "PidBackend":
        return PidBackend(pid, window_id, Quartz=self.Q)

    def _mouse_event(self, kind, x, y, button, clicks, flags):
        Q = self.Q
        etype = self._kinds[("move", "left")] if kind == "move" else self._kinds[(kind, button)]
        ev = Q.CGEventCreateMouseEvent(self.source, etype, (x, y), BUTTONS[button])
        Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, clicks)
        Q.CGEventSetFlags(ev, flags)  # explicit, even when 0: never inherit modifier state
        return ev

    def mouse(self, kind, x, y, button="left", clicks=1, flags=0):
        self._post(self._mouse_event(kind, x, y, button, clicks, flags))

    def key(self, code, down, flags=0):
        ev = self.Q.CGEventCreateKeyboardEvent(self.source, code, down)
        self.Q.CGEventSetFlags(ev, flags)
        self._post(ev)

    def unicode(self, ch, down):
        ev = self.Q.CGEventCreateKeyboardEvent(self.source, 0, down)
        self.Q.CGEventSetFlags(ev, 0)
        self.Q.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
        self._post(ev)

    def scroll(self, dy, dx=0, x=None, y=None):
        ev = self.Q.CGEventCreateScrollWheelEvent(self.source, self.Q.kCGScrollEventUnitLine, 2, int(dy), int(dx))
        if x is not None and y is not None:
            self.Q.CGEventSetLocation(ev, (x, y))
        self._post(ev)

    def cursor(self) -> tuple[float, float]:
        loc = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return float(loc.x), float(loc.y)

    def warp(self, x: float, y: float):
        self.Q.CGWarpMouseCursorPosition((x, y))
        self.Q.CGAssociateMouseAndMouseCursorPosition(True)

    def sleep(self, s):
        time.sleep(s)


# CGEventField numbers (CGEventTypes.h); pyobjc exposes them too, these are fallbacks.
FIELD_WINDOW_UNDER_POINTER = 91
FIELD_WINDOW_THAT_CAN_HANDLE = 92


class PidBackend(QuartzBackend):
    """Background: events from a PRIVATE event source, flags always set explicitly, posted
    with CGEventPostToPid to one process. The real cursor does not move and focus does not
    change. Mouse events carry the target window id in the window-under-pointer fields."""

    def __init__(self, pid: int, window_id: int | None = None, Quartz=None):
        self.pid = int(pid)
        self.window_id = int(window_id) if window_id else None
        super().__init__(Quartz)

    def _make_source(self):
        return self.Q.CGEventSourceCreate(self.Q.kCGEventSourceStatePrivate)

    def _post(self, ev):
        tag_own(ev, self.Q)
        self.Q.CGEventPostToPid(self.pid, ev)

    def to_pid(self, pid, window_id=None):
        return PidBackend(pid, window_id, Quartz=self.Q)

    def _mouse_event(self, kind, x, y, button, clicks, flags):
        ev = super()._mouse_event(kind, x, y, button, clicks, flags)
        if self.window_id:
            Q = self.Q
            for name, num in (("kCGMouseEventWindowUnderMousePointer", FIELD_WINDOW_UNDER_POINTER),
                              ("kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent",
                               FIELD_WINDOW_THAT_CAN_HANDLE)):
                Q.CGEventSetIntegerValueField(ev, getattr(Q, name, num), self.window_id)
        return ev

    def warp(self, x, y):
        raise RuntimeError("PidBackend never moves the real cursor.")


_backend = None


def get_backend():
    global _backend
    if _backend is None:
        _backend = RecordingBackend() if os.environ.get("T3CU_DRY_RUN") == "1" else QuartzBackend()
    return _backend


def set_backend(b) -> None:
    global _backend
    _backend = b


def backend_for(mode: str, pid: int | None = None, window_id: int | None = None):
    """'background' -> the base backend bound to `pid` (CGEventPostToPid, private source);
    'foreground' -> the base backend itself (HID tap, v1 behaviour)."""
    base = get_backend()
    if mode == "background":
        if not pid:
            raise ValueError("Background mode needs a target app (pid).")
        return base.to_pid(pid, window_id)
    if mode == "foreground":
        return base
    raise ValueError("mode must be 'background' or 'foreground'.")


# --- telling our own events from the human's, by SOURCE ---------------------------------------
# Every event this server posts carries OWN_EVENT_TAG in its kCGEventSourceUserData field (unique
# per server process). A listen-only event tap counts every key/mouse/scroll event that does NOT
# carry the tag: that is the human (or another program), never us. No time windows: a human event
# between two of our events is counted however close together they are.

FIELD_SOURCE_USER_DATA = 42  # kCGEventSourceUserData
OWN_EVENT_TAG = (0x74336375 << 24) | (os.getpid() & 0xFFFFFF)  # 't3cu' + pid
# key down/up, flags changed, mouse down/up/moved/dragged (all buttons), scroll
HUMAN_EVENT_TYPES = (1, 2, 3, 4, 5, 6, 7, 10, 11, 12, 22, 25, 26, 27)
TAP_DISABLED_TYPES = (0xFFFFFFFE, 0xFFFFFFFF)  # kCGEventTapDisabledByTimeout / ByUserInput


def tag_own(ev, Q) -> None:
    Q.CGEventSetIntegerValueField(ev, getattr(Q, "kCGEventSourceUserData", FIELD_SOURCE_USER_DATA),
                                  OWN_EVENT_TAG)


class HumanInputMonitor:
    """Counts input events that are not ours. `observe(type, user_data)` is the whole decision
    (the tap callback calls it; tests call it directly). `gaps` counts times macOS disabled the
    tap: events may have been missed then, so a check spanning a gap can't vouch for the human."""

    def __init__(self):
        self.human = 0
        self.own = 0
        self.gaps = 0
        self.last_human = None
        self._lock = threading.Lock()

    def observe(self, etype: int, user_data: int) -> None:
        with self._lock:
            if etype in TAP_DISABLED_TYPES:
                self.gaps += 1
            elif etype not in HUMAN_EVENT_TYPES:
                return
            elif user_data == OWN_EVENT_TAG:
                self.own += 1
            else:
                self.human += 1
                self.last_human = time.monotonic()

    def mark(self) -> dict:
        with self._lock:
            return {"human": self.human, "gaps": self.gaps}

    def since(self, mark: dict):
        """True: a human event since `mark`; False: none; None: the tap was off for a while."""
        with self._lock:
            if self.human > mark["human"]:
                return True
            if self.gaps > mark["gaps"]:
                return None
            return False


class QuartzInputMonitor(HumanInputMonitor):
    """The live tap: listen-only, at the session tap, on its own run-loop thread. `start()`
    returns False (and the server falls back to the idle clock) when macOS won't give us one."""

    def __init__(self, Quartz=None):
        super().__init__()
        if Quartz is None:
            import Quartz
        self.Q = Quartz
        self._tap = None

    def _callback(self, proxy, etype, ev, refcon):
        Q = self.Q
        if etype in TAP_DISABLED_TYPES and self._tap is not None:
            Q.CGEventTapEnable(self._tap, True)
        try:
            ud = Q.CGEventGetIntegerValueField(ev, getattr(Q, "kCGEventSourceUserData", FIELD_SOURCE_USER_DATA))
        except Exception:
            ud = 0
        self.observe(int(etype), int(ud or 0))
        return ev

    def start(self, timeout: float = 1.0) -> bool:
        Q = self.Q
        pre = getattr(Q, "CGPreflightListenEventAccess", None)
        if pre is not None and not pre():
            return False  # no Input Monitoring: keys would be filtered out of the tap silently
        mask = 0
        for t in HUMAN_EVENT_TYPES:
            mask |= 1 << t
        ready = threading.Event()

        def run():
            try:
                tap = Q.CGEventTapCreate(Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap,
                                         Q.kCGEventTapOptionListenOnly, mask, self._callback, None)
                if not tap:
                    return
                src = Q.CFMachPortCreateRunLoopSource(None, tap, 0)
                Q.CFRunLoopAddSource(Q.CFRunLoopGetCurrent(), src, Q.kCFRunLoopCommonModes)
                self._tap = tap  # before enabling: the callback re-enables a disabled tap through it
                Q.CGEventTapEnable(tap, True)
            except Exception:
                self._tap = None
                return
            finally:
                ready.set()  # a thread that fails or raises never makes start() wait the timeout
            Q.CFRunLoopRun()

        threading.Thread(target=run, name="t3cu-input-monitor", daemon=True).start()
        ready.wait(timeout)
        return self._tap is not None


_secure_input_fn = None
_secure_input_tried = False


def secure_input_on() -> bool:
    """macOS Secure Input (IsSecureEventInputEnabled): while on, event taps get no keyboard
    events. False when unknown or in dry run."""
    global _secure_input_fn, _secure_input_tried
    if os.environ.get("T3CU_DRY_RUN") == "1":
        return False
    if not _secure_input_tried:
        _secure_input_tried = True
        try:
            import ctypes
            carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
            carbon.IsSecureEventInputEnabled.restype = ctypes.c_bool
            _secure_input_fn = carbon.IsSecureEventInputEnabled
        except Exception:
            _secure_input_fn = None
    if _secure_input_fn is None:
        return False
    try:
        return bool(_secure_input_fn())
    except Exception:
        return False


_monitor = None
_monitor_tried = False


def input_monitor():
    """The process-wide human-input monitor, started on first use; None when unavailable
    (dry run, no permission, tap refused). Callers then fall back to the idle clock."""
    global _monitor, _monitor_tried
    if _monitor_tried:
        return _monitor
    _monitor_tried = True
    if os.environ.get("T3CU_DRY_RUN") == "1" or os.environ.get("T3CU_INPUT_MONITOR") == "0":
        return None
    try:
        m = QuartzInputMonitor()
        _monitor = m if m.start() else None
    except Exception:
        _monitor = None
    return _monitor


def set_input_monitor(m) -> None:
    global _monitor, _monitor_tried
    _monitor, _monitor_tried = m, True


def idle_seconds() -> float:
    """Seconds since the last user input event (keyboard or mouse) in the login session."""
    import Quartz
    return float(Quartz.CGEventSourceSecondsSinceLastEventType(
        Quartz.kCGEventSourceStateCombinedSessionState, Quartz.kCGAnyInputEventType))


def wait_for_idle(min_idle: float = 3.0, max_wait: float = 30.0, idle_fn=None,
                  sleep_fn=time.sleep, now_fn=time.monotonic, poll: float = 0.25) -> dict:
    """Block until the user has been idle >= min_idle seconds, or max_wait passes.

    Returns {"idle": bool, "waited": seconds, "idle_seconds": last reading}. Raises only what
    `sleep_fn` raises (the server's checks the kill switch); the caller decides what to do when
    idle is False.
    """
    idle_fn = idle_fn or idle_seconds
    start = now_fn()
    while True:
        idle = idle_fn()
        waited = now_fn() - start
        if idle >= min_idle:
            return {"idle": True, "waited": round(waited, 2), "idle_seconds": round(idle, 2)}
        if waited >= max_wait:
            return {"idle": False, "waited": round(waited, 2), "idle_seconds": round(idle, 2)}
        # sleep just long enough for the idle clock to reach min_idle, capped
        sleep_fn(max(poll, min(min_idle - idle, max_wait - waited, 1.0)))


# --- high-level actions (global points) -------------------------------------------------

def _pacing_env(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name, default))
    except ValueError:
        v = default
    return max(0.005, min(v, 0.2))


def click_move_sleep() -> float:
    """move->down (and scroll move->wheel) gap in seconds (T3CU_CLICK_MOVE_SLEEP, default 0.05)."""
    return _pacing_env("T3CU_CLICK_MOVE_SLEEP", 0.05)


def click_hold_sleep() -> float:
    """down->up and inter-click gap in seconds (T3CU_CLICK_HOLD, default 0.03)."""
    return _pacing_env("T3CU_CLICK_HOLD", 0.03)


def key_sleep() -> float:
    """Inter-event pacing sleep inside key() in seconds (T3CU_KEY_SLEEP, default 0.03)."""
    return _pacing_env("T3CU_KEY_SLEEP", 0.03)


def move(x: float, y: float, backend=None) -> None:
    (backend or get_backend()).mouse("move", x, y)


def click(x: float, y: float, button: str = "left", count: int = 1, modifiers=None, backend=None) -> None:
    if button not in BUTTONS:
        raise ValueError("button must be left, right or middle")
    if count not in (1, 2, 3):
        raise ValueError("count must be 1, 2 or 3")
    b = backend or get_backend()
    mods = normalize_modifiers(modifiers)
    flags = mod_flags(mods)
    move_pace = click_move_sleep()
    hold_pace = click_hold_sleep()
    for m in mods:  # press modifier keys so apps that read key state also see them
        b.key(KEYCODES_MOD[m], True, flags)
    b.mouse("move", x, y, flags=flags)
    b.sleep(move_pace)
    for c in range(1, count + 1):
        b.mouse("down", x, y, button, clicks=c, flags=flags)
        b.sleep(hold_pace)
        b.mouse("up", x, y, button, clicks=c, flags=flags)
        if c < count or mods:
            b.sleep(hold_pace)
    for m in reversed(mods):
        b.key(KEYCODES_MOD[m], False, 0)


KEYCODES_MOD = {"cmd": 55, "shift": 56, "alt": 58, "ctrl": 59, "fn": 63}


def drag(x1, y1, x2, y2, steps: int = 30, hold: float = 0.15, button: str = "left", modifiers=None,
         backend=None) -> None:
    if button not in BUTTONS:  # before any event: a bad button must not leave a modifier held
        raise ValueError("button must be left, right or middle")
    b = backend or get_backend()
    steps = max(1, min(int(steps), 500))
    mods = normalize_modifiers(modifiers)
    flags = mod_flags(mods)
    for m in mods:
        b.key(KEYCODES_MOD[m], True, flags)
    b.mouse("move", x1, y1, flags=flags)
    b.sleep(0.05)
    b.mouse("down", x1, y1, button, flags=flags)
    b.sleep(hold)
    for i in range(1, steps + 1):
        b.mouse("drag", x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps, button, flags=flags)
        b.sleep(0.015)
    b.sleep(hold)
    b.mouse("up", x2, y2, button, flags=flags)
    for m in reversed(mods):
        b.key(KEYCODES_MOD[m], False, 0)


def scroll(x: float, y: float, dy: int, dx: int = 0, backend=None) -> None:
    b = backend or get_backend()
    b.mouse("move", x, y)
    b.sleep(click_move_sleep())
    b.scroll(int(dy), int(dx), x=x, y=y)  # location set on the event: pid delivery has no cursor


def key(combo: str, repeat: int = 1, backend=None) -> dict:
    code, mods, name = parse_combo(combo)
    b = backend or get_backend()
    flags = mod_flags(mods)
    pace = key_sleep()
    n = max(1, min(int(repeat), 100))
    for i in range(n):
        b.key(code, True, flags)
        b.sleep(pace)
        b.key(code, False, flags)
        if i < n - 1:
            b.sleep(pace)
    return {"keycode": code, "modifiers": mods, "key": name}


def type_text(text: str, interval: float = 0.01, backend=None) -> None:
    b = backend or get_backend()
    for ch in text:
        if ch == "\n":
            b.key(KEYCODES["return"], True, 0)
            b.key(KEYCODES["return"], False, 0)
        elif ch == "\t":
            b.key(KEYCODES["tab"], True, 0)
            b.key(KEYCODES["tab"], False, 0)
        else:
            b.unicode(ch, True)
            b.unicode(ch, False)
        b.sleep(interval)
