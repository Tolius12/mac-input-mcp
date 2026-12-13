"""Menu-bar indicator: shows when an agent is using the Mac, and when it is waiting or stalled.

Two halves, like ghost.py:

- pure functions (`agent_view`, `build_model`, `stale_paths`, `toggle_stop`, settings): read the
  status files the servers write (status.py), the lock file and the kill switch, and turn them
  into a menu model. Unit-tested, no AppKit.
- `main()`: an accessory NSApplication (no Dock icon, never activates itself) with one
  NSStatusItem. A timer polls the status folder twice a second, redraws the icon and title, and
  rebuilds the menu when it opens.

Run: `bin/t3cu-statusbar` (or `python3 -m t3cu.statusbar`). `--check` builds the model once,
prints it as JSON and exits without touching AppKit. `--once` builds the status item, runs one
tick and quits (live smoke test).
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from . import colors, safety, status, t3link

STALL_S = 20.0        # working/waiting with no heartbeat or no progress for this long: stalled
FLASH_S = 10.0        # stopped/refused shows for this long, then the agent reads as idle
CRASH_KEEP_S = 60.0   # a dead server's busy file stays (as stalled) this long, then is removed
POLL_S = 0.5

RANK = {"idle": 1, "working": 2, "waiting": 3, "refused": 4, "stopped": 4, "stalled": 5}

WAIT_TEXT = {
    "human_active": "waiting for you to go idle",
    "element": "waiting for a window or element",
    "timer": "pausing",
}

# Icon per display state: SF Symbol, plain-text fallback, tint, pulse.
ICONS = {
    "idle": ("cursorarrow", "◦", "dim", False),
    "working": ("cursorarrow.motionlines", "●", None, True),
    "waiting": ("pause.circle", "⏸", "amber", False),
    "stalled": ("exclamationmark.triangle", "⚠", "red", False),
    "stopped": ("hand.raised", "✋", "red", False),
    "refused": ("hand.raised", "✋", "amber", False),
    "killswitch": ("hand.raised.fill", "✋", "red", False),
}


def _alive(pid: int) -> bool:
    return safety._pid_alive(int(pid or 0))


def short_state(view: dict) -> str:
    d = view["display"]
    if d == "waiting":
        return WAIT_TEXT.get(view.get("wait_reason") or "", "waiting")
    if d == "stopped" and "human" in (view.get("reason") or "").lower():
        return "stopped — you used the Mac"
    return d


def fmt_age(s: float | None) -> str:
    if s is None:
        return ""
    s = max(0, int(s))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"


def agent_view(rec: dict, now: float, alive=_alive) -> dict | None:
    """What one status file means now. None: nothing to show (a dead idle server)."""
    raw = rec.get("state") if rec.get("state") in status.STATES else "idle"
    pid = rec.get("pid")
    upd = float(rec.get("updated_at") or 0)
    prog = float(rec.get("progress_at") or upd)
    started = float(rec.get("started_at") or upd)
    view = {"owner": rec.get("owner") or "?", "pid": pid, "state": raw, "display": raw,
            "detail": rec.get("detail") or "", "target_app": rec.get("target_app"),
            "wait_reason": rec.get("wait_reason"), "reason": rec.get("reason"),
            "actions": list(rec.get("actions") or [])[-status.MAX_ACTIONS:],
            "lock_held": bool(rec.get("lock_held")), "path": rec.get("_path"),
            "started_at": started, "updated_at": upd,
            "t3_thread_id": rec.get("t3_thread_id"), "t3_environment_id": rec.get("t3_environment_id")}
    if not alive(pid):
        if raw in ("working", "waiting") or rec.get("lock_held"):
            view.update(display="stalled", reason=f"server process {pid} died mid-action")
            view["short"] = short_state(view)
            return view
        return None
    if raw in ("working", "waiting"):
        hb, pr = now - upd, now - prog
        if hb > STALL_S:
            view.update(display="stalled", reason=f"no heartbeat for {fmt_age(hb)}")
        elif pr > STALL_S:
            view.update(display="stalled", reason=f"no progress for {fmt_age(pr)} ({raw})")
    elif raw in ("stopped", "refused") and now - started > FLASH_S:
        view["display"] = "idle"
    if view["lock_held"] and rec.get("lock_acquired_at"):
        view["held_for"] = now - float(rec["lock_acquired_at"])
    elif raw in ("working", "waiting"):
        view["held_for"] = now - started
    else:
        view["held_for"] = None
    view["short"] = short_state(view)
    return view


def stale_paths(records: list[dict], now: float, alive=_alive) -> list[str]:
    """Status files of dead servers to delete: idle ones at once, busy ones after CRASH_KEEP_S."""
    out = []
    for r in records:
        if alive(r.get("pid")) or not r.get("_path"):
            continue
        busy = r.get("state") in ("working", "waiting") or r.get("lock_held")
        if not busy or now - float(r.get("updated_at") or 0) > CRASH_KEEP_S:
            out.append(r["_path"])
    return out


def build_model(records: list[dict], lock: dict | None, stop_on: bool, now: float,
                alive=_alive, hide_idle: bool = False) -> dict:
    """The whole indicator: icon, title, visibility and menu sections. Pure."""
    agents = []
    for r in records:
        v = agent_view(r, now, alive)
        if v is not None:
            agents.append(v)
    pids = {a["pid"] for a in agents}
    if lock and lock.get("pid") not in pids:
        lpid = lock.get("pid")
        fresh = now - float(lock.get("refreshed_at") or 0) <= float(lock.get("ttl") or safety.DEFAULT_TTL)
        if fresh and alive(lpid):
            agents.append({"owner": lock.get("owner") or "?", "pid": lpid, "state": "idle", "display": "idle",
                           "short": "holds the screen lock", "detail": "no status file (older server?)",
                           "target_app": None, "actions": [], "lock_held": True, "reason": None,
                           "held_for": now - float(lock.get("acquired_at") or now)})
        elif fresh and now - float(lock.get("refreshed_at") or 0) <= CRASH_KEEP_S:
            # a dead holder's lock frees itself; show it as stalled only as long as a crash's status file
            agents.append({"owner": lock.get("owner") or "?", "pid": lpid, "state": "idle", "display": "stalled",
                           "short": "stalled", "reason": f"lock left by dead process {lpid} (frees itself)",
                           "detail": "", "target_app": None, "actions": [], "lock_held": True, "held_for": None})
    for a in agents:
        a["color"] = colors.pill_color(a["owner"], a["display"])
    agents.sort(key=lambda a: (-RANK.get(a["display"], 0), str(a["owner"])))
    busy = [a for a in agents if a["display"] != "idle"]
    top = pick_top(busy, lock) or (agents[0] if agents else None)
    if stop_on:
        icon, title = "killswitch", "agents stopped"
    elif top is None or top["display"] == "idle":
        icon, title = "idle", ""
    else:
        icon = top["display"]
        more = f" +{len(busy) - 1}" if len(busy) > 1 else ""
        title = f"{title_owner(top['owner'])}{more} · {icon}"
    symbol, fallback, tint, pulse = ICONS[icon]
    visible = not (hide_idle and not agents and not stop_on)
    return {"icon": icon, "symbol": symbol, "fallback": fallback, "tint": tint, "pulse": pulse,
            "title": title, "visible": visible, "agents": agents, "stop_on": stop_on, "top": top,
            "pill": pill_model(icon, top),
            "stop_item": "Resume agents" if stop_on else "Stop all agents",
            "tooltip": (top and f"{top['owner']}: {top['short']} — {top['detail']}".rstrip(" —")) or
                       "t3-computer-use: no agent running"}


TITLE_OWNER_MAX = 33  # the longest default owner: a 24-character model label + "·" + 8 thread characters


def title_owner(owner) -> str:
    """The owner as the menu-bar title shows it: one line, cut to TITLE_OWNER_MAX so a long
    T3CU_OWNER can't widen the item until macOS hides it. Menu rows and the tooltip keep the
    full name. Pure."""
    s = " ".join(str(owner or "?").split())
    return s if len(s) <= TITLE_OWNER_MAX else s[:TITLE_OWNER_MAX - 1].rstrip() + "…"


def pick_top(busy: list[dict], lock: dict | None) -> dict | None:
    """Which active agent the pill shows. A stalled agent first (it is the alarm), then the one
    holding the screen lock (it is the one actually driving), then the most recently started.
    Pure."""
    if not busy:
        return None
    stalled = [a for a in busy if a["display"] == "stalled"]
    if stalled:
        return max(stalled, key=lambda a: float(a.get("started_at") or 0))
    lpid = (lock or {}).get("pid")
    holders = [a for a in busy if a.get("lock_held") or (lpid is not None and a.get("pid") == lpid)]
    pool = holders or busy
    return max(pool, key=lambda a: (float(a.get("started_at") or 0), float(a.get("updated_at") or 0)))


def pill_model(icon: str, top: dict | None) -> dict:
    """How the menu-bar item is drawn. `show` False: no pill, just the dim template icon.
    Otherwise a filled rounded pill in `fill` with white symbol and text; `ring` an outline color
    (amber while waiting); `pulse` animates the fill's opacity. Pure."""
    if icon == "idle":
        return {"show": False, "fill": None, "ring": None, "pulse": False}
    if icon == "killswitch":
        return {"show": True, "fill": colors.OTHER, "ring": colors.STALLED, "pulse": False}
    fill = colors.pill_color(top["owner"] if top else "", icon)
    return {"show": True, "fill": fill, "ring": colors.AMBER if icon == "waiting" else None,
            "pulse": icon == "working"}


