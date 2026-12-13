"""Exact T3 model detection (level 1): the thread's model from T3's CLI, short labels, family
colors, the ghost pointer's owner kept in step with the lock and the pill, and the additive
status fields. The CLI is always a fake runner here: no test runs the real `t3`."""
import json
import subprocess
import threading

import pytest

from conftest import FakeProc
from t3cu import colors, ghost, safety, server, status, t3link
from test_background import desk, out  # noqa: F401
from test_hardening import apps, log_rows  # noqa: F401

TID = "00000000-0000-4000-8000-000000000001"
CLI = "/opt/fake/t3"


class Runner:
    """Stands in for subprocess.run: answers `t3 thread show` from `self.thread`."""

    def __init__(self, provider="claudeAgent", model="claude-opus-5-5"):
        self.thread = {"providerInstanceId": provider, "model": model, "title": "private title"}
        self.calls = []
        self.returncode = 0
        self.stdout = None
        self.exc = None

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.exc:
            raise self.exc
        body = self.stdout if self.stdout is not None else json.dumps({"thread": self.thread, "messages": []})
        return subprocess.CompletedProcess(argv, self.returncode, stdout=body, stderr="")


@pytest.fixture
def t3env(monkeypatch):
    monkeypatch.setenv("T3CODE_THREAD_ID", TID)
    monkeypatch.setenv("T3CODE_CLI_PATH", CLI)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.delenv("T3CU_OWNER", raising=False)
    r = Runner()
    monkeypatch.setattr(t3link, "_RUNNER", r)
    t3link.clear_model_cache()
    return r


# --- thread_model ---------------------------------------------------------------------------------

def _cli(provider, model):
    def run(argv, **kw):
        return subprocess.CompletedProcess(
            argv, 0, stdout=json.dumps({"thread": {"providerInstanceId": provider, "model": model}}), stderr="")
    return run


@pytest.mark.parametrize("cli,env,want", [
    (("claudeAgent", "claude-opus-5-5"), ("codex", "gpt-6-astra"), ("claudeAgent", "claude-opus-5-5")),
    ((None, "claude-opus-5-5"), ("codex", None), ("codex", "claude-opus-5-5")),
    (("claudeAgent", None), (None, None), ("claudeAgent", None)),
    (("claudeAgent", None), (None, "gpt-6-astra"), ("claudeAgent", "gpt-6-astra")),
    (("claudeAgent", None), ("codex", "gpt-6-astra"), ("codex", "gpt-6-astra")),
    (("claudeAgent", None), ("codex", None), ("claudeAgent", None)),
    ((None, None), (None, "gpt-6-astra"), (None, "gpt-6-astra")),
    ((None, None), ("codex", None), ("codex", None)),
    ((123, ["x"]), ("codex", "gpt-6-astra"), ("codex", "gpt-6-astra")),   # non-string CLI fields are dropped
])
def test_cli_first_env_fills_the_gaps(cli, env, want):
    t3link.clear_model_cache()
    e = {"T3CODE_THREAD_ID": TID, "T3CODE_CLI_PATH": CLI}
    e.update({k: v for k, v in zip(("T3CODE_PROVIDER_INSTANCE_ID", "T3CODE_MODEL"), env) if v})
    assert t3link.thread_model(env=e, runner=_cli(*cli), max_age=0) == want


def test_asks_the_cli_for_two_fields_without_messages_or_a_shell(t3env):
    assert t3link.thread_model() == ("claudeAgent", "claude-opus-5-5")
    argv, kw = t3env.calls[0]
    assert argv == [CLI, "thread", "show", TID, "--messages", "0", "--json"]
    assert kw["shell"] is False and kw["timeout"] == 2.0 and kw["stdin"] == subprocess.DEVNULL


def test_answers_are_cached_and_refresh_picks_up_a_model_switch(t3env):
    assert t3link.thread_model()[1] == "claude-opus-5-5"
    t3env.thread["model"], t3env.thread["providerInstanceId"] = "gemini-4-neon", "antigravity"
    assert t3link.thread_model()[1] == "claude-opus-5-5" and len(t3env.calls) == 1   # cached
    assert t3link.cached_thread_model()[1] == "claude-opus-5-5" and len(t3env.calls) == 1
    assert t3link.refresh_thread_model() == ("antigravity", "gemini-4-neon") and len(t3env.calls) == 2
    assert t3link.refresh_thread_model(max_age=60) == ("antigravity", "gemini-4-neon") and len(t3env.calls) == 2


