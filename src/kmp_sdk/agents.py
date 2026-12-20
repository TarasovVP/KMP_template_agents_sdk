"""Definitions of the shared and platform agents: options, per-role MCP server, path guard, running one agent."""
import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from pathlib import Path

from claude_agent_sdk import (
    ClaudeAgentOptions,
    HookMatcher,
    ResultMessage,
    query,
)
from kmp_mcp import policy

from . import config
from .plan import PLAN_OUTPUT_FORMAT, Plan
from .reports import OUTPUT_FORMAT, AgentReport, ReportError

MCP_SERVER_NAME = "kmp"
FILE_TOOLS = ("Read", "Edit", "Write")
WRITE_TOOLS = ("Edit", "Write")
# Every tool that writes a file: the path guard is registered for all of them, although only Edit and Write exist.
GUARDED_TOOLS = (*WRITE_TOOLS, "MultiEdit", "NotebookEdit")
# Named explicitly as well, although `tools` already leaves them out: a second wall.
FORBIDDEN_BUILTINS = ("Bash", "BashOutput", "KillShell", "WebFetch", "WebSearch", "Task", "Agent", "NotebookEdit",
                      "MultiEdit",
                      "Glob", "Grep", "TodoWrite", "Skill", "SlashCommand", "ExitPlanMode")
# The CLI adds this tool itself when output_format is set; it is how the report is delivered.
STRUCTURED_OUTPUT_TOOL = "StructuredOutput"


class AgentRunError(RuntimeError):
    """The run itself failed (CLI error, budget, turn limit, no report)."""


class AgentTimeout(AgentRunError):
    """The agent did not finish within its wall-clock limit; its run was cancelled."""


class AgentBudgetExceeded(AgentRunError):
    """The agent reached its cost cap (max_budget_usd) before it reported."""


def system_prompt(role: str) -> str:
    """The prompt file without its leading provenance comment."""
    text = (config.PROMPTS_DIR / config.PROMPT_FILES[role]).read_text(encoding="utf-8")
    return re.sub(r"\A\s*<!--.*?-->\s*", "", text, count=1, flags=re.S)


def mcp_tool_names(role: str) -> list[str]:
    return [f"mcp__{MCP_SERVER_NAME}__{tool}" for tool in policy.tools_for(role)]


def mcp_server(role: str, root: Path = config.ROOT) -> dict:
    """The agent's OWN kmp-mcp: started with its own --role, so the server itself refuses other tools."""
    return {
        "type": "stdio",
        "command": str(config.KMP_MCP),
        "args": ["serve", "--role", role, "--root", str(root)],
        "timeout": config.MCP_TIMEOUT_MS,  # as in v2's .mcp.json; passed through to the CLI as-is
    }


# ---- path guard (v2 scripts/hooks/guard-paths.sh) ----

def _inside_git_dir(target: Path, own: str) -> bool:
    """True if target is a .git directory of the clone or inside one, at any depth.

    macOS volumes are case-insensitive, so `.GIT/config` is the real `.git/config`: the names are compared
    case-folded, and every existing ancestor is also compared with samefile (which follows what the filesystem
    itself treats as the same directory, e.g. other Unicode spellings)."""
    parts = target.relative_to(own).parts
    if any(part.casefold() == ".git" for part in parts):
        return True
    git_dir = os.path.join(own, ".git")
    if not os.path.exists(git_dir):
        return False
    current = Path(own)
    for part in parts:
        current = current / part
        try:
            if os.path.samefile(current, git_dir):
                return True
        except OSError:      # the rest does not exist yet
            break
    return False


