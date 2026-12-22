import asyncio
import json
from pathlib import Path

import pytest
from kmp_mcp import policy

from kmp_sdk import agents, config
from kmp_sdk.agents import RunData
from kmp_sdk.mcp_client import ToolRefused
from kmp_sdk.orchestrator import Pipeline, check_ignored_outputs, normalize_reported, parse_status
from kmp_sdk.plan import Plan
from kmp_sdk.reports import AgentReport, ReportError
from kmp_sdk.runlog import RunRecord

ROLES = config.AGENT_ROLES
REV_FILE = "Packages/KMPTemplate/.shared-rev"      # what the real propagate rewrites in ios


def run_data():
    return RunData("sid", "success", False, 10, 9, 3, 0.01, {}, {}, [], "end_turn", "completed", "log")


def make_plan(shared=None, platforms=("android", "ios", "desktop", "web"), message="Show the OS version"):
    tasks = {p: (f"do {p}" if p in platforms else None) for p in ("android", "ios", "desktop", "web")}
    return Plan(shared is not None, shared, tasks, message, "because")


class FakeSession:
    """Stands in for the orchestrator MCP session, with a commit gate like the real one."""

    def __init__(self, root, builds=(), propagates=(), dirty=None):
        self.root, self.calls = root, []
        self.dirty = {r: {} for r in ROLES} | (dirty or {})
        self.builds, self.propagates = list(builds), list(propagates)
        self.green, self.propagated = False, False
        self.branches = {}          # repo -> the text after "## " of git status --branch; default "main"

    def names(self):
        return [c[0] for c in self.calls if c[0] not in ("git_status", "git_diff", "contract")]

    async def call(self, tool, **kw):
        self.calls.append((tool, kw))
        if tool == "git_status":
            branch = self.branches.get(kw["repo"], "main")
            return f"## {branch}\n" + "".join(f" M {p}\n" for p in self.dirty[kw["repo"]])
        if tool == "git_diff":
            return "diff"
        if tool == "contract":
            return {"exists": True, "shared_head": "abc1234", "shared_rev": "rev99"}
        if tool == "propagate":
            self.green = False
            result = self.propagates.pop(0) if self.propagates else {"ok": True, "errors": [], "tail": ""}
            if result["ok"]:
                self.propagated = True
                self.dirty["ios"][REV_FILE] = "M"
                (self.root / config.CLONE_DIRS["ios"] / REV_FILE).parent.mkdir(parents=True, exist_ok=True)
                (self.root / config.CLONE_DIRS["ios"] / REV_FILE).write_text("rev")
            return result
        if tool == "build_all":
            failed = self.builds.pop(0) if self.builds else {}
            self.green = not failed
            return {"ok": not failed, "projects": [
                {"name": r, "ok": r not in failed, "errors": failed.get(r, []), "log_path": "l", "duration_s": 1,
                 **({} if r not in failed else {"tail": "tail"})} for r in ROLES]}
        if tool == "commit":
            if not self.green:
                raise ToolRefused("DENIED: commit needs a green build_all() after the last propagate(). Run build_all() and "
                                  "commit only if every project is ok.")
            if not self.propagated:
                raise ToolRefused("DENIED: shared's sources changed since the last successful propagate() (or it never ran), "
                                  "so the consumers may have been built against stale artifacts. Run propagate(), then "
                                  "build_all().")
            self.dirty[kw["repo"]] = {}
            return {"ok": True, "repo": kw["repo"], "commit": f"c_{kw['repo']}", "files": kw["paths"]}
        raise AssertionError(tool)


class FakeRunner:
    """Agents that write one file each (or misbehave as scripted)."""

    def __init__(self, session, plan, behaviors=None, delay=0.01):
        self.session, self.plan, self.behaviors = session, plan, behaviors or {}
        self.calls, self.active, self.max_active, self.delay = [], 0, 0, delay
        self.names = {}

    async def __call__(self, role, task):
        if role == "planner":
            return self.plan, run_data()
        n = sum(1 for r, _ in self.calls if r == role) + 1
        self.calls.append((role, task))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(self.delay)
        self.active -= 1
        behavior = self.behaviors.get(role, {}).get(n) or self.behaviors.get(role, {}).get("always") or "ok"
        name = self.names.get(role, f"f_{role}.txt")
        clone = self.session.root / config.CLONE_DIRS[role]
        clone.mkdir(exist_ok=True)
        if behavior == "second_file":      # a build fix in ANOTHER file; reports every file since the task started
            other = f"g_{role}.txt"
            (clone / other).write_text(f"{role} fix")
            self.session.dirty[role][other] = "M"
            return AgentReport("done", f"{role} summary", [name, other], []), run_data()
        if behavior in ("ok", "wrong_list", "blocked"):
            (clone / name).parent.mkdir(parents=True, exist_ok=True)
            (clone / name).write_text(f"{role} v{n}")
            self.session.dirty[role][name] = "M"
        status = "blocked" if behavior == "blocked" else "done"
        files = [name]
        if behavior == "wrong_list":
            files = ["other.txt"]
        if behavior == "no_change":
            files = []
        if behavior == "fix_report":          # changes nothing now, only reports what the first attempt changed
            files = [name]
        return AgentReport(status, f"{role} summary", files, []), run_data()


@pytest.fixture
def env(tmp_path):
    def build(plan, builds=(), propagates=(), behaviors=None, parallel=True, dirty=None, max_returns=2):
        session = FakeSession(tmp_path, builds, propagates, dirty)
        runner = FakeRunner(session, plan, behaviors)
        record = RunRecord("task", {}, tmp_path / "runs")
        pipeline = Pipeline(session, runner, record, tmp_path, parallel=parallel, max_returns=max_returns,
                            check_ignored=lambda root: [])
        return session, runner, record, pipeline
    return build


def run(pipeline, dry=False):
    return asyncio.run(pipeline.run("task", dry_run=dry))


def test_happy_path_order(env):
    session, runner, record, pipe = env(make_plan(shared="add api"))
    outcome = run(pipe)
    assert outcome["status"] == "committed"
    assert [r for r, _ in runner.calls] == ["shared", "android", "ios", "desktop", "web"]
    assert session.names() == ["propagate", "build_all", "commit", "commit", "commit", "commit", "commit"]
    commits = [c[1] for c in session.calls if c[0] == "commit"]
    assert [c["repo"] for c in commits] == ["shared", "ios", "android", "desktop", "web"]
    assert all(c["message"].startswith("Show the OS version") for c in commits)
    ios = commits[1]
    assert REV_FILE in ios["paths"] and "rev99" in ios["message"] and "c_shared" in ios["message"]
    assert outcome["commits"]["web"] == "c_web"
    saved = record.path.read_text()
    assert '"outcome"' in saved and '"agent:shared"' in saved and '"total_cost_usd"' in saved


