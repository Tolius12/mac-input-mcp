"""T3 Code thread linkage: env -> owner, status file, audit log, indicator menu. Mocked."""
import json
import time

from t3cu import safety, status, statusbar, t3link

DELEG = ("thread:delegated-task:command%3Amcp%3Aaaaaaaaa-0000-4000-8000-000000000003"
         "%3Adelegate-task%3Abbbbbbbb-0000-4000-8000-000000000004")
PLAIN = "00000000-0000-4000-8000-000000000001"
ENV_ID = "00000000-0000-4000-8000-000000000002"


def test_short_thread_takes_the_last_uuid_block():
    assert t3link.short_thread(PLAIN) == "00000000"
    assert t3link.short_thread(DELEG) == "bbbbbbbb"
    assert t3link.short_thread("mcp:abc_def-xyz12345") == "mcpabcde"
    assert t3link.short_thread("") is None and t3link.short_thread(None) is None


def test_default_owner_names_the_agent_and_the_thread():
    assert t3link.default_owner({"T3CODE_THREAD_ID": PLAIN, "CLAUDECODE": "1"}) == "claude·00000000"
    assert t3link.default_owner({"T3CODE_THREAD_ID": PLAIN, "CODEX_HOME": "/x"}) == "codex·00000000"
    assert t3link.default_owner({"T3CODE_THREAD_ID": PLAIN, "ANTIGRAVITY_X": "1"}) == "antigravity·00000000"
    assert t3link.default_owner({"T3CODE_THREAD_ID": PLAIN}) == "agent·00000000"
    assert t3link.default_owner({}) is None


def test_owner_prefers_t3cu_owner_then_the_thread_then_unknown(monkeypatch):
    monkeypatch.setenv("T3CODE_THREAD_ID", PLAIN)
    monkeypatch.setenv("CLAUDECODE", "1")
    assert safety.owner() == "tester"
    monkeypatch.delenv("T3CU_OWNER")
    assert safety.owner() == "claude·00000000"
    monkeypatch.delenv("T3CODE_THREAD_ID")
    assert safety.owner() == "unknown"


def test_environment_id_file(tmp_path):
    p = tmp_path / "environment-id"
    assert t3link.environment_id(p) is None
    p.write_text(ENV_ID + "\n")
    assert t3link.environment_id(p) == ENV_ID
    p.write_text("../../etc/passwd")
    assert t3link.environment_id(p) is None


def test_open_url_and_in_app_link():
    assert t3link.open_url(PLAIN, ENV_ID) == f"t3code://threads/{ENV_ID}/{PLAIN}"
    # an already-encoded delegated id is passed through, not double-encoded
    assert t3link.open_url(DELEG, ENV_ID) == f"t3code://threads/{ENV_ID}/{DELEG}"
    assert t3link.open_url(PLAIN, None) is None and t3link.open_url(None, ENV_ID) is None
    assert t3link.thread_link(PLAIN) == f"t3-thread://v1/{PLAIN}"


def test_thread_action_opens_when_t3_can_else_copies():
    a = {"t3_thread_id": PLAIN, "t3_environment_id": ENV_ID}
    assert t3link.thread_action(a, lambda u: True) == ("open", f"t3code://threads/{ENV_ID}/{PLAIN}")
    assert t3link.thread_action(a, lambda u: False) == ("copy", f"t3-thread://v1/{PLAIN}")
    assert t3link.thread_action({"t3_thread_id": PLAIN}, lambda u: True) == ("copy", f"t3-thread://v1/{PLAIN}")
    assert t3link.thread_action({}, lambda u: True) is None


def test_status_file_carries_schema_and_thread(isolated_home, monkeypatch, tmp_path):
    monkeypatch.setenv("T3CODE_THREAD_ID", PLAIN)
    monkeypatch.setenv("T3CODE_DESKTOP_HOST_SCOPE", "0000000000000000000000000000000a")
    envf = tmp_path / "eid"
    envf.write_text(ENV_ID)
    monkeypatch.setattr(t3link, "ENV_FILE", envf)
    st = status.Status(start_thread=False)
    st.touch()
    rec = json.loads(st.path.read_text())
    assert rec["schema"] == 1 and rec["t3_thread_id"] == PLAIN
    assert rec["t3_host_scope"] == "0000000000000000000000000000000a" and rec["t3_environment_id"] == ENV_ID
    st.close()


def test_status_file_outside_t3_has_no_thread_fields(isolated_home):
    st = status.Status(start_thread=False)
    st.touch()
    rec = json.loads(st.path.read_text())
    assert rec["schema"] == 1 and not any(k.startswith("t3_") for k in rec)
    st.close()


def test_audit_rows_carry_the_thread(isolated_home, monkeypatch):
    safety.audit("click", {"x": 1}, "Finder")
    monkeypatch.setenv("T3CODE_THREAD_ID", PLAIN)
    monkeypatch.setenv("T3CODE_DESKTOP_HOST_SCOPE", "abc")
    safety.audit("click", {"x": 2}, "Finder")
    rows = [json.loads(x) for x in (safety.home() / "actions.log").read_text().splitlines()]
    assert "t3_thread_id" not in rows[0]
    assert rows[1]["t3_thread_id"] == PLAIN and rows[1]["t3_host_scope"] == "abc"


def test_indicator_menu_shows_the_thread():
    now = time.time()
    rec = {"owner": "claude·00000000", "pid": 990500, "state": "working", "started_at": now - 1,
           "updated_at": now, "progress_at": now, "t3_thread_id": PLAIN, "t3_environment_id": ENV_ID,
           "_path": "/x"}
    m = statusbar.build_model([rec], None, False, now, lambda p: True)
    a = m["agents"][0]
    assert "    T3 thread: 00000000" in statusbar.menu_lines(a)
    assert t3link.thread_action(a, lambda u: True)[0] == "open"
    assert m["pill"]["fill"] == "#D97757"  # claude·… still reads as the Claude family
