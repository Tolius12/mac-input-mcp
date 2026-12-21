"""Displays and screenshots.

Capture always goes through `screencapture -x -R x,y,w,h` on a rectangle of GLOBAL
points. That one primitive covers displays (including negative-origin ones),
windows, and the stitched panorama, and it shows whatever is really on screen,
so popups and sheets over a window are included.

Background capture ("window:<app>") is different: CGWindowListCreateImage grabs one
window by id even when it is covered or its app is not frontmost, and the app's own
popups/sheets that overlap it are captured the same way and composited on top.
"""
from __future__ import annotations

import io
import json
import math
import os
import subprocess
import tempfile


from PIL import Image, ImageDraw

from .coords import Space, SpaceRegistry, fit_size, union_rect


_BIDI = {*range(0x202A, 0x202F), *range(0x2066, 0x206A)}


def _label_text(s, n: int = 120) -> str:
    """Untrusted text (a window title) for the server's own coordinate text: control and bidi
    characters removed, whitespace collapsed, at most n characters, returned as a JSON-quoted
    literal so it can't close the quote and read as the server's instructions."""
    s = "".join(c for c in str(s or "") if not (ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0 or ord(c) in _BIDI))
    s = " ".join(s.split())
    if len(s) > n:
        s = s[:n - 1] + "…"
    return json.dumps(s, ensure_ascii=False)


def list_displays() -> list[dict]:
    """Active displays, 1-based index in Quartz's active-display order (main first)."""
    import Quartz
    err, ids, n = Quartz.CGGetActiveDisplayList(16, None, None)
    out = []
    for i, d in enumerate(ids[:n]):
        b = Quartz.CGDisplayBounds(d)
        mode = Quartz.CGDisplayCopyDisplayMode(d)
        px_w = Quartz.CGDisplayModeGetPixelWidth(mode) if mode else Quartz.CGDisplayPixelsWide(d)
        out.append(dict(
            index=i + 1, id=int(d),
            x=float(b.origin.x), y=float(b.origin.y),
            w=float(b.size.width), h=float(b.size.height),
            scale=round(px_w / b.size.width, 3) if b.size.width else 1.0,
            main=bool(Quartz.CGDisplayIsMain(d)),
        ))
    return out


def capture_rect(x: float, y: float, w: float, h: float) -> Image.Image:
    """Capture a global-point rect. Returns the raw (retina-resolution) image."""
    fd, path = tempfile.mkstemp(suffix=".png", prefix="t3cu-")
    os.close(fd)
    try:
        rect = f"{int(round(x))},{int(round(y))},{int(round(w))},{int(round(h))}"
        subprocess.run(["screencapture", "-x", "-t", "png", "-R", rect, path],
                       check=True, capture_output=True, timeout=20)
        with Image.open(path) as im:
            im.load()
            return im.convert("RGB")
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def cgimage_to_pil(cgimg) -> Image.Image | None:
    import Quartz
    if cgimg is None:
        return None
    w, h = Quartz.CGImageGetWidth(cgimg), Quartz.CGImageGetHeight(cgimg)
    if not w or not h:
        return None
    bpr = Quartz.CGImageGetBytesPerRow(cgimg)
    data = Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(cgimg))
    try:  # straight to RGB, skipping the alpha byte (same pixels as the RGBA path, ~2x faster)
        return Image.frombuffer("RGB", (w, h), memoryview(data), "raw", "BGRX", bpr, 1).copy()
    except (TypeError, ValueError):
        im = Image.frombuffer("RGBA", (w, h), bytes(data), "raw", "BGRA", bpr, 1)
        return im.convert("RGB")


def capture_window(window_id: int, nominal: bool = False) -> Image.Image | None:
    """Capture ONE window by id, even when it is covered or its app is not frontmost
    (CGWindowListCreateImage + kCGWindowListOptionIncludingWindow). The image matches the
    window's kCGWindowBounds (framing/shadow excluded). nominal=True gives 1 px per point
    (cheap, for change hashes). Returns None when nothing could be captured."""
    import Quartz
    opts = Quartz.kCGWindowImageBoundsIgnoreFraming
    if nominal:
        opts |= Quartz.kCGWindowImageNominalResolution
    img = Quartz.CGWindowListCreateImage(Quartz.CGRectNull, Quartz.kCGWindowListOptionIncludingWindow,
                                         int(window_id), opts)
    return cgimage_to_pil(img)