def test_propagate_only_when_needed(env):
    # no shared change: no shared agent, no propagate before the build; the gate refuses the first commit, so ONE
    # propagate and a second build_all follow (v2's note), then the commits
    session, runner, _, pipe = env(make_plan(platforms=("web",)))
    outcome = run(pipe)
    assert outcome["status"] == "committed"
    assert [r for r, _ in runner.calls] == ["web"]
    assert session.names()[:4] == ["build_all", "commit", "propagate", "build_all"]
    assert session.names().count("propagate") == 1


def test_propagate_once_after_shared_not_again(env):
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("web",)))
    assert run(pipe)["status"] == "committed"
    assert session.names().count("propagate") == 1
    assert session.names().index("propagate") < session.names().index("build_all")


def test_build_failure_reruns_only_affected_role(env):
    err = [{"file": "A.kt", "line": 7, "message": "boom"}]
    session, runner, _, pipe = env(make_plan(), builds=[{"android": err}])
    outcome = run(pipe)
    assert outcome["status"] == "committed"
    roles = [r for r, _ in runner.calls]
    assert roles.count("android") == 2 and roles.count("ios") == 1 and roles.count("web") == 1
    feedback = [t for r, t in runner.calls if r == "android"][1]
    assert "FEEDBACK" in feedback and "A.kt:7: boom" in feedback
    assert session.names().count("build_all") >= 2


def test_shared_build_failure_reruns_shared_then_propagates(env):
    err = [{"file": "S.kt", "line": 1, "message": "bad"}]
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("web",)), builds=[{"shared": err}])
    assert run(pipe)["status"] == "committed"
    assert [r for r, _ in runner.calls] == ["shared", "web", "shared"]
    names = session.names()
    assert names[:5] == ["propagate", "build_all", "propagate", "build_all", "commit"]


def _events(session, runner, pipe):
    """A list of what happens, in order: the agents (not the planner) and the acting tools. It is cut at the first
    commit, which is where the build cycle ends (the commits themselves come one per repository)."""
    events = []
    orig_call, orig_agent = session.call, pipe.run_agent

    async def call(tool, **kw):
        if tool not in ("git_status", "git_diff", "contract") and "commit" not in events:
            events.append(tool)
        return await orig_call(tool, **kw)

    async def agent(role, task):
        if role != "planner":
            events.append(f"agent:{role}")
        return await orig_agent(role, task)
    session.call, pipe.run_agent = call, agent
    return events


def test_shared_is_repaired_before_the_platforms_and_they_are_returned_only_if_still_red(env):
    err = [{"file": "S.kt", "line": 1, "message": "bad"}]
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("web",)),
                                   builds=[{"shared": err, "web": err}, {"web": err}])
    events = _events(session, runner, pipe)
    assert run(pipe)["status"] == "committed"
    assert events == ["agent:shared", "propagate", "agent:web", "build_all",          # first build: both red
                      "agent:shared", "propagate", "build_all",                        # shared alone, then a new build
                      "agent:web", "build_all", "commit"]                              # web: still red, returned now
    web_feedback = [t for r, t in runner.calls if r == "web"][1]
    assert "FEEDBACK" in web_feedback and "build_all() failed" in web_feedback


def test_a_platform_that_was_red_only_because_of_shared_is_not_returned(env):
    err = [{"file": "S.kt", "line": 1, "message": "bad"}]
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("web",)), builds=[{"shared": err, "web": err}])
    events = _events(session, runner, pipe)
    outcome = run(pipe)
    assert outcome["status"] == "committed" and outcome["returns"]["shared"] == 1 and outcome["returns"]["web"] == 0
    assert [r for r, _ in runner.calls] == ["shared", "web", "shared"]
    assert events == ["agent:shared", "propagate", "agent:web", "build_all", "agent:shared", "propagate", "build_all",
                      "commit"]


def test_shared_and_platform_failures_never_run_together(env):
    err = [{"file": "S.kt", "line": 1, "message": "bad"}]
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("android", "web")),
                                   builds=[{"shared": err, "android": err, "web": err}, {"android": err, "web": err}])
    events = _events(session, runner, pipe)
    assert run(pipe)["status"] == "committed"
    second = events[events.index("build_all") + 1:]
    # shared, propagate, build_all, and only then the two platforms (together), then the last build
    assert second[:3] == ["agent:shared", "propagate", "build_all"]
    assert sorted(second[3:5]) == ["agent:android", "agent:web"] and second[5:] == ["build_all", "commit"]


def test_a_platform_only_failure_is_returned_at_once_without_propagate(env):
    err = [{"file": "A.kt", "line": 7, "message": "boom"}]
    session, runner, _, pipe = env(make_plan(platforms=("android", "web")), builds=[{"android": err, "web": err}])
    events = _events(session, runner, pipe)
    assert run(pipe)["status"] == "committed"
    # no propagate in the build cycle (the fake gate asks for one at the commit, after the cycle: see `_events`)
    first_build = events.index("build_all")
    after = events[first_build + 1:]
    assert sorted(after[:2]) == ["agent:android", "agent:web"] and after[2] == "build_all"


def test_the_retry_limit_still_stops_when_shared_keeps_failing(env):
    err = [{"file": "S.kt", "line": 1, "message": "bad"}]
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("web",)),
                                   builds=[{"shared": err, "web": err}] * 5)
    outcome = run(pipe)
    assert outcome["status"] == "stopped" and outcome["reason"] == "build_failed"
    assert "retry limit reached for shared" in outcome["detail"]
    assert outcome["returns"]["shared"] == 2 and outcome["returns"]["web"] == 0 and "commit" not in session.names()


def test_retry_limit_stops_without_commit(env):
    err = [{"file": "A.kt", "line": 7, "message": "boom"}]
    session, runner, _, pipe = env(make_plan(platforms=("android",)), builds=[{"android": err}] * 5)
    outcome = run(pipe)
    assert outcome["status"] == "stopped" and outcome["reason"] == "build_failed"
    assert [r for r, _ in runner.calls].count("android") == 3     # the first run + two returns
    assert "commit" not in session.names()
    assert session.names().count("build_all") == 3


