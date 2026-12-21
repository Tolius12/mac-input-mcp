"""Accessibility (AX) reads and actions, plus CoreGraphics window info.

App lookup uses fresh sources (CGWindowList owners + NSRunningApplication by pid)
because NSWorkspace's cached lists go stale in a process without a run loop.
"""
from __future__ import annotations

import itertools
import time

import AppKit
import CoreFoundation
import Quartz
from ApplicationServices import (
    AXUIElementCopyActionNames,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementCreateSystemWide,
    AXUIElementGetTypeID,
    AXUIElementIsAttributeSettable,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXUIElementSetMessagingTimeout,
    AXValueGetValue,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)

DIALOG_SUBROLES = {"AXDialog", "AXSystemDialog", "AXFloatingWindow", "AXSystemFloatingWindow"}
TEXT_ATTRS = ("AXTitle", "AXDescription", "AXValue", "AXHelp", "AXPlaceholderValue", "AXIdentifier")


def screen_is_locked(session_fn=None, front_fn=None) -> bool:
    """True when the macOS session is locked or the login window is frontmost. Two reads: the
    session dictionary (CGSSessionScreenIsLocked) and the frontmost app. Fails closed: when
    neither read succeeds, it answers locked."""
    session_fn = session_fn or Quartz.CGSessionCopyCurrentDictionary
    front_fn = front_fn or (lambda: AppKit.NSWorkspace.sharedWorkspace().frontmostApplication())
    reads = 0
    try:
        sess = session_fn()
        if sess is not None:
            reads += 1
            if bool(sess.get("CGSSessionScreenIsLocked", False)):
                return True
    except Exception:
        pass
    try:
        front = front_fn()
        if front is not None:
            reads += 1
            bid = str(front.bundleIdentifier() or "").lower()
            name = str(front.localizedName() or "").lower()
            if bid == "com.apple.loginwindow" or name == "loginwindow":
                return True
    except Exception:
        pass
    return reads == 0


# --- low-level helpers -----------------------------------------------------------------------

def get(el, attr):
    try:
        err, v = AXUIElementCopyAttributeValue(el, attr, None)
    except Exception:
        return None
    return v if err == 0 else None


def frame(el) -> tuple[float, float, float, float] | None:
    p, s = get(el, "AXPosition"), get(el, "AXSize")
    if p is None or s is None:
        return None
    try:
        _, pt = AXValueGetValue(p, kAXValueCGPointType, None)
        _, sz = AXValueGetValue(s, kAXValueCGSizeType, None)
    except Exception:
        return None
    return float(pt.x), float(pt.y), float(sz.width), float(sz.height)


def text(v, limit: int = 200) -> str:
    if v is None:
        return ""
    if isinstance(v, (str, int, float, bool)):
        s = str(v)
    else:
        try:
            s = str(v) if isinstance(v, AppKit.NSString) else ""
        except Exception:
            s = ""
    return s[:limit]


def actions(el) -> list[str]:
    try:
        err, names = AXUIElementCopyActionNames(el, None)
        return list(names or []) if err == 0 else []
    except Exception:
        return []


# --- apps ----------------------------------------------------------------------------------

def _app_info(pid: int) -> dict | None:
    ra = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if ra is None:
        return None
    return {"pid": int(pid), "name": str(ra.localizedName() or ""),
            "bundle_id": str(ra.bundleIdentifier() or "")}


def app_info(pid: int) -> dict | None:
    return _app_info(pid)


def frontmost_app() -> dict | None:
    """The app with keyboard focus, read fresh from the AX system-wide element."""
    sysw = AXUIElementCreateSystemWide()
    AXUIElementSetMessagingTimeout(sysw, 1.0)
    app = get(sysw, "AXFocusedApplication")
    if app is not None:
        try:
            from ApplicationServices import AXUIElementGetPid
            err, pid = AXUIElementGetPid(app, None)
            if err == 0 and pid:
                info = _app_info(pid)
                if info:
                    return info
        except Exception:
            pass
    # Fallback: owner of the topmost normal-layer on-screen window.
    for w in cg_windows():
        if w["layer"] == 0:
            return _app_info(w["pid"])
    return None


def _cg_pids(on_screen_only: bool = True) -> list[int]:
    """Unique window-owning PIDs in CoreGraphics z-order, without building full window dicts."""
    opts = (Quartz.kCGWindowListOptionOnScreenOnly if on_screen_only else Quartz.kCGWindowListOptionAll)
    opts |= Quartz.kCGWindowListExcludeDesktopElements
    seen: set[int] = set()
    out: list[int] = []
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        p = int(w.get("kCGWindowOwnerPID", 0))
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


_APP_PID_HINT: dict[str, tuple[int, float]] = {}
_APP_PID_HINT_TTL_S = 5.0
_APP_PID_HINT_MAX = 64


def _find_app_exact(q: str) -> dict | None:
    """Fast path for find_app: the ONE live process whose name is exactly q, or None.

    Candidates are the owners of on-screen windows (read live) and NSWorkspace's list (its
    names only pre-filter: that list is frozen in a process with no main run loop, so every
    candidate is re-read live by pid). When an app was launched after this process started and
    its windows are off-screen/on another Space, a short-TTL PID hint is re-verified live via
    _app_info(pid) so repeated calls don't scan every window on the Mac. None when nothing
    matches or when two processes share the name (Messages and its Assistant Extension):
    find_app then runs the complete search, which prefers window owners in CoreGraphics order."""
    hits: dict[int, dict] = {}
    for p in _cg_pids(on_screen_only=True):
        i = _app_info(p)
        if i and i["name"].lower() == q:
            hits[p] = i
    for ra in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        p = int(ra.processIdentifier())
        if p > 0 and p not in hits and str(ra.localizedName() or "").lower() == q:
            i = _app_info(p)
            if i and i["name"].lower() == q:
                hits[p] = i
    hint = _APP_PID_HINT.get(q)
    if hint is not None:
        hp, ts = hint
        if (time.monotonic() - ts) > _APP_PID_HINT_TTL_S:
            _APP_PID_HINT.pop(q, None)
        elif hp not in hits:
            hi = _app_info(hp)
            if hi and hi["name"].lower() == q:
                hits[hp] = hi
            else:
                _APP_PID_HINT.pop(q, None)
    return next(iter(hits.values())) if len(hits) == 1 else None


def find_app(name: str) -> dict:
    """Running app by name (exact, then case-insensitive substring), or bundle id."""
    q = (name or "").strip().lower()
    if not q:
        raise ValueError("App name is required.")
    hit = _find_app_exact(q)
    if hit:
        return hit
    cg_pids = _cg_pids(on_screen_only=False)
    cg_infos = [i for i in (_app_info(p) for p in cg_pids) if i and i["name"]]
    # CG window owners precede NSWorkspace-only PIDs and exact-name has highest precedence, so an
    # exact-name match among CG window owners is final without probing every NSWorkspace PID.
    cg_exact = [i for i in cg_infos if i["name"].lower() == q]
    if cg_exact:
        if len(cg_exact) == 1:
            _APP_PID_HINT[q] = (cg_exact[0]["pid"], time.monotonic())
            while len(_APP_PID_HINT) > _APP_PID_HINT_MAX:
                _APP_PID_HINT.pop(next(iter(_APP_PID_HINT)))
        return cg_exact[0]
    seen = set(cg_pids)
    extra_pids: list[int] = []
    for ra in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        p = int(ra.processIdentifier())
        if p not in seen:
            seen.add(p)
            extra_pids.append(p)
    infos = cg_infos + [i for i in (_app_info(p) for p in extra_pids) if i and i["name"]]
    for pred in (lambda i: i["name"].lower() == q,
                 lambda i: i["bundle_id"].lower() == q,
                 lambda i: q in i["name"].lower()):
        hits = [i for i in infos if pred(i)]
        if hits:
            return hits[0]
    raise ValueError(f"App not running: '{name}'.")


