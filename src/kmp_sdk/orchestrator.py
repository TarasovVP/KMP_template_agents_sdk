"""The pipeline: plan, shared, propagate, platforms, build, commit. All code; the LLM only plans and edits."""
import asyncio
import hashlib
import os
import subprocess
from dataclasses import asdict
from pathlib import Path

from . import config
from .agents import AgentBudgetExceeded, AgentTimeout
from .mcp_client import ToolRefused
from .plan import PLATFORMS, Plan
from .reports import AgentReport
from .runlog import RunRecord

MAX_RETURNS = 2                      # v2: "No more than two such returns per task; after that stop"
PLATFORM_ORDER = PLATFORMS           # v2 started android, ios, desktop, web
COMMIT_ORDER = ("shared", "ios", "android", "desktop", "web")   # shared first: ios records the shared revision
# never part of a change or a commit: IDE/Xcode user state (the server refuses them) and Kotlin's build metadata
IGNORED_PARTS = {"xcuserdata", ".idea", ".kotlin"}
DIFF_RECORD_LIMIT = 20_000


class Stop(Exception):
    """The run ends here, without a commit."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}")
        self.reason, self.detail = reason, detail


def parse_status(text: str) -> dict[str, str]:
    """git status --short --branch output -> {path: 'XY'} (renames give both paths)."""
    changes = {}
    for line in str(text).splitlines():
        if line.startswith("[truncated:"):
            # the server cuts git output at 40 000 characters: the rest of the files is unknown, so nothing built on
            # this list (what changed, what to commit) could be trusted
            raise Stop("status_truncated", "git status is longer than the server returns, so the list of changed "
                       "files is incomplete: " + line)
        if line.startswith("##") or len(line) < 4:
            continue
        code, path = line[:2], line[3:]
        paths = path.split(" -> ") if " -> " in path else [path]
        for item in paths:
            item = item.strip('"')
            if not IGNORED_PARTS.intersection(Path(item).parts):
                changes[item] = code
    return changes


def parse_branch(text: str) -> str | None:
    """The branch from the first line of `git status --short --branch`; None for a detached HEAD."""
    first = str(text).splitlines()[0] if str(text).strip() else ""
    if not first.startswith("## "):
        return None
    head = first[3:]
    if head.startswith("HEAD (no branch)"):
        return None
    for prefix in ("No commits yet on ", "Initial commit on "):
        if head.startswith(prefix):
            return head[len(prefix):]
    return head.split("...")[0].strip() or None


def normalize_reported(path: str, clone: Path, repo_dir: str, changed: set[str] | frozenset = frozenset()) -> str:
    """A reported path as the path git_status uses (relative to the repository root).

    A path that is already a real change is taken as it is: ios has a folder named like the repository
    (KMP_template_ios/KMP_template_ios/ContentView.swift is the repo-relative path KMP_template_ios/ContentView.swift),
    so a leading repository name may be part of the path. Otherwise an absolute clone path, "./" and a leading
    repository name are stripped."""
    path = path.strip()
    if path.startswith(str(clone) + os.sep):
        path = path[len(str(clone)) + 1:]
    if path in changed:
        return path
    if path.startswith("./"):
        path = path[2:]
    if path not in changed and path.startswith(repo_dir + os.sep):
        path = path[len(repo_dir) + 1:]
    return path


# Where the builds and the kmp-mcp server write inside the harness repository. The commit gate fingerprints that
# repository (HEAD, status, diff, untracked files), so anything written there during a build must be git-ignored.
OUTPUT_PATHS = (".build/ios-dd/x", "logs/mcp-state.json", "runs/x/run.json")
OUTPUT_DIRS = (".build", "logs", "runs")


def check_ignored_outputs(root: Path) -> list[str]:
    """Problems that would make the commit gate refuse after a green build; empty if there are none."""
    problems = []
    for path in OUTPUT_PATHS:
        if subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "--", path]).returncode != 0:
            problems.append(f"{path} is not git-ignored")
    tracked = subprocess.run(["git", "-C", str(root), "ls-files", "--", *OUTPUT_DIRS], capture_output=True,
                             text=True).stdout.split()
    if tracked:
        problems.append(f"{len(tracked)} tracked files under {', '.join(OUTPUT_DIRS)}, e.g. {tracked[0]}")
    return problems


def is_propagation_artifact(role: str, path: str) -> bool:
    """What propagate() leaves in ios: the XCFramework and its revision file. v2's runs started with these modified
    (the preparation ran propagate), and they are committed together with the shared revision."""
    return role == "ios" and path.startswith("Packages/KMPTemplate/") and (
        path.endswith("/.shared-rev") or "/shared.xcframework/" in path)


# The two refusals of the commit gate that a propagate and a new build_all cure (kmp_mcp.core._check_gate): "commit
# needs a green build_all() after the last propagate()" and "shared's sources changed since the last successful
# propagate()". Any other text, even one that contains the word, is a real refusal and stops the run.
PROPAGATE_REFUSALS = ("after the last propagate()", "since the last successful propagate()")


def needs_propagate(refusal: str) -> bool:
    return any(marker in refusal for marker in PROPAGATE_REFUSALS)


def file_sha256(file: Path) -> str:
    """The sha256 of a file's content, read in chunks (never all in memory); "absent" if it is not a file."""
    if not file.is_file():
        return "absent"
    try:
        with file.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except FileNotFoundError:      # gone between the check and the open
        return "absent"