def is_solid_black(im: Image.Image | None, level: int = 4) -> bool:
    """True for a capture with no pixel brighter than `level`: what window capture returns for
    windows an app draws outside the window server's reach (Lightroom's panel windows). Pure."""
    if im is None:
        return False
    rgb = im if im.mode == "RGB" else im.convert("RGB")
    return all(hi <= level for _, hi in rgb.getextrema())


def composite_windows(parts: list[tuple[Image.Image | None, list]], scale: float | None = None,
                      canvas_rect: tuple | None = None):
    """Paste window images (BACK to front) onto one canvas (global points). canvas_rect
    defaults to the union of all frames; pass the main window's frame (grown by any
    popups that should extend it) to clip off-window panels. scale = image px per point
    (default: the first part's). Returns (image, (x, y, w, h)). Pure."""
    parts = [(im, fr) for im, fr in parts if im is not None and fr[2] > 0 and fr[3] > 0]
    if not parts:
        raise ValueError("Nothing to composite: the window could not be captured "
                         "(Screen Recording permission, minimized, or on another Space?).")
    if scale is None:
        im0, fr0 = parts[0]
        scale = im0.width / fr0[2]
    ux, uy, uw, uh = canvas_rect or union_rect([tuple(fr) for _, fr in parts])
    canvas = Image.new("RGB", (max(1, round(uw * scale)), max(1, round(uh * scale))), (40, 40, 40))
    for im, (x, y, w, h) in parts:
        size = (max(1, round(w * scale)), max(1, round(h * scale)))
        if im.size != size:
            im = im.resize(size, Image.LANCZOS)
        canvas.paste(im, (round((x - ux) * scale), round((y - uy) * scale)))
    return canvas, (ux, uy, uw, uh)


def window_fingerprint(window_id: int | None, frame=None) -> dict | None:
    """Grayscale capture of one window at 1 px per point, for before/after change checks.
    {img, frame}; frame (global points) lets callers mask regions such as the caret."""
    if not window_id:
        return None
    try:
        im = capture_window(window_id, nominal=True)
    except Exception:
        return None
    if im is None:
        return None
    return {"img": im.convert("L"), "frame": tuple(frame) if frame else None}


_DEFAULT_WINDOW_FINGERPRINT = window_fingerprint


def downscale_fingerprint(fp: dict | None, factor: int = 4) -> dict | None:
    """Downscale an existing 1x fingerprint dict for cheap settle polling. Pure."""
    if not fp or fp.get("img") is None:
        return None
    im = fp["img"]
    if factor > 1 and im.width >= factor * 2 and im.height >= factor * 2:
        small = im.reduce(factor)
        return {"img": small, "frame": fp.get("frame"), "scale": 1.0 / factor}
    return {"img": im, "frame": fp.get("frame"), "scale": 1.0}


def window_fingerprint_quarter(window_id: int | None, frame=None) -> dict | None:
    """1/4-scale grayscale capture of one window for cheap settle polling.

    When window_fingerprint has not been monkeypatched, downscales RGB before converting to
    grayscale (16x fewer pixels). Otherwise delegates through window_fingerprint so test
    fakes keep working."""
    if not window_id:
        return None
    if window_fingerprint is not _DEFAULT_WINDOW_FINGERPRINT:
        return downscale_fingerprint(window_fingerprint(window_id, frame))
    try:
        im = capture_window(window_id, nominal=True)
    except Exception:
        return None
    if im is None:
        return None
    if im.width >= 8 and im.height >= 8:
        return {"img": im.reduce(4).convert("L"), "frame": tuple(frame) if frame else None, "scale": 0.25}
    return {"img": im.convert("L"), "frame": tuple(frame) if frame else None, "scale": 1.0}


