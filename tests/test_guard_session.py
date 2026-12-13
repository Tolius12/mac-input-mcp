"""Step 5, part 2: safety ports from Neon's build and the app guard rules.

- the app guard is broad by default: ordinary apps (photo apps that carry the developer-tools
  category included) are allowed; only the high-risk set is refused;
- login, lock, authorization and consent hosts are refused whatever the settings (S4-S1 inverted);
- T3CU_ALLOW_APPS / T3CU_ALLOWLIST match exact names or bundle ids only;
- foreground input is refused while the Mac is locked: at entry, after the wait, after
  activation and before every event; the lock check fails closed (F2);
- the human's idle time is re-read after activation (S4-S5 inverted);
- lock / unlock take no `force`, and the kill-switch refusal says so (F6).
All mocked: fake pids, no real events."""
import inspect
import json

import pytest

from conftest import REAL
from t3cu import ax, inputs, safety, server
from test_background import LR, T3, desk, out  # noqa: F401

DEV_TOOLS = {"LSApplicationCategoryType": "public.app-category.developer-tools"}


def last_log():
    return json.loads((safety.home() / "actions.log").read_text().splitlines()[-1])


# --- the guard: broad by default -------------------------------------------

ALLOWED = [
    ("Narrative Select + Edit", "com.narrative.select"),
    ("Safari", "com.apple.Safari"),
    ("Lightroom Classic", "com.adobe.LightroomClassicCC7"),
    ("Adobe Photoshop 2026", "com.adobe.Photoshop"),
    ("Finder", "com.apple.finder"),
    ("Notes", "com.apple.Notes"),
    ("Topaz Photo AI", "com.topazlabs.TopazPhotoAI"),
    ("Luminar Neo", "com.skylum.LuminarNeo"),
    ("FontBase", "com.dominiklevitsky.fontbase"),
    ("UA Connect", "com.uaudio.ua-connect"),
    ("Native Access", "com.native-instruments.nativeaccess2"),
]


@pytest.mark.parametrize("name,bid", ALLOWED)
def test_ordinary_apps_are_allowed_even_with_the_developer_tools_category(name, bid, monkeypatch):
    monkeypatch.setattr(safety, "bundle_plist", lambda b: dict(DEV_TOOLS, CFBundleIdentifier=b))
    safety.check_app(name, bid)


HIGH_RISK = [
    # terminals and shell hosts
    ("Terminal", "com.apple.Terminal"), ("Ghostty", "com.mitchellh.ghostty"), ("iTerm2", "com.googlecode.iterm2"),
    ("cmux", "com.cmuxterm.app"),
    # IDEs with built-in terminals
    ("Code", "com.microsoft.VSCode"), ("Cursor", "com.todesktop.230313mzl4w4u92"), ("Xcode", "com.apple.dt.Xcode"),
    ("PyCharm", "com.jetbrains.pycharm"), ("Docker", "com.docker.docker"),
    # script runners
    ("Script Editor", "com.apple.ScriptEditor2"), ("Automator", "com.apple.Automator"),
    ("Shortcuts", "com.apple.shortcuts"),
    # password managers
    ("Passwords", "com.apple.Passwords"), ("Keychain Access", "com.apple.keychainaccess"),
    ("1Password", "com.1password.1password"), ("KeePassXC", "org.keepassxc.keepassxc"),
    # system auth, login, lock, installer, disk and migration hosts
    ("loginwindow", "com.apple.loginwindow"), ("SecurityAgent", "com.apple.SecurityAgent"),
    ("Installer", "com.apple.installer"), ("Disk Utility", "com.apple.DiskUtility"),
    ("Migration Assistant", "com.apple.MigrateAssistant"), ("Erase Assistant", "com.apple.EraseAssistant"),
    ("Directory Utility", "com.apple.DirectoryUtility"), ("balenaEtcher", "io.balena.etcher"),
    # remote control
    ("Screen Sharing", "com.apple.ScreenSharing"), ("iPhone Mirroring", "com.apple.ScreenContinuity"),
    ("PS Remote Play", "com.playstation.RemotePlay"),
    # settings, T3 Code and agent apps
    ("System Settings", "com.apple.systempreferences"), ("T3 Code (Beta)", "com.t3tools.t3code"),
    ("Claude", "com.anthropic.claudefordesktop"), ("ChatGPT", "com.openai.codex"),
    ("Grok Bot", "com.anysphere.sand"), ("Antigravity IDE", "com.google.antigravity-ide"),
]


@pytest.mark.parametrize("name,bid", HIGH_RISK)
def test_high_risk_set_is_refused(name, bid):
    with pytest.raises(safety.Refused, match="App guard"):
        safety.check_app(name, bid)


