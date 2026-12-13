"""Safety: screen lock, kill switch, app guard, audit log.

State lives in T3CU_HOME (default ~/.t3-computer-use):
  lock.json    {owner, pid, session, acquired_at, refreshed_at, ttl}; held per server process
  lock.flock   flock(2) target that serialises lock.json updates
  STOP         if present, every input AND read tool refuses (lock_status still answers)
  actions.log  one JSON line per input or read action (no screenshots, no typed text, no
               values read); mode 0600, rotated to actions.log.1 past 5 MB (under a flock on
               actions.log.lock, so two servers never both rotate)
The folder and status/ are kept at mode 0700. These guards are cooperative: they hold against
an agent that only has these tools, not against one that also has a shell as the same user.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from pathlib import Path

DEFAULT_TTL = 600.0
MAX_TTL = 3600.0
LOG_MAX_BYTES = 5 * 1024 * 1024
PID_MAX = 2_147_483_647   # pid_t is a signed 32-bit int; anything larger is forged
CLOCK_SKEW = 5.0          # a lock time this far in the future is still read as "now"



class Refused(Exception):
    """An input action was refused by a safety check."""


def private_dir(p: Path) -> Path:
    """Create `p` (mode 0700) or tighten it to 0700 if group/other can read it."""
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        if p.stat().st_mode & 0o077:
            os.chmod(p, 0o700)
    st = p.stat()  # verify, never assume: STOP and the lock live here
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise Refused(f"{p} must be owned by this user with mode 0700 (it is uid {st.st_uid}, mode "
                      f"{oct(st.st_mode & 0o777)}); fix it by hand. Refusing to use it (fail closed).")
    return p


def _home_path() -> Path:
    return Path(os.environ.get("T3CU_HOME") or Path.home() / ".t3-computer-use")


def home() -> Path:
    return private_dir(_home_path())


def owner() -> str:
    """T3CU_OWNER, else `<model>·<thread>` when T3 Code launched us and its CLI names the
    thread's model (`Opus 5.5·00000000`), else the provider T3 reports (`Codex·00000000`), else
    `<agent>·<thread>` (`claude·00000000`), else "unknown"."""
    from . import t3link
    return os.environ.get("T3CU_OWNER", "").strip() or t3link.default_owner() or "unknown"


def t3_fields() -> dict:
    """The T3 Code thread this server belongs to (empty outside T3): for status files and the
    audit log."""
    from . import t3link
    tid = t3link.thread_id()
    if not tid:
        return {}
    out = {"t3_thread_id": tid}
    if t3link.host_scope():
        out["t3_host_scope"] = t3link.host_scope()
    return out


def t3_model_fields() -> dict:
    """The thread's provider instance and model as T3 Code reports them (last cached lookup;
    empty outside T3 or when the T3 CLI can't say)."""
    from . import t3link
    prov, model = t3link.cached_thread_model()
    return {k: v for k, v in (("t3_provider", prov), ("t3_model", model)) if v}


# --- kill switch ---------------------------------------------------------------------------

def stop_path() -> Path:
    return home() / "STOP"


def check_stop() -> None:
    p = _home_path() / "STOP"
    if p.exists():
        raise Refused(f"Kill switch is on ({p} exists). Input is disabled until a human removes it.")


# --- lock ----------------------------------------------------------------------------------
#
# A holder is one SERVER PROCESS, not an owner name: two Claude threads both named "claude"
# are different holders. Identity = (pid, session), session = pid + process start time + a
# random token, so a recycled pid can't impersonate a dead holder. Every read-modify-write
# runs under fcntl.flock on lock.flock, and lock.json is replaced atomically (a uniquely
# named temp file in the same directory, then os.replace).

import contextlib
import fcntl
import secrets
import tempfile

PROCESS_START = time.time()
SESSION = f"{os.getpid()}-{int(PROCESS_START * 1000)}-{secrets.token_hex(4)}"


def lock_path() -> Path:
    return home() / "lock.json"


def identity() -> dict:
    return {"owner": owner(), "pid": os.getpid(), "session": SESSION}


def is_mine(lock: dict | None) -> bool:
    return bool(lock) and lock.get("pid") == os.getpid() and lock.get("session") == SESSION


def holder_label(lock: dict | None) -> str:
    if not lock:
        return "nobody"
    return f"'{lock.get('owner')}' (pid {lock.get('pid')})"


_HELD = 0  # how many _locked() blocks this process is inside (a signal can land in one)


