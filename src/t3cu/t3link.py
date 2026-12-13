"""Which T3 Code thread launched this server, which model it runs, and how to link back to
it. No AppKit.

T3 Code passes every agent it starts `T3CODE_THREAD_ID` (and `T3CODE_DESKTOP_HOST_SCOPE`,
`T3CODE_CLI_PATH`); MCP servers inherit the environment, so the server knows its thread without
being told. The thread's model is not in the environment, so `thread_model` asks T3's own CLI:
`t3 thread show <thread> --messages 0 --json`, reading only `thread.providerInstanceId` and
`thread.model` (never a message; `--messages 0` asks for none).

Links (read from T3 Code (Beta) 2026-11, app.asar `promptLinks.ts` and the thread-link helpers):
- `t3code://threads/<environmentId>/<threadId>` is what macOS can open: Info.plist registers
  the `t3code` scheme, and the desktop app routes `threads/<a>/<b>` to `/$environmentId/$threadId`.
  The environment id is `~/.t3/userdata/environment-id` (not the host scope, which only tells a
  Windows server and its WSL server they share a machine).
- `t3-thread://v1/<threadId>` is the in-app link T3's own messages use. macOS does not open it,
  so it is what the indicator copies when it cannot open the thread.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import quote

from . import colors

ENV_FILE = Path.home() / ".t3" / "userdata" / "environment-id"
_UUID8 = re.compile(r"([0-9a-f]{8})-[0-9a-f]{4}-", re.I)


def thread_id(env=None) -> str | None:
    v = (env if env is not None else os.environ).get("T3CODE_THREAD_ID", "").strip()
    return v or None


def host_scope(env=None) -> str | None:
    v = (env if env is not None else os.environ).get("T3CODE_DESKTOP_HOST_SCOPE", "").strip()
    return v or None


def environment_id(path: Path | None = None) -> str | None:
    try:
        v = (path or ENV_FILE).read_text().strip()
    except OSError:
        return None
    return v if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", v) else None


def short_thread(tid: str | None) -> str | None:
    """8 characters a person can match against T3: the last UUID's first block (a delegated
    task's id ends in its task UUID), else the first 8 letters or digits."""
    if not tid:
        return None
    m = _UUID8.findall(tid)
    if m:
        return m[-1].lower()
    alnum = re.sub(r"[^A-Za-z0-9]", "", tid)
    return alnum[:8] or None


def provider(env=None) -> str:
    """Best guess at the agent app that started this server, from its environment."""
    e = env if env is not None else os.environ
    if e.get("CLAUDECODE") or e.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    if any(k.startswith("CODEX_") for k in e):
        return "codex"
    if any("ANTIGRAVITY" in k for k in e):
        return "antigravity"
    return "agent"


# --- the thread's model ---------------------------------------------------------------------

MODEL_TTL = 15.0       # seconds a lookup stays fresh for ordinary reads
CLI_TIMEOUT = 2.0
FAIL_BACKOFF = 60.0    # after a failed or timed-out lookup, don't ask again for this long
_ID_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,79}")
_TID_OK = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.%-]{0,199}")
_CACHE: dict[tuple, tuple[float, tuple[str | None, str | None], bool]] = {}  # key -> (when, answer, ok)
_CACHE_LOCK = threading.Lock()
_IN_FLIGHT: set[tuple] = set()  # keys a background refresh is asking T3 about now (under _CACHE_LOCK)
_RUNNER = subprocess.run  # replaced in unit tests


def _clean_id(v) -> str | None:
    v = v.strip() if isinstance(v, str) else ""
    return v if _ID_OK.fullmatch(v) else None


def _cli_path(env) -> str | None:
    p = (env.get("T3CODE_CLI_PATH") or "").strip() or shutil.which("t3") or ""
    return p if os.path.isabs(p) else None


def _query(cli: str, tid: str, runner) -> tuple[str | None, str | None]:
    """Run the T3 CLI once; (provider, model), or (None, None) on any failure."""
    try:
        r = runner([cli, "thread", "show", tid, "--messages", "0", "--json"], shell=False,
                   capture_output=True, text=True, timeout=CLI_TIMEOUT, stdin=subprocess.DEVNULL)
        if getattr(r, "returncode", 1) != 0:
            return None, None
        th = json.loads(r.stdout or "").get("thread")
        if not isinstance(th, dict):
            return None, None
        return _clean_id(th.get("providerInstanceId")), _clean_id(th.get("model"))
    except Exception:
        return None, None