def test_blocked_stops_without_build_or_commit(env):
    session, runner, _, pipe = env(make_plan(), behaviors={"ios": {"always": "blocked"}})
    outcome = run(pipe)
    assert outcome["reason"] == "blocked" and "ios" in outcome["detail"]
    assert "build_all" not in session.names() and "commit" not in session.names()


def test_report_diff_mismatch_is_caught_and_fed_back(env):
    session, runner, record, pipe = env(make_plan(platforms=("web",)), behaviors={"web": {1: "wrong_list"}})
    outcome = run(pipe)
    assert outcome["status"] == "committed"
    assert [r for r, _ in runner.calls] == ["web", "web"]
    assert "other.txt" in runner.calls[1][1] and "f_web.txt" in runner.calls[1][1]
    first = [s for s in record.data["steps"] if s["name"] == "agent:web"][0]
    assert "does not match" in first["result"]["verification"]


def test_mismatch_persisting_stops(env):
    session, runner, _, pipe = env(make_plan(platforms=("web",)), behaviors={"web": {"always": "wrong_list"}})
    outcome = run(pipe)
    assert outcome["reason"] == "verification_failed"
    assert "build_all" not in session.names() and "commit" not in session.names()


def test_done_with_empty_diff_is_a_failure(env):
    session, runner, _, pipe = env(make_plan(platforms=("web",)), behaviors={"web": {"always": "no_change"}})
    outcome = run(pipe)
    assert outcome["reason"] == "verification_failed" and "empty diff" in outcome["detail"]
    assert "commit" not in session.names()


def test_no_commit_after_red_build_even_if_gate_would_allow(env):
    session, runner, _, pipe = env(make_plan(platforms=("web",)), builds=[{"web": []}] * 5, max_returns=0)
    outcome = run(pipe)
    assert outcome["status"] == "stopped" and "commit" not in session.names()


def test_commit_refusal_after_partial_commits_stops(env):
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("web",)))
    orig = session.call

    async def flaky(tool, **kw):
        if tool == "commit" and kw["repo"] == "web":
            raise ToolRefused("DENIED: web changed since the last green build_all()")
        return await orig(tool, **kw)
    session.call = flaky
    outcome = run(pipe)
    assert outcome["reason"] == "commit_refused" and "web" in outcome["detail"]
    assert "c_shared" in str(pipe.commits.values())


@pytest.mark.parametrize("parallel", [True, False])
def test_parallel_and_sequential(env, parallel):
    session, runner, _, pipe = env(make_plan(), parallel=parallel)
    assert run(pipe)["status"] == "committed"
    assert runner.max_active == (4 if parallel else 1)
    assert sorted(r for r, _ in runner.calls) == ["android", "desktop", "ios", "web"]


def test_dirty_clone_stops_before_planning(env):
    session, runner, _, pipe = env(make_plan(), dirty={"web": {"x.js": "M"}})
    outcome = run(pipe)
    assert outcome["reason"] == "dirty_start" and runner.calls == []


def test_dry_run_plans_only(env):
    session, runner, record, pipe = env(make_plan(shared="x"))
    outcome = run(pipe, dry=True)
    assert outcome["status"] == "dry_run" and runner.calls == []
    assert session.names() == [] and record.data["plan"]["shared_task"] == "x"


def test_agent_error_is_a_stop_not_a_success(env):
    session, runner, _, pipe = env(make_plan(platforms=("web",)))

    async def broken(role, task):
        if role == "planner":
            return make_plan(platforms=("web",)), run_data()
        raise ReportError("no report")
    pipe.run_agent = broken
    outcome = run(pipe)
    assert outcome["status"] == "stopped" and outcome["reason"] == "error" and "commit" not in session.names()


def test_parse_status():
    text = "## main\n M a/b.txt\n?? new.txt\nR  old.txt -> new2.txt\n?? .kotlin/x\n M KMP/xcuserdata/u.plist\n"
    assert set(parse_status(text)) == {"a/b.txt", "new.txt", "old.txt", "new2.txt"}


def test_plan_validation():
    good = make_plan(shared="x").to_dict()
    assert Plan.from_data(good).shared_task == "x"
    for bad in [{**good, "contract_change": False},
                {**good, "shared_task": None},
                {**good, "commit_message": " "},
                {**good, "platform_tasks": {"android": None}},
                {**make_plan().to_dict(), "platform_tasks": {p: None for p in ("android", "ios", "desktop", "web")}},
                "x"]:
        with pytest.raises(ReportError):
            Plan.from_data(bad)


def test_planner_is_read_only():
    options = agents.build_options("planner")
    mcp = {t for t in options.allowed_tools if t.startswith("mcp__")}
    assert mcp == {f"mcp__kmp__{t}" for t in policy.COMMON_TOOLS}
    assert options.tools == ["Read"] and options.model == "opus"
    for tool in ("propagate", "build_all", "commit"):
        assert f"mcp__kmp__{tool}" in options.disallowed_tools
    for tool in ("Edit", "Write", "Bash"):
        assert tool in options.disallowed_tools and tool not in options.allowed_tools
    assert options.hooks is None and options.setting_sources == []
    assert options.mcp_servers["kmp"]["args"][:3] == ["serve", "--role", "orchestrator"]


def test_propagation_artifacts_in_ios_are_not_dirt(env):
    # v2's runs started right after a propagate: ios had the XCFramework and .shared-rev modified
    artifacts = {"Packages/KMPTemplate/.shared-rev": "M",
                 "Packages/KMPTemplate/shared.xcframework/ios-arm64/shared.framework/shared": "M"}
    session, runner, _, pipe = env(make_plan(platforms=("web",)), dirty={"ios": dict(artifacts)})
    assert run(pipe)["status"] == "committed"
    assert not [c for c in session.calls if c[0] == "commit" and c[1]["repo"] == "ios"]   # not this task's: left alone
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("web",)), dirty={"ios": dict(artifacts)})
    assert run(pipe)["status"] == "committed"
    ios_commit = [c for c in session.calls if c[0] == "commit" and c[1]["repo"] == "ios"][0][1]
    assert set(artifacts) <= set(ios_commit["paths"])          # shared changed: committed with the shared revision
    session, runner, _, pipe = env(make_plan(platforms=("web",)), dirty={"ios": {**artifacts, "KMP_template_ios/ContentView.swift": "M"}})
    assert run(pipe)["reason"] == "dirty_start"
    session, runner, _, pipe = env(make_plan(platforms=("web",)), dirty={"android": dict(artifacts)})
    assert run(pipe)["reason"] == "dirty_start"                # only ios has such artifacts


