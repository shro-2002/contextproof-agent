"""`contextproof demo init|run|kill`: the judge path (DEPLOYMENT_ARCHITECTURE section 3)."""

import argparse
import asyncio
import sys
from pathlib import Path

from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import ContextProofError
from contextproof_agent.harness.demo import DemoSession, ensure_env_file, kill_demo, run_demo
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


def _session(keep_state: bool = False) -> DemoSession:
    if ensure_env_file():
        print("created .env from .env.example")
    return DemoSession(
        load_settings(), keep_state=keep_state, out=lambda line: print(line, flush=True)
    )


def run_run(args: argparse.Namespace) -> int:
    session = _session(args.keep_state)
    return asyncio.run(run_demo(session, exit_when_done=args.exit_when_done))


def run_kill(args: argparse.Namespace) -> int:
    return asyncio.run(kill_demo(_session()))


def register(subparsers: argparse._SubParsersAction) -> None:
    demo = subparsers.add_parser("demo", help="judge path: demo repository, run and kill")
    commands = demo.add_subparsers(dest="demo_command", required=True)
    init = commands.add_parser("init", help="build the demo git repository")
    init.add_argument("--path", type=Path, default=DEFAULT_PATH, help="target directory")
    init.set_defaults(handler=run_init)
    run = commands.add_parser("run", help="open the three demo pull requests and serve")
    run.add_argument("--keep-state", action="store_true", help="keep the existing database")
    run.add_argument("--exit-when-done", action="store_true", help="exit after the runs")
    run.set_defaults(handler=run_run)
    kill = commands.add_parser("kill", help="engage the kill switch during a pending write")
    kill.set_defaults(handler=run_kill)
