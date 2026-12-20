import os

import pytest

from kmp_mcp import policy

COMMON = {"search", "list_files", "git_status", "git_diff", "contract", "exported_api"}
EXTRA = {
    "shared": {"build_shared", "smoke_web"},
    "android": {"build_android"},
    "ios": {"build_ios"},
    "desktop": {"build_desktop", "smoke_desktop"},
    "web": {"build_web", "npm_install_web", "smoke_web"},
    "orchestrator": {"propagate", "build_all", "commit"},
}


@pytest.mark.parametrize("role", sorted(EXTRA))
def test_tools_per_role(role):
    assert set(policy.tools_for(role)) == COMMON | EXTRA[role]


def test_all_is_every_tool_once_and_every_repo_but_no_write_dir(tmp_path):
    tools = policy.tools_for("all")
    assert set(tools) == COMMON.union(*EXTRA.values()) and len(tools) == len(set(tools))
    assert policy.repos_for("all") == tuple(policy.REPO_DIRS)
    assert not policy.can_write("all", tmp_path, tmp_path / "KMP_template_ios" / "x")


def test_unknown_role():
    with pytest.raises(ValueError):
        policy.tools_for("admin")


def test_only_orchestrator_sees_every_repo():
    assert set(policy.repos_for("orchestrator")) == {"harness", "shared", "android", "ios", "desktop", "web"}
    for role in ("shared", "android", "ios", "desktop", "web"):
        assert policy.repos_for(role) == (role,)


def test_write_inside_own_directory(tmp_path):
    own = tmp_path / "KMP_template_ios"
    own.mkdir()
    assert policy.can_write("ios", tmp_path, own / "new" / "File.swift")
    assert policy.can_write("ios", tmp_path, "KMP_template_ios/File.swift")


@pytest.mark.parametrize("path", [
    "KMP_template_web/app.js",
    "KMP_template_ios/../scripts/build-all.sh",
    "KMP_template_ios_evil/x",
    "/etc/hosts",
])
def test_write_outside_own_directory(tmp_path, path):
    assert not policy.can_write("ios", tmp_path, path)


def test_symlink_escape(tmp_path):
    own = tmp_path / "KMP_template_ios"
    own.mkdir()
    os.symlink("/tmp", own / "out")
    assert not policy.can_write("ios", tmp_path, own / "out" / "x")


def test_orchestrator_writes_nowhere(tmp_path):
    assert not policy.can_write("orchestrator", tmp_path, tmp_path / "CLAUDE.md")