def test_progress_lines(env, tmp_path):
    import re
    err = [{"file": "A.kt", "line": 7, "message": "boom"}]
    session, runner, record, pipe = env(make_plan(shared="x", platforms=("android",)), builds=[{"android": err}])
    lines = []
    record.progress = lines.append
    outcome = run(pipe)
    assert outcome["status"] == "committed"
    assert all(re.match(r"\[\d\d:\d\d:\d\d\] ", line) for line in lines)
    text = "\n".join(lines)
    for needle in ("preflight: start", "plan: start", "plan: done", "agent:shared: start", "agent:shared: done",
                   "propagate: ok", "agent:android: start", "build_all: FAILED", "android (1 errors)",
                   "retry 1/2 for android", "agent:android: start (with feedback)", "build_all: ok",
                   "commit:shared: start", "commit:shared: committed c_shared", "OUTCOME: committed"):
        assert needle in text, needle
    # start comes before finish, and the order follows the pipeline
    assert text.index("plan: start") < text.index("plan: done") < text.index("agent:shared: start")
    assert text.index("build_all: FAILED") < text.index("retry 1/2") < text.rindex("build_all: ok")


def test_progress_does_not_change_the_record_or_the_run(env):
    def shape(record):
        return ([s["name"] for s in record.data["steps"]], record.data["outcome"]["status"], record.data["plan"])
    err = [{"file": "A.kt", "line": 7, "message": "boom"}]
    a = env(make_plan(platforms=("android", "web")), builds=[{"android": err}])
    b = env(make_plan(platforms=("android", "web")), builds=[{"android": err}])
    b[2].progress = lambda line: 1 / 0          # a broken printer must not matter either
    run(a[3]), run(b[3])
    assert shape(a[2]) == shape(b[2])
    assert a[0].names() == b[0].names()


def test_progress_reports_stops(env):
    session, runner, record, pipe = env(make_plan(), behaviors={"ios": {"always": "blocked"}})
    lines = []
    record.progress = lines.append
    run(pipe)
    assert "OUTCOME: stopped (blocked: ios: ios summary)" in "\n".join(lines)
    assert any("agent:ios: blocked in" in line for line in lines)


def test_cli_interrupt_prints_and_exits_130(monkeypatch, capsys):
    from kmp_sdk import cli, orchestrator

    async def boom(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(orchestrator, "execute", boom)
    assert cli.main(["run", "task"]) == 130
    assert "INTERRUPTED" in capsys.readouterr().err


def test_ios_path_with_the_repository_name_inside_is_not_a_mismatch(env):
    # the Xcode folder of ios is named like the repository: the repo-relative path is KMP_template_ios/ContentView.swift
    path = "KMP_template_ios/ContentView.swift"
    session, runner, record, pipe = env(make_plan(platforms=("ios",)))
    runner.names["ios"] = path
    outcome = run(pipe)
    assert outcome["status"] == "committed"
    assert [r for r, _ in runner.calls] == ["ios"]            # no return for a false mismatch
    step = [s for s in record.data["steps"] if s["name"] == "agent:ios"][0]
    assert step["result"]["verification"] == "ok" and step["result"]["actual_changes"] == [path]


def test_normalize_reported():
    clone = Path("/r/KMP_template_ios")
    n = lambda p, changed=(): normalize_reported(p, clone, "KMP_template_ios", frozenset(changed))
    assert n("KMP_template_ios/ContentView.swift", {"KMP_template_ios/ContentView.swift"}) == "KMP_template_ios/ContentView.swift"
    assert n("/r/KMP_template_ios/KMP_template_ios/ContentView.swift", {"KMP_template_ios/ContentView.swift"}) == \
        "KMP_template_ios/ContentView.swift"
    assert n("./KMP_template_ios/ContentView.swift", {"KMP_template_ios/ContentView.swift"}) == \
        "KMP_template_ios/ContentView.swift"
    # the repository name as a prefix of a top-level file (v2 style) is still stripped
    assert n("KMP_template_ios/Package.swift", {"Package.swift"}) == "Package.swift"
    assert n("/r/KMP_template_ios/Package.swift", {"Package.swift"}) == "Package.swift"
    assert n("ContentView.swift", {"KMP_template_ios/ContentView.swift"}) == "ContentView.swift"   # still a mismatch


def test_retry_that_only_corrects_the_report_is_accepted(env):
    # attempt 1 edits f_web.txt but lists other.txt; attempt 2 edits nothing more and lists the right file.
    # The baseline is the state before attempt 1, so attempt 2 is not an "empty diff".
    session, runner, record, pipe = env(make_plan(platforms=("web",)),
                                        behaviors={"web": {1: "wrong_list", 2: "fix_report"}})
    outcome = run(pipe)
    assert outcome["status"] == "committed"
    assert [r for r, _ in runner.calls] == ["web", "web"]
    second = [s for s in record.data["steps"] if s["name"] == "agent:web"][1]
    assert second["result"]["verification"] == "ok" and second["result"]["actual_changes"] == ["f_web.txt"]


def test_retry_that_still_changes_nothing_and_reports_nothing_still_fails(env):
    # the earlier edits count, but a report that lists none of them is still a mismatch
    session, runner, _, pipe = env(make_plan(platforms=("web",)),
                                   behaviors={"web": {1: "wrong_list", "always": "no_change"}})
    outcome = run(pipe)
    assert outcome["reason"] == "verification_failed" and "f_web.txt" in outcome["detail"]
    assert "commit" not in session.names()


def _git_repo(path, gitignore="", tracked=()):
    import subprocess
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / ".gitignore").write_text(gitignore)
    for name in tracked:
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text("x")
    subprocess.run(["git", "-C", str(path), "add", "-f", "."], check=True)


