"""`contextproof demo init|run|kill`: the judge path (DEPLOYMENT_ARCHITECTURE section 3)."""

import argparse
import asyncio
import sys
from pathlib import Path

from contextproof_agent.domain.errors import ContextProofError
from contextproof_agent.harness.demo_repo import DEFAULT_PATH, build_demo_repo


def run_init(args: argparse.Namespace) -> int:
    try:
        heads = asyncio.run(build_demo_repo(args.path))
    except ContextProofError as err:
        print(f"demo init failed: {err}", file=sys.stderr)
        return 1
    print(f"demo repository built at {args.path}")
    for branch, sha in heads.items():
        print(f"  {sha}  {branch}")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    demo = subparsers.add_parser("demo", help="judge path: demo repository, run and kill")
    commands = demo.add_subparsers(dest="demo_command", required=True)
    init = commands.add_parser("init", help="build the demo git repository")
    init.add_argument("--path", type=Path, default=DEFAULT_PATH, help="target directory")
    init.set_defaults(handler=run_init)
