import json
import os
import time

import pytest

from t3cu import safety


def write_lock(owner, refreshed_ago=0, ttl=600, pid=None):
    now = time.time()
    safety.lock_path().write_text(json.dumps({
        "owner": owner, "pid": pid or os.getpid(), "acquired_at": now - refreshed_ago,
        "refreshed_at": now - refreshed_ago, "ttl": ttl}))


def test_acquire_free_lock():
    data = safety.acquire()
    assert data["owner"] == "tester" and data["pid"] == os.getpid()
    st = safety.lock_status()
    assert st["locked"] and st["mine"] and st["holder"] == "tester"


def test_refuse_when_other_owner_holds_live_lock():
    write_lock("neon")
    with pytest.raises(safety.Refused, match="locked by 'neon'"):
        safety.acquire()
    with pytest.raises(safety.Refused):
        safety.check_lock()
    assert safety.read_lock()["owner"] == "neon"  # untouched


def test_expired_lock_is_taken_over():
    write_lock("neon", refreshed_ago=700, ttl=600)
    assert not safety.lock_is_live(safety.read_lock())
    data = safety.check_lock()
    assert data["owner"] == "tester"


def test_dead_pid_lock_is_stale():
    write_lock("neon", pid=999_999)
    assert not safety.lock_is_live(safety.read_lock())
    assert safety.acquire()["owner"] == "tester"


def test_refresh_keeps_acquired_time_and_extends():
    first = safety.acquire(ttl=600)
    lk = safety.read_lock()
    lk["refreshed_at"] -= 500  # pretend 500 s passed
    safety.lock_path().write_text(json.dumps(lk))
    again = safety.check_lock()
    assert again["acquired_at"] == first["acquired_at"]
    assert time.time() - again["refreshed_at"] < 5
    assert safety.lock_status()["expires_in"] > 590


def test_nothing_breaks_a_live_lock_and_release_rules():
    write_lock("neon")
    with pytest.raises(safety.Refused):
        safety.release()
    with pytest.raises(safety.Refused):
        safety.acquire()
    assert safety.read_lock()["owner"] == "neon"
    safety.lock_path().unlink()
    assert safety.acquire()["owner"] == "tester"
    assert safety.release()["released"] is True
    assert safety.read_lock() is None


def test_auto_lock_off_requires_explicit_lock():
    with pytest.raises(safety.Refused, match="call lock first"):
        safety.check_lock(auto_acquire=False)
    safety.acquire()
    assert safety.check_lock(auto_acquire=False)["owner"] == "tester"


def test_stop_file_refuses():
    safety.check_stop()  # no file: fine
    safety.stop_path().write_text("")
    with pytest.raises(safety.Refused, match="Kill switch"):
        safety.check_stop()


@pytest.mark.parametrize("name,bundle", [
    ("T3 Code (Beta)", "com.t3tools.t3code"), ("T3 Code", ""), ("Terminal", "com.apple.Terminal"),
    ("Ghostty", ""), ("System Settings", ""), ("Claude", "com.anthropic.claudefordesktop"),
    ("ChatGPT", "com.openai.codex"), ("Herdr", "dev.herdr.app"), ("Antigravity IDE", ""),
    ("Whatever", "com.t3tools.t3code"),
])
def test_app_guard_blocks_defaults(name, bundle):
    with pytest.raises(safety.Refused, match="App guard"):
        safety.check_app(name, bundle)


def test_app_guard_allows_normal_apps_and_word_boundary():
    safety.check_app("Lightroom Classic", "com.adobe.LightroomClassicCC7")
    safety.check_app("Finder", "com.apple.finder")
    safety.check_app("Terminally Ill Game", "com.example.game")  # prefix but not at a word boundary


def test_app_guard_overrides(monkeypatch):
    monkeypatch.setenv("T3CU_ALLOW_APPS", "Terminal")
    safety.check_app("Terminal", "com.apple.Terminal")
    monkeypatch.setenv("T3CU_BLOCK_APPS", "Mail")
    with pytest.raises(safety.Refused):
        safety.check_app("Mail", "com.apple.mail")
    monkeypatch.setenv("T3CU_ALLOWLIST", "Lightroom Classic")
    safety.check_app("Lightroom Classic", "com.adobe.LightroomClassicCC7")
    with pytest.raises(safety.Refused, match="ALLOWLIST"):
        safety.check_app("Finder", "com.apple.finder")
    with pytest.raises(safety.Refused, match="can't identify"):
        safety.check_app("Lightroom Classic", "")  # allowlisted, but unidentified: fail closed


def test_audit_log_lines():
    safety.audit("type_text", {"length": 5}, "Lightroom Classic")
    safety.audit("click", {"x": 1, "y": 2}, "Finder", result="refused: x", target_app="Lightroom Classic")
    lines = [json.loads(l) for l in (safety.home() / "actions.log").read_text().splitlines()]
    assert lines[0]["tool"] == "type_text" and lines[0]["args"] == {"length": 5}
    assert lines[0]["owner"] == "tester" and lines[0]["frontmost"] == "Lightroom Classic"
    assert lines[1]["result"].startswith("refused") and lines[1]["target_app"] == "Lightroom Classic"


def test_atomic_write_text_is_private_and_cleans_up(tmp_path, monkeypatch):
    p = tmp_path / "x.json"
    safety.atomic_write_text(p, "{}", ".x.")
    assert p.read_text() == "{}" and (p.stat().st_mode & 0o777) == 0o600
    monkeypatch.setattr(safety.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("boom")))
    with pytest.raises(OSError):
        safety.atomic_write_text(p, "[]", ".x.")
    assert [q.name for q in tmp_path.iterdir()] == ["x.json"]
