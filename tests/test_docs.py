"""Machine checks on the docs every agent reads: the policy line (a protected fact), the skill
checklist from Fable's step-4 overview, and honesty about what is unproven live."""
import re
from pathlib import Path

import pytest

from t3cu import server

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skill" / "t3-computer-use"


def flat(t):
    return re.sub(r"\s+", " ", t.lower())


@pytest.mark.parametrize("name,text", [("INSTRUCTIONS", lambda: server.INSTRUCTIONS),
                                       ("SKILL.md", lambda: (SKILL / "SKILL.md").read_text()),
                                       ("README.md", lambda: (ROOT / "README.md").read_text())])
def test_policy_line_says_never_everywhere(name, text):
    """BUILD-RULES: never click links in mail/messages; never payments, trades or sends."""
    f = flat(text())
    assert re.search(r"never click links in mail", f), name
    assert re.search(r"never (make|perform) payments, trades or sends", f), name


def test_one_skill_folder_named_after_the_server():
    assert [p.name for p in (ROOT / "skill").iterdir() if p.is_dir()] == ["t3-computer-use"]
    head = (SKILL / "SKILL.md").read_text().split("---")[1]
    assert re.search(r"^name: t3-computer-use$", head, re.M)
    assert not (SKILL / "TOOLS.md").exists()


def test_skill_checklist():
    t = (SKILL / "SKILL.md").read_text()
    assert len(t.splitlines()) <= 60
    steps = t.split("## Steps", 1)[1].split("\n## ", 1)[0]
    numbered = re.split(r"\n(?=\d\. \*\*)", steps.strip())
    assert len(numbered) == 7
    for step in numbered:
        assert "Done when" in step, step[:40]
    for f in SKILL.glob("*.md"):
        body = f.read_text()
        assert not re.search(r"T3CU_[A-Z]", body), f.name                       # no environment settings
        assert not re.search(r"20\d\d-\d\d-\d\d", body), f.name                  # no dates
        assert not re.search(r"\b(test|live)_\w+\.py", body), f.name             # no test-file names
    for sibling in ("APPS.md", "RECOVERY.md"):
        assert f"]({sibling})" in t, sibling


def test_unproven_capabilities_are_labelled():
    apps, skill = (SKILL / "APPS.md").read_text(), (SKILL / "SKILL.md").read_text()
    assert "Lightroom Classic (sliders live-proven, the rest unproven live)" in apps
    assert "Unproven live" in skill.split("**Gated foreground**", 1)[1].split("\n", 1)[0]
    readme = flat((ROOT / "README.md").read_text())
    assert "unproven" in readme and "lightroom" in readme


def test_lightroom_shortcuts_are_foreground_work():
    t = (SKILL / "APPS.md").read_text()
    lr = t.split("## Lightroom Classic", 1)[1].split("\n## ", 1)[0]
    assert "menu key equivalents" in lr and "gated foreground" in lr.lower()


def test_lightroom_primary_route_is_background_set_value_with_revert():
    lr = (SKILL / "APPS.md").read_text().split("## Lightroom Classic", 1)[1].split("\n## ", 1)[0]
    first = next(l for l in lr.splitlines() if l.startswith("- "))
    assert "set_value" in first and "primary route" in first and "Window > Develop" in first
    assert "revert_value" in lr and "History" in lr


def test_finish_names_a_close_route_and_the_lock():
    t = (SKILL / "SKILL.md").read_text()
    finish = t.split("7. **Finish.**", 1)[1].split("\n## ", 1)[0]
    assert "saving no" in finish and "foreground" in finish and "`mine`" in finish


def test_lightroom_rev2_live_facts_and_revert_caveat():
    lr = (SKILL / "APPS.md").read_text().split("## Lightroom Classic", 1)[1].split("\n## ", 1)[0]
    flat_lr = flat(lr)
    assert "(develop has more than the default 30) (same centre y)" not in flat_lr
    assert "same photo and only while nobody else has moved the slider" in flat_lr
    assert "glow section" in flat_lr and "halation" in flat_lr
    for name in ("amount", "range", "spread", "warmth", "direction", "softness"):
        assert name in flat_lr
    assert "color mixer" in flat_lr and "purple, magenta, blue" in flat_lr
    assert "masks are foreground only" in flat_lr and "select background, range, brush" in flat_lr
    assert "re-find refs" in flat_lr