@pytest.mark.parametrize("break_it", [
    lambda r: setattr(r, "returncode", 1),
    lambda r: setattr(r, "stdout", "not json"),
    lambda r: setattr(r, "stdout", json.dumps({"thread": "nope"})),
    lambda r: setattr(r, "stdout", json.dumps([1, 2])),
    lambda r: setattr(r, "exc", subprocess.TimeoutExpired("t3", 2.0)),
    lambda r: setattr(r, "exc", FileNotFoundError("t3")),
])
def test_any_failure_is_quiet_and_none(break_it, t3env):
    break_it(t3env)
    assert t3link.thread_model() == (None, None)


def test_odd_values_from_the_cli_are_dropped(t3env):
    t3env.thread.update(providerInstanceId="x" * 200, model="bad model; rm -rf /")
    assert t3link.thread_model() == (None, None)


def test_the_cli_beats_launch_time_env_vars(t3env, monkeypatch):
    """A launch-time T3CODE_MODEL must not mask a model switched mid-thread."""
    monkeypatch.setenv("T3CODE_MODEL", "gpt-6-astra")
    monkeypatch.setenv("T3CODE_PROVIDER_INSTANCE_ID", "codex")
    assert t3link.thread_model() == ("claudeAgent", "claude-opus-5-5") and len(t3env.calls) == 1


def test_env_vars_are_the_fallback_when_the_cli_is_missing_or_fails(t3env, monkeypatch):
    monkeypatch.setenv("T3CODE_MODEL", "gpt-6-astra")
    monkeypatch.setenv("T3CODE_PROVIDER_INSTANCE_ID", "codex")
    monkeypatch.delenv("T3CODE_CLI_PATH")
    assert t3link.thread_model() == ("codex", "gpt-6-astra") and t3env.calls == []
    monkeypatch.setenv("T3CODE_CLI_PATH", CLI)
    t3env.returncode = 1
    assert t3link.thread_model() == ("codex", "gpt-6-astra") and len(t3env.calls) == 1


@pytest.mark.parametrize("env", [
    {},                                                          # outside T3
    {"T3CODE_THREAD_ID": TID},                                   # no CLI
    {"T3CODE_THREAD_ID": TID, "T3CODE_CLI_PATH": "t3"},          # relative CLI path
    {"T3CODE_THREAD_ID": "--help", "T3CODE_CLI_PATH": CLI},      # a thread id that looks like a flag
])
def test_nothing_is_run_without_a_safe_thread_id_and_cli(env, t3env):
    assert t3link.thread_model(env=env) == (None, None) and t3env.calls == []


# --- labels and colors ----------------------------------------------------------------------------

@pytest.mark.parametrize("model,label", [
    ("claude-opus-5-5", "Opus 5.5"), ("claude-sonnet-5-5", "Sonnet 5.5"), ("claude-fable-5-2", "Fable 5.2"),
    ("claude-haiku-5-5", "Haiku 5.5"), ("claude-opus-4-1-20250805", "Opus 4.1"),
    ("anthropic/claude-opus-5-5[1m]", "Opus 5.5"),
    ("gemini-4-neon", "Gemini 4 Neon"), ("gemini-4-carbon", "Gemini 4 Carbon"), ("gemini-2.5-pro", "Gemini 2.5 Pro"),
    ("gpt-6.2-sol", "GPT-6.2 Sol"), ("gpt-6.2-astra", "GPT-6.2 Astra"), ("gpt-6-astra", "GPT-6 Astra"),
    ("gpt-5-codex", "GPT-5 Codex"), ("grok-4.7", "Grok 4.7"),
    ("llama-3-1-70b-instruct", "Llama 3.1 70b Instruct"),
])
def test_format_model_label(model, label):
    assert t3link.format_model_label(model) == label


def test_format_model_label_fallbacks():
    long = t3link.format_model_label("some-very-long-experimental-model-name-v9")
    assert len(long) <= t3link.LABEL_MAX and long.endswith("…")
    assert t3link.format_model_label(None, "claudeAgent") == "Claude"
    assert t3link.format_model_label("", "antigravity") == "Antigravity"
    assert t3link.format_model_label(None) is None