def app_element(pid: int):
    el = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(el, 2.0)
    return el


# --- windows -------------------------------------------------------------------------------

def cg_windows(pid: int | None = None, on_screen_only: bool = True) -> list[dict]:
    """CoreGraphics window list, front to back. Includes popups that AX may not expose."""
    opts = (Quartz.kCGWindowListOptionOnScreenOnly if on_screen_only else Quartz.kCGWindowListOptionAll)
    opts |= Quartz.kCGWindowListExcludeDesktopElements
    out = []
    for w in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        wpid = int(w.get("kCGWindowOwnerPID", 0))
        if pid is not None and wpid != pid:
            continue
        b = w.get("kCGWindowBounds") or {}
        out.append({
            "window_id": int(w.get("kCGWindowNumber", 0)), "pid": wpid,
            "owner": str(w.get("kCGWindowOwnerName", "")), "name": str(w.get("kCGWindowName", "") or ""),
            "layer": int(w.get("kCGWindowLayer", 0)),
            "frame": [float(b.get("X", 0)), float(b.get("Y", 0)), float(b.get("Width", 0)), float(b.get("Height", 0))],
            "on_screen": bool(w.get("kCGWindowIsOnscreen", False)),
            "alpha": float(w.get("kCGWindowAlpha", 1.0)),
            "sharing": int(w.get("kCGWindowSharingState", 1)),
        })
    return out


_IGNORED_PIDS_FN = None


def set_ignored_pids_fn(fn) -> None:
    """Register a callable returning the pids whose windows are overlays (the ghost helper)."""
    global _IGNORED_PIDS_FN
    _IGNORED_PIDS_FN = fn


def _ignored_pids() -> set[int]:
    try:
        return {int(p) for p in ((_IGNORED_PIDS_FN and _IGNORED_PIDS_FN()) or ()) if p}
    except Exception:
        return set()


def is_overlay(w: dict) -> bool:
    """Only the ghost helper's own windows are skipped as overlays. Any other window, even
    one that opts out of screen capture or is transparent, counts as being under the point:
    a window that hides from screenshots may still take the click."""
    return int(w.get("pid") or 0) in _ignored_pids()


# --- the Dock and the menu bar -------------------------------------------------------------
#
# While the Dock shows, the real Dock process (bundle id com.apple.dock) keeps a layer-20 window
# the size of the whole display (2560x1440 on a 2560x1440 display). Taken at face value it is
# "under" every point and covers every app, so hit-testing would call every click a Dock click and
# screenshot redaction would black out the whole display. It only takes clicks on its tile strip:
# hit-testing and redaction look through the backdrop, and the strip (the Dock's AXList frames)
# is checked on its own. Dock menus, folder stacks and Mission Control are other, smaller or
# other-layer windows and are reported as the Dock as usual.

DOCK_BUNDLE_ID = "com.apple.dock"
DOCK_LAYER = 20            # kCGDockWindowLevel
DOCK_FALLBACK_BAND = 120.0  # pt from a display's bottom/left/right edge, when the strip can't be read
SCREENCAPTURE_BUNDLE_ID = "com.apple.screencaptureui"
SCREENCAPTURE_BACKDROP_LAYER = 24  # kCGMainMenuWindowLevel
MENU_BAR_MIN = 24.0
MENU_BAR_MAX = 64.0
MENU_BAR_FALLBACK = 44.0   # when NSScreen can't say: wide enough for a notched display's menu bar


def display_rects() -> list[tuple[float, float, float, float]]:
    """Global (x, y, w, h) of every active display, top-left origin; [] when Quartz can't say."""
    try:
        err, ids, n = Quartz.CGGetActiveDisplayList(16, None, None)
        if err:
            return []
        out = []
        for d in list(ids)[:n]:
            b = Quartz.CGDisplayBounds(d)
            out.append((float(b.origin.x), float(b.origin.y), float(b.size.width), float(b.size.height)))
        return out
    except Exception:
        return []


def _covers_a_display(fr, displays) -> bool:
    x, y, w, h = fr
    for dx, dy, dw, dh in displays:
        ix = min(x + w, dx + dw) - max(x, dx)
        iy = min(y + h, dy + dh) - max(y, dy)
        if dw > 0 and dh > 0 and ix > 0 and iy > 0 and ix * iy >= 0.9 * dw * dh:
            return True
    return False


def is_dock_backdrop(w: dict, info: dict | None, displays=None) -> bool:
    """The real Dock's full-display, layer-20 window (see above). Judged by the owner's bundle id
    (not its name, which any process can take), its layer, and covering >= 90% of a display.
    `displays` (global rects) defaults to display_rects(); when that is empty, any Dock layer-20
    window at least 640x480 counts. Pure given `displays`."""
    if str((info or {}).get("bundle_id") or "").lower() != DOCK_BUNDLE_ID:
        return False
    if int(w.get("layer", 0)) != DOCK_LAYER:
        return False
    displays = display_rects() if displays is None else displays
    if not displays:
        return w["frame"][2] >= 640 and w["frame"][3] >= 480
    return _covers_a_display(w["frame"], displays)


def is_screencapture_backdrop(w: dict, info: dict | None, displays=None) -> bool:
    """macOS's Screenshot daemon (com.apple.screencaptureui) keeps an untitled, full-display
    layer-24 backdrop window over the main display. It is not a modal dialog over an app
    window. Real Screenshot dialogs/HUDs (titled, smaller than a display, or at another layer)
    are still reported, and unreadable display bounds fail closed (False). Pure given `displays`."""
    if str((info or {}).get("bundle_id") or "").lower() != SCREENCAPTURE_BUNDLE_ID:
        return False
    if int(w.get("layer", 0)) != SCREENCAPTURE_BACKDROP_LAYER or (w.get("name") or "").strip():
        return False
    displays = display_rects() if displays is None else displays
    if not displays:
        return False
    return _covers_a_display(w["frame"], displays)


def dock_strip_rects(pid: int) -> list[tuple[float, float, float, float]] | None:
    """Where the Dock takes clicks, in global points: the frames of the Dock app's AXList
    children (its tile strip). None when they can't be read (the caller then fails closed)."""
    try:
        kids = get(app_element(pid), "AXChildren") or []
        rects = [f for f in (frame(k) for k in kids if text(get(k, "AXRole")) == "AXList")
                 if f and f[2] > 1 and f[3] > 1]
    except Exception:
        return None
    return rects or None


def on_dock_strip(gx: float, gy: float, backdrop: dict) -> bool:
    """True when (gx, gy) inside the Dock's backdrop window lands on the real Dock: inside its
    tile strip, or, when the strip can't be read, within DOCK_FALLBACK_BAND of the backdrop's
    bottom, left or right edge (where a Dock can sit). Fails closed."""
    strips = dock_strip_rects(backdrop["pid"])
    if strips is None:
        x, y, w, h = backdrop["frame"]
        b = DOCK_FALLBACK_BAND
        return gy >= y + h - b or gx < x + b or gx >= x + w - b
    return any(x <= gx < x + w and y <= gy < y + h for x, y, w, h in strips)


def menu_bar_height() -> float:
    """Height of the menu bar in points: the larger of the status bar's thickness and each
    screen's gap above its visible frame (taller on a notched display). MENU_BAR_FALLBACK when
    it can't be read."""
    try:
        h = float(AppKit.NSStatusBar.systemStatusBar().thickness())
        for sc in AppKit.NSScreen.screens() or []:
            fr, vf = sc.frame(), sc.visibleFrame()
            h = max(h, float((fr.origin.y + fr.size.height) - (vf.origin.y + vf.size.height)))
        return max(MENU_BAR_MIN, min(h, MENU_BAR_MAX))
    except Exception:
        return MENU_BAR_FALLBACK