def test_this_repository_ignores_what_the_server_and_builds_write():
    from kmp_mcp import core
    root = config.ROOT
    assert check_ignored_outputs(root) == []
    import subprocess
    derived = core.xcodebuild(root)[core.xcodebuild(root).index("-derivedDataPath") + 1]
    locations = [Path(derived) / "Build/x", core.Harness(root).state_file, root / "logs/20261219-000000/ios.log",
                 root / "runs/20261219-000000/run.json", root / ".kotlin/errors/x", root / ".gradle/x"]
    for location in locations:
        rel = str(Path(location).relative_to(root))
        assert subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--", rel]).returncode == 0, rel
    assert subprocess.run(["git", "-C", str(root), "ls-files", "--", ".build", "logs", "runs"],
                          capture_output=True, text=True).stdout == ""


def test_check_ignored_outputs_finds_problems(tmp_path):
    _git_repo(tmp_path / "a", gitignore="logs/\nruns/\n")                       # .build/ missing
    assert any(".build" in p and "not git-ignored" in p for p in check_ignored_outputs(tmp_path / "a"))
    _git_repo(tmp_path / "b", gitignore=".build/\nlogs/\nruns/\n", tracked=[".build/ios-dd/f"])
    assert any("tracked files" in p for p in check_ignored_outputs(tmp_path / "b"))
    _git_repo(tmp_path / "c", gitignore=".build/\nlogs/\nruns/\n")
    assert check_ignored_outputs(tmp_path / "c") == []


def test_preflight_stops_when_outputs_are_not_ignored(env):
    session, runner, record, pipe = env(make_plan())
    pipe.check_ignored = lambda root: [".build/ios-dd/x is not git-ignored"]
    outcome = run(pipe)
    assert outcome["reason"] == "harness_not_ignored" and runner.calls == [] and session.names() == []


def committed_repos(session):
    return list(dict.fromkeys(c[1]["repo"] for c in session.calls if c[0] == "commit"))   # a refused try counts once


def test_only_the_changed_repositories_are_committed(env):
    # the plan touches only web: the ios propagation artifacts (left from the preparation, or written by the
    # fallback propagate) are not part of this task and are not committed under its message
    session, runner, _, pipe = env(make_plan(platforms=("web",)))
    outcome = run(pipe)
    assert outcome["status"] == "committed"
    assert committed_repos(session) == ["web"] and list(outcome["commits"]) == ["web"]
    assert REV_FILE in session.dirty["ios"]          # still as it was


def test_propagation_artifacts_are_committed_when_shared_changed(env):
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("web",)))
    outcome = run(pipe)
    assert committed_repos(session) == ["shared", "ios", "web"]
    ios = [c[1] for c in session.calls if c[0] == "commit" and c[1]["repo"] == "ios"][0]
    assert ios["paths"] == [REV_FILE] and "rev99" in ios["message"] and "c_shared" in ios["message"]


@pytest.mark.parametrize("repo,stray", [("web", "package-lock.json"), ("ios", "Packages/KMPTemplate/other.txt"),
                                        ("shared", "shared/stray.kt")])
def test_unexpected_changes_stop_before_any_commit(env, repo, stray):
    session, runner, _, pipe = env(make_plan(shared="x", platforms=("web",)))
    orig = session.call

    async def writes_a_stray_file(tool, **kw):
        result = await orig(tool, **kw)
        if tool == "build_all":
            session.dirty[repo][stray] = "??"
        return result
    session.call = writes_a_stray_file
    outcome = run(pipe)
    assert outcome["status"] == "stopped" and outcome["reason"] == "unexpected_changes"
    assert stray in outcome["detail"] and "commit" not in session.names() and pipe.commits == {}


def test_every_outcome_has_commits_and_a_partial_commit_is_visible(env):
    session, runner, record, pipe = env(make_plan(shared="x", platforms=("ios", "web")))
    orig = session.call

    async def refuses_ios(tool, **kw):
        if tool == "commit" and kw["repo"] == "ios":
            raise ToolRefused("DENIED: ios changed since the last green build_all(). Run build_all() again.")
        return await orig(tool, **kw)
    session.call = refuses_ios
    lines = []
    record.progress = lines.append
    outcome = run(pipe)
    assert outcome["reason"] == "commit_refused" and outcome["commits"] == {"shared": "c_shared"}
    assert record.data["outcome"]["commits"] == {"shared": "c_shared"}
    assert "PARTIAL: already committed" in lines[-1] and "c_shared" in lines[-1]
    # no commit yet, and no run at all: the key is there and empty
    session, runner, _, pipe = env(make_plan(platforms=("web",)), dirty={"web": {"x.js": "M"}})
    assert run(pipe)["commits"] == {}
    session, runner, _, pipe = env(make_plan(platforms=("web",)))
    assert run(pipe, dry=True)["commits"] == {}


def test_cli_prints_the_partial_commit(monkeypatch, capsys):
    from kmp_sdk import cli, orchestrator

    class Record:
        path = "runs/x"

    class Pipe:
        plan = None

    async def stopped(*a, **k):
        return Record(), Pipe(), {"status": "stopped", "reason": "commit_refused", "detail": "d", "returns": {},
                                  "commits": {"shared": "abc1234"}}
    monkeypatch.setattr(orchestrator, "execute", stopped)
    assert cli.main(["run", "task"]) == 1
    captured = capsys.readouterr()
    assert '"commits"' in captured.out and "abc1234" in captured.out
    assert "PARTIAL COMMIT" in captured.err and "shared abc1234" in captured.err


def test_build_retry_may_fix_another_file_and_report_everything_since_the_start(env):
    # attempt 1 edits f_android.txt; the build fails; the retry edits g_android.txt and (as the feedback asks) lists
    # both files. The baseline is the state before attempt 1, so both are changes.
    err = [{"file": "A.kt", "line": 7, "message": "boom"}]
    session, runner, record, pipe = env(make_plan(platforms=("android",)), builds=[{"android": err}],
                                        behaviors={"android": {2: "second_file"}})
    outcome = run(pipe)
    assert outcome["status"] == "committed" and outcome["returns"]["android"] == 1
    second = [s for s in record.data["steps"] if s["name"] == "agent:android"][1]
    assert second["result"]["verification"] == "ok"
    assert second["result"]["actual_changes"] == ["f_android.txt", "g_android.txt"]
    commit = [c[1] for c in session.calls if c[0] == "commit"][0]
    assert commit["paths"] == ["f_android.txt", "g_android.txt"]


