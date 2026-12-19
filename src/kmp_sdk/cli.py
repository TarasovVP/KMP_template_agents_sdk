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
    try:
        report, data = asyncio.run(run_agent(args.role, args.task))
    except (AgentRunError, ReportError) as error:
        print(f"ERROR ({type(error).__name__}): {error}", file=sys.stderr)
        return 2
    print(json.dumps({"report": report.to_dict(), "run": asdict(data)}, indent=2, ensure_ascii=False))
    return 0 if report.status == "done" else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="kmp-sdk", description="KMP agent team on the Claude Agent SDK")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="run a task through the pipeline (placeholder)")
    agent = sub.add_parser("agent", help="run one agent on a task and print its report")
    agent.add_argument("role", choices=config.AGENT_ROLES)
    agent.add_argument("task")
    args = parser.parse_args(argv)
    if args.command == "agent":
        return cmd_agent(args)
    print("not implemented")
    return 0