def in_menu_bar(gx: float, gy: float, displays=None, height: float | None = None) -> bool:
    """True when a global point is in the menu-bar band at the top of the display it is on
    (macOS shows a menu bar on every display; in a full-screen app it slides in when the pointer
    gets there). Fails closed: True when the display layout can't be read."""
    displays = display_rects() if displays is None else displays
    if not displays:
        return True
    if height is None and not any(
            dx <= gx < dx + dw and dy <= gy < dy + min(MENU_BAR_MAX, dh) for dx, dy, dw, dh in displays):
        return False
    h = menu_bar_height() if height is None else height
    return any(dx <= gx < dx + dw and dy <= gy < dy + min(h, dh) for dx, dy, dw, dh in displays)


def app_at_point(gx: float, gy: float) -> dict | None:
    """App owning the topmost visible window under a global point. Skipped: the ghost helper's
    overlays, and the Dock's full-display backdrop except where its tile strip is. The menu
    bar (Window Server), the Dock strip and Dock menus are what a real click there hits, so they
    are reported (and the app guard refuses them)."""
    ignored = _ignored_pids()
    displays = None
    for w in cg_windows():
        x, y, ww, hh = w["frame"]
        if int(w.get("pid") or 0) in ignored:
            continue
        if w["layer"] >= 0 and ww > 1 and hh > 1 and x <= gx < x + ww and y <= gy < y + hh:
            info = _app_info(w["pid"])
            if str((info or {}).get("bundle_id") or "").lower() == DOCK_BUNDLE_ID and int(w.get("layer", 0)) == DOCK_LAYER:
                if displays is None:
                    displays = display_rects()
                if is_dock_backdrop(w, info, displays):
                    if on_dock_strip(gx, gy, w):
                        return info
                    continue
            return info or {"pid": w["pid"], "name": w["owner"], "bundle_id": ""}
    return None


def _element_hash(el) -> int | None:
    """Stable identity hash for an AX element: CFHash for real AXUIElementRef (matches CFEqual
    across separate AX queries of the same sheet/window), id() for dict/mock fakes."""
    if el is None:
        return None
    if isinstance(el, dict):
        return id(el)
    try:
        if CoreFoundation.CFGetTypeID(el) == AXUIElementGetTypeID():
            return int(CoreFoundation.CFHash(el))
    except Exception:
        pass
    return id(el)


def _win_record(w, refs=None) -> dict:
    f = frame(w)
    rec = {
        "role": text(get(w, "AXRole")), "subrole": text(get(w, "AXSubrole")),
        "title": text(get(w, "AXTitle")), "frame": [round(v, 1) for v in f] if f else None,
        "modal": bool(get(w, "AXModal") or False), "main": bool(get(w, "AXMain") or False),
        "focused": bool(get(w, "AXFocused") or False), "minimized": bool(get(w, "AXMinimized") or False),
    }
    eh = _element_hash(w)
    if eh is not None:
        rec["el_hash"] = eh
    if refs is not None:
        rec["ref"] = refs.put(w)
    return rec


INDICATOR_SIGNATURE = ("siri waveform orb", "siri")  # the dictation bubble's orb: description / identifier


CONTAINER_ROLES = ("AXGroup", "AXScrollArea", "AXSplitGroup", "AXLayoutArea", "AXLayoutItem", "AXUnknown", "")


def _controls(el, limit: int = 200) -> list[tuple[str, str, str, str]] | None:
    """(role, title, description, identifier) of every element inside a window that could show
    or take anything: all roles except bare containers, plus any container with a title or a
    description. The whole subtree is walked (no depth cap); for AXStaticText the title slot
    holds its AXValue (the text shown). None when the window holds more than `limit` elements,
    so a window too big to read is never taken for an empty one."""
    out, stack, seen = [], [(el, 0)], 0
    while stack:
        e, d = stack.pop()
        if d:
            seen += 1
            if seen > limit:
                return None
            r = text(get(e, "AXRole"))
            shown = text(get(e, "AXValue" if r == "AXStaticText" else "AXTitle"))
            desc, ident = text(get(e, "AXDescription")), text(get(e, "AXIdentifier"))
            if r not in CONTAINER_ROLES or (shown or "").strip() or (desc or "").strip():
                out.append((r, shown, desc, ident))
        stack.extend((ch, d + 1) for ch in (get(e, "AXChildren") or []))
    return out


def _blank(c: tuple) -> bool:
    """Draws nothing and says nothing: empty static text, or a button with no title, description
    or identifier."""
    role, title, desc, ident = (tuple(c) + ("", "", ""))[:4]
    if (title or "").strip() or (desc or "").strip():
        return False
    return role == "AXStaticText" or (role == "AXButton" and not (ident or "").strip())


def _orb(c: tuple) -> bool:
    role, title, desc, ident = (tuple(c) + ("", "", ""))[:4]
    return (role == "AXButton" and not (title or "").strip()
            and ((desc or "").strip().lower() in INDICATOR_SIGNATURE
                 or (ident or "").strip().lower() in INDICATOR_SIGNATURE))


def _could_be_input_indicator(rec: dict) -> bool:
    if rec.get("subrole") not in DIALOG_SUBROLES or rec.get("modal") or (rec.get("title") or "").strip():
        return False
    f = rec.get("frame")
    return bool(f) and f[2] <= 400 and f[3] <= 250


def looks_like_input_indicator(rec: dict, controls: list[tuple] | None) -> bool:
    """macOS's input-source / dictation bubble (an untitled AXDialog beside the caret, holding an
    untitled 'Siri Waveform Orb' button) is not a popup the agent must answer. Suppressed only
    when the window is untitled, non-modal and small AND either holds the orb with nothing else
    but blank buttons and empty text, or holds nothing at all (only empty text or bare
    containers). Anything else (an image, a slider, a link, a message, a close button, or a
    subtree too big to read: controls None) stays a dialog: rule 4 fails towards reporting. Pure."""
    if controls is None or not _could_be_input_indicator(rec):
        return False
    if all(c[0] == "AXStaticText" and _blank(c) for c in controls):
        return True  # truly empty
    return any(_orb(c) for c in controls) and all(_orb(c) or _blank(c) for c in controls)


def _looks_like_standard_window(w, rec: dict, cg_layer: int = 0) -> bool:
    """True when an AXWindow whose AppKit subrole is 'AXDialog' is actually an ordinary standard
    document window (macOS AppKit reports AXSubrole='AXDialog' for background/untitled TextEdit
    document windows even though they are non-modal layer-0 windows with enabled Close, Minimize
    and Full-Screen titlebar controls and no default/cancel dialog buttons).

    Fails closed (returns False, keeping is_dialog=True) if any of AXCloseButton, AXMinimizeButton
    or AXFullScreenButton is missing, unreadable or disabled, or if AXModal is true, cg_layer > 0,
    or AXDefaultButton/AXCancelButton is present. Two signals do NOT fail closed: an unmatched CG
    frame defaults to layer 0 (required for include_cg=False and windows on another Space, such as
    off-screen TextEdit documents), and a failed AXDefaultButton/AXCancelButton read returns None
    from get() and is indistinguishable from absence."""
    if rec.get("role") != "AXWindow" or rec.get("subrole") != "AXDialog":
        return False
    if rec.get("modal") or cg_layer > 0:
        return False
    if get(w, "AXDefaultButton") is not None or get(w, "AXCancelButton") is not None:
        return False
    for attr in ("AXCloseButton", "AXMinimizeButton", "AXFullScreenButton"):
        btn = get(w, attr)
        if btn is None or not bool(get(btn, "AXEnabled")):
            return False
    return True


def _matched_cg_layer(rec_frame, cg_list: list[dict]) -> int:
    if not rec_frame or not cg_list:
        return 0
    f = tuple(rec_frame)
    return max((int(cw.get("layer", 0)) for cw in cg_list
                if cw.get("frame") and _frame_match(tuple(cw["frame"]), f)), default=0)


