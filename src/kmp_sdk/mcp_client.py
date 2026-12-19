"""One long-lived MCP client session to `kmp-mcp serve --role orchestrator`.

The orchestrator's operations (propagate, build_all, commit, git_status, git_diff, contract) go through the server, so
its rules and the commit gate stay in force. The gate state lives in <root>/logs/mcp-state.json and is read on every
call, but one session for the whole run keeps a single server process (and its lock) for all calls.
"""
import json
import os
from contextlib import AsyncExitStack
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from . import config

CALL_TIMEOUT_S = config.MCP_TIMEOUT_MS / 1000   # the same bound as v2's .mcp.json "timeout"


class ToolRefused(RuntimeError):
    """The server refused or failed a call (isError): a gate refusal, a denied argument, a git error."""


class OrchestratorSession:
    def __init__(self, root: Path = config.ROOT):
        self.root = root
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None

    async def __aenter__(self) -> "OrchestratorSession":
        params = StdioServerParameters(command=str(config.KMP_MCP),
                                       args=["serve", "--role", "orchestrator", "--root", str(self.root)],
                                       # the MCP client passes only a few safe variables by default; the builds
                                       # need ANDROID_HOME, JAVA_HOME, the Xcode and npm setup of the environment
                                       env=dict(os.environ))
        read, write = await self._stack.enter_async_context(stdio_client(params))
        self._session = await self._stack.enter_async_context(ClientSession(read, write))
        await self._session.initialize()
        return self

    async def __aexit__(self, *exc) -> None:
        await self._stack.aclose()

    async def call(self, tool: str, **arguments):
        """Call a tool; returns its structured result (a dict) or its text (git_status, git_diff)."""
        assert self._session is not None, "use `async with OrchestratorSession()`"
        result = await self._session.call_tool(tool, arguments, read_timeout_seconds=CALL_TIMEOUT_S)
        text = "\n".join(getattr(block, "text", "") for block in result.content)
        if result.is_error:
            raise ToolRefused(text)
        if result.structured_content is not None:
            data = result.structured_content
            # FastMCP-style wrapping of non-object results
            return data["result"] if set(data) == {"result"} and not isinstance(data["result"], dict) else data
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