def test_one_baseline_per_role_per_run(env):
    session, runner, _, pipe = env(make_plan(platforms=("web",)))
    taken = []
    orig = pipe._snapshot

    async def counting(role):
        taken.append(role)
        return await orig(role)
    pipe._snapshot = counting
    err = [{"file": "W.js", "line": 1, "message": "x"}]
    session.builds.append({"web": err})
    run(pipe)
    assert taken.count("web") == 3          # one baseline for the run, then one snapshot after each of the two attempts


def test_a_later_propagate_does_not_make_ios_artifacts_the_agents_changes(env):
    # shared changes, ios agent runs and passes; its build fails; shared is re-run and propagate rewrites the ios
    # XCFramework; the ios agent is returned: the rewritten artifacts are not "changed but missing from files_changed"
    err_ios = [{"file": "C.swift", "line": 1, "message": "x"}]
    session, runner, record, pipe = env(make_plan(shared="x", platforms=("ios",)),
                                        builds=[{"ios": err_ios, "shared": err_ios}, {"ios": err_ios}])
    outcome = run(pipe)
    assert outcome["status"] == "committed", outcome
    assert [r for r, _ in runner.calls] == ["shared", "ios", "shared", "ios"]
    for step in record.data["steps"]:
        if step["name"] == "agent:ios":
            assert not [p for p in step["result"]["actual_changes"] if "shared-rev" in p]


def test_prompts_ask_for_every_file_since_the_task_started():
    for role in config.AGENT_ROLES:
        assert "since the task started" in agents.system_prompt(role), role


@pytest.mark.parametrize("error,reason", [(agents.AgentTimeout("web did not finish within 5 s"), "agent_timeout"),
                                          (agents.AgentBudgetExceeded("cap"), "agent_budget")])
def test_agent_timeout_and_budget_stop_the_run_with_their_own_reason(env, error, reason):
    session, runner, record, pipe = env(make_plan(platforms=("web",)))

    async def hangs(role, task):
        if role == "planner":
            return make_plan(platforms=("web",)), run_data()
        raise error
    pipe.run_agent = hangs
    outcome = run(pipe)
    assert outcome["status"] == "stopped" and outcome["reason"] == reason and str(error) in outcome["detail"]
    assert "commit" not in session.names() and "build_all" not in session.names()
    assert record.data["outcome"]["reason"] == reason


# ---- locks, crashes and interrupts ----

def test_the_run_lock_is_exclusive_and_released(tmp_path):
    from kmp_sdk.lock import RunLock, RunLocked
    with RunLock(tmp_path, "agent web") as first:
        assert '"pid"' in first.path.read_text()
        with pytest.raises(RunLocked, match="another kmp-sdk process holds the run lock"):
            with RunLock(tmp_path, "agent web"):
                pass
    with RunLock(tmp_path, "run"):          # released by the first one's exit
        pass


def test_execute_refuses_to_start_while_locked_and_creates_nothing(tmp_path):
    from kmp_sdk import orchestrator
    from kmp_sdk.lock import RunLock, RunLocked
    with RunLock(tmp_path, "run"):
        with pytest.raises(RunLocked):
            asyncio.run(orchestrator.execute("task", root=tmp_path))
    assert [p.name for p in (tmp_path / "runs").iterdir()] == [".lock"]


def test_dry_run_needs_no_lock(tmp_path, monkeypatch):
    from kmp_sdk import mcp_client, orchestrator
    from kmp_sdk.lock import RunLock

    class Session:
        def __init__(self, root): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return None
    monkeypatch.setattr(mcp_client, "OrchestratorSession", Session)

    async def planner(role, task, **kw):
        return make_plan(platforms=("web",)), run_data()
    monkeypatch.setattr(agents, "run_agent", planner)
    with RunLock(tmp_path, "run"):
        record, pipeline, outcome = asyncio.run(orchestrator.execute("task", dry_run=True, root=tmp_path))
    assert outcome["status"] == "dry_run"


def test_a_session_that_does_not_start_is_recorded_as_a_stop(tmp_path, monkeypatch, capsys):
    from kmp_sdk import cli, mcp_client, orchestrator

    class Broken:
        def __init__(self, root): pass
        async def __aenter__(self): raise FileNotFoundError("kmp-mcp is missing")
        async def __aexit__(self, *exc): return None
    monkeypatch.setattr(mcp_client, "OrchestratorSession", Broken)
    record, pipeline, outcome = asyncio.run(orchestrator.execute("task", root=tmp_path))
    assert pipeline is None
    assert outcome["status"] == "stopped" and outcome["reason"] == "error" and "kmp-mcp is missing" in outcome["detail"]
    saved = json.loads(record.path.read_text())
    assert saved["outcome"]["reason"] == "error" and saved["ended"]
    # and the CLI prints it instead of a traceback
    monkeypatch.setattr(orchestrator, "execute", lambda *a, **k: _async_value((record, None, outcome)))
    assert cli.main(["run", "task"]) == 1
    assert "kmp-mcp is missing" in capsys.readouterr().out


async def _async_value(value):
    return value


def test_ctrl_c_is_written_to_the_record_and_reraised(tmp_path, monkeypatch):
    from kmp_sdk import mcp_client, orchestrator

    class Session:
        def __init__(self, root): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return None
    monkeypatch.setattr(mcp_client, "OrchestratorSession", Session)

    async def cancelled(self, task, dry_run=False):
        self.commits["shared"] = "abc"
        self.returns["web"] = 1
        raise asyncio.CancelledError
    monkeypatch.setattr(orchestrator.Pipeline, "run", cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orchestrator.execute("task", root=tmp_path))
    run_json = next((tmp_path / "runs").glob("*/run.json"))
    saved = json.loads(run_json.read_text())
    assert saved["outcome"]["status"] == "interrupted" and saved["ended"]
    assert saved["outcome"]["commits"] == {"shared": "abc"} and saved["outcome"]["returns"]["web"] == 1


def test_an_interrupt_after_the_outcome_is_recorded_does_not_overwrite_it(tmp_path, monkeypatch):
    from kmp_sdk import mcp_client, orchestrator

    class Session:
        def __init__(self, root): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): raise asyncio.CancelledError      # Ctrl+C while the session shuts down
    monkeypatch.setattr(mcp_client, "OrchestratorSession", Session)

    async def committed(self, task, dry_run=False):
        outcome = {"status": "committed", "commits": {"shared": "abc"}, "returns": {}}
        self.record.finish(outcome)
        return outcome
    monkeypatch.setattr(orchestrator.Pipeline, "run", committed)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orchestrator.execute("task", root=tmp_path))
    saved = json.loads(next((tmp_path / "runs").glob("*/run.json")).read_text())
    assert saved["outcome"]["status"] == "committed" and saved["outcome"]["commits"] == {"shared": "abc"}