def list_windows(app: str | dict, refs=None, include_cg: bool = True) -> dict:
    """Every window of an app incl. sheets, dialogs and popups, with roles/titles/frames.
    `app`: a name (looked up with find_app) or the app info dict a guard already approved."""
    info = app if isinstance(app, dict) else find_app(app)
    ax = app_element(info["pid"])
    cg_list = ([w for w in cg_windows(info["pid"]) if w["frame"][2] > 1 and w["frame"][3] > 1]
               if include_cg else [])
    windows = []
    for w in get(ax, "AXWindows") or []:
        rec = _win_record(w, refs)
        rec["is_dialog"] = rec["subrole"] in DIALOG_SUBROLES or rec["modal"]
        if rec["is_dialog"] and _looks_like_standard_window(w, rec, _matched_cg_layer(rec["frame"], cg_list)):
            rec["is_dialog"] = False
        elif rec["is_dialog"] and _could_be_input_indicator(rec) and looks_like_input_indicator(rec, _controls(w)):
            rec["is_dialog"], rec["input_indicator"] = False, True
        sheets = []
        for ch in get(w, "AXChildren") or []:
            if text(get(ch, "AXRole")) == "AXSheet":
                s = _win_record(ch, refs)
                s["is_dialog"] = True
                sheets.append(s)
        if sheets:
            rec["sheets"] = sheets
            rec["has_sheet"] = True
        windows.append(rec)
    out = {"app": info, "windows": windows}
    focused = get(ax, "AXFocusedWindow")
    if focused is not None:
        out["focused_window"] = text(get(focused, "AXTitle"))
    if include_cg:
        out["cg_windows"] = cg_list
    return out


def front_window_rect(app: str | dict) -> tuple[float, float, float, float, str]:
    """(x, y, w, h, label) of an app's focused/main window in global points.
    `app`: a name or the app info dict a guard already approved."""
    info = app if isinstance(app, dict) else find_app(app)
    ax = app_element(info["pid"])
    cands = [get(ax, "AXFocusedWindow"), get(ax, "AXMainWindow")] + list(get(ax, "AXWindows") or [])
    for w in cands:
        if w is None:
            continue
        f = frame(w)
        if f and f[2] > 20 and f[3] > 20:
            return f[0], f[1], f[2], f[3], f"{info['name']} window '{text(get(w, 'AXTitle'))}'"
    for w in cg_windows(info["pid"]):
        if w["layer"] == 0 and w["frame"][2] > 20:
            x, y, ww, hh = w["frame"]
            return x, y, ww, hh, f"{info['name']} window '{w['name']}'"
    raise ValueError(f"'{info['name']}' has no visible window.")


def _intersects(a, b) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def pick_main_window(wins: list[dict], ax_frame=None) -> dict | None:
    """From one app's CG windows, pick its main window: the layer-0 window matching the AX
    focused/main frame, else the largest layer-0 window. Pure (testable)."""
    cands = [w for w in wins if w["layer"] == 0 and w["frame"][2] > 20 and w["frame"][3] > 20
             and w.get("alpha", 1.0) > 0]
    if not cands:
        return None
    if ax_frame:
        for w in cands:
            if all(abs(a - b) <= 2 for a, b in zip(w["frame"], ax_frame)):
                return w
    return max(cands, key=lambda w: w["frame"][2] * w["frame"][3])


def attached_windows(wins: list[dict], main: dict, sibling_ids=()) -> list[dict]:
    """Main window plus the same app's windows that sit IN FRONT of it and overlap it
    (sheets, popups, menus, floating panels), BACK to front, ready for compositing.
    `wins` is front-to-back. Windows behind main are never painted over it, and
    `sibling_ids` (the app's other document windows, from AX) are skipped even when they
    are in front: they are not part of the requested window. Pure."""
    sib = set(sibling_ids) - {main["window_id"]}
    out = []
    for w in wins:
        if w["window_id"] == main["window_id"]:
            out.append(w)
            break  # everything after this is behind main
        if (w["window_id"] not in sib and w["frame"][2] > 1 and w["frame"][3] > 1
                and w.get("alpha", 1.0) > 0 and _intersects(w["frame"], main["frame"])
                and w["layer"] >= main["layer"]):
            out.append(w)
    if not any(w["window_id"] == main["window_id"] for w in out):
        # main is not in this on-screen list (it came from an off-screen fallback or a
        # window id): nothing here is known to be in front of it, so composite nothing.
        return [main]
    return list(reversed(out))


def _frame_match(a, b, tol: float = 2.0) -> bool:
    return a is not None and b is not None and all(abs(x - y) <= tol for x, y in zip(a, b))


def ax_windows(pid: int) -> list[dict]:
    """The app's AX windows: {el, title, subrole, frame, main, focused}. focused = it is the
    app's AXFocusedWindow (where background keys land)."""
    el = app_element(pid)
    fw = get(el, "AXFocusedWindow")
    fwf = frame(fw) if fw is not None else None
    fwt = text(get(fw, "AXTitle")) if fw is not None else None
    out = []
    for w in get(el, "AXWindows") or []:
        f = frame(w)
        t = text(get(w, "AXTitle"))
        out.append({"el": w, "title": t, "subrole": text(get(w, "AXSubrole")), "frame": f,
                    "main": bool(get(w, "AXMain") or False),
                    "focused": fw is not None and _frame_match(f, fwf) and t == fwt})
    return out


def sibling_document_ids(cg: list[dict], axw: list[dict], main: dict) -> list[int]:
    """CG ids of the app's OTHER standard (document) windows, matched to AX by frame and
    title. Pure."""
    out = []
    for a in axw:
        if a["subrole"] != "AXStandardWindow" or a["frame"] is None:
            continue
        for w in cg:
            if (w["window_id"] != main["window_id"] and w["layer"] == 0
                    and _frame_match(w["frame"], a["frame"])
                    and (not w["name"] or not a["title"] or w["name"] == a["title"])):
                out.append(w["window_id"])
    return out


def focused_frame(pid: int):
    """Frame of the app's AXFocusedWindow, else AXMainWindow, else None."""
    try:
        el = app_element(pid)
        for w in (get(el, "AXFocusedWindow"), get(el, "AXMainWindow")):
            f = frame(w) if w is not None else None
            if f:
                return f
    except Exception:
        pass
    return None


def match_ax_window(axw: list[dict], cgw: dict) -> dict | None:
    """The AX window for a CG window: same frame, and same title when both have one. Pure."""
    for a in axw:
        if _frame_match(a["frame"], cgw["frame"]) and (not cgw.get("name") or not a["title"]
                                                         or a["title"] == cgw["name"]):
            return a
    return None


def window_above_app(window_id: int, other_pid: int) -> bool:
    """True when `window_id` sits in front of `other_pid`'s topmost normal window (CG z-order)."""
    t_idx = f_idx = None
    for i, w in enumerate(cg_windows()):
        if w["layer"] != 0 or is_overlay(w):
            continue
        if t_idx is None and w["window_id"] == window_id:
            t_idx = i
        if f_idx is None and w["pid"] == other_pid:
            f_idx = i
    return t_idx is not None and f_idx is not None and t_idx < f_idx