@contextlib.contextmanager
def _locked(timeout: float | None = None):
    """Exclusive advisory lock around every lock.json read-modify-write. With `timeout`, the
    lock is tried without blocking (LOCK_NB) until it runs out, then TimeoutError: for the
    SIGTERM path, which must never wait on a lock its own interrupted frame holds."""
    global _HELD
    fd = os.open(home() / "lock.flock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if timeout is None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("lock.flock is busy") from None
                    time.sleep(0.01)
        _HELD += 1
        try:
            yield
        finally:
            _HELD -= 1
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _pid(v) -> int:
    """A pid from lock.json, or 0 when it is not a whole number in 1..PID_MAX (bools, floats
    with a fraction, inf/NaN, 1e999 and 10**30 all read as 0: a dead holder)."""
    if isinstance(v, bool):
        return 0
    try:
        if isinstance(v, float):
            if not math.isfinite(v) or not v.is_integer():
                return 0
            n = int(v)
        elif isinstance(v, int):
            n = v
        elif isinstance(v, str):
            n = int(v.strip())
        else:
            return 0
    except (TypeError, ValueError, OverflowError):
        return 0
    return n if 1 <= n <= PID_MAX else 0


def _pid_alive(pid: int) -> bool:
    pid = _pid(pid)
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, ValueError, OSError):
        return False
    return True


def _num(v, default: float) -> float:
    """A finite float, else `default` (bools, text, inf, NaN and ints too big for a float)."""
    if isinstance(v, bool):
        return default
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


def read_lock(now: float | None = None) -> dict | None:
    """lock.json, or None when absent or unusable. Any same-user process can write this file,
    so the fields are coerced: a non-object is None; a missing or bad number (text, inf, NaN,
    1e999, 10**400) reads as 0, an expired, dead holder; the pid must be a whole number in
    1..PID_MAX; the ttl is capped at MAX_TTL; and a refresh time in the future (beyond
    CLOCK_SKEW) is invalid, so reads as 0. A forged lock can't jam the screen for longer than
    a real one could, and nothing in the file can raise."""
    try:
        lk = json.loads(lock_path().read_text())
    except (OSError, ValueError, OverflowError, RecursionError):
        return None
    if not isinstance(lk, dict):
        return None
    now = time.time() if now is None else now
    lk["pid"] = _pid(lk.get("pid"))
    lk["ttl"] = min(max(_num(lk.get("ttl", DEFAULT_TTL), DEFAULT_TTL), 0.0), MAX_TTL)
    refreshed = _num(lk.get("refreshed_at"), 0.0)
    if refreshed > now + CLOCK_SKEW:
        refreshed = 0.0           # dated in the future: forged or a broken clock, never "live"
    lk["refreshed_at"] = min(refreshed, now)
    acquired = _num(lk.get("acquired_at"), lk["refreshed_at"])
    lk["acquired_at"] = min(acquired, lk["refreshed_at"]) if acquired > now else acquired
    return lk


def lock_is_live(lock: dict | None, now: float | None = None) -> bool:
    """Live = refreshed within its ttl (at most MAX_TTL ago, never in the future) and its
    process is alive. Coerces its input again, so a raw dict can't raise either."""
    if not lock:
        return False
    now = time.time() if now is None else now
    ttl = min(max(_num(lock.get("ttl", DEFAULT_TTL), DEFAULT_TTL), 0.0), MAX_TTL)
    refreshed = _num(lock.get("refreshed_at", 0), 0.0)
    if refreshed > now + CLOCK_SKEW or now - refreshed > ttl:
        return False
    return _pid_alive(lock.get("pid", 0))


def atomic_write_text(path: Path, text: str, prefix: str) -> None:
    """Write `text` to `path` atomically: a uniquely named 0600 temp file in the same folder,
    then os.replace. On any failure the temp file is removed and the error re-raised."""
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _write_lock(data: dict) -> None:
    atomic_write_text(lock_path(), json.dumps(data, indent=1), "lock.")


def lock_status() -> dict:
    lk = read_lock()
    live = lock_is_live(lk)
    out = {"me": owner(), "my_pid": os.getpid(), "locked": live, "lock_file": str(lock_path()),
           "kill_switch": stop_path().exists()}
    if lk:
        age = time.time() - float(lk.get("refreshed_at", 0))
        out.update(holder=lk.get("owner"), holder_pid=lk.get("pid"), ttl=lk.get("ttl"),
                   seconds_since_refresh=round(age, 1),
                   expires_in=round(float(lk.get("ttl", DEFAULT_TTL)) - age, 1) if live else 0,
                   mine=live and is_mine(lk))
    return out


