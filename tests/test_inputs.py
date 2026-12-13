import pytest

from t3cu import inputs
from t3cu.inputs import KEYCODES, MOD_FLAGS, parse_combo


@pytest.mark.parametrize("combo,code,mods", [
    ("cmd+shift+s", KEYCODES["s"], ["cmd", "shift"]),
    ("Return", 36, []),
    ("esc", 53, []),
    ("command+option+i", KEYCODES["i"], ["cmd", "alt"]),
    ("ctrl+left", 123, ["ctrl"]),
    ("f5", 96, []),
    ("cmd+=", 24, ["cmd"]),
    ("cmd+-", 27, ["cmd"]),
    ("cmd++", 24, ["cmd", "shift"]),
    ("cmd+plus", 24, ["cmd", "shift"]),
    ("cmd+?", KEYCODES["/"], ["cmd", "shift"]),
    ("shift+?", KEYCODES["/"], ["shift"]),
    ("cmd+[", 33, ["cmd"]),
    ("cmd+comma", 43, ["cmd"]),
    ("cmd+1", 18, ["cmd"]),
    ("space", 49, []),
    ("pagedown", 121, []),
    ("+", 24, ["shift"]),
])
def test_parse_combo(combo, code, mods):
    c, m, _ = parse_combo(combo)
    assert c == code
    assert sorted(m) == sorted(mods)


@pytest.mark.parametrize("bad", ["", "cmd+", "hyper+s", "cmd+notakey"])
def test_parse_combo_rejects(bad):
    with pytest.raises(ValueError):
        parse_combo(bad)


def test_key_posts_down_up_with_flags(isolated_home):
    rec = isolated_home
    inputs.key("cmd+shift+s")
    flags = MOD_FLAGS["cmd"] | MOD_FLAGS["shift"]
    assert rec.events == [("key", KEYCODES["s"], True, flags), ("key", KEYCODES["s"], False, flags)]


def test_click_double_right(isolated_home):
    rec = isolated_home
    inputs.click(-500.5, -200, button="right", count=2)
    kinds = [(e[1], e[4], e[5]) for e in rec.events]
    assert kinds == [("move", "left", 1), ("down", "right", 1), ("up", "right", 1),
                     ("down", "right", 2), ("up", "right", 2)]
    assert rec.events[1][2:4] == (-500.5, -200)


def test_click_with_modifier_presses_and_releases(isolated_home):
    rec = isolated_home
    inputs.click(10, 10, modifiers="cmd")
    assert rec.events[0] == ("key", 55, True, MOD_FLAGS["cmd"])
    assert rec.events[-1] == ("key", 55, False, 0)
    assert all(e[6] == MOD_FLAGS["cmd"] for e in rec.events if e[0] == "mouse")


def test_drag_path(isolated_home):
    rec = isolated_home
    inputs.drag(0, 0, 100, -50, steps=4)
    ev = [e for e in rec.events if e[0] == "mouse"]
    assert ev[0][1] == "move" and ev[1][1] == "down"
    drags = [e[2:4] for e in ev if e[1] == "drag"]
    assert drags == [(25, -12.5), (50, -25), (75, -37.5), (100, -50)]
    assert ev[-1][1] == "up" and ev[-1][2:4] == (100, -50)


def test_type_text_unicode_and_newline(isolated_home):
    rec = isolated_home
    inputs.type_text("é😀\n")
    assert rec.events[:2] == [("unicode", "é", True), ("unicode", "é", False)]
    assert rec.events[2:4] == [("unicode", "😀", True), ("unicode", "😀", False)]
    assert rec.events[4:] == [("key", 36, True, 0), ("key", 36, False, 0)]


def test_scroll(isolated_home):
    rec = isolated_home
    inputs.scroll(5, 6, -3)
    assert rec.events == [("mouse", "move", 5, 6, "left", 1, 0), ("scroll", -3, 0)]


def test_bad_args():
    with pytest.raises(ValueError):
        inputs.click(0, 0, button="side")
    with pytest.raises(ValueError):
        inputs.click(0, 0, count=5)