def focus_window_in_app(pid: int, window_id: int, front_pid: int | None = None,
                        set_main=None, raise_fn=None, pause: float = 0.15) -> dict:
    """Make `window_id` the app's focused (key-candidate) window WITHOUT activating the app.
    Background keys land in the app's focused window, so this is what makes keyboard input
    reach the REQUESTED window. AXMain=true first; AXRaise only when that did not take.
    If the window ends up in front of `front_pid`'s window (the human's app), `lifted` says so
    and the caller gives the human focus back.
    Returns {focused, title, was_focused, tried, used_raise, lifted, prior}: `prior` is the
    app's previously focused AX window (to put back after the action)."""
    cgw = _cg_window(pid, window_id)
    if cgw is None:
        return {"focused": False, "reason": f"window {window_id} not found", "tried": False}
    axw = ax_windows(pid)
    a = match_ax_window(axw, cgw)
    if a is None:
        return {"focused": False, "reason": "no accessibility window matches it", "tried": False}
    if a["focused"]:
        return {"focused": True, "title": a["title"], "was_focused": True, "tried": False}
    prior = next((x for x in axw if x["focused"]), None)
    above_before = bool(front_pid and front_pid != pid and window_above_app(window_id, front_pid))
    (set_main or _set_main)(a["el"])
    time.sleep(pause)
    a2 = match_ax_window(ax_windows(pid), cgw)
    used_raise = False
    if not (a2 and a2["focused"]):
        (raise_fn or _raise_only)(a["el"])
        used_raise = True
        time.sleep(pause)
        a2 = match_ax_window(ax_windows(pid), cgw)
    lifted = bool(front_pid and front_pid != pid and not above_before and window_above_app(window_id, front_pid))
    return {"focused": bool(a2 and a2["focused"]), "title": a["title"], "was_focused": False, "tried": True,
            "used_raise": used_raise, "lifted": lifted,
            "prior": prior and {"el": prior["el"], "title": prior["title"]}}


def _set_main(w) -> None:
    try:
        AXUIElementSetAttributeValue(w, "AXMain", True)
    except Exception:
        pass


def _raise_only(w) -> None:
    try:
        AXUIElementPerformAction(w, "AXRaise")
    except Exception:
        pass


def restore_main_window(el) -> bool:
    """Put an app's earlier main window back (AXMain=true only: no raise, no activation)."""
    if el is None:
        return False
    try:
        return AXUIElementSetAttributeValue(el, "AXMain", True) in (0, None)
    except Exception:
        return False


def _range_of(v):
    if v is None:
        return None
    try:
        from ApplicationServices import kAXValueCFRangeType
        ok, r = AXValueGetValue(v, kAXValueCFRangeType, None)
        if not ok:
            return None
        return (int(r[0]), int(r[1])) if isinstance(r, tuple) else (int(r.location), int(r.length))
    except Exception:
        return None


def focused_element(pid: int):
    """The app's AXFocusedUIElement: where its keyboard input goes, read in the background."""
    return get(app_element(pid), "AXFocusedUIElement")


def caret_rect(el, rng) -> tuple | None:
    """Global rect of the caret/selection (AXBoundsForRange), or None."""
    if el is None or rng is None:
        return None
    try:
        from ApplicationServices import (AXUIElementCopyParameterizedAttributeValue, AXValueCreate,
                                         kAXValueCFRangeType, kAXValueCGRectType)
        loc, n = rng
        if n == 0 and loc > 0:
            loc, n = loc - 1, 1  # the char before the caret: its right edge is the caret
        err, v = AXUIElementCopyParameterizedAttributeValue(
            el, "AXBoundsForRange", AXValueCreate(kAXValueCFRangeType, (loc, max(n, 1))), None)
        if err != 0 or v is None:
            return None
        ok, r = AXValueGetValue(v, kAXValueCGRectType, None)
        if not ok:
            return None
        return (float(r.origin.x), float(r.origin.y), float(r.size.width), float(r.size.height))
    except Exception:
        return None


def text_state(pid: int) -> dict | None:
    """Snapshot of the focused element's text: value digest, length, selection, caret rect.
    None when the app exposes no focused element. Values are never returned whole (they
    may be private); only a digest and length."""
    return text_state_of(focused_element(pid))


def text_state_of(el) -> dict | None:
    """text_state for a given element (a ref), focused or not: same keys, same privacy.
    AXSecureTextField is never read (neither AXValue nor selection)."""
    import hashlib
    if el is None:
        return None
    role = text(get(el, "AXRole"))
    subrole = text(get(el, "AXSubrole"))
    if role == "AXSecureTextField" or subrole == "AXSecureTextField":
        win = get(el, "AXWindow")
        return {"role": "AXSecureTextField",
                "window": text(get(win, "AXTitle")) if win is not None else None,
                "value_digest": None, "value_len": None, "selection": None, "caret_rect": None}
    v = get(el, "AXValue")
    sval = v if isinstance(v, str) else (str(v) if v is not None else None)
    rng = _range_of(get(el, "AXSelectedTextRange"))
    win = get(el, "AXWindow")
    return {"role": role,
            "window": text(get(win, "AXTitle")) if win is not None else None,
            "value_digest": hashlib.sha1(sval.encode("utf-8", "replace")).hexdigest()[:12] if sval is not None else None,
            "value_len": len(sval) if sval is not None else None,
            "selection": list(rng) if rng else None,
            "caret_rect": caret_rect(el, rng)}


def text_change(before: dict | None, after: dict | None) -> str | None:
    """What changed between two text_state snapshots: 'value', 'selection' or None. Pure."""
    if not before or not after:
        return None
    if before.get("value_digest") != after.get("value_digest") or before.get("value_len") != after.get("value_len"):
        return "value"
    if before.get("selection") != after.get("selection"):
        return "selection"
    return None


def set_selection(el, start: int, length: int) -> tuple[bool, str]:
    from ApplicationServices import AXValueCreate, kAXValueCFRangeType
    try:
        err = AXUIElementSetAttributeValue(el, "AXSelectedTextRange",
                                           AXValueCreate(kAXValueCFRangeType, (int(start), int(length))))
    except Exception as e:
        return False, f"AXSelectedTextRange set raised {e}"
    return err == 0, "AXSelectedTextRange set ok" if err == 0 else f"AXSelectedTextRange set error {err}"


def resolve_window(spec: str | dict) -> dict:
    """'window:<app>' / '<app>' / '<window id>', or the app info dict a guard already approved ->
    {window_id, pid, app, frame, title, parts}. parts = attached windows (back to front) for
    compositing."""
    cg = None
    main = None
    if isinstance(spec, dict):
        info = spec
    else:
        s = spec.strip()
        if s.lower().startswith("window:"):
            s = s[7:].strip()
        if s.isdigit():
            wid = int(s)
            main = _cg_window(None, wid)
            if main is None:
                raise ValueError(f"No window with id {wid}.")
            info = _app_info(main["pid"]) or {"pid": main["pid"], "name": main["owner"], "bundle_id": ""}
        else:
            info = find_app(s)
    if main is None:
        ax_frame = focused_frame(info["pid"])
        cg = cg_windows(info["pid"])
        main = (pick_main_window(cg, ax_frame)
                or pick_main_window(cg_windows(info["pid"], on_screen_only=False), ax_frame))
        if main is None:
            raise ValueError(f"'{info['name']}' has no capturable window (minimized, hidden or on another Space?).")
    if cg is None:
        cg = cg_windows(main["pid"])
    try:
        sibs = sibling_document_ids(cg, ax_windows(main["pid"]), main)
    except Exception:
        sibs = []
    parts = attached_windows(cg, main, sibs) or [main]
    return {"window_id": main["window_id"], "pid": main["pid"], "app": info, "frame": main["frame"],
            "layer": main["layer"], "title": main["name"], "parts": parts}


def window_at_point(pid: int, gx: float, gy: float) -> int | None:
    """Topmost window of `pid` containing a global point (window id), or None."""
    for w in cg_windows(pid):
        x, y, ww, hh = w["frame"]
        if ww > 1 and hh > 1 and not is_overlay(w) and x <= gx < x + ww and y <= gy < y + hh:
            return w["window_id"]
    return None


def focused_window_id(pid: int, on_screen_first: bool = False) -> int | None:
    """CG id of the app's AXFocusedWindow (matched by frame), or None when it can't be told.

    on_screen_first (the per-keystroke check, where None means 'carry on'): a single on-screen
    frame match is the answer and two are None, without listing every window on the Mac; only
    with no on-screen match is the full list read. The default (the frontmost-target gate, where
    None means 'refuse') always uses the full list."""
    try:
        f = focused_frame(pid)
        if f is None:
            return None
        if on_screen_first:
            hits = [w for w in cg_windows(pid) if w["layer"] == 0 and _frame_match(tuple(w["frame"]), f)]
            if hits:
                return hits[0]["window_id"] if len(hits) == 1 else None
        hits = [w for w in cg_windows(pid, on_screen_only=False) if w["layer"] == 0
                and _frame_match(tuple(w["frame"]), f)]
        return hits[0]["window_id"] if len(hits) == 1 else None
    except Exception:
        return None


