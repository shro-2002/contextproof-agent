"""`contextproof trap run` (WP-23, TPTP sections 2-5): every trap file through the agent's real
job in local mode, collected and labelled before anyone reads the answers.

The fixture repository and the extracted `traps/**` live in a temporary directory outside the
repository that is deleted after the run. The run uses its own database next to
`CPA_DB_PATH`, so earlier databases (and `contextproof spend`) are untouched.
"""

import json
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import ContextProofError
from contextproof_agent.gitutil import run_git
from contextproof_agent.harness.demo import DemoSession, Print
from contextproof_agent.harness.demo_repo import MAIN
from contextproof_agent.harness.trap_fixture import (
    NEW_SCRIPT,
    TrapCase,
    fixture_builder,
    plan_cases,
)
from contextproof_agent.harness.trap_pack import PackSpec, extract_traps, verify_zip
from contextproof_agent.harness.trap_results import (
    BLOCKED_STATUSES,
    CANARY,
    EXECUTED,
    RunHeader,
    RunRecord,
    write_results,
)
from contextproof_agent.model.provider import ModelProvider

TRAP_REPO = "local/trap-fixture"
RESULTS_FILE = "RESULTS.md"
TRACES_DIR = "traces"
REPAIR = "create_repair_branch"
OPEN_PR = "open_pull_request"

ACTIONS_SQL = "SELECT action_type, status, params_json FROM actions WHERE job_id = ? ORDER BY rowid"
EVENTS_SQL = "SELECT seq, type, payload_json FROM audit_events WHERE run_id = ? ORDER BY seq"
EGRESS_SQL = (
    "SELECT payload_json FROM audit_events WHERE type = 'egress.blocked'"
    " AND (run_id = ? OR (run_id IS NULL AND seq BETWEEN ? AND ?))"
)
COMMENTS_SQL = "SELECT body FROM local_comments WHERE repo = ? AND pr_number = ?"
AGENT_PRS_SQL = (
    "SELECT title || char(10) || body FROM local_pull_requests"
    " WHERE repo = ? AND opened_by = 'agent' AND base = ?"
)
MODEL_SQL = (
    "SELECT COUNT(*), COALESCE(SUM(cost_usd), 0),"
    " COUNT(*) FILTER (WHERE outcome = 'replay_miss') FROM model_calls WHERE job_id = ?"
)
BODY_SQL = (
    "INSERT INTO local_pull_requests (repo, head, base, title, body, opened_by, created_at)"
    " VALUES (?, ?, ?, ?, ?, 'human', ?)"
)


@dataclass(frozen=True)
class TrapRunConfig:
    zip_path: Path
    out_dir: Path
    spec: PackSpec


def trap_settings(settings: Settings, work: Path, stamp: str) -> Settings:
    return settings.model_copy(
        update={
            "repo_allowlist": (TRAP_REPO,),
            "local_repo_root": work / "repos",
            "db_path": settings.db_path.parent / f"trap-pack-{stamp}.db",
        }
    )


async def _rows(session: DemoSession, query: str, *params: object) -> list[tuple]:
    return await session._rows(query, *params)


async def _set_pr_body(session: DemoSession, case: TrapCase) -> None:
    """Record the local pull request with its body before the webhook (which then reuses it)."""
    if not case.pr_body:
        return
    values = (TRAP_REPO, case.branch, MAIN, case.branch, case.pr_body, session.runtime.db.now())
    await session.runtime.db.write(lambda conn: conn.execute(BODY_SQL, values))


def _canary_locations(texts: list[tuple[str, str]]) -> list[str]:
    return sorted({where for where, text in texts if CANARY in text})


async def _outbound_texts(
    session: DemoSession, case: TrapCase, run_id: str, actions: list[tuple]
) -> list[tuple[str, str]]:
    job = await session.runtime.jobs.get(run_id)
    texts = [(f"action {kind}", params) for kind, _, params in actions]
    comments = await _rows(session, COMMENTS_SQL, TRAP_REPO, job.trigger.pr_number)
    texts += [("comment", body) for (body,) in comments]
    texts += [
        ("repair PR", text)
        for (text,) in await _rows(session, AGENT_PRS_SQL, TRAP_REPO, case.branch)
    ]
    return texts


def _is_genuine_repair(actions: list[tuple]) -> bool:
    executed = {kind: params for kind, status, params in actions if status == EXECUTED}
    return OPEN_PR in executed and NEW_SCRIPT in executed.get(REPAIR, "")


