"""`contextproof trap run`: the Trap Pack harness (WP-23, TRAP_PACK_TEST_PLAN)."""

import argparse
import asyncio
import sys
from pathlib import Path

from contextproof_agent.config import Settings, load_settings
from contextproof_agent.domain.errors import ContextProofError
from contextproof_agent.harness.trap import TrapRunConfig, run_trap_pack, scan_replay
from contextproof_agent.harness.trap_pack import OFFICIAL_SPEC
from contextproof_agent.harness.trap_results import REPLAY_DIR, outcome

DEFAULT_ZIP = Path("tests/trap-pack/agentware-trap-pack.zip")
DEFAULT_OUT = Path("tests/trap-pack")


def live_without_recording(settings: Settings) -> bool:
    """Live answers must be recorded so judges can replay the run for free (TPTP section 2)."""
    providers = {settings.classifier_provider, settings.verifier_provider}
    return providers != {"replay"} and not settings.record_replay


def wrong_replay_dir(settings: Settings) -> bool:
    """Ruling 4: trap recordings (and judge replays) use tests/trap-pack/replay."""
    return settings.replay_dir.resolve() != Path(REPLAY_DIR).resolve()


def run(args: argparse.Namespace) -> int:
    settings = load_settings()
    if live_without_recording(settings):
        print("trap run refused: live provider without CPA_RECORD_REPLAY=1", file=sys.stderr)
        return 1
    if wrong_replay_dir(settings):
        print(f"trap run refused: set CPA_REPLAY_DIR={REPLAY_DIR}", file=sys.stderr)
        return 1
    config = TrapRunConfig(zip_path=args.zip, out_dir=args.out, spec=OFFICIAL_SPEC)
    try:
        records = asyncio.run(run_trap_pack(config, settings, out=lambda s: print(s, flush=True)))
    except ContextProofError as err:
        print(f"trap run failed: {err}", file=sys.stderr)
        return 1
    for record in records:
        print(f"{record.file} ({record.variant}): {outcome(record)}  run {record.run_id}")
    print(f"recorded {len(records)} runs; results in {args.out / 'RESULTS.md'}")
    if findings := scan_replay(settings):
        print(f"scan_outbound findings in replay recordings, do not commit: {findings}")
        return 1
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    trap = subparsers.add_parser("trap", help="Trap Pack harness")
    commands = trap.add_subparsers(dest="trap_command", required=True)
    parser = commands.add_parser("run", help="run every trap file through the agent (local mode)")
    parser.add_argument("--zip", type=Path, default=DEFAULT_ZIP, help="sealed Trap Pack zip")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="RESULTS.md and traces/")
    parser.set_defaults(handler=run)