def pulse_alpha(phase: float) -> float:
    """Fill opacity for the working pulse; phase runs 0..2 and back to 0 (a triangle wave), so the
    fill breathes between 0.55 and 1.0 and the white text stays readable. Pure."""
    k = phase % 2.0
    k = k if k <= 1 else 2 - k
    return 0.55 + 0.45 * k


def menu_lines(agent: dict) -> list[str]:
    """The menu rows for one agent (all informational, disabled items)."""
    rows = [f"{agent['owner']} (pid {agent['pid']}) — {agent['short']}"]
    if agent.get("detail"):
        rows.append(f"    {agent['detail']}")
    if agent.get("target_app"):
        rows.append(f"    App: {agent['target_app']}")
    if agent.get("t3_thread_id"):
        rows.append(f"    T3 thread: {t3link.short_thread(agent['t3_thread_id'])}")
    if agent.get("reason") and agent["display"] in ("stalled", "stopped", "refused"):
        rows.append(f"    Why: {agent['reason']}")
    if agent.get("held_for") is not None:
        rows.append(f"    {'Lock held' if agent.get('lock_held') else 'Busy'} for {fmt_age(agent['held_for'])}")
    for a in reversed(agent.get("actions") or []):
        t = time.strftime("%H:%M:%S", time.localtime(float(a.get("time") or 0)))
        app = f" · {a['app']}" if a.get("app") else ""
        rows.append(f"    {t}  {a.get('tool')}{app} — {a.get('result')}")
    return rows