def _acquire_unlocked(ttl: float, lk: dict | None = None, now: float | None = None,
                      live: bool | None = None) -> dict:
    if now is None:
        now = time.time()
    if lk is None and live is None:
        lk = read_lock(now)
    if live is None:
        live = lock_is_live(lk, now)
    if live and not is_mine(lk):
        left = round(float(lk.get("ttl", DEFAULT_TTL)) - (now - float(lk.get("refreshed_at", 0))))
        raise Refused(f"Screen is locked by {holder_label(lk)}, {left}s left. Wait, or ask that agent "
                      f"to unlock. (Same owner name in another process still counts as another holder.)")
    acquired = lk["acquired_at"] if (live and is_mine(lk)) else now
    data = {**identity(), "acquired_at": acquired, "refreshed_at": now, "ttl": float(ttl)}
    _write_lock(data)
    return data


def acquire(ttl: float = DEFAULT_TTL) -> dict:
    """Take the lock for THIS process. Refuses if another live holder has it; nothing breaks a
    live holder's lock."""
    with _locked():
        return _acquire_unlocked(ttl)


def release() -> dict:
    with _locked():
        lk = read_lock()
        if not lk:
            return {"released": False, "reason": "no lock"}
        if not is_mine(lk) and lock_is_live(lk):
            raise Refused(f"Lock is held by {holder_label(lk)}, not this process (pid {os.getpid()}). "
                          f"Wait, or ask that agent or the human.")
        lock_path().unlink(missing_ok=True)
        return {"released": True, "previous_holder": lk.get("owner"), "previous_pid": lk.get("pid")}


def refresh_mine() -> dict:
    """Mid-action: the lock must still be this process's and live; refresh its time. Raises
    Refused when it expired or another holder took it (the action must stop)."""
    with _locked():
        lk = read_lock()
        if not (is_mine(lk) and lock_is_live(lk)):
            raise Refused(f"the screen lock is no longer this agent's (now held by {holder_label(lk if lock_is_live(lk) else None)}); "
                          f"it expired or was taken during the action.")
        data = {**lk, "owner": owner(), "refreshed_at": time.time()}
        _write_lock(data)
        return data


def release_if_mine(timeout: float = 0.3) -> bool:
    """Shutdown (SIGTERM): drop this process's own lock. Never raises, never blocks for long,
    never touches another's lock. A signal can arrive while this very process is inside
    _locked(): waiting on that flock would deadlock, so it bails at once (the lock then frees
    itself, as its pid is about to die); another process holding it briefly is waited on for
    at most `timeout` seconds."""
    if _HELD:
        return False
    try:
        with _locked(timeout=timeout):
            if is_mine(read_lock()):
                lock_path().unlink(missing_ok=True)
                return True
    except Exception:
        pass
    return False


def check_lock(auto_acquire: bool = True) -> dict:
    """Before an input action: refuse if another holder has the lock; otherwise take/refresh it."""
    with _locked():
        now = time.time()
        lk = read_lock(now)
        live = lock_is_live(lk, now)
        if live and not is_mine(lk):
            return _acquire_unlocked(DEFAULT_TTL, lk=lk, now=now, live=live)  # raises Refused with a clear message
        if live or auto_acquire:
            ttl = float(lk.get("ttl", DEFAULT_TTL)) if live else DEFAULT_TTL
            return _acquire_unlocked(ttl, lk=lk, now=now, live=live)
    raise Refused("Screen lock is free; call lock first (auto-lock is off: T3CU_AUTO_LOCK=0).")


# --- app guard -----------------------------------------------------------------------------
#
# The guard is built on what an app IS, read from its bundle, not on a short list of names:
#  0. login, lock, authorization and consent hosts and system UI (SYSTEM_HOST_*) are always refused; no
#     setting lifts them, and they are checked before any setting is read;
#  1. the target must be identified by bundle id, and its Info.plist must be readable;
#     otherwise input is refused (fail closed). When the pid is known, the bundle the RUNNING
#     process came from is read (never the installed copy as a fallback), and it must be an
#     .app: XPC services and app extensions (.xpc, .appex) are refused;
#  2. refused by bundle id: terminals and shells, agent apps and IDEs (they run agents and
#     shells), script editors, launchers and macro runners, password managers / Keychain /
#     authenticators, System Settings, T3 Code, remote screens and remote-control apps, virtual
#     machines, system monitors (Console, Activity Monitor), system UI (Dock, Control Center,
#     menu extras, Notification Center), installers, uninstallers and disk / migration tools;
#  3. refused by what it opens: an app that declares it opens shell scripts or Unix
#     executables (CFBundleDocumentTypes) is a terminal, whatever its name.
# Everything else is allowed: agents may drive any ordinary app (owner's decision, 2026-11-29). The app
# category is NOT a reason to refuse: "developer-tools" also marks photo and audio apps.
# T3CU_ALLOW_APPS (exact names or bundle ids) lifts a refusal from rules 2-3; T3CU_BLOCK_APPS
# adds names/ids; T3CU_ALLOWLIST (exact names or bundle ids) is an opt-in narrowing, unset by
# default, that restricts input to those apps (still after rules 0-3).

