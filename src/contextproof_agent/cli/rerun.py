"""`contextproof rerun RUN_ID`: queue the next attempt of a failed or halted run
(AGENT_STATE_MACHINE section 1.3). The running server, or the next one, picks it up."""

import argparse
import asyncio
import sys

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import InvalidTransition
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import JobStore

EXIT_REFUSED = 1


async def _rerun(jobs: JobStore, audit: AuditLog, run_id: str) -> str:
    new_id = await jobs.create_next_attempt(run_id)
    job = await jobs.get(new_id)
    payload = {"run_id": new_id, "stage": job.state, "attempt": 0, "attempt_no": job.attempt_no}
    await audit.append("operator", "run.created", payload, new_id)
    return new_id


def _run(args: argparse.Namespace) -> int:
    settings = load_settings()
    db = Database(settings.db_path)
    try:
        db.migrate()
        jobs = JobStore(db, settings.max_attempts_per_job_key)
        audit = AuditLog(db, settings.secret_values())
        new_id = asyncio.run(_rerun(jobs, audit, args.run_id))
        print(f"queued {new_id}", flush=True)
    except InvalidTransition as err:
        print(f"cannot rerun {args.run_id}: {err}", file=sys.stderr)
        return EXIT_REFUSED
    finally:
        db.close()
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("rerun", help="rerun a FAILED or HALTED run")
    parser.add_argument("run_id", help="the latest attempt of its pull request head")
    parser.set_defaults(handler=_run)