@pytest.mark.parametrize("owner,family", [
    ("Opus 5.5·00000000", "claude"), ("Sonnet 5.5·00000000", "claude"), ("Fable 5.2·00000000", "claude"),
    ("Haiku 5.5·00000000", "claude"), ("claude·00000000", "claude"),
    ("GPT-6.2 Sol·00000000", "openai"), ("GPT-6.2 Astra·00000000", "openai"), ("codex·00000000", "openai"),
    ("GPT-6 Terra·0", "openai"), ("GPT-6 Luna·0", "openai"),
    ("Gemini 4 Neon·00000000", "gemini"), ("Gemini 4 Carbon·00000000", "gemini"),
    ("Gemini 4 Hydrogen·00000000", "gemini"), ("antigravity·00000000", "gemini"),
    ("Grok 4.7·00000000", "other"), ("agent·00000000", "other"),
    ("console-agent·1", "other"), ("terraform·1", "other"), ("solver", "other"), ("resolver", "other"),
    ("lunar", "other"), ("claudecode", "claude"), ("geminicli", "gemini"), ("codexcli", "openai"),
    ("gpt5", "openai"), ("luna-review", "openai"),
])
def test_family_follows_the_model_label(owner, family):
    assert colors.family(owner) == family


def test_gemini_launched_through_another_app_is_still_blue(t3env, monkeypatch):
    monkeypatch.delenv("CLAUDECODE")
    monkeypatch.setenv("CURSOR_AGENT", "1")
    t3env.thread.update(providerInstanceId="cursor", model="gemini-4-neon")
    t3link.refresh_thread_model()
    assert safety.owner() == "Gemini 4 Neon·00000000"
    assert colors.model_color(safety.owner()) == colors.GEMINI


# --- owner -------------------------------------------------------------------------------------------

def test_owner_is_model_then_agent_then_unknown(t3env, monkeypatch):
    assert safety.owner() == "Opus 5.5·00000000"
    monkeypatch.setenv("T3CU_OWNER", "reviewer")
    assert safety.owner() == "reviewer"                      # the override still wins
    monkeypatch.delenv("T3CU_OWNER")
    t3env.returncode = 1
    t3link.refresh_thread_model()
    assert safety.owner() == "Opus 5.5·00000000"             # one failed lookup keeps T3's last answer
    t3link.clear_model_cache()
    t3link.refresh_thread_model()
    assert safety.owner() == "claude·00000000"               # T3 never answered: the agent app's name
    monkeypatch.delenv("T3CODE_THREAD_ID")
    assert safety.owner() == "unknown"


