import subprocess

import pytest

from kmp_mcp.policy import REPO_DIRS


def git(repo, *args):
    cmd = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
           "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60).stdout


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A fake harness: six git repositories with one commit each."""
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(var, "t")
    for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "t@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    base = (tmp_path / "harness").resolve()
    for name, rel in REPO_DIRS.items():
        repo = base / rel
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "-q")
        (repo / "file.txt").write_text(f"{name}\n")
        if name == "harness":
            (repo / ".gitignore").write_text("KMP_template_*/\nlogs/\n.build/\n")
            git(repo, "add", ".gitignore")
        git(repo, "add", "file.txt")
        git(repo, "commit", "-qm", "init")
    return base