def main_window_id(pid: int) -> int | None:
    """The app's focused/main window (AX), else its largest layer-0 window: the same choice
    resolve_window('window:<app>') makes, so captures and keystrokes agree."""
    w = pick_main_window(cg_windows(pid), focused_frame(pid))
    return w["window_id"] if w else None


def window_id_by_title(pid: int, q: str) -> int:
    """CG id of the app's layer-0 window whose title equals q, else the single one containing
    it (case-insensitive). q may also be a window id ('5358'), which must belong to the app.
    Raises ValueError when none or several match."""
    ql = (q or "").strip().lower()
    if ql.isdigit() and _cg_window(pid, int(ql)) is not None:
        return int(ql)  # on-screen windows are checked first, then all of the app's windows
    all_wins = cg_windows(pid, on_screen_only=False)
    wins = [w for w in all_wins if w["layer"] == 0 and w["frame"][2] > 20]
    if ql.isdigit():
        raise ValueError(f"Window {ql} is not a window of this app. Windows: "
                         f"{sorted((w['window_id'], w['name']) for w in wins)}")
    exact = [w for w in wins if w["name"].lower() == ql]
    hits = exact or [w for w in wins if ql in w["name"].lower()]
    if len(hits) == 1:
        return hits[0]["window_id"]
    names = sorted({w["name"] for w in wins if w["name"]})
    if not hits:
        raise ValueError(f"No window titled like '{q}'. Windows: {names}")
    raise ValueError(f"Several windows match '{q}': {sorted({w['name'] for w in hits})}. Use the full title.")


def _match_window_id(win, cg: list[dict], require_title: bool = False) -> int | None:
    """CG id of the AX window `win` among `cg`: frame match, a title match preferred. With
    require_title, only a frame-and-title match counts."""
    try:
        f, t = frame(win), text(get(win, "AXTitle"))
        if f is None:
            return None
        wins = sorted(cg, key=lambda w: w.get("layer", 0) != 0)
        hits = [w for w in wins if _frame_match(tuple(w["frame"]), f)]
        named = [w for w in hits if t and (w.get("name") or w.get("title") or "") == t]
        pick = named if require_title else (named or hits)
        return pick[0]["window_id"] if pick else None
    except Exception:
        return None


def element_window_id_of_window(win, pid: int) -> int | None:
    """CG id of an AX window (matched by frame, then title), or None. An on-screen window with
    the same frame AND title answers without listing every window on the Mac; otherwise the
    full list decides, so a visible tab is never picked over the off-screen tab named here."""
    try:
        hit = _match_window_id(win, cg_windows(pid), require_title=True)
        if hit is not None:
            return hit
        return _match_window_id(win, cg_windows(pid, on_screen_only=False))
    except Exception:
        return None


_DEFAULT_ELEMENT_WINDOW_ID = element_window_id_of_window


def element_window_id(el, pid: int) -> int | None:
    """CG id of the window that holds an AX element (its AXWindow, matched by frame, then
    title), or None. Lets tools that act on a ref fingerprint THAT window, not the focused one."""
    try:
        win = get(el, "AXWindow")
    except Exception:
        return None
    return None if win is None else element_window_id_of_window(win, pid)


def _cg_window(pid: int | None, window_id: int | None) -> dict | None:
    """Look up one CG window by id: checks on-screen windows first (~0.15 ms), falling back
    to all windows (~10 ms) only for off-screen / minimized / other-Space windows."""
    if not window_id:
        return None
    for on_screen in (True, False):
        for w in cg_windows(pid, on_screen_only=on_screen):
            if w["window_id"] == window_id:
                return w
    return None


def window_owner(window_id: int) -> dict | None:
    """The CG record of one window by id (its pid and owner name), or None. Reads nothing else,
    so a guard can judge the owner before any of that app's other windows are read."""
    return _cg_window(None, window_id)


def window_frame(pid: int | None, window_id: int | None):
    w = _cg_window(pid, window_id)
    return tuple(w["frame"]) if w else None


def window_title(pid: int | None, window_id: int | None) -> str | None:
    w = _cg_window(pid, window_id)
    return w["name"] if w else None


def normal_window_count(pid: int) -> int:
    return len([w for w in cg_windows(pid, on_screen_only=False)
                if w["layer"] == 0 and w["frame"][2] > 20 and w["frame"][3] > 20 and w.get("alpha", 1.0) > 0])


def _sheet_count(w) -> int:
    """Number of AXSheets attached to AXWindow `w`. Prefers AXSheets (1 AX call) over walking
    every child in AXChildren."""
    sh = get(w, "AXSheets")
    if sh is not None:
        return len(sh)
    return sum(1 for ch in (get(w, "AXChildren") or []) if text(get(ch, "AXRole")) == "AXSheet")


def window_sheet_count(pid: int) -> tuple[int, int, frozenset[int]]:
    """Cheap poll signal for event-driven settle: (AX window count, AX sheet count, on-screen CG
    window ids) for `pid`."""
    ax_el = app_element(pid)
    wins = list(get(ax_el, "AXWindows") or [])
    sheets = sum(_sheet_count(w) for w in wins)
    cg_ids = frozenset(w["window_id"] for w in cg_windows(pid)
                       if w["frame"][2] > 1 and w["frame"][3] > 1)
    return (len(wins), sheets, cg_ids)


def _match_rec_wid(rec_frame, title: str, cg_list: list[dict], *,
                   prefer_raised: bool = False, exclude_wid: int | None = None) -> int | None:
    """Match an AX window/sheet record's frame against a CG window list (as _match_window_id does)."""
    if not rec_frame or not cg_list:
        return None
    f = tuple(rec_frame)
    pool = [w for w in cg_list if w["window_id"] != exclude_wid]
    wins = sorted(pool, key=lambda w: (w.get("layer", 0) == 0) if prefer_raised else (w.get("layer", 0) != 0))
    hits = [w for w in wins if _frame_match(tuple(w["frame"]), f)]
    named = [w for w in hits if title and (w.get("name") or w.get("title") or "") == title]
    pick = named or hits
    return pick[0]["window_id"] if pick else None


def _window_snapshot_impl(pid: int) -> tuple[dict[str, dict], tuple[int, int, frozenset[int]]]:
    """Build window_snapshot(pid) AND the matching window_sheet_count(pid) signature in one pass."""
    snap: dict[str, dict] = {}
    ax_el = app_element(pid)
    wins = list(get(ax_el, "AXWindows") or [])
    cg_list = [w for w in cg_windows(pid) if w["frame"][2] > 1 and w["frame"][3] > 1]
    cg_ids = frozenset(w["window_id"] for w in cg_list)
    indicator_frames = set()
    raw_sheets = 0
    for w in wins:
        rec = _win_record(w)
        key = f"ax|{rec['role']}|{rec['subrole']}|{rec['title']}|{rec['frame']}"
        rec["is_dialog"] = rec["subrole"] in DIALOG_SUBROLES or rec["modal"]
        if rec["is_dialog"] and _looks_like_standard_window(w, rec, _matched_cg_layer(rec["frame"], cg_list)):
            rec["is_dialog"] = False
        elif rec["is_dialog"] and _could_be_input_indicator(rec) and looks_like_input_indicator(rec, _controls(w)):
            indicator_frames.add(tuple(round(v) for v in rec["frame"]))
            continue  # neither a dialog nor a new window the action caused
        w_wid = _match_rec_wid(rec["frame"], rec["title"], cg_list, prefer_raised=rec["is_dialog"])
        if w_wid is not None:
            rec["window_id"] = w_wid
        snap[key] = rec
        sh_attr = get(w, "AXSheets")
        children = get(w, "AXChildren") or []
        win_sheets = 0
        for ch in children:
            if text(get(ch, "AXRole")) == "AXSheet":
                win_sheets += 1
                s = _win_record(ch)
                s["is_dialog"] = True
                s["parent_window"] = rec["title"]
                s["parent_window_id"] = w_wid
                s_wid = _match_rec_wid(s["frame"], s["title"], cg_list, prefer_raised=True, exclude_wid=w_wid)
                if s_wid is not None:
                    s["window_id"] = s_wid
                snap[f"sheet|{rec['title']}|{s['title']}|{s['frame']}"] = s
        raw_sheets += len(sh_attr) if sh_attr is not None else win_sheets
    for w in cg_list:
        if tuple(round(v) for v in w["frame"]) not in indicator_frames:
            snap[f"cg|{w['window_id']}"] = {"cg": True, "title": w["name"], "layer": w["layer"],
                                            "frame": w["frame"], "window_id": w["window_id"],
                                            "is_dialog": w["layer"] > 0}
    return snap, (len(wins), raw_sheets, cg_ids)