@pytest.mark.parametrize("ext", ["sh", "command", ".zsh"])
def test_shell_extension_handler_is_refused(ext, monkeypatch):
    monkeypatch.setattr(safety, "bundle_plist", lambda b: dict(DEV_TOOLS, CFBundleDocumentTypes=[
        {"CFBundleTypeExtensions": ["txt", ext]}]))
    with pytest.raises(safety.Refused, match="terminal or shell host"):
        safety.check_app("New Editor", "com.example.neweditor")


def test_shell_script_handler_is_refused_whatever_its_name(monkeypatch):
    monkeypatch.setattr(safety, "bundle_plist", lambda b: {"CFBundleDocumentTypes": [
        {"LSItemContentTypes": ["public.shell-script"]}]})
    with pytest.raises(safety.Refused, match="terminal or shell host"):
        safety.check_app("Photo Helper", "com.example.photohelper")


# --- P2: the 21 system hosts the base allowed, from the real-bundle scan -----------------------

SYSTEM_21 = [
    ("Installer", "com.apple.installer"), ("Installer Progress", "com.apple.Installer-Progress"),
    ("LockScreen", "com.apple.LockScreen"), ("NetAuthAgent", "com.apple.NetAuthAgent"),
    ("ARDAgent", "com.apple.RemoteDesktopAgent"),
    ("Remote Desktop Message", "com.apple.RemoteDesktopMessageAgent"),
    ("Share Screen Request", "com.apple.VNCGuestRequest"), ("SSDragHelper", "com.apple.VNCDragHelper"),
    ("Spotlight", "com.apple.Spotlight"), ("AppSSOAgent", "com.apple.AppSSOAgent"),
    ("BackgroundTaskManagementAgent", "com.apple.backgroundtaskmanagement.agent"),
    ("EscrowSecurityAlert", "com.apple.EscrowSecurityAlert"),
    ("LaunchPolicyAlertAgent", "com.apple.devicemanagementclient.alertagent"),
    ("Keychain Circle Notification", "com.apple.security.Keychain-Circle-Notification"),
    ("Screen Time", "com.apple.ScreenTimeWidgetApplication"), ("Script Menu", "com.apple.ScriptMenuApp"),
    ("AppleScript Utility", "com.apple.AppleScriptUtility"),
    ("UniversalAccessControl", "com.apple.UniversalAccessControl"),
    ("universalAccessAuthWarn", "com.apple.accessibility.universalAccessAuthWarn"),
    ("Xcode Service", "com.apple.dt.mcp-server"), ("Xcode Previews", "com.apple.PreviewShell"),
]


@pytest.mark.parametrize("name,bid", SYSTEM_21)
def test_p2_system_hosts_refused_by_bundle_id_under_any_name(name, bid):
    with pytest.raises(safety.Refused, match="App guard"):
        safety.check_app(name, bid)
    with pytest.raises(safety.Refused, match="App guard"):
        safety.check_app("Photo Helper", bid)


F4 = ["com.apple.mcx.agent", "com.apple.SetupAssistant", "com.apple.CertificateAssistant",
      "com.apple.ipainstaller", "com.apple.PackageUIKit.Install", "com.apple.dt.CommandLineTools.installondemand",
      "com.apple.MDMMigrationTrampoline", "com.adobe.Install", "com.adobe.HDInstaller",
      "com.adobe.HDUninstaller", "com.blackmagic-design.DaVinciRemoteMonitor", "com.uaudio.UAD2Uninstaller",
      "com.example.thing.installondemand"]


@pytest.mark.parametrize("bid", F4)
def test_f4_installer_disk_and_uninstaller_ids_refused(bid):
    with pytest.raises(safety.Refused, match="App guard"):
        safety.check_app("Helper", bid)


def test_uninstaller_name_refused_even_with_innocent_bundle_id():
    with pytest.raises(safety.Refused, match="uninstaller"):
        safety.check_app("Uninstall Fresh Air", "com.slatedigital.freshair.helper")


# --- P1: hosts no setting lifts (S4-S1 inverted) -------------------------------------------------

@pytest.mark.parametrize("name,bid", [("loginwindow", "com.apple.loginwindow"),
                                      ("SecurityAgent", "com.apple.SecurityAgent"),
                                      ("UserNotificationCenter", "com.apple.UserNotificationCenter"),
                                      ("LockScreen", "com.apple.LockScreen"),
                                      ("Keychain Circle Notification",
                                       "com.apple.security.Keychain-Circle-Notification")])