def format_errors(project: dict) -> str:
    lines = [f"- {e.get('file')}:{e.get('line')}: {e.get('message')}" for e in project.get("errors") or []]
    if not lines and project.get("tail"):
        lines = ["(no parsed errors; end of the output)", project["tail"]]
    return "\n".join(lines)


class Pipeline:
    def __init__(self, session, run_agent, record: RunRecord, root: Path = config.ROOT, parallel: bool = True,
                 max_returns: int = MAX_RETURNS, check_ignored=check_ignored_outputs):
        self.session, self.run_agent, self.record = session, run_agent, record
        self.check_ignored = check_ignored
        self.root, self.parallel, self.max_returns = root, parallel, max_returns
        self.returns = {role: 0 for role in config.AGENT_ROLES}
        self.tasks: dict[str, str] = {}
        self.reports: dict[str, AgentReport] = {}
        self.commits: dict[str, str] = {}
        self.also_failed: list[str] = []          # failures of parallel agents after the first (that one is the outcome)
        self.baselines: dict[str, dict] = {}      # per role: the clone as it was before the agent's first run
        self.verified: dict[str, set[str]] = {}   # per role: the files its agent really changed, report verified
        self.plan: Plan | None = None

    # ---- helpers ----

    def _clone(self, role: str) -> Path:
        return self.root / config.CLONE_DIRS[role]

    async def _status(self, role: str) -> dict[str, str]:
        return self._parse(role, await self.session.call("git_status", repo=role))

    @staticmethod
    def _parse(role: str, text: str) -> dict[str, str]:
        try:
            return parse_status(text)
        except Stop as stop:
            raise Stop(stop.reason, f"{role}: {stop.detail}") from None

    async def _snapshot(self, role: str) -> dict[str, tuple]:
        """{path: (status code, content hash)} of everything changed in the clone, from git_status and the files.

        The propagation artifacts (the iOS XCFramework, which can be large) are left out: work() filters them out of
        every comparison anyway. The files are hashed in chunks in a worker thread, so that agents running in parallel
        are not held up while a big file is read."""
        status = {path: code for path, code in (await self._status(role)).items()
                  if not is_propagation_artifact(role, path)}
        clone = self._clone(role)
        digests = await asyncio.to_thread(lambda: [file_sha256(clone / path) for path in status])
        return {path: (code, digest) for (path, code), digest in zip(status.items(), digests)}

    def _take_return(self, role: str) -> bool:
        if self.returns[role] >= self.max_returns:
            return False
        self.returns[role] += 1
        self.record.log(f"retry {self.returns[role]}/{self.max_returns} for {role}")
        return True

    def _agent_task(self, role: str, task: str, feedback: str | None) -> str:
        parts = [f"Task: {task}"]
        if role != "shared" and "shared" in self.reports:
            parts.append("Shared was changed in this run and propagated to the consumers. Report of the shared agent:\n"
                         + self.reports["shared"].summary
                         + "\nCheck what is really exported with exported_api before you rely on a symbol.")
        if feedback:
            parts.append("FEEDBACK from the orchestrator on your previous attempt (fix this, then report again):\n"
                         + feedback)
        return "\n\n".join(parts)

    # ---- one agent, verified ----

    async def work(self, role: str, task: str, feedback: str | None = None) -> AgentReport:
        """Run an agent; check its report against the real changes; return it with feedback while returns last.

        The baseline is taken once per role and run, before the agent's first attempt: every later call for the same
        role (a retry after a failed report, a build or a propagate failure) still sees the earlier edits as changes,
        because the report has to list every file changed since the task started."""
        if role not in self.baselines:
            self.baselines[role] = await self._snapshot(role)
        before = self.baselines[role]
        while True:
            with self.record.step(f"agent:{role}", role=role, task=task, feedback=feedback) as step:
                report, data = await self.run_agent(role, self._agent_task(role, task, feedback))
                after = await self._snapshot(role)
                # propagate rewrites the iOS XCFramework after the baseline was taken (a shared retry): not the agent's
                changed = {p for p in after.keys() | before.keys()
                           if before.get(p) != after.get(p) and not is_propagation_artifact(role, p)}
                diff = await self.session.call("git_diff", repo=role)
                problem = self._verify(role, report, changed)
                step["result"] = {"report": report.to_dict(), "run": asdict(data), "actual_changes": sorted(changed),
                                  "diff": str(diff)[:DIFF_RECORD_LIMIT], "verification": problem or "ok"}
            if report.status == "blocked":
                raise Stop("blocked", f"{role}: {report.summary}")
            if problem is None:
                self.reports[role] = report
                self.verified.setdefault(role, set()).update(changed)
                return report
            if not self._take_return(role):
                raise Stop("verification_failed", f"{role}: {problem}")
            feedback = problem

    def _verify(self, role: str, report: AgentReport, changed: set[str]) -> str | None:
        clone, repo_dir = self._clone(role), config.CLONE_DIRS[role]
        reported = {normalize_reported(p, clone, repo_dir, changed) for p in report.files_changed}
        if report.status == "done" and not changed:
            return "Your report says done, but there are no changes in your project (empty diff)."
        problems = []
        if reported - changed:
            problems.append(f"reported but not actually changed: {sorted(reported - changed)}")
        if changed - reported:
            problems.append(f"changed but missing from files_changed: {sorted(changed - reported)}")
        if problems:
            return ("files_changed does not match the real changes (git status of your project): "
                    + "; ".join(problems) + ". Report every file changed in your project since the task started, "
                    "the earlier attempts included.")
        return None

    async def work_many(self, jobs: list[tuple[str, str, str | None]]) -> None:
        """Parallel or one after another. Every agent finishes before a failure is raised: none is left editing."""
        if self.parallel and len(jobs) > 1:
            results = await asyncio.gather(*(self.work(*job) for job in jobs), return_exceptions=True)
            errors = [r for r in results if isinstance(r, BaseException)]
            if errors:
                # the first one (in job order) decides the outcome; the others must not vanish from it
                self.also_failed += [f"{type(e).__name__}: {e}" for e in errors[1:]]
                raise errors[0]
        else:
            for job in jobs:
                await self.work(*job)

    # ---- propagate, build ----

    async def propagate(self) -> None:
        while True:
            with self.record.step("propagate") as step:
                result = await self.session.call("propagate")
                step["result"] = result
            if result["ok"]:
                return
            text = format_errors(result)
            role = "web" if "package.json" in text else "shared"
            if not self._take_return(role):
                raise Stop("propagate_failed", text)
            await self.work(role, self.tasks.get(role) or "Fix the propagation failure below.",
                            f"propagate() failed:\n{text}")

    async def build_all(self) -> dict:
        with self.record.step("build_all") as step:
            result = await self.session.call("build_all")
            step["result"] = result
        return result

    async def green_build(self) -> None:
        """build_all; on errors re-run the affected agents with the errors, then again. Limit: max_returns.

        Shared goes first and alone: the consumers are built against what propagate hands them from shared, so a
        platform that fails next to a failing shared may fail only because of it. Shared is returned, propagate runs,
        build_all runs again, and only the platforms that still fail are returned (together, as before)."""
        while True:
            result = await self.build_all()
            if result["ok"]:
                return
            failed = [p for p in result["projects"] if not p["ok"]]
            affected = [p["name"] for p in failed if p["name"] in config.AGENT_ROLES]
            unknown = [p["name"] for p in failed if p["name"] not in config.AGENT_ROLES]
            if unknown or not affected:     # a project no agent owns cannot be returned to anyone: stop, do not guess
                raise Stop("build_failed", f"failed projects with no agent to return them to: {unknown or '[]'}; all "
                           f"failed: {[p['name'] for p in failed]}\n"
                           + "\n".join(f"{p['name']}:\n{format_errors(p)}" for p in failed))
            # the agents returned in this round: shared alone while it fails, otherwise the failing platforms
            now = ["shared"] if "shared" in affected else affected
            exhausted = [r for r in now if self.returns[r] >= self.max_returns]
            if exhausted:
                raise Stop("build_failed", "retry limit reached for " + ", ".join(exhausted) + "\n"
                           + "\n".join(f"{p['name']}:\n{format_errors(p)}" for p in failed))
            jobs = []
            for p in failed:
                role = p["name"]
                if role not in now:
                    continue
                self._take_return(role)
                jobs.append((role, self.tasks.get(role) or "Fix the build failure of your project.",
                             f"build_all() failed in your project:\n{format_errors(p)}"))
            await self.work_many(jobs)
            if "shared" in now:
                await self.propagate()

    # ---- commit ----

    async def commit_plan(self) -> list[tuple[str, list[str]]]:
        """What to commit in each repository, decided before the first commit is made.

        Only what was verified: the files the agent really changed (its report matched git), plus the iOS
        propagation artifacts when shared changed in this run. Artifacts left over from the preparation are not part of
        a task that did not touch shared and stay as they were. Anything else in a clone is unexpected (a build wrote
        it, or someone edited the clone during the run): the run stops before anything is committed."""
        shared_changed = "shared" in self.reports
        plan, unexpected = [], {}
        for role in COMMIT_ORDER:
            status, verified = await self._status(role), self.verified.get(role, set())
            paths, extra = [], []
            for path in sorted(status):
                if path in verified or (shared_changed and is_propagation_artifact(role, path)):
                    paths.append(path)
                elif not is_propagation_artifact(role, path):
                    extra.append(path)
            if extra:
                unexpected[role] = extra
            if paths:
                plan.append((role, paths))
        if unexpected:
            raise Stop("unexpected_changes", f"changes in the clones that no verified agent report accounts for, "
                       f"nothing was committed: {unexpected}")
        return plan

    async def commit_all(self) -> None:
        plan_message = self.plan.commit_message
        done: dict[str, dict] = {}
        for role, paths in await self.commit_plan():
            message = plan_message
            if any(p.endswith(".shared-rev") for p in paths):
                contract = await self.session.call("contract")
                head = (done.get("shared") or {}).get("commit") or contract.get("shared_head")
                message += f"\n\nXCFramework built from shared rev {contract.get('shared_rev')} (shared {head})."
            with self.record.step(f"commit:{role}", repo=role, paths=paths, message=message) as step:
                try:
                    result = await self.session.call("commit", repo=role, paths=paths, message=message)
                except ToolRefused as refusal:
                    step["result"] = {"refused": str(refusal)}
                    raise
                step["result"] = result
            if not result.get("ok"):
                raise Stop("commit_failed", f"{role}: {result.get('error')}")
            done[role] = result
            self.commits[role] = result["commit"]

    async def commit(self) -> None:
        try:
            await self.commit_all()
        except ToolRefused as refusal:
            # v2: "If commit nevertheless says propagate() is needed, run it, then build_all() again."
            if self.commits or not needs_propagate(str(refusal)):
                raise Stop("commit_refused", str(refusal)) from None
            await self.propagate()
            await self.green_build()
            try:
                await self.commit_all()
            except ToolRefused as again:
                raise Stop("commit_refused", str(again)) from None

    # ---- the run ----

    async def make_plan(self, task: str) -> Plan:
        with self.record.step("plan", task=task) as step:
            plan, data = await self.run_agent("planner", task)
            step["result"] = {"plan": plan.to_dict(), "run": asdict(data)}
        self.plan = plan
        self.record.set_plan(plan.to_dict())
        return plan

    async def run(self, task: str, dry_run: bool = False) -> dict:
        try:
            if not dry_run:
                with self.record.step("preflight") as step:
                    raw = {role: await self.session.call("git_status", repo=role) for role in config.AGENT_ROLES}
                    branches = {role: parse_branch(text) for role, text in raw.items()}
                    dirty = {role: self._parse(role, text) for role, text in raw.items()}
                    artifacts = {role: sorted(p for p in paths if is_propagation_artifact(role, p))
                                 for role, paths in dirty.items()}
                    dirty = {role: sorted(p for p in paths if not is_propagation_artifact(role, p))
                             for role, paths in dirty.items()}
                    dirty = {role: paths for role, paths in dirty.items() if paths}
                    ignored = self.check_ignored(self.root)
                    step["result"] = {"branches": branches, "dirty": dirty, "propagation_artifacts": {r: p for r, p in artifacts.items() if p},
                                      "ignored_outputs_problems": ignored}
                detached = sorted(role for role, branch in branches.items() if branch is None)
                if detached:
                    raise Stop("detached_head", f"the clones of {', '.join(detached)} are on a detached HEAD: a "
                               "commit there belongs to no branch and is easy to lose. Check out a branch in each "
                               "(scripts/clone-projects.sh --bench-start creates bench/os-version). Branches: "
                               + ", ".join(f"{r}={b or 'DETACHED'}" for r, b in branches.items()))
                if ignored:
                    raise Stop("harness_not_ignored", "build outputs would change the harness repository and make "
                               "the commit gate refuse: " + "; ".join(ignored))
                if dirty:
                    raise Stop("dirty_start", f"uncommitted changes (not ours to touch or commit): {dirty}")
            plan = await self.make_plan(task)
            if dry_run:
                outcome = {"status": "dry_run"}
            else:
                self.tasks = {p: t for p, t in plan.platform_tasks.items() if t}
                if plan.shared_task:
                    self.tasks["shared"] = plan.shared_task
                    await self.work("shared", plan.shared_task)
                    await self.propagate()      # v2: after the shared edits, and only then
                jobs = [(p, plan.platform_tasks[p], None) for p in PLATFORM_ORDER if plan.platform_tasks[p]]
                await self.work_many(jobs)
                await self.green_build()
                await self.commit()
                outcome = {"status": "committed", "commits": self.commits}
        except Stop as stop:
            outcome = {"status": "stopped", "reason": stop.reason, "detail": stop.detail}
        except AgentTimeout as error:
            outcome = {"status": "stopped", "reason": "agent_timeout", "detail": str(error)}
        except AgentBudgetExceeded as error:
            outcome = {"status": "stopped", "reason": "agent_budget", "detail": str(error)}
        except Exception as error:   # agent/report errors, MCP failures: the run ends, nothing is committed
            outcome = {"status": "stopped", "reason": "error", "detail": f"{type(error).__name__}: {error}"}
        outcome["returns"] = dict(self.returns)
        outcome["commits"] = dict(self.commits)
        if self.also_failed:
            outcome["also_failed"] = list(self.also_failed)      # in every outcome: a stop after the first commit is a partial one
        self.record.finish(outcome)
        return outcome


