"""Judge path (DEPLOYMENT_ARCHITECTURE section 3): fresh state, session admin token, the app
served in-process on loopback, demo pull requests opened by signed synthetic webhooks.

Output always names where model answers came from (replay, scripted or live): replayed or
scripted answers are never presented as a live run.
"""

import asyncio
import secrets
import signal
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import uvicorn
from pydantic import SecretStr

from contextproof_agent.cli.local import post_synthetic_pr
from contextproof_agent.cli.serve import _Server, run_service
from contextproof_agent.config import LOCAL_DEMO_REPO, Settings
from contextproof_agent.domain.errors import ContextProofError
from contextproof_agent.domain.models import PlanOutput
from contextproof_agent.forge.factory import local_repo_dirs
from contextproof_agent.harness.demo_repo import (
    DEMO_PR_BRANCHES,
    KILL_DEMO,
    MAIN,
    build_demo_repo,
)
from contextproof_agent.model.provider import ModelProvider
from contextproof_agent.runtime.wiring import Runtime, build_runtime
from contextproof_agent.server.app import create_app

TERMINAL = frozenset({"DONE", "FAILED", "HALTED", "SKIPPED", "SUPERSEDED"})
RUN_TIMEOUT_S = 180.0
POLL_S = 0.05
SERVER_START_TIMEOUT_S = 10.0
RESUME_SETTLE_S = 1.0  # several watcher polls and worker passes
REPAIR_ACTION = "create_repair_branch"
KILL_REASON = "demo kill: engaged while the first write was pending"
RESUME_REASON = "demo kill: resume after the halt"
Print = Callable[[str], None]
RepoBuilder = Callable[[Path], Awaitable[dict[str, str]]]  # directory -> branch tip shas

ACTIONS_SQL = (
    "SELECT action_type, status, sent, forge_ref FROM actions"
    " WHERE job_id = ? ORDER BY attempted_at, rowid"
)
PENDING_SQL = (
    "SELECT 1 FROM actions WHERE job_id = ? AND action_type = ? AND status = 'attempted'"
    " AND sent = 0"
)
STATUSES_SQL = "SELECT context, state, description FROM local_statuses WHERE repo = ? AND sha = ?"
ANCHOR_SQL = "SELECT hash FROM audit_events WHERE run_id = ? ORDER BY seq DESC LIMIT 1"
MISSES_SQL = "SELECT COUNT(*) FROM model_calls WHERE job_id = ? AND outcome = 'replay_miss'"


class DemoError(ContextProofError):
    code = "DEMO_FAILED"


@dataclass(frozen=True)
class RunSummary:
    branch: str
    run_id: str
    state: str
    reason_code: str | None
    verdicts: dict[str, int]
    actions: list[tuple[str, str, bool, str | None]]  # type, status, sent, forge ref
    statuses: dict[str, tuple[str, str]]  # context -> (state, description)
    anchor: str | None
    replay_misses: int
    trace: Path

    @property
    def pr_urls(self) -> list[str]:
        return [ref for kind, _, _, ref in self.actions if kind == "open_pull_request" and ref]


