# S0 Skeleton: WP-01, WP-02

One session, serial: WP-01, then WP-02. Lanes 1 and 3 start when WP-01 merges (Gate S0); lane 2 starts when WP-02 merges.

Conventions for every package file:
- Abbreviations: API = `docs/architecture/API_CONTRACTS.md`, MPI = `MODEL_PROVIDER_INTERFACE.md`, ASM = `AGENT_STATE_MACHINE.md`, DATA = `DATA_ARCHITECTURE.md`, LLD = `LOW_LEVEL_DESIGN.md`, CD = `COMPONENT_DESIGN.md`, ADR = `ARCHITECTURE_DECISIONS.md`, KSD = `docs/security/KILL_SWITCH_DESIGN.md`, TM = `THREAT_MODEL.md`, STP = `SECURITY_TEST_PLAN.md`, TPTP = `docs/competition/TRAP_PACK_TEST_PLAN.md`, DEMO = `DEMO_PLAN.md`, QG = `docs/quality/QUALITY_GATES.md`, REG = `docs/review/REMEDIATION_REGISTER.md`. Citations give the document and section title.
- Threat ids T01-T20 are in TM "Threats"; SEC-01..SEC-20 in STP (SEC-nn verifies Tnn).
- "Skeleton test" = `tests/integration/test_skeleton_e2e.py` (QG G2a). It stays green on every merge.
- Global Definition of Done: `docs/planning/DEFINITION_OF_DONE.md`. Package branches never edit `docs/planning/USER_STORIES.md`.
- File ownership: `docs/planning/DEPENDENCY_GRAPH.md` §3. Edit only files your package owns; WP-01 creates stubs that their owners replace.

---

## WP-01 Walking skeleton