def compare_fingerprints_fast(before: dict | None, after: dict | None, mask_rects=()) -> dict:
    """Compare two downscaled (or 1x) fingerprints for settle polling. Pure."""
    scale = (after or {}).get("scale", (before or {}).get("scale", 1.0))
    if scale < 1.0:
        return compare_fingerprints(before, after, mask_rects=mask_rects,
                                    level=25, min_pixels=2, caret_max_w=1)
    return compare_fingerprints(before, after, mask_rects=mask_rects)


def _mask(diff: Image.Image, frame, rects, pad: float = 3.0) -> None:
    """Black out global rects (e.g. the caret before and after) in a diff image, in place."""
    if not frame or not rects:
        return
    fx, fy, fw, fh = frame
    sx = diff.width / fw if fw else 1.0
    sy = diff.height / fh if fh else 1.0
    dr = ImageDraw.Draw(diff)
    for r in rects:
        if not r:
            continue
        x, y, w, h = r
        dr.rectangle([(x - pad - fx) * sx, (y - pad - fy) * sy,
                      (x + w + pad - fx) * sx, (y + h + pad - fy) * sy], fill=0)


def compare_fingerprints(before: dict | None, after: dict | None, mask_rects=(),
                         level: int = 40, min_pixels: int = 4, caret_max_w: int = 3) -> dict:
    """Pixel change between two window_fingerprint()s.

    A pixel counts when it moved more than `level` grey levels. Masked rects (global points,
    padded) are ignored. A change whose bounding box is at most `caret_max_w` px wide is a
    blinking caret, not an edit, so it is ignored too; a typed character moves the caret as
    well, so a real 1-char edit is always wider than that.
    Returns {changed (None if unknown), diff (mean), changed_px, bbox}. Pure."""
    if not before or not after or before.get("img") is None or after.get("img") is None:
        return {"changed": None, "diff": None, "changed_px": None, "bbox": None}
    a, b = before["img"], after["img"]
    if a.size != b.size:
        return {"changed": True, "diff": None, "changed_px": None, "bbox": None, "resized": True}
    from PIL import ImageChops
    d = ImageChops.difference(a, b)
    hist = d.histogram()
    mean = sum(i * c for i, c in enumerate(hist)) / max(1, a.width * a.height)
    if mask_rects:
        _mask(d, after.get("frame") or before.get("frame"), mask_rects)
        hist = d.histogram()
    count = sum(hist[level + 1:])
    if count:
        m = d.point([255 if i > level else 0 for i in range(256)])
        bbox = m.getbbox()
    else:
        bbox = None
    caret_only = bbox is not None and (bbox[2] - bbox[0]) <= caret_max_w
    changed = count >= min_pixels and not caret_only
    return {"changed": changed, "diff": round(mean, 3), "changed_px": count,
            "bbox": list(bbox) if bbox else None, "caret_blink_ignored": bool(caret_only and count)}


def build_panorama(displays: list[dict], grabs: list[Image.Image]) -> tuple[Image.Image, tuple]:
    """Stitch per-display grabs into the real arrangement at 1 px = 1 point.

    Returns (image, (min_x, min_y, w_pts, h_pts)). Gaps between displays are dark grey.
    """
    bx, by, bw, bh = union_rect([(d["x"], d["y"], d["w"], d["h"]) for d in displays])
    canvas = Image.new("RGB", (int(round(bw)), int(round(bh))), (40, 40, 40))
    for d, im in zip(displays, grabs):
        im = im.resize((int(round(d["w"])), int(round(d["h"]))), Image.LANCZOS)
        canvas.paste(im, (int(round(d["x"] - bx)), int(round(d["y"] - by))))
    return canvas, (bx, by, bw, bh)