def test_an_interrupted_record_keeps_the_failures_of_parallel_agents(tmp_path, monkeypatch):
    from kmp_sdk import mcp_client, orchestrator

    class Session:
        def __init__(self, root): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): return None
    monkeypatch.setattr(mcp_client, "OrchestratorSession", Session)

    async def cancelled(self, task, dry_run=False):
        self.also_failed.append("AgentTimeout: web did not finish")
        raise asyncio.CancelledError
    monkeypatch.setattr(orchestrator.Pipeline, "run", cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(orchestrator.execute("task", root=tmp_path))
    saved = json.loads(next((tmp_path / "runs").glob("*/run.json")).read_text())
    assert saved["outcome"]["status"] == "interrupted"
    assert saved["outcome"]["also_failed"] == ["AgentTimeout: web did not finish"]


def test_cli_exits_3_when_locked(monkeypatch, capsys):
    from kmp_sdk import cli, orchestrator
    from kmp_sdk.lock import RunLocked

    async def locked(*a, **k):
        raise RunLocked("another kmp-sdk run is running (pid 1)")
    monkeypatch.setattr(orchestrator, "execute", locked)
    assert cli.main(["run", "task"]) == 3
    assert "another kmp-sdk run" in capsys.readouterr().err


def test_a_progress_text_that_cannot_be_built_does_not_end_the_run(tmp_path):
    lines = []
    record = RunRecord("task", {}, tmp_path / "runs", progress=lines.append)
    with record.step("build_all") as step:      # a result of an unexpected shape: describe_end used to raise here
        step["result"] = {"ok": False, "projects": [{"ok": False}]}
    assert any("progress text unavailable" in line for line in lines)
    assert record.data["steps"][0]["ended"] and not record.data["steps"][0].get("error")
    with pytest.raises(ValueError, match="the real error"):
        with record.step("commit:web") as step:
            step["result"] = {"refused": 5}
            raise ValueError("the real error")
    assert record.data["steps"][1]["error"].endswith("the real error")


@pytest.mark.parametrize("line,branch", [
    ("## main", "main"), ("## bench/os-version", "bench/os-version"),
    ("## main...origin/main", "main"), ("## main...origin/main [ahead 2, behind 1]", "main"),
    ("## HEAD (no branch)", None), ("## No commits yet on main", "main"), ("## Initial commit on dev", "dev"),
    ("", None), ("garbage", None)])
def test_parse_branch(line, branch):
    from kmp_sdk.orchestrator import parse_branch
    assert parse_branch(line + "\n M a.txt\n") == branch


def test_detached_head_stops_before_planning_and_names_the_clones(env):
    session, runner, record, pipe = env(make_plan(platforms=("web",)))
    session.branches = {"ios": "HEAD (no branch)", "web": "HEAD (no branch)"}
    outcome = run(pipe)
    assert outcome["reason"] == "detached_head" and "ios, web" in outcome["detail"]
    assert "ios=DETACHED" in outcome["detail"] and "android=main" in outcome["detail"]
    assert runner.calls == [] and "commit" not in session.names()


def test_preflight_records_and_prints_each_branch(env):
    session, runner, record, pipe = env(make_plan(platforms=("web",)))
    session.branches = {r: "bench/os-version" for r in ROLES}
    lines = []
    record.progress = lines.append
    run(pipe)
    pre = [s for s in record.data["steps"] if s["name"] == "preflight"][0]
    assert pre["result"]["branches"] == {r: "bench/os-version" for r in ROLES}
    assert any("branches: shared=bench/os-version" in line and "web=bench/os-version" in line for line in lines)
    session, runner, record, pipe = env(make_plan(platforms=("web",)))
    run(pipe, dry=True)
    assert not [s for s in record.data["steps"] if s["name"] == "preflight"]       # a dry run reads nothing


# ---- scripts/clone-projects.sh --bench-start ----

def _bench_roots(tmp_path):
    import shutil
    import subprocess
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(config.ROOT / "scripts" / "clone-projects.sh", root / "scripts")
    env = {"KMP_SDK_BENCH_COMMIT_" + n.upper(): "" for n in ROLES}
    git = lambda d, *a: subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True, text=True).stdout.strip()
    for name in ROLES:
        d = root / f"KMP_template_{name}"
        subprocess.run(["git", "init", "-q", "-b", "main", str(d)], check=True)
        git(d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "start")
        env["KMP_SDK_BENCH_COMMIT_" + name.upper()] = git(d, "rev-parse", "HEAD")
        git(d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "later")
    return root, env, git


def _script(root, env):
    import os
    import subprocess
    return subprocess.run(["bash", str(root / "scripts/clone-projects.sh"), "--bench-start"], capture_output=True,
                          text=True, env={**os.environ, **env})


def test_bench_start_puts_each_clone_on_a_branch_at_the_start_commit(tmp_path):
    root, env, git = _bench_roots(tmp_path)
    done = _script(root, env)
    assert done.returncode == 0, done.stderr
    for name in ROLES:
        d = root / f"KMP_template_{name}"
        assert git(d, "branch", "--show-current") == "bench/os-version"           # not detached
        assert git(d, "rev-parse", "HEAD") == env["KMP_SDK_BENCH_COMMIT_" + name.upper()]
    assert _script(root, env).returncode == 0                                   # a second run changes nothing


def test_bench_start_never_resets_an_existing_branch(tmp_path):
    import subprocess
    root, env, git = _bench_roots(tmp_path)
    d = root / "KMP_template_web"
    git(d, "branch", "bench/os-version", "HEAD")                    # at "later", not at the start commit
    done = _script(root, env)
    assert done.returncode == 1 and "not at the start commit" in done.stderr
    assert git(d, "rev-parse", "bench/os-version") == git(d, "rev-parse", "HEAD")      # untouched