async def execute(task: str, dry_run: bool = False, parallel: bool = True, root: Path = config.ROOT,
                  progress=None):
    """A whole run with the real agents and ONE orchestrator MCP session. Returns (record, pipeline, outcome).

    pipeline is None if the run failed before there was one (the MCP session did not start). Whatever happens, the
    record gets an outcome: stopped/error for an exception, interrupted for Ctrl+C (which is then re-raised).
    Raises RunLocked, before anything is created, if another run holds the lock (a dry run needs no lock)."""
    from contextlib import nullcontext
    from functools import partial

    from .agents import run_agent
    from .lock import RunLock
    from .mcp_client import OrchestratorSession

    with nullcontext() if dry_run else RunLock(root, "run"):
        record = RunRecord(task, {"dry_run": dry_run, "parallel": parallel}, root / "runs", progress=progress)
        record.log(f"run record: {record.path}")
        pipeline = None
        try:
            async with OrchestratorSession(root) as session:
                pipeline = Pipeline(session, partial(run_agent, root=root), record, root, parallel)
                outcome = await pipeline.run(task, dry_run)
        except (asyncio.CancelledError, KeyboardInterrupt):
            # an outcome already recorded stays: a run that committed and was interrupted while the session shut down
            # is a committed run
            if record.data["outcome"] is None:
                record.finish(_unfinished("interrupted", "interrupted (Ctrl+C); builds the servers had started may "
                                          "still be running", pipeline))
            raise
        except Exception as error:   # the session did not start, or did not shut down cleanly
            if record.data["outcome"] is None:
                record.finish(_unfinished("stopped", f"{type(error).__name__}: {error}", pipeline, reason="error"))
            outcome = record.data["outcome"]
    return record, pipeline, outcome


def _unfinished(status: str, detail: str, pipeline, reason: str | None = None) -> dict:
    outcome = {"status": status, "reason": reason or status, "detail": detail,
               "returns": dict(pipeline.returns) if pipeline else {},
               "commits": dict(pipeline.commits) if pipeline else {}}
    if pipeline and pipeline.also_failed:
        outcome["also_failed"] = list(pipeline.also_failed)      # as in the normal path of Pipeline.run
    return outcome