_LAST_SNAP_SIG: dict[int, tuple[int, tuple[int, int, frozenset[int]]]] = {}


def window_snapshot(pid: int) -> dict[str, dict]:
    """Keyed snapshot of an app's AX windows, sheets and CG windows, for before/after diffs."""
    snap, sig = _window_snapshot_impl(pid)
    _LAST_SNAP_SIG[pid] = (id(snap), sig)
    if len(_LAST_SNAP_SIG) > 64:
        _LAST_SNAP_SIG.pop(next(iter(_LAST_SNAP_SIG)))
    return snap


_DEFAULT_WINDOW_SNAPSHOT = window_snapshot


def sig_of_snapshot(pid: int, snap: dict) -> object:
    """Cheap poll signature matching `snap` returned by window_snapshot(pid), with zero extra AX calls."""
    if window_snapshot is _DEFAULT_WINDOW_SNAPSHOT:
        hit = _LAST_SNAP_SIG.get(pid)
        if hit is not None and hit[0] == id(snap):
            return hit[1]
    return frozenset(snap.keys())


# Hosts whose windows are dialogs for whatever app asked: open/save panels, permission and
# authorization prompts, alerts. Matched in the owner name or bundle id (lowercase).
EXTERNAL_DIALOG_TOKENS = ("openandsavepanelservice", "com.apple.appkit.xpc.", "coreservicesuiagent",
                          "coreservices.uiagent", "usernotificationcenter", "securityagent",
                          "universalaccessauthwarn", "authorizationpromptservice", "osascript")
IGNORED_EXTERNAL_OWNERS = {"window server", "dock", "control center", "systemuiserver", "spotlight"}


def external_popup_snapshot(exclude_pids=(), target_frame=None, front_pid: int | None = None) -> dict[str, dict]:
    """Dialogs owned by OTHER processes that belong to the action: system dialog hosts (open and
    save panels, permission prompts, alerts) at any layer, and raised windows (layer > 0) that
    overlap the target's window. Windows of `front_pid` (the human's own app) are never
    counted unless they are a dialog host."""
    exclude = {int(p) for p in exclude_pids if p}
    ignored = _ignored_pids()
    infos: dict[int, dict] = {}
    displays = None
    snap: dict[str, dict] = {}
    for w in cg_windows():
        wpid = int(w["pid"])
        if wpid in exclude or wpid in ignored or w["frame"][2] <= 20 or w["frame"][3] <= 20:
            continue
        owner_l = (w.get("owner") or "").strip().lower()
        if owner_l in IGNORED_EXTERNAL_OWNERS:
            continue
        if wpid not in infos:
            infos[wpid] = _app_info(wpid) or {}
        info = infos[wpid]
        bid_l = (info.get("bundle_id") or "").lower()
        if bid_l == SCREENCAPTURE_BUNDLE_ID and int(w.get("layer", 0)) == SCREENCAPTURE_BACKDROP_LAYER and not (w.get("name") or "").strip():
            if displays is None:
                displays = display_rects()
            if is_screencapture_backdrop(w, info, displays):
                continue
        host = any(t in owner_l or t in bid_l for t in EXTERNAL_DIALOG_TOKENS)
        overlaps = bool(target_frame) and _intersects(w["frame"], target_frame)
        modal = w["layer"] > 0 and overlaps and (not front_pid or wpid != int(front_pid))
        if not (host or modal):
            continue
        snap[f"ext|{wpid}|{w['window_id']}"] = {
            "cg": True, "external_process": True, "pid": wpid, "owner": w["owner"],
            "bundle_id": info.get("bundle_id", ""), "title": w["name"] or w["owner"], "layer": w["layer"],
            "frame": w["frame"], "window_id": w["window_id"], "overlaps_target": overlaps, "is_dialog": True}
    return snap


def diff_new_windows(before: dict[str, dict], after: dict[str, dict]) -> list[dict]:
    """Windows present after but not before. CG entries are dropped when an AX entry with
    the same frame already reports the window."""
    new = [dict(v) for k, v in after.items() if k not in before]
    ax_frames = {tuple(round(x) for x in (n["frame"] or [])) for n in new if not n.get("cg")}
    return [n for n in new if not (n.get("cg") and tuple(round(x) for x in n["frame"]) in ax_frames)]


# --- elements ------------------------------------------------------------------------------

class RefStore:
    """Short refs (e1, e2, ...) for AX elements so tools can address them later."""

    def __init__(self, keep: int = 2000):
        self._els: dict[str, object] = {}
        self._c = itertools.count(1)
        self._keep = keep

    def put(self, el) -> str:
        r = f"e{next(self._c)}"
        self._els[r] = el
        while len(self._els) > self._keep:
            self._els.pop(next(iter(self._els)))
        return r

    def get(self, ref: str):
        el = self._els.get((ref or "").strip())
        if el is None:
            raise ValueError(f"Unknown or expired element ref '{ref}'. Call find_elements again.")
        return el


def _norm_role(role: str) -> str:
    r = (role or "").strip()
    if r and not r.lower().startswith("ax"):
        r = "AX" + r[0].upper() + r[1:]
    return r.lower()


def element_record(el, refs: RefStore | None = None) -> dict:
    f = frame(el)
    role = text(get(el, "AXRole"))
    subrole = text(get(el, "AXSubrole"))
    secure = role == "AXSecureTextField" or subrole == "AXSecureTextField"
    rec = {"role": role, "subrole": subrole}
    for a in ("AXTitle", "AXDescription", "AXValue", "AXHelp", "AXIdentifier", "AXPlaceholderValue"):
        if secure and a == "AXValue":
            continue
        t = text(get(el, a))
        if t:
            rec[a[2:].lower()] = t
    en = get(el, "AXEnabled")
    if en is not None:
        rec["enabled"] = bool(en)
    if f:
        rec["frame"] = [round(v, 1) for v in f]
        rec["center"] = [round(f[0] + f[2] / 2, 1), round(f[1] + f[3] / 2, 1)]
    acts = actions(el)
    if acts:
        rec["actions"] = acts
    if refs is not None:
        rec["ref"] = refs.put(el)
    return rec


