# Status-file contract, `schema: 1`

Each running Mac Input MCP server (registered as `t3-computer-use`) reports what it is doing in a
file that any local app can read. The bundled menu-bar indicator reads it, and another app could use
it to show a line such as "claude · controlling TextEdit · waiting for you".

Within one `schema` number, fields are only added. A change that removes, renames or retypes a
field, or changes what a value means, bumps `schema`. Readers skip files whose `schema` they
don't know, and ignore fields they don't know.

## Where

`$T3CU_HOME/status/<owner>-<pid>.json` (default `~/.t3-computer-use/status/`), one file per
running server process. `<owner>` has every character outside `A-Za-z0-9_.-` replaced by `_`.

- **Atomic:** each write goes to a temp file `.st.*.tmp` in the same folder, then `os.replace`.
  A reader never sees half a file. Skip names starting with `.`, and skip unparseable files.
- **Lifetime:** written at server start (`idle`), on every state change, and once a second while
  `working` or `waiting`. Removed on clean exit. A file left by a crash still names its `pid`,
  so check that the pid is alive (see "Stalled").
- **Privacy:** typed text, set values and screenshots are left out. `detail` comes from an allowlist of
  argument keys, typed text appears only as "N chars", and a single-character `key()` combo
  (typing one key at a time) appears as `<char>`. Search text, element titles, identifiers
  and menu paths are omitted from the summary. App names, shortcuts, refusal details and
  thread ids can still be sensitive. The folder is mode 0700.

## Fields

| Field | Type | Meaning |
|---|---|---|
| `schema` | int | `1` |
| `owner` | string | Agent name: `T3CU_OWNER`, else `<model>·<thread8>` when T3 Code launched it and its CLI names the thread's model (`Opus 5.5·00000000`), else the provider T3 reports (`Codex·00000000`), else `<agent>·<thread8>` (`claude·00000000`), else `unknown`. It can change mid-session when the thread switches model |
| `pid` | int | Server process id |
| `state` | string | `idle` · `working` · `waiting` · `stopped` · `refused` |
| `t3_thread_id` | string? | `T3CODE_THREAD_ID` as T3 passed it (absent outside T3) |
| `t3_host_scope` | string? | `T3CODE_DESKTOP_HOST_SCOPE` |
| `t3_environment_id` | string? | `~/.t3/userdata/environment-id` when the thread id is set |
| `t3_provider` | string? | The thread's provider instance as T3 reports it (`claudeAgent`, `antigravity`), absent when unknown. Added in schema 1, optional |
| `t3_model` | string? | The thread's model id as T3 reports it (`claude-opus-5-5`, `gemini-4-neon`), absent when unknown. Follows a mid-thread model switch. Added in schema 1, optional |
| `tool` | string? | Current or last tool (`click`, `set_value`, `wait`…) |
| `target_app` | string? | App being driven (`Lightroom Classic`) |
| `detail` | string? | Short safe summary, ≤ 80 chars: `set_value · Lightroom Classic` |
| `wait_reason` | string? | When `waiting`: `human_active` (waiting for the person to go idle), `element` (a window or element to appear), `timer` (a pause) |
| `note` | string? | Optional text for the wait |
| `reason` | string? | When `stopped` or `refused`: why, ≤ 120 chars |
| `started_at` | float | Unix seconds the current state began |
| `updated_at` | float | Heartbeat: last write (≤ 1 s old while working/waiting) |
| `progress_at` | float | Last real progress (an event posted, a wait poll) |
| `server_started_at` | float | When the server process started |
| `lock_held` | bool? | This server holds the one-driver screen lock (`null` means unknown) |
| `lock_acquired_at` | float? | When it took the lock |
| `actions` | list | Last 5 actions, oldest first: `{tool, app, result, time}` |

## Reading it

- **Stalled:** `state` is `working` or `waiting` and `updated_at` or `progress_at` is more than
  20 s old, or the pid is dead while `state` is busy or `lock_held` is true. The indicator shows
  a lock left by a dead pid as stalled for at most 60 s after its last refresh. Such a lock frees
  itself and never blocks another agent.
- **`stopped` / `refused`** are momentary. Show them for about 10 s from `started_at`, then
  treat the server as idle. `stopped` with "human" in `reason` means the person used the Mac and
  the agent backed off.
- **Kill switch:** While `$T3CU_HOME/STOP` exists, the server refuses desktop input and guarded reads. `lock_status` remains available.
- **Per thread:** match `t3_thread_id` to the thread. One thread can own several files (one per
  server process).
- **Model:** `t3_provider` / `t3_model` come from `t3 thread show <thread> --messages 0 --json`
  (only `thread.providerInstanceId` and `thread.model` are read, and no messages). The server asks
  when it takes the lock, at the start of an action (if the last answer is over 5 s old) and
  at the start of a read (over 15 s old). Taking the lock waits for the answer, while an action or read
  refreshes a stale answer in the background, so the new model can show one action later. A failed
  or timed-out lookup keeps the last answer T3 gave and waits 60 s before asking again. `T3CODE_MODEL` / `T3CODE_PROVIDER_INSTANCE_ID` are used only when the CLI can't
  answer. Older readers ignore both fields.

## Opening the thread

macOS opens `t3code://threads/<t3_environment_id>/<t3_thread_id>` in T3 Code, which registers the
`t3code` scheme and routes `threads/<env>/<thread>` to the thread. Thread ids
that are already percent-encoded go in as they are. Without an environment id, the in-app
link is `t3-thread://v1/<t3_thread_id>`.

## Example

All ids below are synthetic.

```json
{"schema": 1, "owner": "Opus 5.5·00000000", "pid": 41234, "state": "waiting",
 "t3_thread_id": "00000000-0000-4000-8000-000000000001",
 "t3_host_scope": "0000000000000000000000000000000a",
 "t3_environment_id": "00000000-0000-4000-8000-000000000002",
 "t3_provider": "claudeAgent", "t3_model": "claude-opus-5-5",
 "tool": "set_value", "target_app": "Lightroom Classic",
 "detail": "set_value · Lightroom Classic", "wait_reason": "human_active",
 "started_at": 1764484212.1, "updated_at": 1764484215.0, "progress_at": 1764484214.9,
 "server_started_at": 1764483000.0, "lock_held": true, "lock_acquired_at": 1764484100.2,
 "actions": [{"tool": "screenshot", "app": "Lightroom Classic", "result": "ok", "time": 1764484200.0}]}
```
