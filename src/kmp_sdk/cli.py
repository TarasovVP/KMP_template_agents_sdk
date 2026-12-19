"""Console script `kmp-sdk`."""
import argparse


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="kmp-sdk", description="KMP agent team on the Claude Agent SDK")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="run a task through the pipeline (placeholder)")
    parser.parse_args(argv)
    print("not implemented")
    return 0
