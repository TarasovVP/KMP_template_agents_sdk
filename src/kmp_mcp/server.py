"""MCP server: it registers only the tools of its role (see policy.py); the role 'all' has every tool."""
import json
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from . import reading
from .core import Denied, Harness
from .policy import tools_for

Repo = Literal["harness", "shared", "android", "ios", "desktop", "web"]
Result = dict[str, Any]


def _tool_functions(harness: Harness, role: str) -> dict:
    """Every tool there is. Docstrings are what the model reads."""
    root = harness.root

    def search(pattern: str, path: str = ".") -> Result:
        """Search file contents for a Python regex under a file or directory (relative to the harness root)."""
        return reading.search(root, pattern, path)

    def list_files(path: str = ".", glob: str = "*") -> Result:
        """List files under a directory of the harness root whose name matches the glob (with '/': whole path)."""
        return reading.list_files(root, path, glob)

    def git_status(repo: Repo) -> str:
        """git status of a repository. Agents ask about their own; only the orchestrator looks at the others."""
        return harness.git_status(role, repo)

    def git_diff(repo: Repo) -> str:
        """Staged and unstaged changes against HEAD; new files are listed by git_status only."""
        return harness.git_diff(role, repo)

    def contract() -> Result:
        """The contract fingerprint written by the last propagate (logs/contract.txt)."""
        return reading.contract(root)

    def exported_api(platform: Literal["swift", "js"], source: Literal["consumed", "built"] = "consumed") -> Result:
        """What shared really exports. consumed: what the app builds against; built: what shared last built."""
        return reading.exported_api(root, platform, source)

    def build_shared(task: Literal["assemble", "xcframework", "js"]) -> Result:
        """Build shared: assemble everything, the release XCFramework, or the JS library. Never publishes."""
        return harness.build_shared(task)

    def build_android(target: Literal["assemble", "test"]) -> Result:
        """Build the Android app (debug) or run its unit tests."""
        return harness.build_android(target)

    def build_ios() -> Result:
        """Build the iOS app for the simulator with xcodebuild."""
        return harness.build_ios()

    def build_desktop() -> Result:
        """Compile the desktop app with Maven, offline."""
        return harness.build_desktop()

    def smoke_desktop() -> Result:
        """Behaviour check of the desktop app; run build_desktop first."""
        return harness.smoke_desktop()

    def build_web() -> Result:
        """Build the web page with Vite."""
        return harness.build_web()

    def npm_install_web() -> Result:
        """npm install in the web project, always with --ignore-scripts."""
        return harness.npm_install_web()

    def smoke_web(mode: Literal["browser", "node"]) -> Result:
        """Behaviour check of the shared JS package with a stubbed browser navigator or in plain Node."""
        return harness.smoke_web(mode)

    def propagate() -> Result:
        """Build shared's artifacts, hand them to the consumers and record the contract fingerprint."""
        return harness.propagate()

    def build_all() -> Result:
        """Build and check all five projects. commit works only after a green run."""
        return harness.build_all()

    def commit(repo: Repo, paths: list[str], message: str) -> Result:
        """Commit explicit paths (relative to the repository). Needs a green build_all and nothing changed since."""
        return harness.commit(repo, paths, message)

    return {name: function for name, function in locals().items() if callable(function)}


class HarnessServer(MCPServer):
    """Adds the denial log: refusals by the harness and calls the library itself rejects."""

    def __init__(self, harness: Harness, role: str):
        super().__init__("kmp", log_level="WARNING")
        self.harness, self.role, self.allowed = harness, role, tools_for(role)
        functions = _tool_functions(harness, role)
        for name in self.allowed:
            self.add_tool(functions[name])

    async def call_tool(self, name, arguments, context=None):
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as error:
            cause = error.__cause__
            target = json.dumps(arguments, ensure_ascii=False)
            if name not in self.allowed:
                reason = f"the role '{self.role}' has no tool '{name}'."
            elif isinstance(cause, Denied):
                reason, target = str(cause), cause.target or target
            elif isinstance(cause, ValidationError):
                problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in cause.errors())
                reason = f"invalid arguments for {name}: {problems}"
            elif isinstance(cause, (ValueError, RuntimeError, OSError)):
                raise ToolError(f"{name}: {cause}") from cause   # the library would hide the message
            else:
                raise
            raise ToolError(self.harness.deny(self.role, name, target, reason)) from None


def build_server(root, role: str) -> HarnessServer:
    return HarnessServer(Harness(root), role)
