import pytest

from t3cu.coords import Space, SpaceRegistry, fit_size, resolve_point, union_rect

# An example three-display layout (global points).
MAIN = dict(x=0, y=0, w=1496, h=967)            # retina, 2x
TOP = dict(x=725, y=-1440, w=2560, h=1440)       # 1x
LEFT = dict(x=-1195, y=-1080, w=1920, h=1080)    # retina, 2x, negative origin


def space_for(d, raw_scale, max_size=1600, sid="s1"):
    """Simulate a capture: raw image = points * retina scale, then fit to max_size."""
    raw_w, raw_h = int(d["w"] * raw_scale), int(d["h"] * raw_scale)
    iw, ih = fit_size(raw_w, raw_h, max_size)
    return Space(id=sid, target="x", kind="display", origin_x=d["x"], origin_y=d["y"],
                 width_pts=d["w"], height_pts=d["h"], img_w=iw, img_h=ih)


def test_fit_size_keeps_aspect_and_never_upscales():
    assert fit_size(3840, 2160, 1600) == (1600, 900)
    assert fit_size(800, 600, 1600) == (800, 600)
    assert fit_size(1000, 3000, 1500) == (500, 1500)
    assert fit_size(5000, 10, 0) == (5000, 10)


def test_retina_negative_origin_display_round_trip():
    sp = space_for(LEFT, raw_scale=2.0)          # 3840x2160 raw -> 1600x900
    assert (sp.img_w, sp.img_h) == (1600, 900)
    # image center -> center of the display in global points
    gx, gy = sp.to_global(800, 450)
    assert gx == pytest.approx(-1195 + 960)
    assert gy == pytest.approx(-1080 + 540)
    # top-left and bottom-right corners
    assert sp.to_global(0, 0) == pytest.approx((-1195, -1080))
    assert sp.to_global(1600, 900) == pytest.approx((725, 0))
    # inverse
    assert sp.from_global(-235, -540) == pytest.approx((800, 450))


def test_retina_scale_does_not_change_mapping():
    """Same display captured at 1x or 2x maps identically once fitted (scale is the server's job)."""
    a = space_for(MAIN, raw_scale=1.0, max_size=10000)
    b = space_for(MAIN, raw_scale=2.0, max_size=10000)
    assert (a.img_w, b.img_w) == (1496, 2992)
    assert a.to_global(748, 483.5) == pytest.approx(b.to_global(1496, 967))


def test_non_retina_top_display():
    sp = space_for(TOP, raw_scale=1.0)            # 2560x1440 -> 1600x900
    assert sp.to_global(0, 0) == pytest.approx((725, -1440))
    assert sp.to_global(1600, 900) == pytest.approx((3285, 0))
    assert sp.sx == pytest.approx(1.6)


def test_panorama_union_and_mapping():
    x, y, w, h = union_rect([(d["x"], d["y"], d["w"], d["h"]) for d in (MAIN, TOP, LEFT)])
    assert (x, y, w, h) == (-1195, -1440, 3285 + 1195, 1440 + 967)
    iw, ih = fit_size(int(w), int(h), 1600)
    sp = Space(id="p", target="all", kind="panorama", origin_x=x, origin_y=y,
               width_pts=w, height_pts=h, img_w=iw, img_h=ih)
    # global origin of the main display maps into the image and back
    px, py = sp.from_global(0, 0)
    assert 0 < px < iw and 0 < py < ih
    assert sp.to_global(px, py) == pytest.approx((0, 0))
    assert sp.contains_global(-1195, -1080) and not sp.contains_global(-1196, 0)


def test_window_space():
    sp = Space(id="w", target="Lightroom", kind="window", origin_x=-1187, origin_y=-1042,
               width_pts=1904, height_pts=1034, img_w=1600, img_h=869)
    gx, gy = sp.to_global(100, 50)
    assert gx == pytest.approx(-1187 + 100 * 1904 / 1600)
    assert gy == pytest.approx(-1042 + 50 * 1034 / 869)


def test_registry_and_resolve_point():
    reg = SpaceRegistry(keep=3)
    with pytest.raises(ValueError, match="No screenshot"):
        resolve_point(reg, 1, 1, "last")
    assert resolve_point(reg, 5, 6, "global") == (5.0, 6.0, None)
    a = reg.add(space_for(LEFT, 2.0, sid=reg.new_id()))
    b = reg.add(space_for(MAIN, 2.0, sid=reg.new_id()))
    assert (a.id, b.id) == ("s1", "s2")
    gx, gy, sp = resolve_point(reg, 0, 0, "last")
    assert sp is b and (gx, gy) == (0, 0)
    gx, gy, sp = resolve_point(reg, 0, 0, "s1")
    assert sp is a and (gx, gy) == (-1195, -1080)
    with pytest.raises(ValueError, match="Unknown screenshot id"):
        resolve_point(reg, 0, 0, "s99")
    for _ in range(3):
        reg.add(space_for(MAIN, 2.0, sid=reg.new_id()))
    assert reg.get("s1") is None  # evicted (keep=3)


def test_describe_mentions_id_and_mapping():
    sp = space_for(LEFT, 2.0, sid="s7")
    d = sp.describe()
    assert "s7" in d and "-1195" in d and "1600x900" in d
