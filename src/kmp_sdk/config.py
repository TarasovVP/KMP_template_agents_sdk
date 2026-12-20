"""Paths, roles, models and limits of a run."""
import os
import sys
from pathlib import Path

# The repository root: this file is <root>/src/kmp_sdk/config.py. KMP_SDK_ROOT overrides it.
ROOT = Path(os.environ.get("KMP_SDK_ROOT") or Path(__file__).resolve().parents[2]).resolve()

PROMPTS_DIR = ROOT / "prompts"
LOGS_DIR = ROOT / "logs"
# The kmp-mcp script of the environment that runs kmp-sdk (next to its Python; not resolved: a venv's python is a
# symlink). So a different venv location (UV_PROJECT_ENVIRONMENT, a plain `pip install -e .`) works as well.
KMP_MCP = Path(sys.executable).parent / "kmp-mcp"

# Roles whose agents edit code (the roles of kmp_mcp.policy, without the orchestrator).
AGENT_ROLES = ("shared", "android", "ios", "desktop", "web")

# The clone each agent works in and may edit. The same table as kmp_mcp.policy.REPO_DIRS (a test keeps them equal).
CLONE_DIRS = {
    "shared": "KMP_template_shared",
    "android": "KMP_template_android",
    "ios": "KMP_template_ios",
    "desktop": "KMP_template_desktop",
    "web": "KMP_template_web",
}

# Same models as v2 (the .claude/agents frontmatter). "planner" is the orchestrator's planning step.
MODELS = {
    "planner": "opus",
    "shared": "opus",
    "android": "sonnet",
    "ios": "sonnet",
    "desktop": "haiku",
    "web": "haiku",
}

# maxTurns of the v2 agents (40); the v2 orchestrator had none.
# The planner had none in v2 (the orchestrator did everything); a planning run took 21 turns in the benchmark.
MAX_TURNS = {"planner": 60, "shared": 40, "android": 40, "ios": 40, "desktop": 40, "web": 40}

# Wall-clock limit and cost cap of ONE agent run (not of the whole pipeline). Generous: the benchmark's longest agent
# run took 143 s and cost $0.33, but an agent may wait for a build (a cold build takes many minutes). Override with
# KMP_SDK_PLANNER_TIMEOUT_S, KMP_SDK_AGENT_TIMEOUT_S and KMP_SDK_MAX_BUDGET_USD (read at each run).
DEFAULT_TIMEOUT_S = {"planner": 900.0, "agent": 3600.0}
DEFAULT_BUDGET_USD = 5.0


def _env_number(name: str, default: float) -> float:
    text = os.environ.get(name, "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{name}={text!r} is not a number") from None
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {text}")
    return value


def timeout_s(role: str) -> float:
    if role == "planner":
        return _env_number("KMP_SDK_PLANNER_TIMEOUT_S", DEFAULT_TIMEOUT_S["planner"])
    return _env_number("KMP_SDK_AGENT_TIMEOUT_S", DEFAULT_TIMEOUT_S["agent"])


def budget_usd(role: str) -> float:
    return _env_number("KMP_SDK_MAX_BUDGET_USD", DEFAULT_BUDGET_USD)

PROMPT_FILES = {
    "planner": "orchestrator-planner.md",
    **{role: f"{role}.md" for role in AGENT_ROLES},
}

# v2 .mcp.json: "timeout": 7200000 (ms) for the server.
MCP_TIMEOUT_MS = 7_200_000


def clone_dir(role: str) -> Path:
    return ROOT / CLONE_DIRS[role]