@dataclass
class DemoSession:
    """One in-process server over a fresh database and a freshly built demo repository."""

    settings: Settings
    provider: ModelProvider | None = None
    keep_state: bool = False
    out: Print = print
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    runtime: Runtime | None = None
    server: uvicorn.Server | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    repo_name: str = LOCAL_DEMO_REPO  # the Trap Pack harness serves its own fixture repository
    repo_builder: RepoBuilder = build_demo_repo
    _service: asyncio.Task | None = None

    @property
    def repo_dir(self) -> Path:
        dirs = local_repo_dirs(self.settings.repo_allowlist, self.settings.local_repo_root)
        if self.repo_name not in dirs:
            raise DemoError(f"{self.repo_name} must be in CPA_REPO_ALLOWLIST for the demo")
        return dirs[self.repo_name]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.settings.port}/#token={self.token}"

    def provenance(self) -> str:
        if self.provider is not None:
            return f"SCRIPTED ({self.provider.name}): not a live model run"
        roles = {
            "classify": (self.settings.classifier_provider, self.settings.classifier_model),
            "verify": (self.settings.verifier_provider, self.settings.verifier_model),
        }
        labels = [
            f"{role}: replay of {model} (recorded, $0, not live)"
            if provider == "replay"
            else f"{role}: LIVE {provider} {model}"
            for role, (provider, model) in roles.items()
        ]
        return "; ".join(labels)

    async def start(self) -> None:
        if self.settings.mode != "local":
            raise DemoError("the demo runs in local mode only (CPA_MODE=local)")
        if not self.keep_state:
            _remove_database(self.settings.db_path)
        heads = await self.repo_builder(self.repo_dir)
        self.out(f"demo repository: {self.repo_dir} (main {heads[MAIN][:12]})")
        self.settings = self.settings.model_copy(update={"admin_token": SecretStr(self.token)})
        self.runtime = build_runtime(self.settings, provider=self.provider)
        config = uvicorn.Config(
            create_app(self.settings, self.runtime),
            host="127.0.0.1",
            port=self.settings.port,
            log_level="warning",
        )
        self.server = _Server(config)
        self._service = asyncio.create_task(run_service(self.runtime, self.server, self.stop))
        await self._wait_started()
        self.out(f"model answers: {self.provenance()}")
        self.out(f"session admin token: {self.token}")
        self.out(f"dashboard: {self.url}")

    async def _wait_started(self) -> None:
        async with asyncio.timeout(SERVER_START_TIMEOUT_S):
            while not self.server.started:
                if self._service.done():
                    raise DemoError(f"the server did not start on port {self.settings.port}")
                await asyncio.sleep(POLL_S)

    async def close(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
        self.stop.set()
        if self._service is not None:
            await self._service
        if self.runtime is not None:
            await self.runtime.aclose()

    async def open_pr(self, branch: str) -> str:
        return await post_synthetic_pr(self.settings, self.repo_dir, branch, MAIN)

    async def wait_terminal(self, run_id: str, timeout_s: float = RUN_TIMEOUT_S) -> str:
        try:
            async with asyncio.timeout(timeout_s):
                while (state := (await self.runtime.jobs.get(run_id)).state) not in TERMINAL:
                    await asyncio.sleep(POLL_S)
        except TimeoutError:
            raise DemoError(f"run {run_id} not terminal after {timeout_s:.0f} s") from None
        return state

    async def summary(self, branch: str, run_id: str) -> RunSummary:
        job = await self.runtime.jobs.get(run_id)
        plan = await self.runtime.jobs.stage_output(run_id, "PLANNING", PlanOutput)
        verdicts = Counter(v.label.value for v in plan.final_verdicts) if plan else Counter()
        repo, sha = job.trigger.repo.full_name, job.trigger.head_sha
        return RunSummary(
            branch=branch,
            run_id=run_id,
            state=job.state,
            reason_code=job.reason_code,
            verdicts=dict(sorted(verdicts.items())),
            actions=[
                (k, s, bool(sent), ref) for k, s, sent, ref in await self._rows(ACTIONS_SQL, run_id)
            ],
            statuses={r[0]: (r[1], r[2]) for r in await self._rows(STATUSES_SQL, repo, sha)},
            anchor=next(iter(await self._rows(ANCHOR_SQL, run_id)), (None,))[0],
            replay_misses=(await self._rows(MISSES_SQL, run_id))[0][0],
            trace=self.settings.trace_dir / f"{run_id}.jsonl",
        )

    async def _rows(self, query: str, *params: object) -> list[tuple]:
        found = await self.runtime.db.read(lambda conn: conn.execute(query, params).fetchall())
        return [tuple(row) for row in found]

    async def has_pending_write(self, run_id: str, action_type: str) -> bool:
        return bool(await self._rows(PENDING_SQL, run_id, action_type))


def _remove_database(path: Path) -> None:
    """Fresh state (DEPLOYMENT_ARCHITECTURE section 6): the demo's own database only."""
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def format_summary(run: RunSummary) -> list[str]:
    lines = [f"run {run.run_id}  {run.branch}  {run.state}" + _reason(run)]
    verdicts = ", ".join(f"{label}={n}" for label, n in run.verdicts.items()) or "none"
    lines.append(f"  verdicts: {verdicts}")
    for kind, status, sent, ref in run.actions:
        lines.append(f"  action {kind}: {status} (sent={str(sent).lower()})" + _ref(ref))
    for context, (state, description) in sorted(run.statuses.items()):
        lines.append(f"  status {context}: {state} ({description})")
    lines.append(f"  pull requests: {', '.join(run.pr_urls) or 'no repair PR'}")
    lines.append(f"  audit anchor: {run.anchor}")
    lines.append(f"  trace: {run.trace}")
    if run.replay_misses:
        lines.append(
            f"  ReplayMiss: {run.replay_misses} model call(s) had no recorded fixture;"
            " deterministic repairs still apply and contextproof/memory reports error"
        )
    return lines


def _reason(run: RunSummary) -> str:
    return f" ({run.reason_code})" if run.reason_code else ""


def _ref(ref: str | None) -> str:
    return f" -> {ref}" if ref and "://" in ref else ""


async def demo_runs(session: DemoSession) -> list[RunSummary]:
    """Open the three demo pull requests one by one and summarise each terminal run."""
    summaries = []
    for branch in DEMO_PR_BRANCHES:
        run_id = await session.open_pr(branch)
        session.out(f"opened {branch} -> run {run_id}")
        await session.wait_terminal(run_id)
        summaries.append(await session.summary(branch, run_id))
    for run in summaries:
        for line in format_summary(run):
            session.out(line)
    misses = sum(run.replay_misses for run in summaries)
    session.out(f"ReplayMiss total: {misses}")
    return summaries


async def _serve_until_interrupted(session: DemoSession) -> None:
    session.out("serving until Ctrl-C (Kill and Resume work from the dashboard)")
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, session.stop.set)
    await session.stop.wait()