def test_a_failed_lookup_keeps_the_last_answer(t3env, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(t3link.time, "monotonic", lambda: clock[0])
    assert t3link.refresh_thread_model() == ("claudeAgent", "claude-opus-5-5")
    t3env.exc = subprocess.TimeoutExpired("t3", 2.0)
    clock[0] += 20
    assert t3link.refresh_thread_model(max_age=5.0) == ("claudeAgent", "claude-opus-5-5") and len(t3env.calls) == 2
    assert safety.owner() == "Opus 5.5·00000000"
    clock[0] += 20
    assert t3link.refresh_thread_model(max_age=5.0) == ("claudeAgent", "claude-opus-5-5") and len(t3env.calls) == 2  # backoff
    t3env.exc = None
    t3env.thread.update(providerInstanceId="antigravity", model="gemini-4-neon")
    clock[0] += t3link.FAIL_BACKOFF
    assert t3link.refresh_thread_model(max_age=5.0) == ("antigravity", "gemini-4-neon") and len(t3env.calls) == 3


def test_stale_action_refresh_does_not_wait_for_the_cli(t3env, monkeypatch):
    """A stale label is refreshed in the background (single flight): the action never waits on
    the T3 CLI, and the ghost is relabelled when the answer arrives."""
    import threading
    import time as _t
    monkeypatch.setenv("T3CU_GHOST", "1")
    proc = FakeProc()
    server.GHOST = ghost.GhostClient(popen=lambda *a, **k: proc)
    assert t3link.thread_model() == ("claudeAgent", "claude-opus-5-5")
    server.GHOST.move(1, 1)
    key = next(iter(t3link._CACHE))
    w, a, ok = t3link._CACHE[key]
    t3link._CACHE[key] = (w - 10, a, ok)
    gate = threading.Event()
    calls = []

    def slow(argv, **kw):
        calls.append(argv)
        gate.wait(5)
        return t3env(argv, **kw)
    monkeypatch.setattr(t3link, "_RUNNER", slow)
    t3env.thread.update(providerInstanceId="antigravity", model="gemini-4-neon")
    t0 = _t.monotonic()
    server._refresh_owner(server.ACTION_MODEL_MAX_AGE)
    assert _t.monotonic() - t0 < 0.1
    server._refresh_owner(server.ACTION_MODEL_MAX_AGE)
    gate.set()
    end = _t.monotonic() + 2
    while key in getattr(t3link, "_IN_FLIGHT", ()) and _t.monotonic() < end:
        _t.sleep(0.01)
    for _ in range(200):          # on_done runs just after the in-flight mark is cleared
        if {"op": "owner", "name": "Gemini 4 Neon·00000000"} in proc.lines():
            break
        _t.sleep(0.01)
    assert len(calls) == 1                                   # single flight
    assert t3link.cached_thread_model()[1] == "gemini-4-neon"
    assert {"op": "owner", "name": "Gemini 4 Neon·00000000"} in proc.lines()


# --- the ghost pointer --------------------------------------------------------------------------------

def test_ghost_defaults_to_the_same_owner_as_the_lock(t3env, monkeypatch):
    monkeypatch.setenv("T3CU_GHOST", "1")
    spawned = []
    g = ghost.GhostClient(popen=lambda argv, **k: spawned.append(argv) or FakeProc(argv))
    assert g.owner == safety.owner() == "Opus 5.5·00000000"
    g.move(1, 2)
    assert spawned[0][-2:] == ["--owner", "Opus 5.5·00000000"]


def test_set_owner_relabels_a_running_ghost_only_when_it_changes(monkeypatch):
    monkeypatch.setenv("T3CU_GHOST", "1")
    proc = FakeProc()
    g = ghost.GhostClient(owner="Opus 5.5·0", popen=lambda *a, **k: proc)
    assert g.set_owner("Gemini 4 Neon·0") is False and g.owner == "Gemini 4 Neon·0"   # not started: kept
    g.move(1, 1)
    assert g.set_owner("Gemini 4 Neon·0") is False                                     # unchanged
    assert g.set_owner("GPT-6.2 Sol·0") is True
    assert proc.lines()[-1] == {"op": "owner", "name": "GPT-6.2 Sol·0"}
    assert g.status() == "on (GPT-6.2 Sol·0)"


def test_owner_message_is_validated_and_recolors_the_state():
    assert ghost.parse_message('{"op": "owner", "name": "  Gemini   4 Neon·0 "}') == {"op": "owner", "name": "Gemini 4 Neon·0"}
    assert ghost.parse_message('{"op": "owner", "name": ""}') is None
    assert ghost.parse_message('{"op": "owner", "name": 5}') is None
    long = ghost.parse_message(json.dumps({"op": "owner", "name": "x" * 500}))
    assert len(long["name"]) == ghost.OWNER_MAX
    st = ghost.GhostState()
    st.drawn_alpha = 1.0
    st.handle({"op": "owner", "name": "Gemini 4 Neon·0"}, 1.0)
    assert st.owner == "Gemini 4 Neon·0" and st.drawn_alpha is None       # repaint with the new name
    assert ghost.color_for(st.owner) == colors.rgb(colors.GEMINI)


def test_a_mid_thread_model_switch_reaches_the_ghost_and_the_lock(desk, isolated_home, t3env, monkeypatch):
    monkeypatch.setenv("T3CU_GHOST", "1")
    monkeypatch.setattr(server, "ACTION_MODEL_MAX_AGE", 0.0)
    proc = FakeProc()
    server.GHOST = ghost.GhostClient(popen=lambda *a, **k: proc)
    assert server.GHOST.owner == "Opus 5.5·00000000"
    out(server.click(800, 434.5))
    assert safety.read_lock()["owner"] == "Opus 5.5·00000000"
    t3env.thread.update(providerInstanceId="antigravity", model="gemini-4-neon")
    out(server.click(800, 434.5))
    assert {"op": "owner", "name": "Gemini 4 Neon·00000000"} in proc.lines()
    assert safety.read_lock()["owner"] == "Gemini 4 Neon·00000000"


def test_reads_refresh_the_model_but_only_when_stale(desk, isolated_home, t3env, monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(t3link.time, "monotonic", lambda: clock["t"])
    server.wait(seconds=0)
    server.wait(seconds=0)
    assert len(t3env.calls) == 1
    clock["t"] += server.READ_MODEL_MAX_AGE + 1
    server.wait(seconds=0)                     # stale: refreshed on a background thread
    for _ in range(200):
        if len(t3env.calls) == 2 and not t3link._IN_FLIGHT:
            break
        threading.Event().wait(0.01)
    assert len(t3env.calls) == 2


def test_taking_the_lock_asks_t3_for_the_model_now(desk, isolated_home, t3env, monkeypatch):
    monkeypatch.setenv("T3CU_GHOST", "1")
    server.GHOST = ghost.GhostClient(popen=lambda *a, **k: FakeProc())
    assert server.GHOST.owner == "Opus 5.5\u00b700000000"
    t3env.thread.update(providerInstanceId="antigravity", model="gemini-4-neon")
    server.lock()
    assert safety.read_lock()["owner"] == "Gemini 4 Neon\u00b700000000"
    assert server.GHOST.owner == "Gemini 4 Neon\u00b700000000"


@pytest.mark.parametrize("break_it", [
    lambda r, mp: setattr(r, "exc", subprocess.TimeoutExpired("t3", 2.0)),
    lambda r, mp: [mp.setattr(t3link, n, lambda **k: 1 / 0)
                   for n in ("refresh_thread_model", "refresh_thread_model_soon")],
], ids=["cli-times-out", "lookup-raises"])
def test_a_broken_model_lookup_never_changes_what_is_allowed_or_refused(break_it, apps, t3env, monkeypatch):
    break_it(t3env, monkeypatch)
    assert out(server.click(800, 434.5))["ok"]
    with pytest.raises(RuntimeError, match="REFUSED: App guard"):
        server.key("a", app="1Password")
    assert log_rows()[-1]["result"].startswith("refused: App guard")
    safety.stop_path().write_text("")
    with pytest.raises(RuntimeError, match="REFUSED: Kill switch"):
        server.click(800, 434.5)
    assert log_rows()[-1]["result"].startswith("refused: Kill switch")
    assert len(t3env.calls) <= 1          # a failure waits out FAIL_BACKOFF


def test_only_provider_and_model_reach_any_state_file(desk, isolated_home, t3env):
    out(server.click(800, 434.5))
    server.lock()
    files = [p for p in safety.home().rglob("*") if p.is_file()]
    assert {"lock.json", "actions.log"} <= {p.name for p in files} and len(files) >= 3
    for p in files:
        assert "private title" not in p.read_text(errors="replace"), p.name


# --- status fields ----------------------------------------------------------------------------------

def test_status_file_carries_provider_and_model_in_t3(isolated_home, t3env):
    t3link.refresh_thread_model()
    st = status.Status(start_thread=False)
    st.touch()
    rec = json.loads(st.path.read_text())
    assert rec["schema"] == 1 and rec["t3_provider"] == "claudeAgent" and rec["t3_model"] == "claude-opus-5-5"
    assert rec["owner"] == "Opus 5.5·00000000"
    t3env.thread["model"] = "claude-sonnet-5-5"                  # switched mid-thread
    t3link.refresh_thread_model()
    st.touch()
    assert json.loads(st.path.read_text())["t3_model"] == "claude-sonnet-5-5"
    assert "private title" not in st.path.read_text()           # only the two fields are kept
    st.close()


def test_status_file_omits_model_fields_when_unknown(isolated_home, t3env):
    t3env.returncode = 1
    st = status.Status(start_thread=False)
    st.touch()
    rec = json.loads(st.path.read_text())
    assert rec["t3_thread_id"] == TID and "t3_model" not in rec and "t3_provider" not in rec
    st.close()


# --- batch 4-model-perf-P2 regressions ------------------------------------------------------------

@pytest.mark.parametrize("owner", ["console-check", "resolver", "isolation-test", "terraform-bot", "octopus",
                                   "Solar Pro·00000000"])
def test_family_ignores_keys_inside_other_words(owner):
    assert colors.family(owner) == "other"


@pytest.mark.parametrize("owner,fam", [
    ("O3 Mini·0", "openai"), ("o4-mini", "openai"), ("anthropic-review", "claude"), ("claude2", "claude"),
    ("gpt5", "openai"), ("sol-edit", "openai"), ("neon_r2", "gemini"), ("claudeAgent", "claude"),
    ("OpenAI", "openai"), ("GPT-6.2 Sol·00000000", "openai"),
])
def test_family_whole_words(owner, fam):
    assert colors.family(owner) == fam


def test_provider_only_answer_names_the_provider(t3env, monkeypatch):
    monkeypatch.delenv("CLAUDECODE")
    t3env.thread.update(providerInstanceId="codex", model=None)
    t3link.refresh_thread_model()
    assert safety.owner() == "Codex·00000000"
    assert colors.family(safety.owner()) == "openai"


@pytest.mark.parametrize("model,label", [
    ("claude-opus-4-5@20251101", "Opus 4.5"), ("claude-mythos-6", "Claude Mythos 6"),
])
def test_format_model_label_vertex_and_new_claude_families(model, label):
    assert t3link.format_model_label(model) == label


def test_format_model_label_only_latest_falls_back_to_provider():
    assert t3link.format_model_label("latest", "claudeAgent") == "Claude"