**ID:** WP-01
**Epic:** S0 Skeleton
**Title:** Walking skeleton: scaffold, `cli/` package, settings, contracts, ports, `run_git()`, fakes, eight stub stages, signed webhook, end-to-end gate test
**Priority:** P0
**Complexity:** M (3.5 h). Calibration package: record actual time.
**Dependencies:** none
**Can run concurrently with:** nothing (first package). OWN-2 runs in parallel on the owner side.
**User story:** As every later implementer, I want a running end-to-end pipeline made of stubs with final module paths and signatures, so that I replace one stub at a time against a test that already proves webhook-to-repair-PR.
**Technical description:** Scaffold with `uv` and exact pins (ADR-016 packages only). Settings per LLD §13 Settings (defaults: both providers `replay`, classifier `claude-sonnet-5-5`, verifier `claude-haiku-5-5`, `action_grace_ms=1500`). Transcribe the contracts verbatim: API §1 Domain types and §1.0 Stage output models into `domain/models.py` (action types `create_repair_branch`, `open_pull_request`, `upsert_comment`, `set_status`; outcome statuses including `cancel_requested`, `cancelled_before_effect`, `executed_before_cancel`, `cancel_outcome_unknown`), `ModelUsage` (defined in `domain/models.py` and re-exported by `model/provider.py`, ADR-022), CD C1 errors plus `ActionCancelled`, `ShutdownCancelled(ActionCancelled)`, `KillSwitchEngaged`, `ModelOutputTruncated`, `InvalidTransition`, `BranchTampered` into `domain/errors.py`, API §2.1 ForgePort into `forge/base.py`, MPI §2 Protocol into `model/provider.py`, and the `Stage` protocol and `RunContext` (with `verifier_independent`, `existing_repair_pr`) into `runtime/stages.py`. `run_git()` in `gitutil.py` per LLD §14.1 (REG ARCH-08): the only way to start git; `asyncio.create_subprocess_exec`, never a shell or `subprocess.run`; isolated environment, fixed flags, timeout, kill and reap on cancellation. CLI is a package: `cli/__init__.py` discovers every sibling module exposing `register(subparsers)`. The server app factory auto-includes every `server/*.py` module exposing `router`. Every module that the composition root imports exists at its final path as a minimal stub with the final public signature; owners replace bodies later without touching the wiring.
**Business justification:** Engineering 15% (reproducible build, one contract source); de-risks every rubric criterion by integrating first (REG STORY-02).
**Implementation scope:**
- `pyproject.toml` pins (`fastapi`, `uvicorn`, `httpx`, `pydantic`, `anthropic`, `pyyaml`; dev `pytest`, `pytest-asyncio`, `ruff`), `uv.lock`, `asyncio_mode = "auto"`, `Makefile` (`test`, `lint`, `check`, `demo`).
- `config.py`: frozen `Settings`, stdlib `.env` reader, `load_settings()`, `secret_values()`, exit 78 naming the variable, masked repr.
- `cli/__init__.py`: `main(argv=None) -> int`, `--version`, module discovery.
- Contracts as listed above; `gitutil.py` with `run_git()`.
- `tests/helpers/fake_forge.py` (`FakeForge`: scripted snapshot, files, PR head; records writes; per-call hooks `before_send` and `after_send` as `asyncio.Event` gates, and a mode that applies the write then waits), `tests/helpers/scripted_provider.py`, `tests/helpers/clock.py` (`FrozenClock`).
- Stubs (final path, final signature, in-memory or pass-through body): `store/db.py`, `store/jobs.py`, `store/actions.py`, `store/control.py`, `runtime/state_machine.py` (happy-path transitions T1, T2, T5, T8, T9, T11, T12, T14, T15 of ASM §1.2), `runtime/worker.py`, `runtime/wiring.py`, `audit/log.py`, `actions/inflight.py` (`run(kind: Literal["forge_write","model","git"], coro, *, label: str = "")` awaits the coroutine), `actions/gateway.py` (audit + forge call), `control/killswitch.py` (always released), `model/registry.py` (returns the injected provider), `pipeline/extract.py`, `pipeline/evidence.py`, `pipeline/classify.py` (also exports `needs_model(bundle) -> bool`, stub returns `True`; WP-11 imports it before WP-18, R2-08), `pipeline/verify.py`, `pipeline/plan.py`, `pipeline/fusion.py`, `pipeline/act.py`, `pipeline/report.py` (incl. `compose_repair_pr`), `pipeline/reporting.py`, `policy/registry.py` (`load_policy` returns `source_ref=""`; the EXTRACTING stage sets it to `default_branch_sha`), `policy/guard.py` (`guard_findings(base_entries, head_entries, rules, *, base_texts, head_texts)`), `server/app.py`, `server/webhook.py` (HMAC check, `create_or_get`, 202).
- `pipeline/snapshot.py` final (calls `forge.snapshot`).
- `tests/unit/test_architecture_rules.py` (rules of LLD §1 Module layout: gateway-only forge writes, egress-only `httpx`, provider-only `anthropic`, `gitutil.py`-only git, no `subprocess.run`; passes vacuously for absent modules).
- Gate test `tests/integration/test_skeleton_e2e.py`.