def annotate(img: Image.Image, space: Space, displays: list[dict] | None, grid: int) -> None:
    """Draw display outlines/labels (panorama) and an optional grid labeled in IMAGE pixels."""
    dr = ImageDraw.Draw(img)
    if displays:
        for d in displays:
            x0, y0 = space.from_global(d["x"], d["y"])
            x1, y1 = space.from_global(d["x"] + d["w"], d["y"] + d["h"])
            dr.rectangle([x0, y0, x1 - 1, y1 - 1], outline=(0, 255, 255), width=2)
            dr.text((x0 + 6, y0 + 6), f"DISPLAY {d['index']}", fill=(0, 255, 255))
    if grid and grid > 0:
        grid = max(20, int(grid))  # a 1-px grid paints the whole image magenta
        for gx in range(0, img.width, grid):
            dr.line([(gx, 0), (gx, img.height)], fill=(255, 0, 255), width=1)
            dr.text((gx + 2, 2), str(gx), fill=(255, 255, 0))
        for gy in range(grid, img.height, grid):
            dr.line([(0, gy), (img.width, gy)], fill=(255, 0, 255), width=1)
            dr.text((2, gy + 2), str(gy), fill=(255, 255, 0))


def redact(img: Image.Image, rect: tuple, rects) -> int:
    """Fill each global-point rect in `rects` with solid black on `img`, which shows the global
    rect `rect` = (x, y, w, h) at any scale. Edges round outward (floor left/top, ceil
    right/bottom), so a fractional frame never leaves a sliver of the window showing. Rects
    outside the image are skipped. Returns how many were painted. In place. Pure."""
    ox, oy, w, h = rect
    if not w or not h:
        return 0
    sx, sy = img.width / w, img.height / h
    dr = ImageDraw.Draw(img)
    n = 0
    for r in rects or ():
        x, y, rw, rh = r
        x0, y0 = max(0.0, (x - ox) * sx), max(0.0, (y - oy) * sy)
        x1, y1 = min(float(img.width), (x + rw - ox) * sx), min(float(img.height), (y + rh - oy) * sy)
        if x1 <= x0 or y1 <= y0:
            continue
        dr.rectangle([math.floor(x0), math.floor(y0), math.ceil(x1) - 1, math.ceil(y1) - 1], fill=(0, 0, 0))
        n += 1
    return n


def encode(img: Image.Image, fmt: str = "jpeg", quality: int = 80) -> tuple[bytes, str]:
    fmt = (fmt or "jpeg").lower()
    buf = io.BytesIO()
    if fmt == "png":
        img.save(buf, format="PNG", compress_level=6)  # optimize=True cost ~5x the time for ~3%
        return buf.getvalue(), "image/png"
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue(), "image/jpeg"