def _merge(cli: tuple, env: tuple) -> tuple[str | None, str | None]:
    """The CLI's answer first; launch-time env vars fill what it lacks. A model taken from the
    env brings the env's provider, so the pair comes from one source."""
    if cli[1]:
        return (cli[0] or env[0], cli[1])
    if env[1]:
        return (env[0] or cli[0], env[1])
    return (cli[0] or env[0], None)


def thread_model(tid: str | None = None, env=None, runner=None,
                 max_age: float = MODEL_TTL) -> tuple[str | None, str | None]:
    """(provider instance id, model id) of the T3 thread that launched us, e.g.
    ('claudeAgent', 'claude-opus-5-5') or ('antigravity', 'gemini-4-neon'); (None, None)
    outside T3 or when T3 can't say. The T3 CLI is asked first (2 s timeout, no shell): it
    follows a model switched mid-thread, which a launch-time env var can't. The answer is cached
    for `max_age` seconds (0 = ask now); a failed or timed-out lookup is not retried for
    FAIL_BACKOFF seconds, whatever `max_age`, so actions don't each stall on a broken CLI; a
    failed lookup keeps the last answer T3 gave, so one slow CLI start doesn't flip the label.
    T3CODE_MODEL / T3CODE_PROVIDER_INSTANCE_ID are the fallback when the CLI is unavailable or
    can't say. Never raises."""
    e = env if env is not None else os.environ
    direct = (_clean_id(e.get("T3CODE_PROVIDER_INSTANCE_ID")), _clean_id(e.get("T3CODE_MODEL")))

    tid = (tid or thread_id(e) or "").strip()
    if not tid or not _TID_OK.fullmatch(tid):
        return _merge((None, None), direct)
    cli = _cli_path(e)
    if not cli:
        return _merge((None, None), direct)
    key = (cli, tid)
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and (now - hit[0] < max_age or (not hit[2] and now - hit[0] < FAIL_BACKOFF)):
            return _merge(hit[1], direct)
    res = _store(key, _query(cli, tid, runner or _RUNNER))
    return _merge(res, direct)


def _store(key: tuple, res: tuple) -> tuple:
    """Cache one lookup. A failure keeps the last answer T3 gave (still marked failed, so
    FAIL_BACKOFF applies). Returns the answer now cached."""
    ok = res != (None, None)
    with _CACHE_LOCK:
        prev = _CACHE.get(key)
        if not ok and prev is not None:
            res = prev[1]  # T3 didn't answer this time: keep the last answer it gave
        _CACHE[key] = (time.monotonic(), res, ok)
    return res


def _key_for(env=None):
    """(env, cache key, cli, tid) for this process's thread, or None when there is nothing to ask."""
    e = env if env is not None else os.environ
    tid = (thread_id(e) or "").strip()
    if not tid or not _TID_OK.fullmatch(tid):
        return None
    cli = _cli_path(e)
    if not cli:
        return None
    return e, (cli, tid), cli, tid


def refresh_thread_model_soon(env=None, max_age: float = MODEL_TTL, on_done=None) -> None:
    """Like refresh_thread_model, but a stale answer is refreshed on a background thread (one at
    a time per thread id) so the caller never waits on the T3 CLI. A cold cache is still asked
    synchronously. `on_done()` runs after a lookup finishes. Never raises."""
    try:
        k = _key_for(env)
        if k is None:
            return
        e, key, cli, tid = k
        now = time.monotonic()
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
            cold = hit is None
            if not cold:
                if (now - hit[0] < max_age or (not hit[2] and now - hit[0] < FAIL_BACKOFF)
                        or key in _IN_FLIGHT):
                    return
                _IN_FLIGHT.add(key)
                runner = _RUNNER
        if cold:
            thread_model(env=env, max_age=max_age)
            if on_done is not None:
                on_done()
            return

        def work():
            try:
                _store(key, _query(cli, tid, runner))
            finally:
                with _CACHE_LOCK:
                    _IN_FLIGHT.discard(key)
            if on_done is not None:
                try:
                    on_done()
                except Exception:
                    pass
        try:
            threading.Thread(target=work, name="t3cu-model-refresh", daemon=True).start()
        except Exception:
            with _CACHE_LOCK:
                _IN_FLIGHT.discard(key)
    except Exception:
        pass


def refresh_thread_model(env=None, max_age: float = 0.0) -> tuple[str | None, str | None]:
    """Re-ask T3 unless the last answer is younger than `max_age` (taking the lock: 0; the start
    of an action: a few seconds), so a model switched mid-thread shows on the next action."""
    return thread_model(env=env, max_age=max_age)


def cached_thread_model(env=None) -> tuple[str | None, str | None]:
    """The last answer, however old; asks T3 only if it was never asked. For paths that must not
    wait on a subprocess (status heartbeat, audit lines)."""
    return thread_model(env=env, max_age=float("inf"))


