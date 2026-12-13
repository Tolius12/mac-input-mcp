"""Sol review of PR #1 (2026-12-10): window-inventory failure refuses capture, numeric window
screenshots guard the owner before reading its windows, accessibility writes re-check the
driver lock, and the private folder fails closed. All mocked."""
import os
import time

import pytest

from conftest import FOREIGN_PID
from t3cu import ax, safety, server
from test_background import desk  # noqa: F401
from test_hardening import TERM, apps, log_rows  # noqa: F401
from test_round2 import TE, te  # noqa: F401


def test_an_empty_window_inventory_refuses_the_capture(monkeypatch):
    monkeypatch.setattr(ax, "cg_windows", lambda *a, **k: [])  # CGWindowListCopyWindowInfo returned None
    with pytest.raises(safety.Refused, match="fail closed"):
        server._redact_rects((0, 0, 100, 100))


def test_a_missing_window_id_is_reported_without_resolving_anything(apps, monkeypatch):
    monkeypatch.setattr(ax, "window_owner", lambda wid: None)
    monkeypatch.setattr(ax, "resolve_window", lambda spec: pytest.fail("resolved without an owner"))
    with pytest.raises(ValueError, match="No window with id 12345"):
        server._guarded_window("window:12345")


class _El:
    pass


def test_ax_write_refused_when_the_lock_changes_hands_during_the_snapshots(te, isolated_home, monkeypatch):
    el = _El()
    server.REFS._els["e1"] = el
    monkeypatch.setattr(ax, "element_record", lambda e, refs=None: {"role": "AXTextField", "value": "x"})
    monkeypatch.setattr(ax, "element_app", lambda e: TE)
    sets = []
    monkeypatch.setattr(ax, "set_value", lambda e, v: sets.append(v) or (True, "ok"))

    def snapshots(pids):
        now = time.time()  # the lock expires and another agent takes it while 'before' is read
        safety._write_lock({"owner": "other", "pid": FOREIGN_PID, "session": "s", "acquired_at": now,
                            "refreshed_at": now, "ttl": 600})
        return {}
    monkeypatch.setattr(server, "_snapshots", snapshots)
    with pytest.raises(RuntimeError, match="REFUSED: .*no longer this agent's.*'other'"):
        server.set_value("agent", ref="e1")
    assert sets == []
    assert log_rows()[-1]["result"].startswith("refused")


def test_private_dir_refuses_a_folder_it_cannot_make_private(tmp_path, monkeypatch):
    d = tmp_path / "shared"
    d.mkdir()
    os.chmod(d, 0o777)
    monkeypatch.setattr(safety.os, "chmod", lambda *a, **k: (_ for _ in ()).throw(PermissionError("not owner")))
    with pytest.raises(safety.Refused, match="mode 0700.*fail closed"):
        safety.private_dir(d)


def test_private_dir_tightens_and_accepts_its_own_folder(tmp_path):
    d = tmp_path / "mine"
    d.mkdir()
    os.chmod(d, 0o755)
    assert safety.private_dir(d) == d
    assert d.stat().st_mode & 0o777 == 0o700