def _env_list(name: str) -> list[str]:
    return [s.strip() for s in os.environ.get(name, "").split(",") if s.strip()]


# Login, lock, authorization and consent hosts, and system UI. Always refused: no setting lifts them.
# Names match exactly (case-insensitive); bundle ids match as lowercase prefixes.
SYSTEM_HOST_NAMES = (
    "loginwindow", "SecurityAgent", "LockScreen", "CoreServicesUIAgent", "UserNotificationCenter",
    "AuthorizationPromptService", "universalAccessAuthWarn", "UniversalAccessControl", "NetAuthAgent",
    "Keychain Circle Notification", "AppSSOAgent", "PlatformSSOUIAgent", "AuthKitUIMacService",
    "BackgroundTaskManagementAgent", "EscrowSecurityAlert", "LaunchPolicyAlertAgent", "Screen Time",
    "Dock", "Control Center", "ControlCenter", "SystemUIServer", "NotificationCenter",
    "Notification Center", "WindowManager", "Siri",
)
SYSTEM_HOST_PREFIXES = (
    "com.apple.loginwindow", "com.apple.securityagent", "com.apple.lockscreen", "com.apple.tcc.",
    "com.apple.coreservices.uiagent", "com.apple.usernotificationcenter",
    "com.apple.accessibility.universalaccessauthwarn", "com.apple.universalaccessauthwarn",
    "com.apple.universalaccesscontrol", "com.apple.netauthagent", "com.apple.security.",
    "com.apple.appsso", "com.apple.platformsso", "com.apple.authkit", "com.apple.backgroundtaskmanagement",
    "com.apple.escrowsecurityalert", "com.apple.devicemanagementclient.alertagent",
    "com.apple.launchpolicyalertagent", "com.apple.familycontrols.", "com.apple.screentime",
    # system UI: the Dock launches any app (blocked ones too), Control Center and the menu-bar
    # extras toggle network and sharing, Notification Center shows 2FA codes, Siri runs commands
    "com.apple.dock", "com.apple.controlcenter", "com.apple.systemuiserver",
    "com.apple.notificationcenterui", "com.apple.windowmanager", "com.apple.siri",
    # passkey / password autofill sheets and the share sheet (sends files and links out)
    "com.apple.authenticationservices", "com.apple.sharing.",
)

# Matched as lowercase prefixes of the bundle id.
BLOCKED_BUNDLE_PREFIXES = [
    # agent apps and T3 Code
    "com.t3tools.", "com.anthropic.", "com.openai.", "dev.herdr", "com.google.antigravity",
    "com.superlogical.rex", "com.cmuxterm.", "com.anysphere.",
    # IDEs with built-in terminals and agents (Xcode and its services and previews)
    "com.todesktop.", "com.microsoft.vscode", "com.exafunction.windsurf", "dev.zed.", "com.apple.dt.",
    "com.apple.previewshell", "com.jetbrains.", "com.google.android.studio",
    "com.docker.", "com.electron.dockerdesktop",
    # terminals and shells
    "com.apple.terminal", "com.googlecode.iterm2", "com.mitchellh.ghostty", "dev.warp.", "io.alacritty",
    "org.alacritty", "net.kovidgoyal.kitty", "com.github.wez.wezterm", "co.zeit.hyper", "com.raphaelamorim.rio",
    "com.termius", "com.panic.prompt", "org.tabby", "dev.commandline.waveterm",
    # script editors and automation that runs code
    "com.apple.scripteditor", "com.apple.automator", "com.apple.shortcuts", "com.latenightsw.scriptdebugger",
    "com.apple.applescriptutility", "com.apple.scriptmenuapp",
    # launchers and macro runners (each runs scripts or shell commands)
    "com.raycast.", "com.runningwithcrayons.alfred", "at.obdev.launchbar", "org.hammerspoon.",
    "com.stairways.keyboardmaestro", "com.hegenberg.bettertouchtool", "com.folivora.bettertouchtool",
    # system monitors (Console reads every log; Activity Monitor force-quits and samples)
    "com.apple.console", "com.apple.activitymonitor",
    # secrets and settings
    "com.apple.passwords", "com.apple.keychainaccess", "com.apple.systempreferences", "com.apple.settings",
    "com.1password.", "com.agilebits.", "com.bitwarden.", "org.keepassxc.", "com.dashlane.", "com.lastpass.",
    "me.proton.pass", "ch.protonmail.pass", "com.callpod.keepermac", "com.keepersecurity.", "in.sinew.enpass",
    "com.nordpass.", "com.authy.", "com.twilio.authy",
    "com.apple.spotlight",
    # remote screens (keys typed into Screen Sharing or iPhone Mirroring land in whatever is
    # frontmost over there) and remote management
    "com.apple.screensharing", "com.apple.screencontinuity", "com.apple.remotedesktop", "com.apple.vnc",
    "com.apple.ardforcedviewer", "com.microsoft.rdc.", "com.playstation.remoteplay",
    "com.blackmagic-design.davinciremotemonitor",
    "com.teamviewer.", "com.philandro.anydesk", "com.carriez.rustdesk", "com.p5sys.jump",
    "tv.parsec.", "com.google.chrome.remotedesktop", "com.google.chromeremotedesktop",
    # virtual machines and container hosts (each is a whole other computer with a shell)
    "com.utmapp.", "com.parallels.", "com.vmware.fusion", "dev.kdrag0n.macvirt", "dev.orbstack",
    # installers, device management, disk, erase and migration tools
    "com.apple.installer", "com.apple.mcx.", "com.apple.setupassistant", "com.apple.certificateassistant",
    "com.apple.ipainstaller", "com.apple.packageuikit", "com.apple.eraseassistant",
    "com.apple.migrateassistant", "com.apple.mdmmigration", "com.apple.diskutility",
    "com.apple.directoryutility", "com.adobe.install", "com.adobe.hdinstall", "io.balena.etcher",
    # screen capture and recording tools (they save unredacted images of guarded apps)
    "com.apple.screencaptureui", "com.apple.screenshot.", "com.apple.grab",
]
# Substrings that mark a bundle id as a terminal, a shell host or an uninstaller.
BLOCKED_BUNDLE_WORDS = ("terminal", "iterm", ".shell", ".console", "console.", "uninstall")
BLOCKED_BUNDLE_SUFFIXES = (".installondemand",)
# UTIs an app declares it opens: only terminals open shell scripts / Unix executables.
TERMINAL_UTIS = ("public.unix-executable", "public.shell-script", "com.apple.terminal.shell-script",
                 "public.script")
