"""Ghost cursor: the agent's own visible pointer, drawn in a click-through overlay.

Two halves in one module:

- `GhostClient` (used by the server): lazily starts `python -m t3cu.ghost` as a child
  process and sends it JSON lines on stdin: {"op":"move","x":..,"y":..},
  {"op":"click","x":..,"y":..,"button":"left"}, {"op":"hide"}. Coordinates are GLOBAL
  Quartz points (origin top-left of the main display, y down). If the helper can't start
  or dies, the client turns itself off and input keeps working; `status()` says why.
- `main()` (the helper process): an accessory NSApplication (no Dock icon, never
  activates) with one borderless, transparent, click-through window per display at
  status-window level, on every Space. It draws an arrow in the model's color (colors.py) plus the owner's name,
  glides (~200 ms ease) to each point, ripples on click, and fades after 20 s idle.
  It exits when stdin closes (the server went away).

`python -m t3cu.ghost --check` builds the app and windows WITHOUT showing them and exits
0 with "ok" (safe self-test). Disable the ghost entirely with T3CU_GHOST=0.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time

from . import colors, safety

GLIDE_S = 0.2      # animation time to a new point
BATCH_GLIDE_S = 0.08  # shorter glide inside a batch (ripple stays)
RIPPLE_S = 0.45    # click ripple duration
IDLE_FADE_S = 20.0  # fade out after this long without a message
FADE_S = 0.6
LABEL_MAX = 60     # characters of the state label under the name
OWNER_MAX = 48     # characters of the owner name on the pointer


# --- pure helpers (unit-tested) ----------------------------------------------------------

def color_for(owner: str) -> tuple[float, float, float]:
    """The owner's model-family color (colors.py), the same one its menu-bar pill uses."""
    return colors.rgb(colors.model_color(owner))


def ease(t: float) -> float:
    """easeInOutCubic on [0, 1]."""
    t = max(0.0, min(1.0, t))
    return 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def lerp_point(a: tuple[float, float], b: tuple[float, float], t: float) -> tuple[float, float]:
    k = ease(t)
    return a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k


def needs_redraw(animating: bool, ripples: int, alpha: float, drawn_alpha: float | None) -> bool:
    """The 60 Hz ticker repaints only while something moves: a glide, a ripple, a fade step,
    or one last frame after the pointer hid. Idle and hidden costs nothing. Pure."""
    return animating or ripples > 0 or drawn_alpha is None or abs(alpha - drawn_alpha) > 1e-3


def parse_message(line: str) -> dict | None:
    """Validate one IPC line. Returns the message or None if it is not usable."""
    try:
        m = json.loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(m, dict):
        return None
    op = m.get("op")
    if op in ("move", "click"):
        try:
            m["x"], m["y"] = float(m["x"]), float(m["y"])
        except (KeyError, TypeError, ValueError):
            return None
        if "glide_s" in m and m["glide_s"] is not None:
            try:
                m["glide_s"] = max(0.0, min(float(m["glide_s"]), 1.0))
            except (TypeError, ValueError):
                m.pop("glide_s", None)
        return m
    if op == "label":
        t = m.get("text")
        m["text"] = (" ".join(t.split())[:LABEL_MAX]) if isinstance(t, str) else ""
        return m
    if op == "owner":
        n = m.get("name")
        if not isinstance(n, str) or not " ".join(n.split()):
            return None
        m["name"] = " ".join(n.split())[:OWNER_MAX]
        return m
    if op in ("hide", "ping", "quit"):
        return m
    return None


