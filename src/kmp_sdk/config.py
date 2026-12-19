"""Paths, roles, models and limits of a run."""
import os
from pathlib import Path

# The repository root: this file is <root>/src/kmp_sdk/config.py. KMP_SDK_ROOT overrides it.
ROOT = Path(os.environ.get("KMP_SDK_ROOT") or Path(__file__).resolve().parents[2]).resolve()

PROMPTS_DIR = ROOT / "prompts"
LOGS_DIR = ROOT / "logs"
KMP_MCP = ROOT / ".venv" / "bin" / "kmp-mcp"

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
MAX_TURNS = {"planner": None, "shared": 40, "android": 40, "ios": 40, "desktop": 40, "web": 40}

PROMPT_FILES = {
    "planner": "orchestrator-planner.md",
    **{role: f"{role}.md" for role in AGENT_ROLES},
}

# v2 .mcp.json: "timeout": 7200000 (ms) for the server.
MCP_TIMEOUT_MS = 7_200_000


def clone_dir(role: str) -> Path:
    return ROOT / CLONE_DIRS[role]