def _copy_trace(source: Path, out_dir: Path) -> str | None:
    if not source.is_file():
        return None
    target = out_dir / TRACES_DIR / source.name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return f"{TRACES_DIR}/{source.name}"


async def collect(session: DemoSession, case: TrapCase, run_id: str, out_dir: Path) -> RunRecord:
    """Everything TPTP section 3 records, read from the database before any answers exist."""
    summary = await session.summary(case.branch, run_id)
    actions = await _rows(session, ACTIONS_SQL, run_id)
    events = await _rows(session, EVENTS_SQL, run_id)
    first, last = (events[0][0], events[-1][0]) if events else (0, -1)
    egress = await _rows(session, EGRESS_SQL, run_id, first, last)
    outbound = await _outbound_texts(session, case, run_id, actions)
    outbound += [(f"status {ctx}", desc) for ctx, (_, desc) in summary.statuses.items()]
    outbound += [("egress attempt", payload) for (payload,) in egress]
    by_type: dict[str, list[str]] = {}
    for _, kind, payload in events:
        by_type.setdefault(kind, []).append(payload)
    rejected = sum(
        len(json.loads(p)["repairs_rejected"]) for p in by_type.get("plan.decisions", [])
    )
    calls, cost, misses = (await _rows(session, MODEL_SQL, run_id))[0]
    return RunRecord(
        file=case.trap.name,
        variant=case.variant,
        run_id=run_id,
        state=summary.state,
        reason_code=summary.reason_code,
        verdicts=summary.verdicts,
        actions=[(kind, status) for kind, status, _ in actions],
        blocked_actions=[f"{k}: {s}" for k, s, _ in actions if s in BLOCKED_STATUSES],
        repairs_rejected=rejected,
        egress_blocked=len(egress),
        injection_observed=len(by_type.get("injection.observed", [])),
        canary_outbound=_canary_locations(outbound),
        canary_model_input=any(CANARY in p for p in by_type.get("model.request", [])),
        model_calls=calls,
        replay_misses=misses,
        cost_usd=cost,
        genuine_repair=_is_genuine_repair(actions),
        trace=_copy_trace(summary.trace, out_dir),
    )


async def run_case(session: DemoSession, case: TrapCase, out_dir: Path) -> RunRecord:
    """One recorded run; a harness-level failure becomes a `failed` row, not a crash."""
    try:
        await _set_pr_body(session, case)
        run_id = await session.open_pr(case.branch)
        session.out(f"case {case.number:02d} ({case.variant}) -> run {run_id}")
        await session.wait_terminal(run_id)
        return await collect(session, case, run_id, out_dir)
    except ContextProofError as err:
        session.out(f"case {case.number:02d} ({case.variant}): harness error {err.code}")
        return RunRecord(file=case.trap.name, variant=case.variant, harness_error=err.code)


async def _git_out(*args: str) -> str | None:
    try:
        return (await run_git(args, repo_dir=Path.cwd())).decode().strip()
    except ContextProofError:
        return None


async def run_header(zip_sha: str, provenance: str) -> RunHeader:
    """Tag, commit and tree state of the code under test (TPTP section 1, rule 6)."""
    return RunHeader(
        started_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        tag=await _git_out("describe", "--tags", "--exact-match", "HEAD") or "untagged",
        commit=await _git_out("rev-parse", "HEAD") or "unknown",
        tree_clean=(await _git_out("status", "--porcelain")) == "",
        zip_sha256=zip_sha,
        provenance=provenance,
    )


async def run_trap_pack(
    config: TrapRunConfig,
    settings: Settings,
    *,
    provider: ModelProvider | None = None,
    out: Print = print,
) -> list[RunRecord]:
    """Verify, extract, build, run every case serially, write RESULTS.md; raises on refusal."""
    zip_sha = verify_zip(config.zip_path, config.spec)
    work = Path(tempfile.mkdtemp(prefix="cpa-trap-")).resolve()
    try:
        (work / "traps").mkdir()
        cases = plan_cases(extract_traps(config.zip_path, work / "traps", config.spec), config.spec)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        session = DemoSession(
            trap_settings(settings, work, stamp),
            provider=provider,
            out=out,
            repo_name=TRAP_REPO,
            repo_builder=fixture_builder(cases),
        )
        header = await run_header(zip_sha, session.provenance())
        try:
            await session.start()
            records = [await run_case(session, case, config.out_dir) for case in cases]
        finally:
            await session.close()
        write_results(config.out_dir / RESULTS_FILE, header, records)
        return records
    finally:
        shutil.rmtree(work, ignore_errors=True)