def test_bench_start_leaves_a_dirty_clone_alone(tmp_path):
    root, env, git = _bench_roots(tmp_path)
    dirty = root / "KMP_template_ios"
    (dirty / "x.txt").write_text("x")
    done = _script(root, env)
    assert done.returncode == 1 and "uncommitted changes" in done.stderr
    assert git(dirty, "branch", "--show-current") == "main"


def test_a_failed_project_no_agent_owns_stops_the_run_even_next_to_an_agents(env):
    session, runner, _, pipe = env(make_plan(platforms=("android",)), builds=[{"android": []}])
    orig = session.call

    async def extra_project(tool, **kw):
        result = await orig(tool, **kw)
        if tool == "build_all":
            result["ok"] = False
            result["projects"].append({"name": "docs", "ok": False, "errors": [], "tail": "docs broke", "log_path": "l",
                                       "duration_s": 1})
        return result
    session.call = extra_project
    outcome = run(pipe)
    assert outcome["status"] == "stopped" and outcome["reason"] == "build_failed"       # not a KeyError / "error"
    assert "docs" in outcome["detail"] and "docs broke" in outcome["detail"]
    assert [r for r, _ in runner.calls] == ["android"] and "commit" not in session.names()


@pytest.mark.parametrize("text,cures", [
    ("DENIED: commit needs a green build_all() after the last propagate(). Run build_all() and commit only if ok.", True),
    ("DENIED: shared's sources changed since the last successful propagate() (or it never ran), so the consumers...", True),
    ("DENIED: these repositories changed since the last green build_all(): harness. Run build_all() again.", False),
    ("DENIED: 'scripts/propagate.sh' is under logs/, which is never committed.", False),
    ("DENIED: I would propagate this", False)])
def test_needs_propagate_is_exact(text, cures):
    from kmp_sdk.orchestrator import needs_propagate
    assert needs_propagate(text) is cures


def test_a_refusal_that_only_mentions_propagate_does_not_start_a_new_build_cycle(env):
    session, runner, _, pipe = env(make_plan(platforms=("web",)))
    orig = session.call

    async def refuses(tool, **kw):
        if tool == "commit":
            raise ToolRefused("DENIED: 'scripts/propagate.sh' is under logs/, which is never committed.")
        return await orig(tool, **kw)
    session.call = refuses
    outcome = run(pipe)
    assert outcome["reason"] == "commit_refused" and session.names().count("build_all") == 1
    assert "propagate" not in session.names()


def test_every_parallel_failure_is_in_the_outcome_not_only_the_first(env):
    session, runner, _, pipe = env(make_plan(platforms=("android", "desktop", "web")),
                                   behaviors={"desktop": {"always": "blocked"}, "web": {"always": "blocked"}})
    outcome = run(pipe)
    assert outcome["reason"] == "blocked" and "desktop" in outcome["detail"]       # job order decides
    assert len(outcome["also_failed"]) == 1 and "web" in outcome["also_failed"][0]
    assert sorted(r for r, _ in runner.calls) == ["android", "desktop", "web"]     # all three ran to the end
    session, runner, _, pipe = env(make_plan(platforms=("android",)))
    assert "also_failed" not in run(pipe)


# ---- _snapshot: chunks, off the event loop, without the propagation artifacts ----

def _snapshot_of(env, files, dirty_extra=()):
    """A pipeline whose ios clone holds `files` ({path: bytes}) and whose status lists them (plus dirty_extra)."""
    session, _, _, pipe = env(make_plan())
    clone = session.root / config.CLONE_DIRS["ios"]
    for path, data in files.items():
        (clone / path).parent.mkdir(parents=True, exist_ok=True)
        (clone / path).write_bytes(data)
        session.dirty["ios"][path] = "M"
    for path in dirty_extra:
        session.dirty["ios"][path] = "M"
    return session, pipe


def test_snapshot_hashes_in_chunks_and_gives_the_same_digest_as_before(env, monkeypatch):
    import hashlib
    big = bytes(range(256)) * 20_000                         # 5 MB: more than one chunk
    session, pipe = _snapshot_of(env, {"A.swift": b"let a = 1\n", "big.bin": big}, dirty_extra=["gone.swift"])
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(AssertionError("read whole")))
    snap = asyncio.run(pipe._snapshot("ios"))
    assert snap["A.swift"] == (" M", hashlib.sha256(b"let a = 1\n").hexdigest())
    assert snap["big.bin"] == (" M", hashlib.sha256(big).hexdigest())
    assert snap["gone.swift"] == (" M", "absent")             # in the status, not on disk: as before


def test_snapshot_skips_the_propagation_artifacts(env, monkeypatch):
    from kmp_sdk import orchestrator
    framework = "Packages/KMPTemplate/shared.xcframework/ios-arm64/shared.framework/shared"
    rev = "Packages/KMPTemplate/.shared-rev"
    session, pipe = _snapshot_of(env, {"A.swift": b"x", framework: b"binary", rev: b"rev"})
    hashed = []
    real = orchestrator.file_sha256
    monkeypatch.setattr(orchestrator, "file_sha256", lambda file: hashed.append(file.name) or real(file))
    snap = asyncio.run(pipe._snapshot("ios"))
    assert set(snap) == {"A.swift"} and hashed == ["A.swift"]      # the big binary is not even opened
    # the other roles have no such artifacts: a file named alike there is a real change
    session.dirty["android"][rev] = "M"
    (session.root / config.CLONE_DIRS["android"] / rev).parent.mkdir(parents=True, exist_ok=True)
    (session.root / config.CLONE_DIRS["android"] / rev).write_text("x")
    assert rev in asyncio.run(pipe._snapshot("android"))


def test_snapshot_does_not_block_the_event_loop(env, monkeypatch):
    import threading
    import time

    from kmp_sdk import orchestrator
    session, pipe = _snapshot_of(env, {"A.swift": b"x"})
    threads = []

    def slow(file):
        threads.append(threading.current_thread())
        time.sleep(0.3)                                       # a big file being read
        return "digest"
    monkeypatch.setattr(orchestrator, "file_sha256", slow)

    async def main():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)                     # another agent, waiting for its turn on the loop
                ticks += 1
        task = asyncio.create_task(ticker())
        snap = await pipe._snapshot("ios")
        task.cancel()
        return snap, ticks
    snap, ticks = asyncio.run(main())
    assert snap == {"A.swift": (" M", "digest")}
    assert threads and all(t is not threading.main_thread() for t in threads)
    assert ticks >= 10                                        # the loop kept running during the 0.3 s of hashing