def check_write(role: str, file_path: str, cwd: str | os.PathLike, root: Path = config.ROOT) -> str | None:
    """None if the role may edit file_path, otherwise the reason for the refusal.

    Physical paths: symlinks and '..' are resolved first. Relative paths are taken from cwd (the role's clone).
    """
    own = policy.write_dir(role, root)
    if own is None:
        return f"role {role!r} edits nothing"
    if not file_path:
        return "could not determine the file path from the tool call. Edit blocked."
    target = Path(os.path.realpath(os.path.join(cwd, file_path)))
    if policy.is_inside(target, own):
        # A repository's .git (hooks, config) is executed by git later with other rights: never writable.
        if _inside_git_dir(target, os.path.realpath(own)):
            return (f"{file_path} (-> {target}) is inside a .git directory. Hooks and git config run later with "
                    "other rights, so the agents never edit them. Describe the needed edit in `notes` of your report.")
        return None
    return (f"{file_path} (-> {target}) is outside the allowed directory {own}. You may only edit inside {own}. "
            "Edits in another project belong to that project's agent. Do not try to work around this: describe "
            "the needed edit in `notes` of your report and set status to blocked.")


def make_path_guard(role: str, root: Path = config.ROOT):
    async def path_guard(input_data, tool_use_id, context):
        tool_input = input_data.get("tool_input") or {}
        file_path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        reason = check_write(role, file_path, input_data.get("cwd") or config.clone_dir(role), root)
        if reason is None:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": f"DENIED: {reason}"}}
    return path_guard


# ---- options ----

# The planner reads only: its own server has the orchestrator role (the only one that sees all six repositories),
# so the tools that act are named in disallowed_tools, which also removes them from the model's context.
PLANNER_FORBIDDEN_MCP = [f"mcp__{MCP_SERVER_NAME}__{tool}" for tool in policy.ROLE_TOOLS["orchestrator"]]