# File extensions an app declares it opens (CFBundleTypeExtensions): shell scripts and executables.
TERMINAL_EXTS = ("sh", "bash", "zsh", "csh", "fish", "command", "tool")

# Names refused even when the bundle id is unusual (kept as a second net, not the main one).
DEFAULT_BLOCKED = [
    "T3 Code", "Claude", "ChatGPT", "Codex", "Antigravity", "Herdr", "cmux", "Rex", "Cursor",
    "Terminal", "iTerm2", "iTerm", "Ghostty", "Warp", "Alacritty", "kitty", "WezTerm", "Hyper",
    "Script Editor", "Automator", "Shortcuts", "AppleScript Utility", "Script Menu",
    "Passwords", "Keychain Access", "1Password", "Bitwarden", "KeePassXC", "Dashlane", "LastPass",
    "System Settings", "System Preferences", "Spotlight",
    "Screen Sharing", "iPhone Mirroring", "ARDAgent", "Remote Desktop", "Share Screen Request",
    "SSDragHelper", "Microsoft Remote Desktop", "Windows App",
    "Installer", "Disk Utility", "Erase Assistant", "Migration Assistant", "Directory Utility",
    "Setup Assistant", "Certificate Assistant", "balenaEtcher", "Docker",
    "Xcode", "Visual Studio Code", "Windsurf", "Zed",
    "Console", "Activity Monitor",
    "Screenshot", "screencaptureui", "Grab",
    "Raycast", "Alfred", "LaunchBar", "Hammerspoon", "Keyboard Maestro", "Keyboard Maestro Engine",
    "BetterTouchTool", "TeamViewer", "AnyDesk", "RustDesk", "Jump Desktop", "Parsec",
    "Chrome Remote Desktop", "UTM", "Parallels Desktop", "VMware Fusion", "OrbStack",
    "Proton Pass", "Keeper Password Manager", "Keeper", "Enpass", "NordPass", "Authy", "Authy Desktop",
]
# A name containing this word is an uninstaller, whatever its bundle id.
BLOCKED_NAME_WORDS = ("uninstall",)


_SYSTEM_HOST_NAMES_LOWER = frozenset(n.lower() for n in SYSTEM_HOST_NAMES)
_TERMINAL_UTIS_SET = frozenset(TERMINAL_UTIS)
_TERMINAL_EXTS_SET = frozenset(TERMINAL_EXTS)

_PLIST_CACHE: dict[tuple[str, int, int, int], dict] = {}
_PLIST_CACHE_MAX = 256
_PLIST_CACHE_LOCK = threading.Lock()