**Explicit non-goals:** No SQLite (WP-02), no real analysis, policy, model, gateway checks or kill switch; no LocalForge; no dashboard; no `.env.example` edits beyond confirming listed variables.
**Expected files and modules:** `pyproject.toml`, `uv.lock`, `Makefile`, `src/contextproof_agent/config.py`, `cli/__init__.py`, `domain/models.py`, `domain/errors.py`, `forge/base.py`, `gitutil.py`, `model/provider.py`, `runtime/stages.py`, `pipeline/snapshot.py`, the stub modules listed above, `tests/helpers/{fake_forge,scripted_provider,clock}.py`, `tests/unit/test_config.py`, `tests/unit/test_domain_models.py`, `tests/unit/test_gitutil.py`, `tests/unit/test_architecture_rules.py`, `tests/integration/test_skeleton_e2e.py`.
**Input/output contracts:**
```python
def main(argv: list[str] | None = None) -> int                        # cli/__init__.py
def register(subparsers: argparse._SubParsersAction) -> None          # every cli/<group>.py
async def run_git(args: Sequence[str], *, repo_dir: Path, input: bytes | None = None,
                  timeout_s: float = 20, extra_env: Mapping[str, str] | None = None) -> bytes   # LLD §14.1
def create_app(settings: Settings, runtime: Runtime) -> FastAPI       # includes every server module's `router`
def build_runtime(settings: Settings, *, forge: ForgePort | None = None,
                  provider: ModelProvider | None = None) -> Runtime   # runtime/wiring.py
```
`run_git` environment: `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, fixed author/committer env, `-c core.hooksPath=/dev/null -c commit.gpgsign=false -c core.fsmonitor=false`; diff calls add `--no-ext-diff --no-textconv --diff-algorithm=myers --src-prefix=a/ --dst-prefix=b/`. Argument lists only.
**Security requirements:** T01 (skeleton webhook checks HMAC before parsing); T08 (masked repr, secrets from env only); T15 (`extra="forbid"`, sha and repo regexes); T18 (`run_git` argument lists, refs rejected if they start with `-`); T03/T07/T09 (architecture rules test).
**Acceptance criteria:**
1. Given a clean clone, when `uv sync && make check` runs, then ruff and pytest exit 0.
2. Given a validly signed synthetic `pull_request.opened` posted to `POST /webhooks/github`, when the worker runs until the job is terminal, then the job is `DONE` and FakeForge recorded exactly one `create_repair_branch`, one `open_pull_request`, one `upsert_comment` and two `set_status` calls, in that order.
3. Given the same request with a wrong signature, then the response is 401 and no job exists.
4. Given `CPA_MODE=github` without `GITHUB_TOKEN`, when `contextproof --version` runs, then exit code is 78 and stderr names `GITHUB_TOKEN`.
5. Given a hostile `$HOME/.gitconfig` (pager, `diff.external`, hooks path) and a repo-local hook, when `run_git` runs `diff` and `commit-tree`, then output matches the isolated baseline and no hook runs.
6. Given `run_git` on a wrapper that sleeps 10 s, when the calling task is cancelled, then the subprocess is killed and reaped within 1 s.
7. Given a new module `cli/foo.py` exposing `register`, when `contextproof foo` runs, then it dispatches without editing `cli/__init__.py`.
8. Given a fixture module importing `httpx` outside `security/egress.py`, when the architecture checker runs on the fixture directory, then it reports the violation.

**Tests:**
- Positive: `test_skeleton_e2e_signed_webhook_to_fake_repair_pr` (AC2, gate); `test_defaults_load_local_replay`; `test_cli_discovers_group_modules` (AC7); `test_trigger_round_trip_json`.
- Negative: `test_skeleton_bad_signature_401_no_job` (AC3); `test_github_mode_requires_token_exit_78` (AC4); `test_models_forbid_extra_fields`; `test_trigger_rejects_short_sha`; `test_arch_checker_detects_fixture_violations` (AC8).
- Edge: `test_run_git_isolated_env` (AC5); `test_run_git_cancel_kills_child` (AC6); `test_repr_masks_secrets`; `test_option_like_ref_rejected`; `test_architecture_rules_pass_on_src`; `tests/security/test_sec_18_hostile_git_config.py` (AC5 as SEC-18, part of QG G4 from S0).

**Required completion evidence:** pytest and ruff summary lines; skeleton test output; `uv run contextproof --version`; actual hours vs 3.5 h estimate (calibration ratio, REG STORY-03) in the commit body.
**Definition of done:** Global DoD; skeleton test green on `main`; every stub listed exists at its final path; calibration ratio reported to the owner.

---

## WP-02 Store

**ID:** WP-02
**Epic:** S0 Skeleton
**Title:** SQLite store: single-thread DB executor, schema, jobs with attempts and rerun, transition table, actions, control state
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-01
**Can run concurrently with:** WP-03, WP-13 (lanes 1 and 3 start at Gate S0)
**User story:** As the worker and every writer, I want durable state whose writes cannot be torn by cancellation, so that a kill or crash never forks the audit chain or loses a job.
**Technical description:** Schema per DATA §2 Schema (revision 2: `jobs` unique `(job_key, attempt_no)`, no lease columns; `actions.status` with the revision-2 outcome set and a `sent` flag; `control_state.generation`). Write discipline per DATA §3 Write discipline and REG ARCH-03: one `ThreadPoolExecutor(max_workers=1)` owns the write connection (`isolation_level=None`); each operation is one synchronous closure running `BEGIN IMMEDIATE ... COMMIT` (or `ROLLBACK`) inside that thread; no transaction spans an `await`. Caller pattern: `fut = loop.run_in_executor(ex, op)`; `await asyncio.shield(fut)`; on `CancelledError` await `asyncio.wait({fut})` until the closure finishes, then re-raise. A second read-only connection on its own single thread serves dashboard reads. Jobs per ASM §1.3 Terminal states and attempts; transitions validated against the complete table in ASM §1.2 (T1-T20).
**Business justification:** Reliability 20% (crash and kill safety, idempotency); Audit Trail bonus (chain never forks).
**Implementation scope:**
- `store/schema.sql` (incl. `jobs.started_at`, set on the attempt's first T1; ASM §2), `store/migrate.py` (idempotent, `schema_version`), `store/db.py` (`Database.write(op)`, `Database.read(op)` with `op(conn) -> T` on the read-only thread per DATA §3, R2-05; a failed `COMMIT` is rolled back before re-raising, R2-08; WAL, `foreign_keys=ON`, `busy_timeout=5000`, `recursive_triggers=ON`, all read back at open, exit 78 on mismatch, ADR-023).
- `store/jobs.py`: `job_key` (LLD §8 Idempotency keys), `job_id` format `run_<13 digits>_<8 hex>`, `create_or_get` (absorb on `DONE`/`SKIPPED`/`SUPERSEDED`/non-terminal; attempt n+1 on `FAILED`/`HALTED`), `create_next_attempt(run_id)` (used by `contextproof rerun`), `next_runnable(now)` (oldest `QUEUED` or due `RETRY_WAIT`), `non_terminal()`, `transition(...)` with checkpoint row and optional `append_in` hook in the same transaction (T1 also sets `started_at`), `schedule_retry`, `stage_output`, `latest_for_pr`, `add_cost`.
- `runtime/state_machine.py`: the ASM §1.2 table as data; `check_transition(from, to)`.
- `store/actions.py`: `get`, `mark_attempted`, `mark_sent`, `mark_outcome`, `count_for_caps(run_id, action_type)` counting distinct keys in every status except `blocked_*` and `skipped_duplicate` (API §3.1 step 4: `attempted`, `executed`, `failed`, `cancelled`, `cancel_requested`, `cancelled_before_effect`, `executed_before_cancel`, `cancel_outcome_unknown`); `mark_attempted`, `mark_sent`, `mark_outcome` take an optional `hook` like `transition`; content over 64 KB stored as sha256 + length.
- `store/control.py`: `get()`, `engage(reason, by, hook=None) -> int` (new generation), `release(reason, by, hook=None) -> ControlState`; every read hits the DB.
- Replace the WP-01 in-memory store stubs; skeleton test now runs on a temp SQLite file.

**Explicit non-goals:** No audit hashing (WP-08); no worker loop logic (WP-11); no leases or heartbeats (REG ARCH-14); no ORM or pool.
**Expected files and modules:** `src/contextproof_agent/store/{schema.sql,migrate.py,db.py,jobs.py,actions.py,control.py}`, `runtime/state_machine.py`, `tests/unit/store/test_db.py`, `test_jobs.py`, `test_actions.py`, `test_control.py`, `tests/unit/runtime/test_transitions.py`.
**Input/output contracts:**
```python
class Database:
    def __init__(self, path: Path, now: Callable[[], str] = utc_now_iso) -> None
    def migrate(self) -> int
    async def write(self, op: Callable[[sqlite3.Connection], T]) -> T      # cancellation-safe (ARCH-03)
    async def read(self, op: Callable[[sqlite3.Connection], T]) -> T          # read-only thread (DATA §3)