class GhostState:
    """What the overlay shows, with no AppKit: position and glide, click ripples, idle fade.
    The helper feeds it IPC messages (`handle`) and asks it each 60 Hz tick whether to repaint
    (`tick`). Times are time.monotonic() seconds. Pure, so it is unit-tested."""

    def __init__(self):
        self.pos: tuple[float, float] | None = None
        self.glide_from = self.glide_to = None
        self.glide_s = GLIDE_S
        self.t0 = 0.0
        self.ripples: list[tuple[float, float, float]] = []  # (x, y, start), global Quartz points
        self.last_msg = 0.0
        self.alpha = 0.0
        self.drawn_alpha: float | None = 0.0
        self.label = ""  # short state under the name ("waiting for you to go idle…"); "" = none
        self.owner: str | None = None  # set by an "owner" message: the name (and color) drawn
        self.quit = False

    def handle(self, m: dict, now: float) -> bool:
        """Apply one message. Returns True when the windows must be shown."""
        self.last_msg = now
        op = m["op"]
        if op == "quit":
            self.quit = True
        elif op == "owner":
            self.owner = m["name"]
            self.drawn_alpha = None  # repaint with the new name and color
        elif op == "label":
            self.label = m.get("text") or ""
            self.drawn_alpha = None  # repaint with the new label
            if self.pos is not None and self.label:
                self.alpha = 1.0
                return True
        elif op == "hide":
            self.alpha = 0.0
            self.drawn_alpha = None  # force one repaint to clear it
        elif op in ("move", "click"):
            self.label = (m.get("label") or "")[:LABEL_MAX] if isinstance(m.get("label"), str) else ""
            target = (m["x"], m["y"])
            gs = m.get("glide_s")
            self.glide_s = max(0.0, min(float(gs), 1.0)) if gs is not None else GLIDE_S
            self.glide_from, self.glide_to, self.t0 = self.pos or target, target, now
            if self.pos is None:
                self.pos = target
            self.alpha = 1.0
            if op == "click":
                self.ripples.append((target[0], target[1], now + self.glide_s))  # ripple when the glide lands
            return True
        return False

    def tick(self, now: float) -> bool:
        """Advance the glide, drop finished ripples, fade after IDLE_FADE_S. True = repaint."""
        moving = self.glide_to is not None  # includes the frame that lands the glide
        if moving:
            k = 1.0 if self.glide_s <= 0 else (now - self.t0) / self.glide_s
            self.pos = lerp_point(self.glide_from, self.glide_to, k)
            if k >= 1:
                self.glide_from = self.glide_to = None
        self.ripples = [rp for rp in self.ripples if now - rp[2] <= RIPPLE_S]
        idle = now - self.last_msg
        if idle > IDLE_FADE_S and self.alpha > 0:
            self.alpha = max(0.0, 1.0 - (idle - IDLE_FADE_S) / FADE_S)
        if needs_redraw(moving, len(self.ripples), self.alpha, self.drawn_alpha):
            self.drawn_alpha = self.alpha
            return True
        return False


# --- client (server side) ----------------------------------------------------------------

def enabled_by_env() -> bool:
    return os.environ.get("T3CU_GHOST", "1").strip().lower() not in ("0", "false", "off", "no")