def test_p1_allow_apps_and_allowlist_cannot_lift_system_hosts(name, bid, monkeypatch):
    monkeypatch.setenv("T3CU_ALLOW_APPS", f"{name},{bid}")
    monkeypatch.setenv("T3CU_ALLOWLIST", f"{name},{bid}")
    with pytest.raises(safety.Refused, match="no setting lifts"):
        safety.check_app(name, bid)


def test_system_host_is_checked_by_name_without_a_bundle_id():
    with pytest.raises(safety.Refused, match="no setting lifts"):
        safety.check_app("SecurityAgent", "")


# --- exact-match overrides ---------------------------------------------------------------------

def test_allow_apps_prefix_lifts_nothing(monkeypatch):
    monkeypatch.setenv("T3CU_ALLOW_APPS", "com.apple.,Script,Term")
    for name, bid in [("Terminal", "com.apple.Terminal"), ("System Settings", "com.apple.systempreferences"),
                      ("Script Editor", "com.apple.ScriptEditor2")]:
        with pytest.raises(safety.Refused, match="App guard"):
            safety.check_app(name, bid)


def test_allow_apps_exact_name_or_bundle_id_lifts(monkeypatch):
    monkeypatch.setenv("T3CU_ALLOW_APPS", "Script Editor,com.apple.Terminal")
    safety.check_app("Script Editor", "com.apple.ScriptEditor2")
    safety.check_app("Terminal", "com.apple.Terminal")


def test_allow_apps_does_not_lift_an_unidentified_app(monkeypatch):
    monkeypatch.setenv("T3CU_ALLOW_APPS", "Mystery")
    with pytest.raises(safety.Refused, match="can't identify"):
        safety.check_app("Mystery", "")


def test_allowlist_is_opt_in_exact_and_only_narrows(monkeypatch):
    safety.check_app("Safari", "com.apple.Safari")          # unset by default: broad
    monkeypatch.setenv("T3CU_ALLOWLIST", "Lightroom,Terminal")
    with pytest.raises(safety.Refused, match="not in T3CU_ALLOWLIST"):
        safety.check_app("Lightroom Classic", "com.adobe.LightroomClassicCC7")
    with pytest.raises(safety.Refused, match="App guard: input to 'Terminal' is blocked"):
        safety.check_app("Terminal", "com.apple.Terminal")   # listed, still blocked
    monkeypatch.setenv("T3CU_ALLOWLIST", "com.adobe.LightroomClassicCC7")
    safety.check_app("Lightroom Classic", "com.adobe.LightroomClassicCC7")



def test_block_apps_matches_a_bundle_id_any_case(monkeypatch):
    monkeypatch.setenv("T3CU_BLOCK_APPS", "COM.APPLE.MAIL")
    with pytest.raises(safety.Refused, match="T3CU_BLOCK_APPS"):
        safety.check_app("Mail", "com.apple.mail")
    with pytest.raises(safety.Refused, match="T3CU_BLOCK_APPS"):
        safety.check_app("Renamed Mail", "com.apple.mail")


def test_allowlist_narrows_even_an_allow_apps_entry(monkeypatch):
    monkeypatch.setenv("T3CU_ALLOWLIST", "Notes")
    monkeypatch.setenv("T3CU_ALLOW_APPS", "Mail")
    with pytest.raises(safety.Refused, match="not in T3CU_ALLOWLIST"):
        safety.check_app("Mail", "com.apple.mail")

# --- F2: the locked-Mac check fails closed --------------------------------------------------------

class _Front:
    def __init__(self, bid, name):
        self.b, self.n = bid, name

    def bundleIdentifier(self):
        return self.b

    def localizedName(self):
        return self.n


def _boom():
    raise OSError("no session")


FINDER = _Front("com.apple.finder", "Finder")


@pytest.mark.parametrize("session,front,locked", [
    (lambda: {"CGSSessionScreenIsLocked": True}, lambda: FINDER, True),
    (lambda: {}, lambda: _Front("com.apple.loginwindow", "loginwindow"), True),
    (lambda: {}, lambda: FINDER, False),
    (_boom, _boom, True),                       # neither read works: locked
    (lambda: None, lambda: None, True),         # both reads empty: locked
    (_boom, lambda: FINDER, False),             # one read works and says unlocked
    (lambda: {}, _boom, False),
])
def test_f2_screen_is_locked_fails_closed(session, front, locked):
    assert REAL["screen_is_locked"](session_fn=session, front_fn=front) is locked


# --- P3: foreground refused while the Mac is locked -------------------------------------------------

