"""Who may do what: the single source of truth for role -> tools, repositories and write boundaries."""
import os
from pathlib import Path

REPO_DIRS = {
    "harness": ".",
    "shared": "KMP_template_shared",
    "android": "KMP_template_android",
    "ios": "KMP_template_ios",
    "desktop": "KMP_template_desktop",
    "web": "KMP_template_web",
}

COMMON_TOOLS = ("search", "list_files", "git_status", "git_diff", "contract", "exported_api")

ROLE_TOOLS = {
    "orchestrator": ("propagate", "build_all", "commit"),
    "shared": ("build_shared", "smoke_web"),
    "android": ("build_android",),
    "ios": ("build_ios",),
    "desktop": ("build_desktop", "smoke_desktop"),
    "web": ("build_web", "npm_install_web", "smoke_web"),
}

ROLES = tuple(ROLE_TOOLS)
# One server for the whole team (v2): every tool, every repository. It cannot tell its callers apart, so who gets
# which tool is decided by the 'tools:' list of each agent file. Those files are not part of this repository, and
# nothing here checks them against ROLE_TOOLS; kmp_sdk starts one server per role instead.
ALL = "all"
SERVER_ROLES = ROLES + (ALL,)


def _check(role: str) -> None:
    if role not in SERVER_ROLES:
        raise ValueError(f"unknown role {role!r}, expected one of: {', '.join(SERVER_ROLES)}")


def tools_for(role: str) -> tuple[str, ...]:
    _check(role)
    if role == ALL:
        return tuple(dict.fromkeys(tool for each in ROLES for tool in tools_for(each)))
    return COMMON_TOOLS + ROLE_TOOLS[role]


def repos_for(role: str) -> tuple[str, ...]:
    """Repositories whose git status and diff the role may see."""
    _check(role)
    return tuple(REPO_DIRS) if role in ("orchestrator", ALL) else (role,)


def write_dir(role: str, root: str | os.PathLike) -> Path | None:
    """The only directory the role may edit, or None if it edits nothing."""
    _check(role)
    if role in ("orchestrator", ALL):
        return None
    return Path(os.path.realpath(root)) / REPO_DIRS[role]


def is_inside(path: str | os.PathLike, base: str | os.PathLike) -> bool:
    """True if the physical path (symlinks and '..' resolved) is base or below it."""
    real, top = os.path.realpath(path), os.path.realpath(base)
    return real == top or real.startswith(top + os.sep)


def can_write(role: str, root: str | os.PathLike, path: str | os.PathLike) -> bool:
    """May the role edit this path? Relative paths are resolved against the harness root."""
    own = write_dir(role, root)
    return own is not None and is_inside(os.path.join(root, path), own)
