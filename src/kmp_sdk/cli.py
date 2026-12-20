"""Console script `kmp-sdk`."""
import argparse
import asyncio
import json
import sys
from dataclasses import asdict

from . import config
from .reports import ReportError


def cmd_agent(args) -> int:
    from .agents import AgentRunError, run_agent
    from .lock import RunLocked, RunLock
    try:
        with RunLock(config.ROOT, f"agent {args.role}"):
            report, data = asyncio.run(run_agent(args.role, args.task))
    except RunLocked as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 3
    except (AgentRunError, ReportError) as error:
        print(f"ERROR ({type(error).__name__}): {error}", file=sys.stderr)
        return 2
    print(json.dumps({"report": report.to_dict(), "run": asdict(data)}, indent=2, ensure_ascii=False))
    return 0 if report.status == "done" else 1


def partial_commit_notice(commits: dict) -> str:
    done = ", ".join(f"{repo} {commit}" for repo, commit in commits.items())
    return (f"PARTIAL COMMIT: the run stopped after committing {done}. Those repositories are committed; the others "
            "still hold their edits uncommitted. See docs/pipeline.md (partial commit) before the next run.")


def cmd_run(args) -> int:
    from .lock import RunLocked
    from .orchestrator import execute

    def progress(line: str) -> None:
        print(line, file=sys.stderr, flush=True)

    try:
        record, pipeline, outcome = asyncio.run(
            execute(args.task, dry_run=args.dry_run, parallel=args.parallel, progress=progress))
    except RunLocked as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        progress("INTERRUPTED (Ctrl+C): the run was cancelled and its record says so; the clones may hold uncommitted "
                 "agent edits and a build may still be running (see docs/pipeline.md, After an interrupted run)")
        return 130
    if pipeline is not None and pipeline.plan is not None:
        print("PLAN:\n" + json.dumps(pipeline.plan.to_dict(), indent=2, ensure_ascii=False))
    print("OUTCOME: " + json.dumps(outcome, indent=2, ensure_ascii=False))
    if outcome["status"] == "stopped" and outcome.get("commits"):
        print(partial_commit_notice(outcome["commits"]), file=sys.stderr)
    print(f"run record: {record.path}")
    return 0 if outcome["status"] in ("committed", "dry_run") else 1


def cmd_report(args) -> int:
    from pathlib import Path

    from .metrics import write_report
    run_dir = Path(args.run_dir).resolve()
    if not (run_dir / "run.json").is_file():
        print(f"ERROR: no run.json in {run_dir}", file=sys.stderr)
        return 2
    try:
        _, text = write_report(run_dir)
    except (ValueError, KeyError, TypeError) as error:
        print(f"ERROR: {run_dir / 'run.json'} cannot be reported ({type(error).__name__}: {error})", file=sys.stderr)
        return 2
    print(text)
    print(f"saved: {run_dir / 'report.json'}, {run_dir / 'report.md'}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="kmp-sdk", description="KMP agent team on the Claude Agent SDK")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="plan a task, run the agents, build, and commit on green")
    run.add_argument("task")
    run.add_argument("--dry-run", action="store_true", help="plan only: print the plan, run no agents, edit nothing")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--parallel", dest="parallel", action="store_true", default=True,
                      help="run the platform agents concurrently (default, as v2 did)")
    mode.add_argument("--sequential", dest="parallel", action="store_false", help="one platform agent after another")
    report = sub.add_parser("report", help="metrics of a finished run: prints it, saves report.json and report.md")
    report.add_argument("run_dir", help="runs/<timestamp>")
    agent = sub.add_parser("agent", help="run one agent on a task and print its report")
    agent.add_argument("role", choices=config.AGENT_ROLES)
    agent.add_argument("task")
    args = parser.parse_args(argv)
    if args.command == "agent":
        return cmd_agent(args)
    if args.command == "report":
        return cmd_report(args)
    return cmd_run(args)