def _load_plist(path: Path) -> dict | None:
    """Parse an Info.plist, caching by (path, device, inode, mtime_ns, ctime_ns, size) so every
    call still stats the file fresh (an edit, atomic replace, or deletion never reads stale data;
    ctime can't be set back from user space, unlike mtime)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (str(path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
    with _PLIST_CACHE_LOCK:
        hit = _PLIST_CACHE.get(key)
        if hit is not None:
            return hit
    try:
        import plistlib
        with open(path, "rb") as f:
            info = plistlib.load(f)
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    with _PLIST_CACHE_LOCK:
        _PLIST_CACHE[key] = info
        while len(_PLIST_CACHE) > _PLIST_CACHE_MAX:
            _PLIST_CACHE.pop(next(iter(_PLIST_CACHE)))
    return info


def _name_matches(app_name: str, entry: str) -> bool:
    """'T3 Code' matches 'T3 Code' and 'T3 Code (Beta)', not 'T3 Codex Helper'."""
    a, e = app_name.lower().strip(), entry.lower().strip()
    return bool(a) and (a == e or (a.startswith(e) and a[len(e)] in " (-"))


def running_bundle(pid: int, bundle_id: str = "") -> tuple[str, dict | None] | None:
    """(bundle path, Info.plist) of the bundle the RUNNING process `pid` was launched from:
    None when the process or its bundle URL can't be found, a None plist when the file can't be
    read. Preferred over bundle_plist: a second copy of an app, or a binary that claims someone
    else's bundle id, is judged by what is actually running. `bundle_id` is what the caller
    believes it is (the unit-test stand-in uses it). (Replaced in unit tests.)"""
    try:
        import AppKit
        ra = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        url = ra.bundleURL() if ra is not None else None
        if url is None:
            return None
        path = str(url.path())
    except Exception:
        return None
    return path, _load_plist(Path(path) / "Contents" / "Info.plist")


# Bundle extensions of processes that are not apps: XPC services (.xpc: the open/save panel
# service, Quick Look, AuthenticationServices.Helper) and app extensions (.appex: the share
# sheet). They host system UI for other apps; input to them is refused unless T3CU_ALLOW_APPS
# names one exactly.
def is_app_bundle(path: str) -> bool:
    return str(path or "").rstrip("/").lower().endswith(".app")


def bundle_plist(bundle_id: str) -> dict | None:
    """Info.plist of the installed app with this bundle id, or None when it can't be found
    or read. (Replaced by a table in unit tests.)"""
    try:
        import AppKit
        url = AppKit.NSWorkspace.sharedWorkspace().URLForApplicationWithBundleIdentifier_(bundle_id)
        if url is None:
            return None
        return _load_plist(Path(str(url.path())) / "Contents" / "Info.plist")
    except Exception:
        return None


def _declared(info: dict, key: str) -> set[str]:
    """Lowercased values of one CFBundleDocumentTypes key (LSItemContentTypes,
    CFBundleTypeExtensions) across all document types."""
    out = set()
    for dt in info.get("CFBundleDocumentTypes") or []:
        if not isinstance(dt, dict):
            continue  # malformed entry (Adobe Media Encoder ships [''])
        types = dt.get(key) or []
        if isinstance(types, str):
            types = [types]
        for u in types:
            out.add(str(u).lower().lstrip("."))
    return out


def _declared_utis(info: dict) -> set[str]:
    return _declared(info, "LSItemContentTypes")


def system_host(app_name: str, bundle_id: str) -> bool:
    """A login, lock, authorization or consent host, or system UI (always refused, nothing
    lifts it)."""
    name, bid = (app_name or "").strip().lower(), (bundle_id or "").strip().lower()
    return (bool(name) and name in _SYSTEM_HOST_NAMES_LOWER) or \
        (bool(bid) and any(bid.startswith(p) for p in SYSTEM_HOST_PREFIXES))


def _exact(name: str, bid: str, entry: str) -> bool:
    """T3CU_ALLOW_APPS / T3CU_ALLOWLIST entries match a whole name or a whole bundle id only:
    'Lightroom' does not lift 'Lightroom Classic', and 'com.apple.' lifts nothing."""
    e = entry.strip().lower()
    return bool(e) and (e == name.strip().lower() or (bool(bid) and e == bid.strip().lower()))


def app_kind(bundle_id: str, info: dict | None) -> str | None:
    """Why an identified app is refused ('terminal or shell', 'agent app', ...), or None."""
    bid = bundle_id.lower()
    for pre in BLOCKED_BUNDLE_PREFIXES:
        if bid.startswith(pre):
            return (f"bundle id {bundle_id} is on the blocked list (terminal, agent app, IDE, script editor, "
                    f"passwords, settings, remote screen, installer, disk or screen capture tool)")
    for w in BLOCKED_BUNDLE_WORDS:
        if w in bid:
            return f"bundle id {bundle_id} names a terminal, shell or uninstaller"
    if bid.endswith(BLOCKED_BUNDLE_SUFFIXES):
        return f"bundle id {bundle_id} is an installer"
    info = info or {}
    hits = _declared_utis(info) & _TERMINAL_UTIS_SET
    if hits:
        return f"it opens {sorted(hits)[0]} files, so it is a terminal or shell host"
    exts = _declared(info, "CFBundleTypeExtensions") & _TERMINAL_EXTS_SET
    if exts:
        return f"it opens .{sorted(exts)[0]} files, so it is a terminal or shell host"
    return None


def app_spec(spec: str) -> tuple[str, str]:
    """Normalise what a caller passed as an app: a name, or a path to an .app bundle.
    '/System/Applications/Utilities/Terminal.app' -> ('Terminal', 'com.apple.Terminal'), so a
    path can't slip past the name/bundle guard. Returns (name, bundle_id or '')."""
    s = (spec or "").strip().rstrip("/")
    if "/" not in s and not s.lower().endswith(".app"):
        return s, ""
    name = os.path.basename(s)
    if name.lower().endswith(".app"):
        name = name[:-4]
    info = _load_plist(Path(s) / "Contents" / "Info.plist") or {}
    bid = str(info.get("CFBundleIdentifier") or "")
    name = str(info.get("CFBundleName") or info.get("CFBundleDisplayName") or name)
    return name, bid