class GhostClient:
    """Talks to one ghost helper process. Never raises into the caller.

    A helper that exits (or whose pipe breaks) is restarted on a later pointer action, after
    RESTART_BACKOFF_S, at most MAX_RESTARTS times; then the pointer stays off for the session.
    An exit with DISPLAY_CHANGED_EXIT (the helper saw the displays change and quit so a fresh
    one reads the new geometry) never uses up that budget."""

    MAX_RESTARTS = 3
    RESTART_BACKOFF_S = 3.0
    DISPLAY_CHANGED_EXIT = 75

    def __init__(self, owner: str | None = None, popen=subprocess.Popen, python: str | None = None,
                 clock=time.monotonic):
        self.owner = owner or safety.owner()  # the same name the lock and the pill show
        self._clock = clock
        self.shown_at: float | None = None  # last move/click; None after hide
        self._popen = popen
        self._python = python or sys.executable
        self.proc = None
        self.off_reason: str | None = None if enabled_by_env() else "disabled (T3CU_GHOST=0)"
        if self.off_reason is None and popen is subprocess.Popen and os.environ.get("T3CU_DRY_RUN") == "1":
            self.off_reason = "disabled in dry-run mode"  # tests never show the real overlay
        self.sent: list[dict] = []
        self._lock = threading.Lock()
        self._restarts = 0
        self._next_try = 0.0
        self._last_exit: str | None = None
        self._last_point: tuple[float, float] | None = None
        self._arrive_at: float = 0.0

    def _lost(self, why: str, code=None) -> None:
        """The helper is gone (exited, or its pipe broke): drop it and schedule a restart after
        the backoff, or switch the pointer off for good once the restart budget is spent."""
        proc, self.proc = self.proc, None
        self._last_exit = why
        self._last_point = None
        self._arrive_at = 0.0
        with contextlib.suppress(Exception):
            proc.stdin.close()
        if code is None and proc is not None:
            with contextlib.suppress(Exception):
                code = proc.poll()
        if code != self.DISPLAY_CHANGED_EXIT:
            self._restarts += 1
        if self._restarts > self.MAX_RESTARTS:
            self.off_reason = f"helper exited {self._restarts} times (last: {why})"
        else:
            self._next_try = self._clock() + self.RESTART_BACKOFF_S

    def _start(self) -> bool:
        if self.off_reason:
            return False
        if self.proc is not None and self.proc.poll() is None:
            return True
        if self.proc is not None:  # it died
            code = self.proc.returncode
            self._lost(f"code {code}", code)
            return False
        if self._clock() < self._next_try:
            return False
        try:
            env = dict(os.environ)
            src = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
            self.proc = self._popen([self._python, "-m", "t3cu.ghost", "--owner", self.owner],
                                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=env, close_fds=True)
        except Exception as e:
            self.off_reason = f"helper failed to start: {e}"
            self.proc = None
            return False
        return True

    def send(self, op: str, **kw) -> bool:
        with self._lock:
            if not self._start():
                return False
            payload = {"op": op, **kw}
            msg = json.dumps(payload, separators=(",", ":")) + "\n"
            try:
                self.proc.stdin.write(msg.encode())
                self.proc.stdin.flush()
            except Exception as e:
                self._lost(f"pipe broken: {e}")
                return False
            self.sent.append(payload)
            if len(self.sent) > 200:
                del self.sent[:-200]
            if op in ("move", "click"):
                now = self._clock()
                pt = (payload.get("x"), payload.get("y"))
                gs = payload.get("glide_s")
                dur = max(0.0, min(float(gs), 1.0)) if gs is not None else GLIDE_S
                already_there = (
                    self._last_point == pt
                    and self.shown_at is not None
                    and (now - self.shown_at) < IDLE_FADE_S
                )
                if not already_there:
                    self._last_point = pt
                    if op == "move" and gs is not None and dur > 0:
                        # Batch moves must budget for the helper's timer and display refresh.
                        # The first point appears without a glide, but AppKit must start first.
                        # This is a timing allowance, not confirmation from the display.
                        dur = max(dur + 0.050, 0.300 if self._arrive_at == 0 else 0.0)
                    self._arrive_at = now + dur
                self.shown_at = now
            elif op == "hide":
                self.shown_at = None
                self._last_point = None
                self._arrive_at = 0.0
            return True

    def glide_remaining(self) -> float:
        """Seconds remaining until the ghost pointer reaches its last target point."""
        if self._arrive_at <= 0.0:
            return 0.0
        return max(0.0, self._arrive_at - self._clock())

    def move(self, x: float, y: float, label: str = "", glide_s: float | None = None) -> bool:
        kw = {}
        if label:
            kw["label"] = label
        if glide_s is not None:
            kw["glide_s"] = round(max(0.0, min(float(glide_s), 1.0)), 3)
        return self.send("move", x=round(float(x), 1), y=round(float(y), 1), **kw)

    def label(self, text: str) -> bool:
        """Show a short state under the agent's name ('' clears it). Never starts the helper:
        with no pointer on screen there is nothing to label."""
        with self._lock:
            running = self.proc is not None and self.proc.poll() is None
        return self.send("label", text=text) if running else False

    def set_owner(self, name: str | None) -> bool:
        """The owner changed (the thread switched model): relabel and recolor the pointer now.
        A helper not yet started just picks the new name up when it starts."""
        name = " ".join((name or "").split())[:OWNER_MAX]
        if not name or name == self.owner:
            return False
        self.owner = name
        with self._lock:
            running = self.proc is not None and self.proc.poll() is None
        return self.send("owner", name=name) if running else False

    def click(self, x: float, y: float, button: str = "left", glide_s: float | None = None) -> bool:
        kw = {}
        if glide_s is not None:
            kw["glide_s"] = round(max(0.0, min(float(glide_s), 1.0)), 3)
        return self.send("click", x=round(float(x), 1), y=round(float(y), 1), button=button, **kw)

    def hide(self) -> bool:
        """Hide the pointer. With no helper running there is nothing on screen to hide, so this
        never starts one (a pointer-free session's unlock stays idle)."""
        with self._lock:
            running = self.proc is not None and self.proc.poll() is None
            if not running:
                self.shown_at = None
                return False
        return self.send("hide")

    def status(self) -> str:
        if self.off_reason:
            return f"off: {self.off_reason}"
        if self.proc is not None:
            code = self.proc.poll()
            if code is None:
                # The helper outlives what it draws: hide (unlock) and the idle fade clear the pointer
                # while the process keeps running, so "on" means the pointer is on screen now.
                if self.shown_at is not None and self._clock() - self.shown_at < IDLE_FADE_S + FADE_S:
                    return f"on ({self.owner})"
                why = "faded after idle" if self.shown_at is not None else "hidden"
                return f"{why} ({self.owner}; shows again on the next pointer action)"
            return f"helper exited (code {code}); restarts on the next pointer action"
        if self._last_exit:
            return f"helper exited ({self._last_exit}); restarts on the next pointer action"
        return "idle (starts on first pointer action)"

    def close(self):
        if self.proc is not None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None


