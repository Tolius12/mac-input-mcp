"""Checks for the standalone distribution. No desktop input or screen capture."""
import asyncio
import json
import plistlib
from pathlib import Path
import shutil
import subprocess
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from live_common import simulate_stop_after
from t3cu import safety

ROOT = Path(__file__).resolve().parents[1]


def test_simulated_stop_preserves_real_stop(isolated_home):
    stop = safety.stop_path()
    with simulate_stop_after(0):
        with pytest.raises(safety.Refused, match="simulated STOP"):
            safety.check_stop()
        assert not stop.exists()
        stop.write_text("human")
        with pytest.raises(safety.Refused, match="until a human removes it"):
            safety.check_stop()
    assert stop.read_text() == "human"
    with pytest.raises(safety.Refused):
        safety.check_stop()


@pytest.mark.parametrize("custom", [True, False])
def test_menu_bar_installer_escapes_paths(tmp_path, custom):
    folder = tmp_path / "Tools & Tests <local>"
    shutil.copytree(ROOT / "bin", folder / "bin")
    shutil.copytree(ROOT / "src", folder / "src", ignore=shutil.ignore_patterns("__pycache__"))
    env = {"HOME": str(folder), "PATH": "/usr/bin:/bin"}
    state = folder / ("State & Data <custom>" if custom else ".t3-computer-use")
    if custom:
        env["T3CU_HOME"] = str(state)
    subprocess.run([folder / "bin/install-statusbar", "--no-load"], env=env, check=True)
    plist, = (folder / "Library/LaunchAgents").glob("*.plist")
    data = plistlib.loads(plist.read_bytes())
    assert data["ProgramArguments"] == [str(folder / "bin/t3cu-statusbar")]
    assert data["StandardOutPath"] == str(state / "statusbar.log")
    assert data["EnvironmentVariables"]["T3CU_HOME"] == str(state)
    (state / "STOP").touch()
    status = subprocess.run(
        data["ProgramArguments"] + ["--check"], check=True, capture_output=True, text=True,
        env={"HOME": str(folder), "PATH": "/usr/bin:/bin", "T3CU_PYTHON": sys.executable,
             **data["EnvironmentVariables"]},
    )
    assert json.loads(status.stdout)["stop_on"] is True


def test_server_from_unrelated_directory(tmp_path):
    async def connect():
        params = StdioServerParameters(
            command=str(ROOT / "bin/t3cu-server"), cwd=tmp_path,
            env={"T3CU_PYTHON": sys.executable, "T3CU_HOME": str(tmp_path / "state"),
                 "T3CU_DRY_RUN": "1", "T3CU_INPUT_MONITOR": "0", "T3CU_GHOST": "0"},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            names = {tool.name for tool in (await session.list_tools()).tools}
            assert {"lock_status", "type_text", "screenshot", "unlock"} <= names

    asyncio.run(asyncio.wait_for(connect(), timeout=30))


@pytest.mark.parametrize("name", ["install-statusbar", "t3cu-server", "t3cu-statusbar"])
def test_launchers_reject_ambiguous_state_directory(tmp_path, name):
    result = subprocess.run(
        [ROOT / "bin" / name, "--no-load"], cwd=tmp_path, timeout=10,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "T3CU_HOME": "relative"},
        capture_output=True, text=True,
    )
    assert result.returncode == 2 and "absolute path" in result.stderr
    assert not (tmp_path / "relative").exists()