def check_app(app_name: str | None, bundle_id: str | None = None, pid: int | None = None) -> None:
    """Refuse input aimed at a login/lock/consent host (always), at an app the guard can't
    identify (fail closed), at a terminal, shell host, agent app, IDE, script editor, password
    manager, remote screen, installer, disk tool or System Settings (see the rules above), or
    at any app outside T3CU_ALLOWLIST when that is set."""
    name = (app_name or "").strip()
    bid = (bundle_id or "").strip()
    label = name or bid or "unknown"
    if system_host(name, bid):
        raise Refused(f"App guard: input to '{label}' is blocked: it is a system host (login, lock, "
                      f"authorization or consent, or system UI such as the Dock, Control Center or "
                      f"Notification Center), which no setting lifts.")
    allowlist = _env_list("T3CU_ALLOWLIST")
    if allowlist and not any(_exact(name, bid, a) for a in allowlist):
        raise Refused(f"App guard: '{label}' is not in T3CU_ALLOWLIST ({', '.join(allowlist)}).")
    if not bid:
        raise Refused(f"App guard: can't identify '{label}' (no bundle id), so input is refused (fail "
                      f"closed). Pass app='<App name>' of a normal app with a bundle.")
    if any(_exact(name, bid, a) for a in _env_list("T3CU_ALLOW_APPS")):
        return
    for b in _env_list("T3CU_BLOCK_APPS"):
        if _name_matches(name, b) or bid.lower() == b.lower():
            raise Refused(f"App guard: input to '{label}' is blocked by T3CU_BLOCK_APPS.")
    for b in DEFAULT_BLOCKED:
        if _name_matches(name, b):
            raise Refused(f"App guard: input to '{label}' is blocked (terminal, agent app, script editor, "
                          f"passwords, settings, remote screen, installer, disk or screen capture tool). Choose another "
                          f"route; the human can set T3CU_ALLOW_APPS.")
    name_l = name.lower()
    if any(w in name_l for w in BLOCKED_NAME_WORDS):
        raise Refused(f"App guard: input to '{label}' is blocked (an uninstaller). Choose another route.")
    info = None
    if pid:
        # Judge what is RUNNING, never the installed copy: if this pid's own bundle can't be
        # read, refuse rather than look the bundle id up (another binary may claim it).
        try:
            rb = running_bundle(pid, bid)
        except Exception:
            rb = None
        if rb is None or rb[1] is None:
            raise Refused(f"App guard: can't read the bundle that the running process of '{label}' ({bid}, pid "
                          f"{pid}) was launched from, so input is refused (fail closed).")
        if not is_app_bundle(rb[0]):
            kind = os.path.splitext(str(rb[0]).rstrip("/"))[1] or "non-app"
            raise Refused(f"App guard: input to '{label}' is blocked: it runs from a {kind} bundle, not an .app "
                          f"(an XPC service or app extension that hosts system UI for other apps, such as "
                          f"save panels, the share sheet or passkey prompts). The human can set T3CU_ALLOW_APPS.")
        info = rb[1]
    try:
        if not pid:
            info = bundle_plist(bid)
        why = app_kind(bid, info)
    except Exception as e:  # any surprise in the bundle data: fail closed, as a refusal
        raise Refused(f"App guard: couldn't check the bundle of '{label}' ({bid}): {type(e).__name__}: {e}. "
                      f"Input is refused (fail closed).") from None
    if why:
        raise Refused(f"App guard: input to '{label}' is blocked: {why}. Choose another route; "
                      f"the human can set T3CU_ALLOW_APPS.")
    if info is None:
        raise Refused(f"App guard: can't read the bundle of '{label}' ({bid}) to check what kind of app "
                      f"it is, so input is refused (fail closed).")


