"""`contextproof spend`: cumulative live model spend across database files (REG MOD-06)."""

import argparse
import asyncio
import sqlite3
import sys
from pathlib import Path

from contextproof_agent.config import load_settings
from contextproof_agent.store.db import Database

SEARCH_ROOT = Path("var")
LIVE_SPEND = (
    "SELECT COALESCE(SUM(cost_usd), 0),"
    " COUNT(*) FILTER (WHERE outcome NOT IN ('budget_exceeded', 'price_unknown'))"
    " FROM model_calls WHERE provider != 'replay'"
)


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("spend", help="print cumulative live model spend")
    parser.add_argument(
        "databases",
        nargs="*",
        type=Path,
        help="database files (default: every *.db under var/ and CPA_DB_PATH)",
    )
    parser.set_defaults(handler=run)


def _default_databases() -> list[Path]:
    found = sorted(SEARCH_ROOT.rglob("*.db"))
    configured = load_settings().db_path
    return [*found, configured] if configured.is_file() else found


def _live_spend(path: Path) -> tuple[float, int]:
    if not path.is_file():  # opening a missing path would create an empty database
        raise FileNotFoundError("no such database file")
    database = Database(path)
    try:
        row = asyncio.run(database.read(lambda conn: conn.execute(LIVE_SPEND).fetchone()))
    finally:
        database.close()
    return row[0], row[1]


def run(args: argparse.Namespace) -> int:
    """Exit 1 without a total if any database is unreadable: a partial sum would understate."""
    paths = args.databases or _default_databases()
    unique = list({path.resolve(): path for path in paths}.values())
    total = 0.0
    for path in unique:
        try:
            spent, calls = _live_spend(path)
        except (OSError, sqlite3.Error) as err:
            print(f"spend: cannot read {path}: {err}", file=sys.stderr)
            return 1
        print(f"{path}: ${spent:.4f} ({calls} live calls)")
        total += spent
    print(f"total live spend: ${total:.4f} ({len(unique)} databases)")
    return 0