def find_elements(app: str | dict, role: str = "", text_q: str = "", window: str = "",
                  max_results: int = 30, max_depth: int = 25, max_nodes: int = 6000,
                  refs: RefStore | None = None, identifier: str = "") -> dict:
    """Walk an app's windows (and menu bar if role asks for menus) for matching elements.
    identifier: exact AXIdentifier (stable across languages and button retitles, e.g.
    TextEdit's 'DontSaveButton', titled 'Delete' on a never-saved document).
    `app`: a name or the app info dict a guard already approved."""
    info = app if isinstance(app, dict) else find_app(app)
    ax = app_element(info["pid"])
    want_role = _norm_role(role)
    q = (text_q or "").strip().lower()
    roots = []
    wid = int(window) if str(window or "").strip().isdigit() else None  # a CG window id, as screenshots give
    use_cached_cg = wid is not None and element_window_id_of_window is _DEFAULT_ELEMENT_WINDOW_ID
    cg_for_wid = cg_windows(info["pid"], on_screen_only=False) if use_cached_cg else None
    for w in get(ax, "AXWindows") or []:
        title = text(get(w, "AXTitle"))
        if wid is not None:
            w_id = _match_window_id(w, cg_for_wid) if use_cached_cg else element_window_id_of_window(w, info["pid"])
            if w_id != wid and window.lower() not in title.lower():
                continue
        elif window and window.lower() not in title.lower():
            continue
        roots.append((w, title))
    if want_role.startswith("axmenu"):
        mb = get(ax, "AXMenuBar")
        if mb is not None:
            roots.append((mb, "<menu bar>"))
    results, visited, truncated = [], 0, False
    deadline = time.time() + 8.0
    stack = [(w, 0, title) for w, title in reversed(roots)]
    has_filter = bool(want_role or q or identifier)
    while stack:
        el, depth, wtitle = stack.pop()
        visited += 1
        if visited > max_nodes or time.time() > deadline:
            truncated = True
            break
        if has_filter and depth > 0:
            ok = True
            r_el = None
            sr_el = None
            if want_role:
                r_el = text(get(el, "AXRole"))
                if r_el.lower() != want_role:
                    sr_el = text(get(el, "AXSubrole"))
                    if sr_el.lower() != want_role:
                        ok = False
            if ok and identifier:
                ok = text(get(el, "AXIdentifier")) == identifier
            if ok and q:
                matched_q = False
                for a in TEXT_ATTRS:
                    if a == "AXValue":
                        if r_el is None:
                            r_el = text(get(el, "AXRole"))
                        if r_el == "AXSecureTextField":
                            continue
                        if sr_el is None:
                            sr_el = text(get(el, "AXSubrole"))
                        if sr_el == "AXSecureTextField":
                            continue
                    if q in text(get(el, a), 500).lower():
                        matched_q = True
                        break
                ok = matched_q
            if ok:
                rec = element_record(el, refs)
                rec["window"] = wtitle
                results.append(rec)
                if len(results) >= max_results:
                    truncated = True
                    break
        if depth < max_depth:
            kids = get(el, "AXChildren") or []
            for ch in reversed(list(kids)):
                stack.append((ch, depth + 1, wtitle))
    return {"app": info, "matches": results, "nodes_visited": visited, "truncated": truncated}


def press(el) -> tuple[bool, str]:
    try:
        err = AXUIElementPerformAction(el, "AXPress")
    except Exception as e:
        return False, f"AXPress raised {e}"
    return err == 0, f"AXPress error {err}" if err else "AXPress ok"


def set_value(el, value) -> tuple[bool, str]:
    """Set AXValue (text fields, sliders, steppers). Numbers are sent as numbers when the
    current value is numeric."""
    cur = get(el, "AXValue")
    v = value
    if isinstance(cur, (int, float)) and not isinstance(cur, bool) and isinstance(value, str):
        try:
            v = int(value)
        except ValueError:
            try:
                v = float(value)
            except ValueError:
                pass
    try:
        err = AXUIElementSetAttributeValue(el, "AXValue", v)
    except Exception as e:
        return False, f"AXValue set raised {e}"
    if err == 0:
        try:
            AXUIElementPerformAction(el, "AXConfirm")
        except Exception:
            pass
    return err == 0, f"AXValue set error {err}" if err else "AXValue set ok"


def insert_text(el, value: str) -> tuple[bool, str]:
    """Insert text at the element's caret or over its selection (AXSelectedText). Never replaces
    the whole value."""
    try:
        err, settable = AXUIElementIsAttributeSettable(el, "AXSelectedText", None)
        if err != 0 or not settable:
            return False, "AXSelectedText is not settable on this element"
        err = AXUIElementSetAttributeValue(el, "AXSelectedText", str(value))
    except Exception as e:
        return False, f"AXSelectedText set raised {e}"
    return err == 0, f"AXSelectedText set error {err}" if err else "AXSelectedText insert ok"


def split_menu_path(path: str) -> list[str]:
    parts = [p.strip() for p in path.replace("→", ">").split(">")]
    if len(parts) < 2 or not all(parts):
        raise ValueError("Menu path needs at least 'Menu > Item', e.g. 'File > Export…'.")
    return parts


def _menu_title_match(title: str, want: str) -> bool:
    norm = lambda t: t.lower().replace("…", "...").strip().rstrip(".").strip()
    return norm(title) == norm(want)


def find_menu_item(app: str | dict, path: str):
    """Walk the app's menu bar via AX: 'File > Export > Export with Preset…'. Returns
    (element, titles walked). Works for apps that are not frontmost. `app`: a name or the app
    info dict a guard already approved."""
    info = app if isinstance(app, dict) else find_app(app)
    want = split_menu_path(path)
    node = get(app_element(info["pid"]), "AXMenuBar")
    if node is None:
        raise ValueError(f"'{info['name']}' exposes no menu bar via accessibility.")
    walked = []
    for i, title in enumerate(want):
        kids = get(node, "AXChildren") or []
        if i > 0:  # menu bar item / menu item -> its AXMenu child holds the items
            menus = [k for k in kids if text(get(k, "AXRole")) == "AXMenu"]
            kids = (get(menus[0], "AXChildren") or []) if menus else kids
        hit = None
        for k in kids:
            t = text(get(k, "AXTitle"))
            if t and _menu_title_match(t, title):
                hit = k
                break
        if hit is None:
            have = [text(get(k, "AXTitle")) for k in kids if text(get(k, "AXTitle"))][:40]
            raise ValueError(f"Menu item '{title}' not found under {' > '.join(walked) or 'menu bar'}. "
                             f"Available: {have}. Some apps (Lightroom Classic is one) only build their "
                             f"full menus while frontmost, and an inactive app ignores menu shortcuts, "
                             f"so background key() won't reach them. Use press_element / set_value on "
                             f"a control, or menu after activate_app / foreground mode (only when the "
                             f"human has agreed).")
        walked.append(text(get(hit, "AXTitle")))
        node = hit
    return node, info, walked


MENU_ROLES = ("AXMenuItem", "AXMenuBarItem")


def menu_path_of(el, max_depth: int = 32) -> list[str]:
    """Titles of the menu items from the menu bar down to `el` ('Apple', 'Recent Items',
    'Terminal'), or [] when `el` is not in a menu. Walks AXParent. Fails closed: when `el` is
    in a menu but the walk can't reach the menu bar or the application (a parent can't be read,
    or the chain is deeper than `max_depth`), it raises ValueError rather than return a partial
    path that would pass the menu rules."""
    titles, node = [], el
    for _ in range(max_depth):
        if node is None:
            break
        role = text(get(node, "AXRole"))
        if role in MENU_ROLES:
            titles.append(text(get(node, "AXTitle")))
        elif role in ("AXMenuBar", "AXApplication"):
            return list(reversed(titles))
        node = get(node, "AXParent")
    if titles:
        raise ValueError("couldn't walk this menu item's parents up to the menu bar")
    return []


def element_app(el) -> dict | None:
    try:
        from ApplicationServices import AXUIElementGetPid
        err, pid = AXUIElementGetPid(el, None)
        return _app_info(pid) if err == 0 else None
    except Exception:
        return None


def activate(app: str) -> dict:
    info = find_app(app)
    ra = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(info["pid"])
    ok = bool(ra and ra.activateWithOptions_(AppKit.NSApplicationActivateAllWindows))
    return {"app": info, "activated": ok}


def activate_pid(pid: int) -> bool:
    ra = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
    return bool(ra and ra.activateWithOptions_(0))
