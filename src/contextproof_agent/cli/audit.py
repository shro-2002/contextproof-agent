"""`contextproof audit verify` and `contextproof trace export` (API_CONTRACTS section 5)."""

import argparse
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from contextproof_agent.audit.log import VerifyReport, verify_chain
from contextproof_agent.audit.trace import export_trace, verify_file
from contextproof_agent.config import Settings, load_settings
from contextproof_agent.domain.errors import PolicyViolation
from contextproof_agent.store.db import Database

EXIT_ERROR = 1  # nothing could be checked
EXIT_TAMPERED = 2


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return EXIT_ERROR


def _with_database(work: Callable[[Database, Settings], int]) -> int:
    settings = load_settings()
    if not settings.db_path.is_file():  # opening a missing path would create it
        return _fail(f"error: no database at {settings.db_path}")
    try:
        with closing(Database(settings.db_path)) as db:
            return work(db, settings)
    except PolicyViolation as err:
        return _fail(f"error: {err}")
    except (OSError, sqlite3.Error, ValueError) as err:
        return _fail(f"error: cannot read {settings.db_path}: {err}")


def _report(report: VerifyReport) -> int:
    if report.bodies_unchecked:
        print(f"warning: {report.bodies_unchecked} posted bodies too large to check")
    if report.ok:
        anchors = f", {report.anchors_checked} anchors checked" if report.anchors_checked else ""
        print(f"ok: {report.events} events{anchors}")
        return 0
    if report.first_bad_line is not None:
        print(f"TAMPERED: first broken line {report.first_bad_line}", file=sys.stderr)
    if report.first_bad_seq is not None:
        print(f"TAMPERED: first broken seq {report.first_bad_seq}", file=sys.stderr)
    if not report.anchors_ok:
        print("TAMPERED: a posted audit anchor is not in the chain", file=sys.stderr)
    return EXIT_TAMPERED


def _verify_database(run_id: str | None, db: Database, settings: Settings) -> int:
    """One run, or the whole chain when no run id is given."""
    report = verify_chain(db, run_id)
    # Without events or posted anchors there is nothing that could have been tampered with.
    if not report.events and report.anchors_ok:
        scope = "in the database" if run_id is None else f"for run {run_id}"
        return _fail(f"error: no audit events {scope}")
    return _report(report)


def _verify(args: argparse.Namespace) -> int:
    if args.file is None:
        return _with_database(lambda db, settings: _verify_database(args.run_id, db, settings))
    try:
        report = verify_file(args.file)
    except OSError as err:
        return _fail(f"error: cannot read {args.file}: {err}")
    return _report(report)


def _export(args: argparse.Namespace) -> int:
    def work(db: Database, settings: Settings) -> int:
        print(export_trace(db, args.run_id, settings.trace_dir))
        return 0

    return _with_database(work)


def _group(subparsers: argparse._SubParsersAction, name: str, summary: str):
    parser = subparsers.add_parser(name, help=summary)
    return parser.add_subparsers(required=True, metavar="COMMAND")


def register(subparsers: argparse._SubParsersAction) -> None:
    audit = _group(subparsers, "audit", "check the audit chain")
    verify = audit.add_parser("verify", help="exit 0 if intact, 2 if tampered")
    target = verify.add_mutually_exclusive_group()
    target.add_argument(
        "run_id", nargs="?", help="check this run in the database (default: the whole chain)"
    )
    target.add_argument("--file", type=Path, help="check an exported trace file")
    verify.set_defaults(handler=_verify)

    trace = _group(subparsers, "trace", "export audit traces")
    export = trace.add_parser("export", help="write a run's events to CPA_TRACE_DIR")
    export.add_argument("run_id")
    export.set_defaults(handler=_export)
