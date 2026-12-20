"""Contract tests: the pipeline against the REAL kmp_mcp commit gate, git and tool server, in temporary git repositories.

Only the builds are replaced (tiny Python commands instead of Gradle, Xcode, Maven and npm). Everything else is real:
`git status`, the fingerprints of the six repositories, the gate's refusal texts, argument checks and the MCP server
class that wraps them. The unit tests in test_pipeline.py use a fake gate; what that fake gets wrong, these catch."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from kmp_mcp.core import Harness
from kmp_mcp.server import HarnessServer
from mcp.server.mcpserver.exceptions import ToolError

from kmp_sdk import config
from kmp_sdk.agents import RunData
from kmp_sdk.mcp_client import ToolRefused
from kmp_sdk.orchestrator import Pipeline, parse_branch, parse_status
from kmp_sdk.plan import Plan
from kmp_sdk.reports import AgentReport
from kmp_sdk.runlog import RunRecord

ROLES = config.AGENT_ROLES
REV_FILE = "Packages/KMPTemplate/.shared-rev"
GITIGNORE = ".build/\nlogs/\nruns/\nKMP_template_*/\n"

PROPAGATE = """
import hashlib, os, pathlib, subprocess
root = pathlib.Path(os.environ['KMP_AGENTS_ROOT'])
src = root / 'KMP_template_shared' / 'shared' / 'src'
digest = hashlib.sha256(b''.join(p.read_bytes() for p in sorted(src.rglob('*')) if p.is_file())).hexdigest()
(root / 'KMP_template_ios' / 'Packages' / 'KMPTemplate' / '.shared-rev').write_text(digest + '\\n')
head = subprocess.run(['git', '-C', str(root / 'KMP_template_shared'), 'rev-parse', '--short', 'HEAD'],
                      capture_output=True, text=True).stdout.strip()
(root / 'logs').mkdir(exist_ok=True)
(root / 'logs' / 'contract.txt').write_text(f'shared HEAD: {head}\\nshared rev: {digest}\\n')
"""


class BuildlessHarness(Harness):
    """The real gate; the builds are small scripts (per project) run in the project's directory."""
    build_scripts: dict = {}

    def build_plan(self):
        return {name: (name, [[[sys.executable, "-c", self.build_scripts.get(name, "pass")]]], [])
                for name in ("shared", "android", "desktop", "ios", "web")}

    def propagate_stages(self):
        return [[[sys.executable, "-c", PROPAGATE]]]


class GateSession:
    """Calls the tools of the real server class, the way OrchestratorSession would through MCP."""

    def __init__(self, harness):
        self.harness = harness
        self.server = HarnessServer(harness, "orchestrator")

    async def call(self, tool, **arguments):
        try:
            result = await self.server.call_tool(tool, arguments)
        except ToolError as error:
            raise ToolRefused(str(error)) from None
        data = result.structured_content
        if data is not None:
            return data["result"] if set(data) == {"result"} and not isinstance(data["result"], dict) else data
        return "\n".join(getattr(block, "text", "") for block in result.content)


def git(directory, *args):
    return subprocess.run(["git", "-C", str(directory), *args], check=True, capture_output=True, text=True).stdout