def take(registry: SpaceRegistry, target: str, max_size: int = 1600, grid: int = 0,
         window_rect_fn=None, capture_fn=capture_rect, displays_fn=list_displays,
         window_fn=None, window_capture_fn=capture_window, redact_fn=None):
    """Capture `target` and register its coordinate space.

    target: "all" (panorama of every display), "1".."N" (display index), "window:<app or id>"
    (that window captured by id even when covered, plus its attached popups/sheets;
    `window_fn` resolves it), or an app name (the on-screen pixels of that app's front
    window; `window_rect_fn(app) -> (x, y, w, h, label)` resolves it).
    `redact_fn((x, y, w, h), app=None) -> [global rects]` names what to black out of an
    on-screen capture (windows of apps the guard refuses; `app` is the target of an app capture,
    so only windows in front of it count). It runs right before AND right after the capture and
    both answers are blacked out, so a guarded window that moves during the capture is still
    covered. It is not applied to a window capture, which holds only the target app's own
    windows. Returns (PIL image, Space).
    """
    target = (str(target).strip() or "all")
    t_lower = target.lower()
    pano_displays = None
    extra = {}
    displays = displays_fn() if (t_lower in ("all", "panorama") or target.isdigit()) else []
    hidden_before: list = []

    def before(rect, app=None):
        if redact_fn is not None:
            hidden_before.extend(redact_fn(rect, app=app) or ())

    if t_lower in ("all", "panorama"):
        before(union_rect([(d["x"], d["y"], d["w"], d["h"]) for d in displays]) if displays else (0, 0, 0, 0))
        grabs = [capture_fn(d["x"], d["y"], d["w"], d["h"]) for d in displays]
        raw, (ox, oy, w, h) = build_panorama(displays, grabs)
        kind, label = "panorama", f"all {len(displays)} displays"
        pano_displays = displays
    elif target.isdigit():
        idx = int(target)
        match = [d for d in displays if d["index"] == idx]
        if not match:
            raise ValueError(f"No display {idx}; displays are 1..{len(displays)}.")
        d = match[0]
        ox, oy, w, h = d["x"], d["y"], d["w"], d["h"]
        before((ox, oy, w, h))
        raw = capture_fn(ox, oy, w, h)
        kind, label = "display", f"display {idx}"
    elif target.lower().startswith("window:"):
        if window_fn is None:
            raise ValueError("Window capture needs window support.")
        win = window_fn(target)
        grabs = [(window_capture_fn(w["window_id"]), w["frame"]) for w in win["parts"]]
        main_img = next((im for (im, _), w in zip(grabs, win["parts"]) if w["window_id"] == win["window_id"]), None)
        # A solid-black child would paint over the real panel the main window already shows: drop it.
        black = [w["window_id"] for (im, _), w in zip(grabs, win["parts"]) if is_solid_black(im)]
        grabs = [(None if (w["window_id"] in black and w["window_id"] != win["window_id"]) else im, fr)
                 for (im, fr), w in zip(grabs, win["parts"])]
        scale = main_img.width / win["frame"][2] if main_img is not None and win["frame"][2] else None
        # Canvas = main window, grown only by higher-layer windows (menus, popovers);
        # same-layer child windows (panels, sheets) are clipped to the main window.
        grow = [tuple(wp["frame"]) for wp in win["parts"]
                if wp["window_id"] == win["window_id"] or wp["layer"] > win.get("layer", 0)]
        raw, (ox, oy, w, h) = composite_windows(grabs, scale, canvas_rect=union_rect(grow))
        kind = "window_capture"
        label = f"{_label_text(win['app']['name'], 60)} window {_label_text(win['title'])} id {win['window_id']}"
        skipped = [b for b in black if b != win["window_id"]]
        composited = len(win["parts"]) - 1 - len(skipped)
        if composited > 0:
            label += f" + {composited} child window(s) of the same app (panels, sheets, popups) composited"
        if skipped:
            label += f"; skipped {len(skipped)} solid-black panel window(s) {skipped} that window capture can't read"
        if win["window_id"] in black:
            label += (f". WARNING: window {win['window_id']} captures as solid black: the app draws it where "
                      f"window capture can't read it (Lightroom's panel windows do this). The image is NOT "
                      f"what is on screen. Capture the app's main window ('window:{win['app']['name']}') "
                      f"or its on-screen pixels (target='{win['app']['name']}') instead")
        extra = {"window_id": win["window_id"], "pid": win["pid"],
                 "part_ids": tuple(wp["window_id"] for wp in win["parts"])}
    else:
        if window_rect_fn is None:
            raise ValueError("App targets need accessibility support.")
        ox, oy, w, h, label = window_rect_fn(target)
        label = _label_text(label, 200)  # it quotes the window's title: untrusted
        before((ox, oy, w, h), app=target)
        raw = capture_fn(ox, oy, w, h)
        kind = "window"
    if redact_fn is not None and kind != "window_capture":
        after = redact_fn((ox, oy, w, h), app=target if kind == "window" else None) or []
        rects = list(dict.fromkeys(tuple(r) for r in list(hidden_before) + list(after)))
        hidden = redact(raw, (ox, oy, w, h), rects)
        if hidden:
            label += f"; {hidden} window(s) of guarded apps blacked out"
    iw, ih = fit_size(raw.width, raw.height, max_size)
    img = raw.resize((iw, ih), Image.LANCZOS) if (iw, ih) != raw.size else raw
    space = Space(id=registry.new_id(), target=target, kind=kind, origin_x=ox, origin_y=oy,
                  width_pts=w, height_pts=h, img_w=img.width, img_h=img.height, label=label, **extra)
    if pano_displays or grid:
        annotate(img, space, pano_displays, grid)
    registry.add(space)
    return img, space