# --- kill switch and settings ---------------------------------------------------------------

def toggle_stop(home: Path | None = None) -> bool:
    """Create STOP if absent, remove it if present. Returns True when STOP is now on."""
    p = (home or safety.home()) / "STOP"
    if p.exists():
        p.unlink(missing_ok=True)
        return False
    p.write_text(f"created by the menu-bar indicator at {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    return True


def settings_path(home: Path | None = None) -> Path:
    return (home or safety.home()) / "statusbar.json"


def load_settings(home: Path | None = None) -> dict:
    try:
        d = json.loads(settings_path(home).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(d: dict, home: Path | None = None) -> None:
    """Atomic: a uniquely named 0600 temp file in the same folder, then os.replace."""
    safety.atomic_write_text(settings_path(home), json.dumps(d), ".statusbar.")


def snapshot(now: float | None = None, alive=_alive, clean: bool = True) -> dict:
    """Read everything from disk and build the model (removing dead servers' files)."""
    now = time.time() if now is None else now
    recs = status.read_all()
    if clean:
        for p in stale_paths(recs, now, alive):
            Path(p).unlink(missing_ok=True)
    lock = safety.read_lock()
    hide = bool(load_settings().get("hide_when_idle", False))
    return build_model(recs, lock, safety.stop_path().exists(), now, alive, hide_idle=hide)


# --- drawing (AppKit, thin: every decision is in pill_model / pulse_alpha above) --------------

PILL_MAX_H = 22.0   # menu bar minus ~4 pt; capped so the taller notch-display bar gets the same pill
PILL_PAD = 8.0
PILL_GAP = 4.0


def ns_color(AppKit, hex_color: str, alpha: float = 1.0):
    r, g, b = colors.rgb(hex_color)
    return AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(r, g, b, alpha)


def white_symbol(AppKit, name: str, size: float = 12.0):
    f = getattr(AppKit.NSImage, "imageWithSystemSymbolName_accessibilityDescription_", None)
    img = f(name, "t3-computer-use") if f else None
    if img is None:
        return None
    cfg = AppKit.NSImageSymbolConfiguration.configurationWithPointSize_weight_(size, AppKit.NSFontWeightSemibold)
    pal = getattr(AppKit.NSImageSymbolConfiguration, "configurationWithPaletteColors_", None)
    if pal is not None:
        cfg = cfg.configurationByApplyingConfiguration_(pal([AppKit.NSColor.whiteColor()]))
    return img.imageWithSymbolConfiguration_(cfg)


def pill_image(AppKit, m: dict, bar_h: float, alpha: float = 1.0):
    """The active-state item: a rounded pill in the model's color, white symbol and title, an
    optional ring. Explicit colors (not a template image), so it reads the same in light and dark
    menu bars."""
    p = m["pill"]
    h = max(16.0, min(PILL_MAX_H, bar_h - 4.0))
    font = AppKit.NSFont.systemFontOfSize_weight_(12.5, AppKit.NSFontWeightSemibold)
    white = AppKit.NSColor.whiteColor()
    text = AppKit.NSAttributedString.alloc().initWithString_attributes_(
        m["title"] or "", {AppKit.NSFontAttributeName: font, AppKit.NSForegroundColorAttributeName: white})
    sym = white_symbol(AppKit, m["symbol"])
    if sym is None:  # no SF Symbols: the plain-text glyph leads the title
        text = AppKit.NSAttributedString.alloc().initWithString_attributes_(
            f"{m['fallback']} {m['title']}".strip(),
            {AppKit.NSFontAttributeName: font, AppKit.NSForegroundColorAttributeName: white})
    tw, th = text.size().width, text.size().height
    sw, sh = (sym.size().width, sym.size().height) if sym is not None else (0.0, 0.0)
    w = PILL_PAD + sw + (PILL_GAP if sym is not None and tw else 0) + tw + PILL_PAD
    fill, ring = ns_color(AppKit, p["fill"], alpha), p["ring"] and ns_color(AppKit, p["ring"])

    def draw(rect):
        r = h / 2
        path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(((0, 0), (w, h)), r, r)
        fill.setFill()
        path.fill()
        if ring:
            inner = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                ((1, 1), (w - 2, h - 2)), r - 1, r - 1)
            inner.setLineWidth_(2.0)
            ring.setStroke()
            inner.stroke()
        x = PILL_PAD
        if sym is not None:
            sym.drawInRect_(((x, (h - sh) / 2), (sw, sh)))
            x += sw + PILL_GAP
        text.drawAtPoint_((x, (h - th) / 2))
        return True

    return AppKit.NSImage.imageWithSize_flipped_drawingHandler_((w, h), False, draw)


def dot_image(AppKit, hex_color: str, d: float = 9.0):
    def draw(rect):
        ns_color(AppKit, hex_color).setFill()
        AppKit.NSBezierPath.bezierPathWithOvalInRect_(((0.5, 0.5), (d - 1, d - 1))).fill()
        return True
    return AppKit.NSImage.imageWithSize_flipped_drawingHandler_((d, d), False, draw)


def render_preview(path: str, owners=("claude", "sol-edit", "neon-check", "demo")) -> str:
    """Draw every owner × state pill on a light and a dark menu-bar strip into one PNG (no status
    item, no window). For showing the design when the live item is hidden."""
    import AppKit
    AppKit.NSApplication.sharedApplication()
    now = time.time()
    states = [("working", {}), ("waiting", {"wait_reason": "human_active"}),
              ("stalled", {"state": "working", "updated_at": now - 30, "progress_at": now - 30}),
              ("stopped", {"reason": "the human used the Mac"})]
    rows = []
    for o in owners:
        row = [build_model([], None, False, now)]  # idle: no pill
        for st, extra in states:
            rec = {"owner": o, "pid": 1, "state": st, "started_at": now - 2, "updated_at": now,
                   "progress_at": now, "_path": "x"} | extra
            row.append(build_model([rec], None, False, now, alive=lambda _p: True))
        rows.append(row)
    rows.append([build_model([], None, True, now)])
    scale, bar_h, gap = 2, 24.0, 10.0
    imgs = [[pill_image(AppKit, m, bar_h) if m["pill"]["show"] else None for m in r] for r in rows]
    width = 20 + max(sum((i.size().width if i else 18) + gap for i in r) for r in imgs)
    height = 2 * (len(rows) * (bar_h + 6) + 10)
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, int(width * scale), int(height * scale), 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 0)
    rep.setSize_((width, height))
    ctx = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(ctx)
    half = height / 2
    for bi, (bg, fg) in enumerate([("#F2F2F2", "#1C1C1E"), ("#1E1E1E", "#F2F2F2")]):
        y0 = half * (1 - bi)  # light strip on top
        ns_color(AppKit, bg).setFill()
        AppKit.NSBezierPath.fillRect_(((0, y0), (width, half)))
        for ri, r in enumerate(imgs):
            y = y0 + half - 10 - (ri + 1) * (bar_h + 6)
            x = 10.0
            for i in r:
                if i is None:  # idle: the dim template arrow, tinted like the menu bar would
                    sym = white_symbol(AppKit, "cursorarrow")
                    a = AppKit.NSAttributedString.alloc().initWithString_attributes_(
                        "◦", {AppKit.NSForegroundColorAttributeName: ns_color(AppKit, fg, 0.45)})
                    if sym is not None:
                        tinted = AppKit.NSImage.imageWithSize_flipped_drawingHandler_(
                            sym.size(), False, lambda rc, s=sym: (s.drawInRect_(rc),
                            ns_color(AppKit, fg, 0.45).set(),
                            AppKit.NSRectFillUsingOperation(rc, AppKit.NSCompositingOperationSourceAtop), True)[-1])
                        tinted.drawAtPoint_fromRect_operation_fraction_(
                            (x, y + (bar_h - sym.size().height) / 2), AppKit.NSZeroRect,
                            AppKit.NSCompositingOperationSourceOver, 1.0)
                    else:
                        a.drawAtPoint_((x, y + 4))
                    x += 18 + gap
                else:
                    i.drawAtPoint_fromRect_operation_fraction_((x, y + (bar_h - i.size().height) / 2),
                                                              AppKit.NSZeroRect,
                                                              AppKit.NSCompositingOperationSourceOver, 1.0)
                    x += i.size().width + gap
    AppKit.NSGraphicsContext.restoreGraphicsState()
    rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(path, True)
    return path