def make_world(tmp_path, monkeypatch, gitignore=GITIGNORE):
    for name, value in (("NAME", "t"), ("EMAIL", "t@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{name}", value)
        monkeypatch.setenv(f"GIT_COMMITTER_{name}", value)
    root = tmp_path / "harness"
    root.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    (root / ".gitignore").write_text(gitignore)
    git(root, "add", ".gitignore")
    git(root, "commit", "-q", "-m", "harness")
    files = {"shared": ["shared/src/commonMain/A.kt"], "ios": [REV_FILE, "KMP_template_ios/ContentView.swift"],
             "android": ["app/Main.kt"], "desktop": ["Main.java"], "web": ["app.js"]}
    for role, names in files.items():
        clone = root / config.CLONE_DIRS[role]
        subprocess.run(["git", "init", "-q", "-b", "main", str(clone)], check=True)
        for name in names:
            (clone / name).parent.mkdir(parents=True, exist_ok=True)
            (clone / name).write_text("start\n")
        git(clone, "add", "-A")
        git(clone, "commit", "-q", "-m", "start")
    harness = BuildlessHarness(root)
    harness.build_scripts = {}
    return root, harness


def plan(shared=None, platforms=("web",), message="Show the OS version"):
    tasks = {p: (f"do {p}" if p in platforms else None) for p in ("android", "ios", "desktop", "web")}
    return Plan(shared is not None, shared, tasks, message, "because")


EDITS = {"shared": "shared/src/commonMain/B.kt", "android": "app/Main.kt", "ios": "KMP_template_ios/ContentView.swift",
         "desktop": "Main.java", "web": "app.js"}


class Agents:
    """Agents that edit one real file in their real clone and report it."""

    def __init__(self, root, the_plan, edits=None):
        self.root, self.plan, self.edits, self.calls = root, the_plan, edits or EDITS, []

    async def __call__(self, role, task):
        data = RunData("sid", "success", False, 10, 9, 3, 0.01, {}, {}, [], "end_turn", "completed", "log")
        if role == "planner":
            return self.plan, data
        self.calls.append(role)
        path = self.root / config.CLONE_DIRS[role] / self.edits[role]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{role} edit\n")
        return AgentReport("done", f"{role} done", [self.edits[role]], []), data


def pipeline(root, harness, the_plan, **kw):
    record = RunRecord("task", {}, root / "runs")
    agents = Agents(root, the_plan, kw.pop("edits", None))
    return Pipeline(GateSession(harness), agents, record, root, **kw), record, agents


def run(pipe):
    return asyncio.run(pipe.run("task"))


def commits_in(root, role):
    return int(git(root / config.CLONE_DIRS[role], "rev-list", "--count", "HEAD").strip())


# ---- the whole pipeline against the real gate ----

def test_a_run_commits_through_the_real_gate_and_leaves_the_harness_repository_clean(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch)
    pipe, record, agents = pipeline(root, harness, plan(shared="add api", platforms=("web", "ios")))
    outcome = run(pipe)
    assert outcome["status"] == "committed", outcome
    assert list(outcome["commits"]) == ["shared", "ios", "web"]
    assert [commits_in(root, r) for r in ("shared", "ios", "web", "android")] == [2, 2, 2, 1]
    message = git(root / "KMP_template_ios", "log", "-1", "--format=%B")
    rev = (root / "KMP_template_ios" / REV_FILE).read_text().strip()
    assert "Show the OS version" in message and f"built from shared rev {rev} (shared " in message
    assert set(git(root / "KMP_template_ios", "show", "--name-only", "--format=").split()) == {
        "KMP_template_ios/ContentView.swift", REV_FILE}
    assert git(root, "status", "--porcelain") == ""      # the harness repository: nothing the run wrote is visible
    assert not git(root / "KMP_template_web", "status", "--porcelain")


def test_a_task_without_a_shared_change_commits_only_what_changed_and_propagates_once_on_demand(tmp_path, monkeypatch):
    # the real gate refuses the first commit ("... never ran"), the pipeline recognises that text, propagates,
    # builds again and commits; the iOS XCFramework files that propagate rewrote are NOT part of the web task
    root, harness = make_world(tmp_path, monkeypatch)
    pipe, record, _ = pipeline(root, harness, plan(platforms=("web",)))
    outcome = run(pipe)
    assert outcome["status"] == "committed" and list(outcome["commits"]) == ["web"]
    names = [s["name"] for s in record.data["steps"]]
    assert names.count("propagate") == 1 and names.count("build_all") == 2
    refused = [s for s in record.data["steps"] if s["name"] == "commit:web" and (s["result"] or {}).get("refused")]
    assert refused and "never ran" in refused[0]["result"]["refused"]
    assert commits_in(root, "ios") == 1 and REV_FILE in git(root / "KMP_template_ios", "status", "--porcelain")


# ---- the harness repository's own fingerprint (the bug of the first benchmark attempt) ----

def test_a_build_that_writes_into_an_unignored_build_directory_makes_the_real_gate_refuse(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch, gitignore="logs/\nruns/\nKMP_template_*/\n")   # no .build/
    harness.build_scripts = {"ios": "import pathlib; p = pathlib.Path('../.build/ios-dd/x'); "
                                    "p.parent.mkdir(parents=True, exist_ok=True); p.write_text('derived')"}
    pipe, record, _ = pipeline(root, harness, plan(shared="x", platforms=("web",)), check_ignored=lambda r: [])
    outcome = run(pipe)
    assert outcome["status"] == "stopped" and outcome["reason"] == "commit_refused"
    assert "changed since the last green build_all(): harness" in outcome["detail"]
    assert outcome["commits"] == {}


def test_the_preflight_stops_before_any_agent_when_the_server_would_refuse_for_that_reason(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch, gitignore="logs/\nruns/\nKMP_template_*/\n")
    pipe, record, agents = pipeline(root, harness, plan(shared="x", platforms=("web",)))      # real check_ignored
    outcome = run(pipe)
    assert outcome["reason"] == "harness_not_ignored" and ".build/ios-dd/x is not git-ignored" in outcome["detail"]
    assert agents.calls == []


def test_a_tracked_file_under_build_makes_the_preflight_stop(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch)
    (root / ".build").mkdir()
    (root / ".build" / "kept").write_text("x")
    git(root, "add", "-f", ".build/kept")
    pipe, _, agents = pipeline(root, harness, plan(platforms=("web",)))
    outcome = run(pipe)
    assert outcome["reason"] == "harness_not_ignored" and "tracked files" in outcome["detail"]


# ---- untracked and unexpected files ----

def test_a_build_that_leaves_an_untracked_file_in_a_clone_is_stopped_before_the_gate_is_asked(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch)
    harness.build_scripts = {"web": "open('stray.txt', 'w').write('x')"}
    pipe, record, _ = pipeline(root, harness, plan(platforms=("web",)))
    outcome = run(pipe)
    assert outcome["reason"] == "unexpected_changes" and "stray.txt" in outcome["detail"]
    assert commits_in(root, "web") == 1
    # and the real gate would have refused as well: the untracked file is part of the fingerprint
    committer = GateSession(harness)
    with pytest.raises(ToolRefused, match="changed since the last green build_all"):
        asyncio.run(committer.call("commit", repo="web", paths=["app.js"], message="m"))


def test_kotlin_cache_files_are_neither_changes_nor_gate_failures(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch)
    harness.build_scripts = {"shared": "import pathlib; p = pathlib.Path('.kotlin/errors/e.log'); "
                                       "p.parent.mkdir(parents=True, exist_ok=True); p.write_text('x')"}
    pipe, _, _ = pipeline(root, harness, plan(shared="x", platforms=("web",)))
    assert run(pipe)["status"] == "committed"


def test_the_gate_refuses_what_the_pipeline_never_sends(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch)
    session = GateSession(harness)
    (root / "KMP_template_web" / "app.js").write_text("changed\n")
    for paths, text in ((["."], "not an explicit path|not a path inside"), (["*.js"], "explicit path"),
                        (["xcuserdata/u.plist"], "never committed")):
        with pytest.raises(ToolRefused, match=text):
            asyncio.run(session.call("commit", repo="web", paths=paths, message="m"))
    with pytest.raises(ToolRefused, match="green build_all"):
        asyncio.run(session.call("commit", repo="web", paths=["app.js"], message="m"))


# ---- real git output: branch, status, truncation ----

def test_detached_head_is_found_in_real_git_output(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch)
    git(root / "KMP_template_ios", "checkout", "-q", "--detach")
    real = asyncio.run(GateSession(harness).call("git_status", repo="ios"))
    assert real.splitlines()[0] == "## HEAD (no branch)" and parse_branch(real) is None
    pipe, record, agents = pipeline(root, harness, plan(platforms=("web",)))
    outcome = run(pipe)
    assert outcome["reason"] == "detached_head" and "ios=DETACHED" in outcome["detail"] and agents.calls == []
    pre = [s for s in record.data["steps"] if s["name"] == "preflight"][0]
    assert pre["result"]["branches"]["shared"] == "main"


def test_branch_and_status_parsing_on_real_git_output(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch)
    web = root / "KMP_template_web"
    (web / "new file with spaces.txt").write_text("x")
    (web / "app.js").write_text("changed\n")
    git(web, "mv", "app.js", "renamed.js")
    (web / "dir").mkdir()
    (web / "dir" / "inner.txt").write_text("x")
    (web / ".kotlin").mkdir()
    (web / ".kotlin" / "cache").write_text("x")
    text = asyncio.run(GateSession(harness).call("git_status", repo="web"))
    assert parse_branch(text) == "main"
    changes = parse_status(text)
    assert set(changes) == {"app.js", "renamed.js", "new file with spaces.txt", "dir/inner.txt"}, text
    empty = tmp_path / "empty"
    subprocess.run(["git", "init", "-q", "-b", "dev", str(empty)], check=True)
    assert parse_branch(git(empty, "status", "--short", "--branch")) == "dev"


def test_a_status_the_server_had_to_cut_is_a_stop_not_a_bogus_path(tmp_path, monkeypatch):
    root, harness = make_world(tmp_path, monkeypatch)
    web = root / "KMP_template_web"
    for n in range(900):
        (web / f"generated-file-with-a-long-name-{n:04d}-{'x' * 30}.txt").write_text("x")
    text = asyncio.run(GateSession(harness).call("git_status", repo="web"))
    assert "[truncated:" in text            # the real server cut it (40 000 characters)
    pipe, _, agents = pipeline(root, harness, plan(platforms=("web",)))
    outcome = run(pipe)
    assert outcome["reason"] == "status_truncated" and "web" in outcome["detail"] and agents.calls == []
    with pytest.raises(Exception, match="incomplete"):
        parse_status(text)