# --- audit log -----------------------------------------------------------------------------

_MOD_ONLY = {"shift"}


def redact_combo(combo: str) -> str:
    """A key combo as the audit log and status file may show it. A single character with no
    modifier but shift is typing, not a shortcut (a password typed one key at a time), so it
    becomes '<char>'; shortcuts ('cmd+s', 'return', 'f5') are kept."""
    from . import inputs
    try:
        _code, mods, name = inputs.parse_combo(combo)
    except Exception:
        return "<unparsed>"
    if len(name) == 1 and set(mods) <= _MOD_ONLY:
        return "<char>"
    return combo


def _log_path() -> Path:
    return home() / "actions.log"


def _rotate(path: Path) -> None:
    """actions.log -> actions.log.1 past LOG_MAX_BYTES. The size check and the rename run under
    an exclusive flock (actions.log.lock), so two servers can't both rotate and the second
    overwrite .1 with a file of a few lines."""
    try:
        if path.stat().st_size <= LOG_MAX_BYTES:
            return
        fd = os.open(path.with_name(path.name + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if path.stat().st_size > LOG_MAX_BYTES:  # re-check: another server may have rotated it
            os.replace(path, path.with_name(path.name + ".1"))
            os.chmod(path.with_name(path.name + ".1"), 0o600)
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def audit(tool: str, args: dict, front_app: str | None, result: str = "ok", target_app: str | None = None) -> None:
    """Append one JSON line to actions.log (mode 0600). Never raises: the action this records
    has already happened (or was refused), and a full disk must not change the tool's answer."""
    try:
        _audit(tool, args, front_app, result, target_app)
    except Exception as e:  # OSError (disk full, permissions), or an unserialisable arg
        import sys
        with contextlib.suppress(Exception):
            print(f"t3cu: audit log write failed: {type(e).__name__}: {e}", file=sys.stderr)


_TITLES_OMITTED = "[window titles omitted]"
_RESULT_CUTS = (
    # Drop caller-supplied searches, menu labels and local paths before truncating.
    (re.compile(r"\(Underlying check:.*", re.S), ""),
    (re.compile(r"No window titled like .*", re.S), "No window titled like " + _TITLES_OMITTED),
    (re.compile(r"(menu (?:path|item)) .*", re.I | re.S), r"\1 [labels omitted]"),
    (re.compile(r"Kill switch is on \(.*", re.S), "Kill switch is on"),
    # (pattern, what stays): the messages that quote an app's window titles
    (re.compile(r" Windows: .*", re.S), " " + _TITLES_OMITTED),              # window_id_by_title
    (re.compile(r"Several windows match.*", re.S), "Several windows match " + _TITLES_OMITTED),
    (re.compile(r" \(window \d+ '.*", re.S), " " + _TITLES_OMITTED),          # _check_window_cover
    # 'window [to] 5 ('Payroll')': greedy, to the LAST "')", so a title that itself holds "')" can't leak its tail
    (re.compile(r"(window (?:to )?\d+) \('.*'\)", re.S), r"\1 (title omitted)"),
)


def scrub_result(s: str) -> str:
    """Remove sensitive details from audit and status messages before shortening them.
    The caller still gets the full message."""
    s = str(s)
    for pat, keep in _RESULT_CUTS:
        s = pat.sub(keep, s)
    s = " ".join(s.split())
    return s if len(s) <= 200 else s[:199] + "…"


def _audit(tool: str, args: dict, front_app: str | None, result: str, target_app: str | None) -> None:
    result = scrub_result(result)
    args = dict(args or {})
    for key in ("text", "value", "title", "identifier", "window", "path"):
        if args.get(key) not in (None, ""):
            args[key + "_len"] = len(str(args.pop(key)))
    mode = args.pop("mode", None)
    rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "owner": owner(), "pid": os.getpid(),
           "tool": tool, "args": args, "frontmost": front_app, "result": result, **t3_fields()}
    if mode:
        rec["mode"] = mode  # background | foreground | ax
    if target_app and target_app != front_app:
        rec["target_app"] = target_app
    line = (json.dumps(rec, default=str) + "\n").encode()
    path = _log_path()
    _rotate(path)
    fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        with contextlib.suppress(OSError):
            if os.fstat(fd).st_mode & 0o077:
                os.fchmod(fd, 0o600)  # a log created before this rule was 0644
        os.write(fd, line)
    finally:
        os.close(fd)