class JobStore:
    async def create_or_get(self, trigger: Trigger) -> tuple[str, bool]       # (job_id, created)
    async def create_next_attempt(self, run_id: str) -> str                   # FAILED/HALTED only
    async def transition(self, job_id: str, to_state: str, *, stage: str | None = None,
                         output: BaseModel | None = None, reason_code: str | None = None,
                         hook: Callable[[sqlite3.Connection], None] | None = None) -> None
def check_transition(from_state: str, to_state: str) -> None                  # raises InvalidTransition
```
**Security requirements:** T02 (job key and attempt rules absorb duplicates); T10 (terminal states never re-entered); T11 (control state read from DB on every call; generation increments per engage); T12 (no transaction spans an await; audit rows of an outcome never lost); T15/T18 (parameterised SQL, CHECK constraints).
**Acceptance criteria:**
1. Given 200 writer tasks each appending a hash-linked row through `Database.write`, when half are cancelled at random points, then every committed row links to its predecessor and no transaction is partial.
2. Given a write closure that holds the executor for 1 s, when a second process engages the kill switch through `ControlStore` on its own connection, then the engage commits within `busy_timeout` and a subsequent read returns `engaged`.
3. Given a latest job `FAILED` for a key, when the same trigger is enqueued, then a new job with `attempt_no = 2` is created; given latest `DONE`, then the existing job id is returned.
4. Given every (from, to) pair of states, when `check_transition` runs, then exactly the 20 rows of ASM §1.2 pass and all other pairs raise `InvalidTransition`.
5. Given a transition whose hook raises, then neither the state change nor the checkpoint row persists.
6. Given `migrate()` run twice, then `schema_version` has one row and `PRAGMA journal_mode` is `wal`.
7. Given `HALTED` run R, when `create_next_attempt(R)` runs, then a `QUEUED` job with the same `job_key` and `attempt_no + 1` exists; given a `DONE` run, then it raises.
8. Given the skeleton test, when run against SQLite, then it passes unchanged.
9. Given a closure whose `COMMIT` fails (injected), then `ROLLBACK` runs, the error propagates, and the next `write` succeeds on a clean connection.
10. Given a job `QUEUED` for 20 minutes and then picked, then `started_at` is the pick time and no `RUN_TIMEOUT` fires at the first boundary.
11. (ADR-023) Given `INSERT OR REPLACE` or `REPLACE INTO` on `audit_events` with an existing `seq`, then the statement fails and the chain is unchanged; given a connection opened without `recursive_triggers`, then `Database` refuses to start.
12. (ADR-023) Given an action row with `sent=1` in `attempted`, `cancel_requested` or `cancel_outcome_unknown`, then `mark_attempted` raises; given any `sent=1` row, then `mark_outcome` with `cancelled`, `blocked_policy`, `blocked_kill_switch` or `skipped_duplicate` raises.

**Tests:**
- Positive: `test_redelivery_after_failed_creates_attempt_2` (AC3); `test_redelivery_after_done_absorbed` (AC3); `test_create_next_attempt_for_halted` (AC7); `test_migrate_idempotent_wal` (AC6).
- Negative: `test_transition_table_enumerated` (AC4); `test_transition_atomic_with_hook_failure` (AC5); `test_rerun_rejects_done_run`; `test_jobs_state_check_constraint`.
- Edge: `test_cancel_200_writers_chain_verifies` (AC1); `test_cli_kill_visible_during_slow_write` (AC2); `test_caps_count_cancel_states`; `test_large_action_params_stored_as_hash`; `test_skeleton_on_sqlite` (AC8); `test_commit_failure_rolls_back` (AC9, R2-08); `test_started_at_set_on_first_pick` (AC10, R2-08); `test_caps_count_failed_status`; `tests/security/test_sec_12_replace_bypass.py` (AC11, SEC-12a); `test_sent_row_guards` (AC12).

**Required completion evidence:** pytest summary for `tests/unit/store` and the skeleton test; `.schema` excerpt of `jobs`, `actions`, `control_state` in the commit body.
**Definition of done:** Global DoD; no `asyncio.Lock` or `asyncio.to_thread` on the write path; skeleton test green on SQLite.