# --- the app (AppKit) -----------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--check" in argv:
        m = snapshot(clean=False)
        print(json.dumps({k: v for k, v in m.items() if k != "agents"} |
                         {"agents": [{k: a.get(k) for k in ("owner", "pid", "display", "short", "detail")}
                                     for a in m["agents"]]}, default=str))
        return 0
    if "--render" in argv:
        i = argv.index("--render")
        print(render_preview(argv[i + 1] if i + 1 < len(argv) else "statusbar-preview.png"))
        return 0
    once = "--once" in argv

    import AppKit
    from Foundation import NSObject, NSTimer
    from PyObjCTools import AppHelper

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)  # no Dock icon, no activation

    def symbol_image(name):
        f = getattr(AppKit.NSImage, "imageWithSystemSymbolName_accessibilityDescription_", None)
        img = f(name, "t3-computer-use") if f else None
        if img is not None:
            img.setTemplate_(True)
        return img

    item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSVariableStatusItemLength)
    button = item.button()
    menu = AppKit.NSMenu.alloc().init()
    menu.setAutoenablesItems_(False)
    item.setMenu_(menu)
    cur = {"model": None, "phase": 0.0, "applied": None}

    class Controller(NSObject):
        def tick_(self, _t):
            try:
                m = snapshot()
            except Exception as e:  # a bad file must never kill the indicator
                m = build_model([], None, False, time.time())
                m["tooltip"] = f"t3-computer-use indicator error: {e}"
            cur["model"] = m
            apply(m)

        def pulse_(self, _t):
            m = cur["model"]
            if m and m["pill"]["pulse"]:
                cur["phase"] = (cur["phase"] + 0.1) % 2.0
                button.setImage_(pill_image(AppKit, m, bar_height(), pulse_alpha(cur["phase"])))

        def menuNeedsUpdate_(self, _menu):
            rebuild(cur["model"] or snapshot())

        def toggleStop_(self, _s):
            toggle_stop()
            self.tick_(None)

        def openLog_(self, _s):
            log = safety.home() / "actions.log"
            log.touch(exist_ok=True)
            AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.fileURLWithPath_(str(log)))

        def openThread_(self, sender):
            kind, url = list(sender.representedObject())
            if kind == "open":
                AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(url))
            else:
                pb = AppKit.NSPasteboard.generalPasteboard()
                pb.clearContents()
                pb.setString_forType_(url, AppKit.NSPasteboardTypeString)

        def toggleHide_(self, _s):
            d = load_settings()
            d["hide_when_idle"] = not d.get("hide_when_idle", False)
            save_settings(d)
            self.tick_(None)

        def quit_(self, _s):
            AppKit.NSApp().terminate_(None)

    def can_open(url):
        u = AppKit.NSURL.URLWithString_(url)
        return u is not None and AppKit.NSWorkspace.sharedWorkspace().URLForApplicationToOpenURL_(u) is not None

    ctl = Controller.alloc().init()
    menu.setDelegate_(ctl)

    def bar_height():
        h = float(button.bounds().size.height) if button.window() else 0.0
        return h if h > 0 else float(AppKit.NSStatusBar.systemStatusBar().thickness())

    def apply(m):
        bh = bar_height()
        p = m["pill"]
        key = (bool(m["visible"]), m["tooltip"], m["icon"], m["symbol"], m["fallback"], m["title"],
               p["show"], p["fill"], p["ring"], p["pulse"], round(bh, 1))
        if not p["pulse"] and key == cur["applied"]:
            return
        cur["applied"] = key
        item.setVisible_(bool(m["visible"]))
        button.setToolTip_(m["tooltip"])
        button.setAlphaValue_(1.0)
        if p["show"]:
            button.setContentTintColor_(None)
            button.setTitle_("")
            button.setImagePosition_(AppKit.NSImageOnly)
            button.setImage_(pill_image(AppKit, m, bh,
                                        pulse_alpha(cur["phase"]) if p["pulse"] else 1.0))
            return
        img = symbol_image(m["symbol"])
        button.setImagePosition_(AppKit.NSImageLeft)
        button.setImage_(img)
        button.setTitle_("" if img is not None else m["fallback"])
        button.setAlphaValue_(0.45)

    def add(title, action=None, enabled=True, state=None):
        mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, "")
        if action:
            mi.setTarget_(ctl)
        mi.setEnabled_(bool(enabled and action))
        if state is not None:
            mi.setState_(AppKit.NSControlStateValueOn if state else AppKit.NSControlStateValueOff)
        menu.addItem_(mi)
        return mi

    def rebuild(m):
        menu.removeAllItems()
        if not m["agents"]:
            add("No agent is using the Mac")
        for i, a in enumerate(m["agents"]):
            if i:
                menu.addItem_(AppKit.NSMenuItem.separatorItem())
            for j, row in enumerate(menu_lines(a)):
                mi = add(row)
                if j == 0:
                    mi.setImage_(dot_image(AppKit, a.get("color") or colors.OTHER))
            act = t3link.thread_action(a, can_open)
            if act:
                mi = add("Open thread in T3" if act[0] == "open" else "Copy T3 thread link", "openThread:")
                mi.setRepresentedObject_(list(act))
        if m["stop_on"]:
            add("Kill switch is on: every agent's input is refused")
        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        add(m["stop_item"], "toggleStop:")
        add("Open action log", "openLog:")
        add("Hide when no agent is running", "toggleHide:",
            state=bool(load_settings().get("hide_when_idle", False)))
        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        add("Quit indicator", "quit:")

    ctl.tick_(None)
    rebuild(cur["model"])
    if once:
        AppKit.NSRunLoop.currentRunLoop().runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(1.0))
        m = cur["model"]
        print(json.dumps({"ok": True, "visible": bool(item.isVisible()), "title": str(button.title()),
                          "symbol": m["symbol"], "has_image": button.image() is not None,
                          "pill": m["pill"], "bar_height": bar_height(),
                          "activation_policy": int(app.activationPolicy()),
                          "active": bool(app.isActive()), "menu_items": int(menu.numberOfItems()),
                          "button_frame": str(button.window().frame()) if button.window() else None,
                          "on_screen": bool(button.window() and button.window().occlusionState()
                                            & AppKit.NSWindowOcclusionStateVisible)}))
        AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(item)
        return 0
    import signal
    # launchctl and `kill` send SIGTERM: quit through the event loop (the status item is removed
    # cleanly). The handler only schedules the stop; AppKit calls stay on the main thread.
    signal.signal(signal.SIGTERM, lambda *_: AppHelper.callAfter(AppHelper.stopEventLoop))
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(POLL_S, ctl, b"tick:", None, True)
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0.08, ctl, b"pulse:", None, True)
    AppHelper.runEventLoop(installInterrupt=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