def test_p3_foreground_refused_at_entry_when_locked(desk, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "screen_is_locked", lambda: True)
    with pytest.raises(RuntimeError, match="REFUSED: the Mac is locked"):
        server.key("a", app="Lightroom", mode="foreground")
    assert isolated_home.events == [] and desk["activated"] == []
    assert last_log()["result"].startswith("refused")


def test_p3_background_is_not_blocked_by_the_session_lock(desk, isolated_home, monkeypatch):
    monkeypatch.setattr(ax, "screen_is_locked", lambda: True)
    assert out(server.key("a", app="Lightroom"))["ok"]


def test_p3_foreground_refused_when_mac_locks_during_the_wait(desk, isolated_home, monkeypatch):
    state = {"locked": False}
    monkeypatch.setattr(ax, "screen_is_locked", lambda: state["locked"])

    def wait(**k):
        state["locked"] = True
        return {"idle": True, "waited": 4.0, "idle_seconds": 3.5}
    monkeypatch.setattr(inputs, "wait_for_idle", wait)
    with pytest.raises(RuntimeError, match="REFUSED: the Mac is locked"):
        server.key("a", app="Lightroom", mode="foreground")
    assert isolated_home.events == [] and desk["activated"] == []


def test_p3_foreground_refused_when_mac_locks_during_activation(desk, isolated_home, monkeypatch):
    calls = {"n": 0}

    def locked():
        calls["n"] += 1
        return desk["front"] is LR   # locks once the target is activated
    monkeypatch.setattr(ax, "screen_is_locked", locked)
    with pytest.raises(RuntimeError, match="REFUSED: after activation the Mac is locked"):
        server.key("a", app="Lightroom", mode="foreground")
    assert isolated_home.events == []
    assert desk["activated"] == [LR["pid"], T3["pid"]]      # focus given back


def test_p3_foreground_burst_stops_when_mac_locks_mid_burst(desk, isolated_home, monkeypatch):
    state = {"locked": False}
    monkeypatch.setattr(ax, "screen_is_locked", lambda: state["locked"])
    real = isolated_home.unicode

    def unicode(ch, down):
        real(ch, down)
        if len(isolated_home.events) >= 4:
            state["locked"] = True
    monkeypatch.setattr(isolated_home, "unicode", unicode)
    with pytest.raises(RuntimeError, match="STOPPED after 4 events.*Mac is locked"):
        server.type_text("hello world", app="Lightroom", mode="foreground")
    downs = [e for e in isolated_home.events if e[0] == "unicode" and e[2]]
    ups = [e for e in isolated_home.events if e[0] == "unicode" and not e[2]]
    assert len(downs) == len(ups)                              # nothing left held down


# --- P4: idle re-checked after activation (S4-S5 inverted) -------------------------------------------

def test_p4_human_active_during_activation_refuses_and_gives_focus_back(desk, isolated_home, monkeypatch):
    def activate(pid):
        desk["activated"].append(pid)
        desk["front"] = LR if pid == LR["pid"] else T3
        desk["idle"] = 0.0 if pid == LR["pid"] else desk["idle"]   # The user touches a key meanwhile
        return True
    monkeypatch.setattr(ax, "activate_pid", activate)
    with pytest.raises(RuntimeError, match="human used the Mac during activation"):
        server.key("1", app="Lightroom", mode="foreground")
    assert isolated_home.events == []
    assert desk["activated"] == [LR["pid"], T3["pid"]]
    assert last_log()["result"].startswith("refused")


def test_p4_idle_read_failure_after_activation_refuses(desk, isolated_home, monkeypatch):
    real_activate = ax.activate_pid

    def activate(pid):
        ok = real_activate(pid)
        if pid == LR["pid"]:
            monkeypatch.setattr(inputs, "idle_seconds", _boom)
        return ok
    monkeypatch.setattr(ax, "activate_pid", activate)
    with pytest.raises(RuntimeError, match="couldn't read the human's idle time"):
        server.key("1", app="Lightroom", mode="foreground")
    assert isolated_home.events == []


# --- F6: no `force`, and the kill-switch refusal says who clears it ------------------------------------

def test_f6_lock_and_unlock_take_no_force():
    assert "force" not in inspect.signature(server.lock).parameters
    assert "force" not in inspect.signature(server.unlock).parameters
    assert "force" not in inspect.signature(safety.acquire).parameters
    assert "force" not in inspect.signature(safety.release).parameters


def test_f6_lock_refusal_names_the_kill_switch_not_another_agent(isolated_home):
    safety.stop_path().touch()
    with pytest.raises(RuntimeError) as e:
        server.lock()
    msg = str(e.value)
    assert msg.startswith("REFUSED: Kill switch") and "Only a human removes the kill switch" in msg
    assert "live locks are not broken" not in msg