async def run_demo(session: DemoSession, *, exit_when_done: bool) -> int:
    """`demo run`: 0 when every demo run is `DONE`, 1 otherwise."""
    try:
        await session.start()
        summaries = await demo_runs(session)
        failed = [run for run in summaries if run.state != "DONE"]
        if failed:
            names = ", ".join(f"{run.branch}={run.state}" for run in failed)
            session.out(f"demo failed: not DONE: {names}")
        else:
            session.out("demo ok: 3 runs DONE")
        if not exit_when_done:
            await _serve_until_interrupted(session)
        return 1 if failed else 0
    except ContextProofError as err:
        session.out(f"demo failed: {err}")
        return 1
    finally:
        await session.close()


async def kill_demo(session: DemoSession) -> int:
    """`demo kill`: engage while `create_repair_branch` waits its grace period; 0 when the
    outcome is `cancelled` with nothing sent and the run stays `HALTED` after resume."""
    try:
        await session.start()
        run_id = await session.open_pr(KILL_DEMO)
        session.out(f"opened {KILL_DEMO} -> run {run_id}")
        async with asyncio.timeout(RUN_TIMEOUT_S):
            while not await session.has_pending_write(run_id, REPAIR_ACTION):
                if (await session.runtime.jobs.get(run_id)).state in TERMINAL:
                    raise DemoError(f"run {run_id} ended before {REPAIR_ACTION} was pending")
                await asyncio.sleep(POLL_S / 5)
        generation = await session.runtime.killswitch.engage(KILL_REASON, "operator")
        session.out(f"kill switch engaged (generation {generation}) during the grace wait")
        state = await session.wait_terminal(run_id)
        run = await session.summary(KILL_DEMO, run_id)
        repair = [(s, sent) for kind, s, sent, _ in run.actions if kind == REPAIR_ACTION]
        for status, sent in repair:
            session.out(f"outcome {REPAIR_ACTION}: {status} (sent={str(sent).lower()})")
        session.out(f"run {run_id}: {state}")
        await session.runtime.killswitch.release(RESUME_REASON, "operator")
        await asyncio.sleep(RESUME_SETTLE_S)
        after = (await session.runtime.jobs.get(run_id)).state
        session.out(f"after resume: run {run_id} is {after} (halted runs stay halted)")
        is_truthful = repair == [("cancelled", False)]
        return 0 if is_truthful and state == after == "HALTED" else 1
    except ContextProofError as err:
        session.out(f"demo kill failed: {err}")
        return 1
    finally:
        await session.close()


def ensure_env_file(env: Path = Path(".env"), example: Path = Path(".env.example")) -> bool:
    """Create `.env` as a copy of `.env.example` when it is missing; never reads `.env`."""
    if env.exists() or not example.is_file():
        return False
    with env.open("xb") as created:
        created.write(example.read_bytes())
    return True
