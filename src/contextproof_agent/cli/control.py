"""`contextproof kill` and `contextproof resume`: write the switch straight to the database,
so both work while the server is down (API_CONTRACTS section 5)."""

import argparse
import asyncio
import sys
from collections.abc import Callable, Coroutine
from functools import partial
from typing import Any

from contextproof_agent.actions.inflight import InFlightRegistry
from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import load_settings
from contextproof_agent.control.killswitch import KillSwitch, kill_state_reader
from contextproof_agent.domain.errors import PolicyViolation
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database

EXIT_USAGE = 2
Command = Callable[[KillSwitch, str], Coroutine[Any, Any, str]]


async def _engage(switch: KillSwitch, reason: str) -> str:
    generation = await switch.engage(reason, "operator")
    return f"kill switch engaged (generation {generation})"


async def _release(switch: KillSwitch, reason: str) -> str:
    state = await switch.release(reason, "operator")
    return f"kill switch released (generation {state.generation}); halted runs stay halted"


def _run(command: Command, args: argparse.Namespace) -> int:
    settings = load_settings()
    db = Database(settings.db_path)
    try:
        db.migrate()
        audit = AuditLog(db, settings.secret_values())
        store = ControlStore(db)
        switch = KillSwitch(store, InFlightRegistry(kill_state_reader(store)), audit)
        print(asyncio.run(command(switch, args.reason)), flush=True)
    except PolicyViolation as err:
        print(f"error: {err}", file=sys.stderr)
        return EXIT_USAGE
    finally:
        db.close()
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    for name, command, summary in (
        ("kill", _engage, "engage the kill switch"),
        ("resume", _release, "release the kill switch"),
    ):
        parser = subparsers.add_parser(name, help=summary)
        parser.add_argument("--reason", required=True, help="1 to 200 characters, audited")
        parser.set_defaults(handler=partial(_run, command))