# --- helper process (AppKit) -------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    check = "--check" in argv
    owner = "agent"
    if "--owner" in argv:
        i = argv.index("--owner")
        if i + 1 < len(argv):
            owner = argv[i + 1]

    import AppKit
    from Foundation import NSObject, NSTimer
    from PyObjCTools import AppHelper

    app = AppKit.NSApplication.sharedApplication()
    # Accessory: no Dock icon, no menu bar, and we never call activate.
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)

    white = AppKit.NSColor.whiteColor()

    state = GhostState()
    state.last_msg = time.monotonic()
    shown = {"visible": False}

    class GhostView(AppKit.NSView):
        def isFlipped(self):
            return True  # view y grows down, like Quartz global coordinates

        def hitTest_(self, point):
            return None  # never take a click

        def drawRect_(self, rect):
            pos = state.pos
            if pos is None or state.alpha <= 0.001:
                return
            origin = self.window().frame().origin
            # this window's top-left in Quartz global points
            wx = origin.x
            wy = primary_h - (origin.y + self.window().frame().size.height)
            a = state.alpha
            now = time.monotonic()
            label_text = state.owner or owner  # an "owner" message relabels and recolors live
            r, g, b = color_for(label_text)
            fill = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, 1.0)
            for (rx, ry, t0) in state.ripples:
                k = (now - t0) / RIPPLE_S
                if 0 <= k <= 1:
                    rad = 6 + 22 * k
                    c = AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, (1 - k) * 0.9 * a)
                    c.setStroke()
                    p = AppKit.NSBezierPath.bezierPathWithOvalInRect_(
                        ((rx - wx - rad, ry - wy - rad), (2 * rad, 2 * rad)))
                    p.setLineWidth_(3.0)
                    p.stroke()
            x, y = pos[0] - wx, pos[1] - wy
            arrow = AppKit.NSBezierPath.bezierPath()
            pts = [(0, 0), (0, 21), (5.5, 16), (9.5, 25), (13, 23.5), (9, 15), (16, 15)]
            arrow.moveToPoint_((x + pts[0][0], y + pts[0][1]))
            for px, py in pts[1:]:
                arrow.lineToPoint_((x + px, y + py))
            arrow.closePath()
            fill.colorWithAlphaComponent_(a).setFill()
            white.colorWithAlphaComponent_(a).setStroke()
            arrow.setLineWidth_(1.6)
            arrow.fill()
            arrow.stroke()
            attrs = {
                AppKit.NSFontAttributeName: AppKit.NSFont.boldSystemFontOfSize_(11),
                AppKit.NSForegroundColorAttributeName: white.colorWithAlphaComponent_(a),
            }
            s = AppKit.NSAttributedString.alloc().initWithString_attributes_(label_text, attrs)
            sz = s.size()
            bx, by = x + 16, y + 22
            pill = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                ((bx, by), (sz.width + 12, sz.height + 4)), 8, 8)
            fill.colorWithAlphaComponent_(0.92 * a).setFill()
            pill.fill()
            s.drawAtPoint_((bx + 6, by + 2))
            if state.label:
                la = {AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_(10),
                      AppKit.NSForegroundColorAttributeName: white.colorWithAlphaComponent_(a)}
                ls = AppKit.NSAttributedString.alloc().initWithString_attributes_(state.label, la)
                lz = ls.size()
                ly = by + sz.height + 7
                lp = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                    ((bx, ly), (lz.width + 12, lz.height + 4)), 7, 7)
                AppKit.NSColor.colorWithCalibratedWhite_alpha_(0.12, 0.85 * a).setFill()
                lp.fill()
                ls.drawAtPoint_((bx + 6, ly + 2))

    def screen_frames():
        return [tuple(round(float(v), 1) for v in (f.origin.x, f.origin.y, f.size.width, f.size.height))
                for f in (sc.frame() for sc in (AppKit.NSScreen.screens() or ()))]

    screens = list(AppKit.NSScreen.screens() or ())
    if not screens:  # no display yet (lid closed, hotplug in progress): let the server retry
        return GhostClient.DISPLAY_CHANGED_EXIT
    primary_h = screens[0].frame().size.height
    frames_at_start = screen_frames()
    windows = []
    behavior = (AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                | AppKit.NSWindowCollectionBehaviorStationary
                | AppKit.NSWindowCollectionBehaviorIgnoresCycle
                | getattr(AppKit, "NSWindowCollectionBehaviorFullScreenAuxiliary", 0))
    for sc in screens:
        w = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            sc.frame(), AppKit.NSWindowStyleMaskBorderless, AppKit.NSBackingStoreBuffered, False)
        w.setOpaque_(False)
        w.setBackgroundColor_(AppKit.NSColor.clearColor())
        w.setHasShadow_(False)
        w.setIgnoresMouseEvents_(True)
        w.setLevel_(AppKit.NSStatusWindowLevel)
        w.setCollectionBehavior_(behavior)
        w.setReleasedWhenClosed_(False)
        w.setSharingType_(AppKit.NSWindowSharingNone)  # keep the ghost out of agents' screenshots
        v = GhostView.alloc().initWithFrame_(((0, 0), sc.frame().size))
        w.setContentView_(v)
        windows.append(w)

    if check:
        rows = [{"display": i + 1, "ignores_mouse_events": bool(w.ignoresMouseEvents()),
                 "can_become_key": bool(w.canBecomeKeyWindow()), "can_become_main": bool(w.canBecomeMainWindow()),
                 "visible": bool(w.isVisible()), "sharing_type": int(w.sharingType()),
                 "level": int(w.level())} for i, w in enumerate(windows)]
        ok = all(r["ignores_mouse_events"] and not r["can_become_key"] and not r["can_become_main"]
                 and not r["visible"] and r["sharing_type"] == int(AppKit.NSWindowSharingNone) for r in rows)
        print("ok" if ok else "bad", json.dumps({"windows": rows, "color": color_for(owner)}))
        return 0 if ok else 1

    def handle(m: dict):
        if state.handle(m, time.monotonic()) and not shown["visible"]:
            for w in windows:
                w.orderFrontRegardless()  # shows without activating the app or taking key
            shown["visible"] = True
        if state.quit:
            AppKit.NSApp().terminate_(None)

    def redraw():
        for w in windows:
            w.contentView().setNeedsDisplay_(True)

    class Ticker(NSObject):
        def tick_(self, _timer):
            if state.tick(time.monotonic()):
                redraw()

    ticker = Ticker.alloc().init()
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(1 / 60, ticker, b"tick:", None, True)

    class ScreenWatcher(NSObject):
        def screensChanged_(self, _note):
            # The overlay windows and primary_h were sized for the old layout: quit, and the
            # server's next pointer action starts a helper that reads the new one. Ignore
            # notifications that leave every display frame as it was (Dock or menu-bar changes).
            # os._exit, not AppHelper.stopEventLoop(): that ends in NSApp.terminate_, which exits
            # the process with code 0, so the server would count this against its restart budget.
            if screen_frames() != frames_at_start:
                os._exit(GhostClient.DISPLAY_CHANGED_EXIT)

    watcher = ScreenWatcher.alloc().init()
    AppKit.NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
        watcher, b"screensChanged:", AppKit.NSApplicationDidChangeScreenParametersNotification, None)

    def reader():
        for line in sys.stdin:
            m = parse_message(line)
            if m is not None:
                AppHelper.callAfter(handle, m)
        AppHelper.callAfter(AppHelper.stopEventLoop)  # stdin closed: server is gone

    threading.Thread(target=reader, daemon=True).start()
    AppHelper.runEventLoop(installInterrupt=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