def build_planner_options(root: Path = config.ROOT, stderr=None) -> ClaudeAgentOptions:
    common = [f"mcp__{MCP_SERVER_NAME}__{tool}" for tool in policy.COMMON_TOOLS]
    return ClaudeAgentOptions(
        system_prompt=system_prompt("planner"),
        model=config.MODELS["planner"],
        max_turns=config.MAX_TURNS["planner"],
        max_budget_usd=config.budget_usd("planner"),
        cwd=str(root),
        tools=["Read"],
        allowed_tools=["Read", *common, STRUCTURED_OUTPUT_TOOL],
        disallowed_tools=[*FORBIDDEN_BUILTINS, "Edit", "Write", *PLANNER_FORBIDDEN_MCP],
        permission_mode="dontAsk",
        mcp_servers={MCP_SERVER_NAME: mcp_server("orchestrator", root)},
        strict_mcp_config=True,
        setting_sources=[],
        extra_args={"disable-slash-commands": None, "no-session-persistence": None},
        env={"CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
        output_format=PLAN_OUTPUT_FORMAT,
        stderr=stderr,
    )


def build_options(role: str, root: Path = config.ROOT, stderr=None) -> ClaudeAgentOptions:
    if role == "planner":
        return build_planner_options(root, stderr)
    if role not in config.AGENT_ROLES:
        raise ValueError(f"unknown agent role {role!r}, expected one of: {', '.join(config.AGENT_ROLES)}")
    return ClaudeAgentOptions(
        system_prompt=system_prompt(role),            # replaces the Claude Code default prompt
        model=config.MODELS[role],
        max_turns=config.MAX_TURNS[role],
        max_budget_usd=config.budget_usd(role),
        cwd=str(root / config.CLONE_DIRS[role]),
        # Built-in tools: ONLY these exist for the model (--tools). MCP tools are listed in allowed_tools.
        tools=list(FILE_TOOLS),
        allowed_tools=[*FILE_TOOLS, *mcp_tool_names(role), STRUCTURED_OUTPUT_TOOL],
        disallowed_tools=list(FORBIDDEN_BUILTINS),
        # dontAsk: nothing prompts; whatever is not in allowed_tools is denied.
        permission_mode="dontAsk",
        mcp_servers={MCP_SERVER_NAME: mcp_server(role, root)},
        strict_mcp_config=True,                       # no MCP servers from any other config
        setting_sources=[],                           # no ~/.claude, no CLAUDE.md, no .claude/ of any project
        extra_args={"disable-slash-commands": None, "no-session-persistence": None},
        env={
            "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0",   # as in v2: a long build must not go to the background
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        },
        hooks={"PreToolUse": [HookMatcher(matcher="|".join(GUARDED_TOOLS),
                                          hooks=[make_path_guard(role, root)], on_failure="block")]},
        output_format=OUTPUT_FORMAT,
        stderr=stderr,
    )


# ---- running ----

@dataclass
class RunData:
    """Raw data of the ResultMessage."""
    session_id: str
    subtype: str
    is_error: bool
    duration_ms: int
    duration_api_ms: int
    num_turns: int
    total_cost_usd: float | None
    usage: dict | None
    model_usage: dict | None
    permission_denials: list | None
    stop_reason: str | None
    terminal_reason: str | None
    log_path: str


def _plain(value):
    """Messages are dataclasses; turn them into JSON-friendly data."""
    if is_dataclass(value) and not isinstance(value, type):
        return {"_type": type(value).__name__, **{f.name: _plain(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return repr(value)


def new_log_path(role: str, logs_dir: Path = config.LOGS_DIR) -> Path:
    logs_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{role}.jsonl"


def report_from_result(result: ResultMessage, role: str = "agent"):
    """AgentReport for a role agent, Plan for the planner. Anything else is an error."""
    if result.is_error or result.subtype != "success":
        detail = "; ".join(result.errors or []) or result.result or ""
        if result.subtype == "error_max_budget_usd":
            raise AgentBudgetExceeded(f"run stopped at its cost cap: {detail}".strip())
        raise AgentRunError(f"run failed: subtype={result.subtype} stop_reason={result.stop_reason} {detail}".strip())
    if result.structured_output is None:
        raise ReportError("the run ended without a structured report")
    return (Plan if role == "planner" else AgentReport).from_data(result.structured_output)


async def run_agent(role: str, task: str, root: Path = config.ROOT, logs_dir: Path | None = None,
                    timeout_s: float | None = None):
    """Run one agent (or the planner). Returns (AgentReport or Plan, RunData).

    Raises AgentTimeout after timeout_s seconds (default: config.timeout_s(role)), AgentBudgetExceeded at the cost
    cap, AgentRunError or ReportError otherwise; never a silent success."""
    options = build_options(role, root)
    limit = timeout_s if timeout_s is not None else config.timeout_s(role)
    log_path = new_log_path(role, logs_dir or root / "logs")
    result = None
    started = time.time()
    with log_path.open("w", encoding="utf-8") as log:
        def write(record):
            log.write(json.dumps(record, ensure_ascii=False, default=repr) + "\n")
            log.flush()

        write({"_type": "RunStart", "role": role, "task": task, "model": options.model, "cwd": options.cwd,
               "tools": options.tools, "allowed_tools": options.allowed_tools, "mcp_servers": options.mcp_servers,
               "timeout_s": limit, "max_budget_usd": options.max_budget_usd})

        async def consume():
            nonlocal result
            async for message in query(prompt=task, options=options):
                write(_plain(message))
                if isinstance(message, ResultMessage):
                    result = message

        try:
            await asyncio.wait_for(consume(), timeout=limit)
        except asyncio.TimeoutError:
            write({"_type": "RunEnd", "wall_s": round(time.time() - started, 2), "timeout": True})
            raise AgentTimeout(f"{role} did not finish within {limit:.0f} s; its run was cancelled "
                               f"(log: {log_path})") from None
        write({"_type": "RunEnd", "wall_s": round(time.time() - started, 2)})
    if result is None:
        raise AgentRunError(f"no ResultMessage received; see {log_path}")
    data = RunData(result.session_id, result.subtype, result.is_error, result.duration_ms, result.duration_api_ms,
                   result.num_turns, result.total_cost_usd, result.usage, _plain(result.model_usage),
                   result.permission_denials, result.stop_reason, result.terminal_reason, str(log_path))
    return report_from_result(result, role), data
