"""Coordinate spaces. Pure math, no macOS calls, so it is fully unit-testable.

Every screenshot covers a rectangle of GLOBAL points (Quartz space: origin at the
main display's top-left, y grows downward, other displays may have negative
origins). The image the model sees has its own pixel size (after retina capture
and downscaling). One linear map links the two:

    global_x = origin_x + img_x * (width_pts  / img_w)
    global_y = origin_y + img_y * (height_pts / img_h)
"""
from __future__ import annotations

from dataclasses import dataclass, asdict, field
import itertools
import time


@dataclass
class Space:
    """The coordinate space of one screenshot."""
    id: str
    target: str          # what was captured: "all", "1", "2", app name...
    kind: str            # "panorama" | "display" | "window" (AX frame) | "window_capture" (by id)
    origin_x: float      # global points of the image's top-left
    origin_y: float
    width_pts: float     # extent in global points
    height_pts: float
    img_w: int           # pixel size of the image returned to the model
    img_h: int
    created: float = field(default_factory=time.time)
    label: str = ""      # human description, e.g. window title
    window_id: int | None = None  # kind == "window": the captured window (background target)
    pid: int | None = None        # kind == "window": its owning process
    part_ids: tuple = ()          # window_capture: ids of the same-app windows composited in

    @property
    def sx(self) -> float:
        return self.width_pts / self.img_w

    @property
    def sy(self) -> float:
        return self.height_pts / self.img_h

    def to_global(self, x: float, y: float) -> tuple[float, float]:
        return self.origin_x + x * self.sx, self.origin_y + y * self.sy

    def from_global(self, gx: float, gy: float) -> tuple[float, float]:
        return (gx - self.origin_x) / self.sx, (gy - self.origin_y) / self.sy

    def contains_global(self, gx: float, gy: float) -> bool:
        return (self.origin_x <= gx < self.origin_x + self.width_pts
                and self.origin_y <= gy < self.origin_y + self.height_pts)

    def describe(self) -> str:
        return (f"Screenshot id '{self.id}' ({self.kind}: {self.label or self.target}). "
                f"Image is {self.img_w}x{self.img_h} px. Pass x,y in THIS image's pixels "
                f"(origin top-left, y down) with space='{self.id}' (or 'last') to click/move/drag/scroll; "
                f"the server converts to global screen points. "
                f"Mapping: global = ({self.origin_x:.0f} + x*{self.sx:.4f}, {self.origin_y:.0f} + y*{self.sy:.4f}). "
                f"Covers global rect x={self.origin_x:.0f}..{self.origin_x + self.width_pts:.0f}, "
                f"y={self.origin_y:.0f}..{self.origin_y + self.height_pts:.0f}.")

    def to_dict(self) -> dict:
        d = asdict(self)
        d["scale_x"] = round(self.sx, 6)
        d["scale_y"] = round(self.sy, 6)
        return d


def fit_size(w: int, h: int, max_size: int) -> tuple[int, int]:
    """Downscale (never upscale) so the long edge is <= max_size, keeping aspect."""
    if max_size <= 0 or max(w, h) <= max_size:
        return w, h
    k = max_size / max(w, h)
    return max(1, round(w * k)), max(1, round(h * k))


def union_rect(rects: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    """Bounding box (x, y, w, h) of several (x, y, w, h) rects."""
    minx = min(r[0] for r in rects)
    miny = min(r[1] for r in rects)
    maxx = max(r[0] + r[2] for r in rects)
    maxy = max(r[1] + r[3] for r in rects)
    return minx, miny, maxx - minx, maxy - miny


class SpaceRegistry:
    """In-memory store of screenshot spaces, with short ids s1, s2, ..."""

    def __init__(self, keep: int = 100):
        self._spaces: dict[str, Space] = {}
        self._counter = itertools.count(1)
        self._keep = keep
        self.last_id: str | None = None

    def new_id(self) -> str:
        return f"s{next(self._counter)}"

    def add(self, space: Space) -> Space:
        self._spaces[space.id] = space
        self.last_id = space.id
        while len(self._spaces) > self._keep:
            self._spaces.pop(next(iter(self._spaces)))
        return space

    def get(self, sid: str) -> Space | None:
        if sid in ("", "last"):
            return self._spaces.get(self.last_id) if self.last_id else None
        return self._spaces.get(sid)

    @property
    def last(self) -> Space | None:
        return self.get("last")


def resolve_point(registry: SpaceRegistry, x: float, y: float, space: str) -> tuple[float, float, Space | None]:
    """Convert (x, y) given in `space` ('global', 'last' or a screenshot id) to global points."""
    space = (space or "last").strip()
    if space.lower() == "global":
        return float(x), float(y), None
    sp = registry.get(space)
    if sp is None:
        if space in ("", "last"):
            raise ValueError("No screenshot taken yet: call screenshot first, or pass space='global'.")
        raise ValueError(f"Unknown screenshot id '{space}' (it may have expired). Take a new screenshot.")
    gx, gy = sp.to_global(x, y)
    return gx, gy, sp