def clear_model_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
        _IN_FLIGHT.clear()


# --- labels ------------------------------------------------------------------------------------

_PROVIDER_LABELS = {"claudeagent": "Claude", "claude": "Claude", "codex": "Codex", "openai": "OpenAI",
                    "antigravity": "Antigravity", "gemini": "Gemini", "cursor": "Cursor", "grok": "Grok",
                    "opencode": "OpenCode"}
_UPPER = {"gpt": "GPT", "ai": "AI", "xl": "XL", "rl": "RL"}
LABEL_MAX = 24


def _word(t: str) -> str:
    return _UPPER.get(t.lower()) or (t if any(c.isupper() for c in t) else t[:1].upper() + t[1:])


def _generic_label(tokens: list[str]) -> str:
    out: list[str] = []
    for t in tokens:
        if out and t.isdigit() and len(t) <= 2 and re.fullmatch(r"\d+(\.\d+)*", out[-1]):
            out[-1] += "." + t  # 3-1 -> 3.1
        else:
            out.append(t if re.fullmatch(r"[\d.]+", t) else _word(t))
    return " ".join(out)


def format_model_label(model_id: str | None, provider_id: str | None = None) -> str | None:
    """A short label for the ghost pointer and the menu-bar pill. Pure.
    claude-opus-5-5 -> 'Opus 5.5'; gemini-4-neon -> 'Gemini 4 Neon'; gpt-6.2-sol ->
    'GPT-6.2 Sol'; grok-4.7 -> 'Grok 4.7'; anything else is title-cased and cut to
    LABEL_MAX. Without a model, the provider's name ('Claude', 'Codex'), or None."""
    m = (model_id or "").strip()
    if not m:
        p = (provider_id or "").strip()
        return _PROVIDER_LABELS.get(p.lower(), _word(p)[:LABEL_MAX]) if p else None
    m = re.sub(r"(\[.*?\]|@\d{8})$", "", m.split("/")[-1]).strip()   # 'anthropic/claude-x[1m]' -> 'claude-x'
    toks = [t for t in re.split(r"[-_\s]+", m) if t and not re.fullmatch(r"\d{8}|latest", t.lower())]
    if not toks:
        return format_model_label(None, provider_id)
    head = toks[0].lower()
    if head == "claude" and len(toks) >= 2 and toks[1].isalpha():
        ver = ".".join(t for t in toks[2:] if t.isdigit())
        rest = [t for t in toks[2:] if not t.isdigit()]
        label = " ".join([_word(toks[1])] + ([ver] if ver else []) + [_word(t) for t in rest])
        if colors.family(label) != "claude":
            label = "Claude " + label  # a Claude family name colors.py doesn't list yet stays coral
    elif head == "gpt" and len(toks) >= 2:
        label = " ".join([f"GPT-{toks[1]}"] + [_word(t) for t in toks[2:]])
    else:  # gemini-4-neon, grok-4.7 and anything unknown
        label = _generic_label(toks)
    return label if len(label) <= LABEL_MAX else label[:LABEL_MAX - 1].rstrip() + "…"


def default_owner(env=None) -> str | None:
    """`<model>·<thread8>` when T3 launched us and its CLI names the thread's model
    (`Opus 5.5·00000000`); without a model, the provider T3 reports (`Codex·00000000`); else
    `<agent>·<thread8>` from the environment (`claude·00000000`); None outside T3.
    T3CU_OWNER (safety.owner) overrides all of them."""
    s = short_thread(thread_id(env))
    if not s:
        return None
    prov, model = cached_thread_model(env)
    label = format_model_label(model, prov)
    return f"{label or provider(env)}·{s}"


def open_url(tid: str | None, env_id: str | None) -> str | None:
    """The URL macOS hands to T3 Code to open the thread, or None without both ids."""
    if not tid or not env_id:
        return None
    return f"t3code://threads/{quote(env_id, safe='')}/{quote(tid, safe=':%-._~')}"


def thread_link(tid: str | None) -> str | None:
    """The in-app link (paste it into a T3 message)."""
    return f"t3-thread://v1/{tid}" if tid else None


def thread_action(agent: dict, can_open) -> tuple[str, str] | None:
    """What 'Open thread in T3' does for one agent: ('open', url) when T3 can open it, else
    ('copy', link). `can_open(url)` says whether an app is registered for the URL. Pure."""
    tid = agent.get("t3_thread_id")
    if not tid:
        return None
    url = open_url(tid, agent.get("t3_environment_id"))
    if url and can_open(url):
        return ("open", url)
    return ("copy", thread_link(tid))
