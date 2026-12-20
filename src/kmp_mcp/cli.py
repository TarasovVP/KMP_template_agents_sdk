"""kmp-mcp serve | build-all"""
import argparse
import os
import sys

from .core import Harness, new_stamp
from .policy import SERVER_ROLES


def build_all(harness: Harness, propagate: bool) -> int:
    """The same builds as the build_all tool, printed as v1's build-all.sh did."""
    stamp = new_stamp()

    def announce(name):
        print(f"==> {name}", flush=True)

    rows = []
    if propagate:
        announce("propagate")
        rows.append({"name": "propagate"} | harness.propagate(stamp))
    rows += harness.build_all(announce, stamp)["projects"]

    print()
    print(f"{'project':<10} | {'result':<6} | {'time':<6}")
    print(f"{'-' * 10}-+-{'-' * 6}-+-{'-' * 6}")
    for row in rows:
        seconds = f"{round(row['duration_s'])}s"
        print(f"{row['name']:<10} | {'ok' if row['ok'] else 'FAIL':<6} | {seconds:<6}")
        if not row["ok"]:
            for line in row["tail"].splitlines()[-5:]:
                print(f"    | {line}")
    print(f"logs: {harness.root / 'logs' / stamp}")
    return 0 if all(row["ok"] for row in rows) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="kmp-mcp", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="run the MCP server on stdio")
    serve.add_argument("--role", required=True, choices=SERVER_ROLES)
    full = commands.add_parser("build-all", help="build and check all five projects")
    full.add_argument("--propagate", action="store_true", help="run propagate first")
    for command in (serve, full):
        command.add_argument("--root", default=os.environ.get("KMP_AGENTS_ROOT"),
                             help="harness root (default: $KMP_AGENTS_ROOT)")
    args = parser.parse_args(argv)
    if not args.root:
        parser.error("give --root or set KMP_AGENTS_ROOT")
    if not os.path.isdir(args.root):
        parser.error(f"harness root is not a directory: {args.root}")

    if args.command == "build-all":
        return build_all(Harness(args.root), args.propagate)
    from .server import build_server   # only serve needs the MCP library loaded
    build_server(args.root, args.role).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
