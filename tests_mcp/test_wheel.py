"""The package must work on its own: build the wheel, install it outside the repository and serve over stdio."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import anyio
import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

from kmp_mcp import policy

REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build and install the wheel")


def uv(*args, cwd):
    subprocess.run(["uv", *args], cwd=cwd, check=True, timeout=600, capture_output=True)


def test_installed_wheel_serves_its_role_and_ships_the_scripts(tmp_path):
    uv("build", "--wheel", "--out-dir", str(tmp_path / "dist"), cwd=REPO)
    [wheel] = (tmp_path / "dist").glob("*.whl")
    uv("venv", "-p", sys.executable, str(tmp_path / "venv"), cwd=tmp_path)
    python = tmp_path / "venv" / "bin" / "python"
    uv("pip", "install", "-p", str(python), str(wheel), cwd=tmp_path)
    harness = tmp_path / "harness"
    harness.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "KMP_AGENTS_ROOT", "VIRTUAL_ENV")}
    server = StdioServerParameters(command=str(tmp_path / "venv" / "bin" / "kmp-mcp"), env=env, cwd=str(tmp_path),
                                   args=["serve", "--root", str(harness), "--role", "ios"])

    async def talk():
        with anyio.fail_after(60):
            async with Client(stdio_client(server)) as client:
                tools = [t.name for t in (await client.list_tools()).tools]
                return tools, await client.call_tool("contract", {})

    tools, contract = anyio.run(talk)
    assert sorted(tools) == sorted(policy.tools_for("ios"))
    assert contract.structured_content == {"exists": False}

    packaged = subprocess.run([str(python), "-c", "from kmp_mcp.core import SCRIPTS; print(SCRIPTS)"],
                              cwd=tmp_path, env=env, check=True, capture_output=True, text=True, timeout=60)
    scripts = Path(packaged.stdout.strip())
    assert scripts.is_relative_to(tmp_path / "venv")
    for name in ("propagate.sh", "check-propagation.sh", "smoke/desktop-smoke.sh", "smoke/web-smoke.sh",
                 "smoke/web-smoke.mjs", "smoke/DesktopSmoke.java"):
        assert (scripts / name).is_file(), name
