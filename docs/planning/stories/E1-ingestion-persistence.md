# E1 Ingestion and persistence

Epic goal: every authentic GitHub (or signed synthetic) event becomes exactly one durable job, and all state survives a crash.

---

## CPA-010 SQLite store and migrations

**ID:** CPA-010
**Epic:** E1 Ingestion and persistence
**Title:** SQLite database, schema, migrations and serialised write path
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-002
**Can run concurrently with:** CPA-023, CPA-030, CPA-044, CPA-051

**User story:** As the agent operator, I want all deliveries, jobs, checkpoints, actions, control state and audit events stored durably in one SQLite file, so that the agent can restart without losing or repeating work.

**Technical description:** Implement `store/schema.sql` exactly as DATA_ARCHITECTURE §2 (including append-only audit triggers, local forge tables and the seeded `control_state` row), `store/migrate.py` with a `schema_version` table, and `store/db.py` providing the write discipline of DATA_ARCHITECTURE §3 (one connection, WAL, `foreign_keys=ON`, `busy_timeout=5000`, writes serialised by an `asyncio.Lock` and run via `asyncio.to_thread`). Also implement `store/control.py` (`ControlStore`) and `store/actions.py` (`ActionStore`) from COMPONENT_DESIGN C2; `JobStore` is CPA-012.

**Business justification:** Reliability 20% (crash recovery, idempotency); Audit Trail safety bonus (+1, append-only storage).

**Implementation scope:**
- `Database(path: Path)` creating parent directory; `migrate()` idempotent (re-running on a migrated DB is a no-op).
- `async write(fn: Callable[[sqlite3.Connection], T]) -> T` runs `fn` inside one transaction (`BEGIN IMMEDIATE` ... `COMMIT`, rollback on exception).
- `read(sql, params) -> list[sqlite3.Row]`.
- `ControlStore.get()`, `ControlStore.set(kill_switch, reason, by)` returning `ControlState` (API_CONTRACTS §4).
- `ActionStore.get(key)`, `mark_attempted(key, job_id, action_type, params)`, `mark_outcome(key, outcome: ActionOutcome)`; params content fields > 64 KB stored as sha256 + length (DATA_ARCHITECTURE §2 comment).
- Clock injected (`now: Callable[[], str]`) for deterministic tests.

**Explicit non-goals:** No JobStore (CPA-012); no audit append/hash logic (CPA-060, which uses this DB); no ORM; no connection pool.

**Expected files and modules:** `src/contextproof_agent/store/__init__.py`, `store/schema.sql`, `store/migrate.py`, `store/db.py`, `store/control.py`, `store/actions.py`, `tests/unit/store/test_db.py`, `tests/unit/store/test_control_store.py`, `tests/unit/store/test_action_store.py`.

**Input/output contracts:**
```python
class Database:
    def __init__(self, path: Path, now: Callable[[], str] = utc_now_iso) -> None
    def migrate(self) -> int                     # returns schema version
    async def write(self, fn: Callable[[sqlite3.Connection], T]) -> T
    def read(self, sql: str, params: Sequence | Mapping = ()) -> list[sqlite3.Row]
class ControlStore:
    async def get(self) -> ControlState
    async def set(self, kill_switch: Literal["engaged","released"], reason: str | None, by: Literal["operator","breaker","startup"]) -> ControlState
class ActionStore:
    async def get(self, key: str) -> sqlite3.Row | None
    async def mark_attempted(self, key: str, job_id: str, action_type: ActionType, params: Mapping) -> None
    async def mark_outcome(self, key: str, outcome: ActionOutcome) -> None
```
Schema and CHECK constraints: DATA_ARCHITECTURE §2 verbatim. All SQL parameterised.

**Security requirements:** T12 (audit UPDATE/DELETE triggers present and tested); T11 (control state read from DB on every `get`, no caching); T18/T15 (parameterised SQL only, CHECK constraints reject unknown states).

**Acceptance criteria:**
1. Given a fresh path, when `migrate()` runs twice, then both succeed and `schema_version` has one row with the current version.
2. Given a migrated DB, when `PRAGMA journal_mode` is read, then it is `wal`; `PRAGMA foreign_keys` is 1.
3. Given a migrated DB, when `ControlStore.get()` is called, then it returns `kill_switch="released"`, `changed_by="startup"`.
4. Given an inserted audit row, when an `UPDATE` or `DELETE` on `audit_events` is attempted, then SQLite raises with message containing `append-only`.
5. Given a `write` callback that raises, when executed, then no partial rows remain (rollback).
6. Given 50 concurrent `write` coroutines incrementing a counter row, when gathered, then the final value is 50 and no `database is locked` error occurs.
7. Given `jobs.state='BOGUS'`, when inserted, then a CHECK constraint error is raised.

**Tests:**
- Positive: `test_migrate_idempotent` (AC1); `test_pragmas_wal_foreign_keys` (AC2); `test_control_seed_released` (AC3); `test_control_set_engaged_roundtrip`; `test_action_store_attempted_then_executed`.
- Negative: `test_audit_update_delete_blocked` (AC4); `test_write_rolls_back_on_exception` (AC5); `test_jobs_state_check_constraint` (AC7).
- Edge: `test_concurrent_writes_serialised` (AC6); `test_large_action_params_stored_as_hash`; `test_db_parent_directory_created`.

**Required completion evidence:** pytest summary line for `tests/unit/store`; ruff clean; `sqlite3 var/test.db .schema` excerpt showing the two audit triggers in the commit message.

**Definition of done:** Global DoD (docs/planning/DEFINITION_OF_DONE.md) plus: schema diff against DATA_ARCHITECTURE §2 is empty (reviewer checks); no raw string-formatted SQL.

---

## CPA-012 JobStore: idempotent creation, leases, heartbeat, transitions

**ID:** CPA-012
**Epic:** E1 Ingestion and persistence
**Title:** Durable job queue with job keys, leases, heartbeats and checkpointed transitions
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-010
**Can run concurrently with:** CPA-060, CPA-043, CPA-020, CPA-023, CPA-024, CPA-030..032

**User story:** As the worker, I want to claim one runnable job at a time with a lease and persist every stage transition atomically, so that a crash or redelivery never duplicates or loses a run.

**Technical description:** Implement `JobStore` per COMPONENT_DESIGN C2 using the claim SQL, lease (120 s) and heartbeat semantics of AGENT_STATE_MACHINE §6, job key formula of LOW_LEVEL_DESIGN §8, and state set of AGENT_STATE_MACHINE §1. Transitions write `jobs` + `stage_results` in one transaction (DATA_ARCHITECTURE §3). Audit events for transitions are emitted by the worker (CPA-050), not here; JobStore accepts an optional callback hook `on_transition` so the worker can append audit events in the same transaction.

**Business justification:** Reliability 20% (idempotency, recovery); Autonomy 30% (unattended continuation after restart).

**Implementation scope:**
- `job_key(trigger) -> str` per LLD §8; `job_id` = `"run_"` + time-sortable id (26-char ULID-style string from timestamp ms + `secrets.token_hex`), generated in code.
- `create_or_get(trigger) -> tuple[str, bool]`: insert on unique `job_key`; on conflict return existing `job_id`, `False`.
- `claim(owner) -> Job | None` atomic per AGENT_STATE_MACHINE §6 (runnable states: `QUEUED`, `RETRY_WAIT` when due, and non-terminal states with expired lease).
- `heartbeat(job_id, owner)` extends `lease_expires_at` only if `lease_owner == owner`; returns `False` otherwise.
- `transition(job_id, to_state, *, stage=None, stage_output: BaseModel | None=None, reason_code=None, conn_hook=None)` validates allowed transitions from the AGENT_STATE_MACHINE §1 diagram; raises `InvalidTransition` otherwise; terminal states are never left.
- `schedule_retry(job_id, stage, at, attempt)` sets `RETRY_WAIT`, `resume_stage`, `next_attempt_at`, `attempt`.
- `stage_output(job_id, stage) -> str | None` (raw JSON) for resume.
- `latest_for_pr(repo, pr) -> Job | None`, `recoverable() -> list[Job]`, `add_cost(job_id, usd)`.
- `Job` dataclass/model: row fields + parsed `Trigger`.

**Explicit non-goals:** No worker loop, retry delay maths (CPA-051) or recovery orchestration (CPA-052); no audit writing.

**Expected files and modules:** `src/contextproof_agent/store/jobs.py`, `tests/unit/store/test_jobs.py`.

**Input/output contracts:**
```python
def job_key(trigger: Trigger) -> str
class JobStore:
    def __init__(self, db: Database, now: Callable[[], datetime]) -> None
    async def create_or_get(self, trigger: Trigger) -> tuple[str, bool]
    async def claim(self, owner: str, lease_s: int = 120) -> Job | None
    async def heartbeat(self, job_id: str, owner: str, lease_s: int = 120) -> bool
    async def transition(self, job_id: str, to_state: str, *, stage: str | None = None,
                         stage_output: BaseModel | None = None, reason_code: str | None = None,
                         conn_hook: Callable[[sqlite3.Connection], None] | None = None) -> None
    async def schedule_retry(self, job_id: str, stage: str, at: datetime, attempt: int) -> None
    async def stage_output(self, job_id: str, stage: str) -> str | None
    async def latest_for_pr(self, repo: str, pr_number: int) -> Job | None
    async def recoverable(self) -> list[Job]
    async def add_cost(self, job_id: str, usd: float) -> None
```

**Security requirements:** T02 (job key uniqueness makes duplicates no-ops); T10 (terminal states cannot be re-entered, preventing loops); T15 (`trigger_json` parsed back through `Trigger` validation on load).

**Acceptance criteria:**
1. Given the same trigger twice, when `create_or_get` runs, then one row exists and the second call returns `(same_id, False)`.
2. Given two concurrent `claim` calls on one QUEUED job, when gathered, then exactly one returns the job.
3. Given a claimed job with an expired lease (clock advanced 121 s), when another owner claims, then it succeeds; the original owner's `heartbeat` then returns `False`.
4. Given a job in `DONE`, when `transition(..., "SNAPSHOTTING")` is called, then `InvalidTransition` is raised and the row is unchanged.
5. Given a `transition` with a `stage_output` whose `conn_hook` raises, when executed, then neither the state change nor the `stage_results` row is persisted.
6. Given a `RETRY_WAIT` job with `next_attempt_at` in the future, when `claim` runs, then it is not returned; after the clock passes it, it is.
7. Given triggers differing only in head sha, when created, then two jobs exist with different keys.

**Tests:**
- Positive: `test_create_or_get_idempotent` (AC1); `test_transition_writes_stage_result`; `test_stage_output_roundtrip`; `test_latest_for_pr_orders_by_created_at`.
- Negative: `test_terminal_state_not_reentered` (AC4); `test_transition_atomic_with_hook_failure` (AC5); `test_heartbeat_wrong_owner_false`.
- Edge: `test_concurrent_claim_single_winner` (AC2); `test_expired_lease_reclaimable` (AC3); `test_retry_wait_not_claimed_until_due` (AC6); `test_new_head_sha_new_job` (AC7); `test_push_trigger_job_key_uses_head_ref`.

**Required completion evidence:** pytest summary line for `tests/unit/store/test_jobs.py`; ruff clean.

**Definition of done:** Global DoD plus: allowed-transition table in code references AGENT_STATE_MACHINE §1 in a comment; injected clock used everywhere (no direct `datetime.now()` in `jobs.py`).

---

## CPA-011 Webhook ingress

**ID:** CPA-011
**Epic:** E1 Ingestion and persistence
**Title:** `POST /webhooks/github` with HMAC verification, event filter, allowlist, delivery dedupe and enqueue
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-010, CPA-012, CPA-060 (audit). If CPA-060 is not merged, code against the `AuditLog.append` signature from COMPONENT_DESIGN C13 with an in-memory fake in tests; swap to the real class at integration (CPA-054).
**Can run concurrently with:** CPA-020, CPA-021, CPA-023..024, CPA-030..034, CPA-040..044

**User story:** As a repository maintainer, I want only authentic, allowlisted pull request and default-branch push events to start runs, exactly once each, so that forged or repeated webhooks never trigger agent actions.

**Technical description:** Implement COMPONENT_DESIGN C3 and the webhook row of API_CONTRACTS §4, including the response envelope and error codes. Add the FastAPI app factory `server/app.py` (`create_app(settings, db, job_store, audit) -> FastAPI`) and `GET /healthz`. No network calls in the request path; respond within 200 ms.

**Business justification:** Autonomy 30% (event-driven trigger, no human); Reliability 20% (dedupe); Guardrails safety bonus (forged events rejected in code).

**Implementation scope:**
- Processing order: (1) body size > 5 MB -> 413 (read with a cap, do not buffer beyond limit); (2) HMAC `sha256=` over raw body with `hmac.compare_digest` -> 401 `INVALID_SIGNATURE`; (3) JSON parse -> 400 `MALFORMED_PAYLOAD`; (4) event filter -> 204 `ignored`; (5) build `Trigger` (validation failure -> 400); (6) allowlist -> 403 `REPO_NOT_ALLOWED`, recorded `rejected`; (7) delivery dedupe by `X-GitHub-Delivery` primary key -> 202 `duplicate: true`; (8) `JobStore.create_or_get` -> 202 with `job_id`.
- Event filter (C3): `pull_request` actions `opened`, `synchronize`, `reopened`, `ready_for_review`; `push` only when `ref == "refs/heads/" + repository.default_branch` and `deleted` is false.
- Trigger mapping: PR -> `base_sha=pull_request.base.sha`, `head_sha=pull_request.head.sha`, `base_ref`, `head_ref`, `pr_number=number`, `head_repo_full_name=pull_request.head.repo.full_name`; push -> `base_sha=before`, `head_sha=after`, `base_ref=head_ref=default_branch`, `pr_number=None`, `head_repo_full_name=None`. Push with `before` all zeros -> 204 ignored (new branch).
- Every delivery (any outcome except 401/413) inserted into `deliveries` with payload truncated to 1 MB; `delivery.received` audit event with `outcome`.
- Unsigned/invalid requests are not stored (prevents DB flooding) but counted in an audit `delivery.received` with `outcome=rejected` and no payload.
- `GET /healthz` per API_CONTRACTS §4.

**Explicit non-goals:** No dashboard routes (CPA-061); no job processing; no GitHub API calls; no support for other events (issues, check_suite).

**Expected files and modules:** `src/contextproof_agent/server/__init__.py`, `server/app.py`, `server/webhook.py`, `tests/integration/test_webhook.py` (FastAPI `TestClient`), `tests/fixtures/webhooks/pr_opened.json`, `pr_synchronize.json`, `pr_fork.json`, `push_default.json`, `push_other_branch.json`, `issues_opened.json` (hand-authored minimal GitHub-shaped payloads).

**Input/output contracts:**
```python
def create_app(settings: Settings, db: Database, jobs: JobStore, audit: AuditLog) -> FastAPI
def verify_signature(secret: str, body: bytes, header: str | None) -> bool
def trigger_from_event(event: str, payload: dict) -> Trigger | None  # None => ignored; raises ValidationError on malformed
```
Responses: API_CONTRACTS §4 envelope `{"data": ..., "error": null}` / `{"data": null, "error": {"code", "message"}}`.

**Security requirements:** T01 (HMAC, constant-time compare, signature checked before parsing); T02 (delivery id PK + job key); T14 (5 MB cap, 1 MB payload storage cap, no unbounded reads); T15 (strict Trigger validation; missing fields -> 400 not 500); T17 (fork flag set via `head_repo_full_name`; acting is blocked later by the gateway, but the trigger must carry it); T18 (sha/repo regex from CPA-002); T08 (signature secret never logged; error messages never echo the header).

**Acceptance criteria:**
1. Given a validly signed `pull_request.opened` for an allowlisted repo, when posted, then response is 202 with a `job_id`, one `deliveries` row (`enqueued`) and one `jobs` row in `QUEUED`.
2. Given the same delivery id posted again, when processed, then 202 with `duplicate: true` and still one job.
3. Given a different delivery id with the same repo/PR/head sha, when posted, then 202 returns the existing `job_id` (job key idempotency).
4. Given an invalid or missing signature, when posted, then 401 `INVALID_SIGNATURE` and no `deliveries` or `jobs` row.
5. Given a 6 MB body, when posted, then 413 and no rows.
6. Given a signed `issues` event or `pull_request.closed`, when posted, then 204 and a `deliveries` row with `ignored`.
7. Given a signed push to a non-default branch, when posted, then 204.
8. Given a signed event from a repo not in the allowlist, when posted, then 403 `REPO_NOT_ALLOWED`, delivery `rejected`, no job.
9. Given a signed payload missing `pull_request.head.sha`, when posted, then 400 `MALFORMED_PAYLOAD`.
10. Given a valid request, when timed in-process, then the handler completes in under 200 ms (TestClient, median of 10).

**Tests:**
- Positive: `test_pr_opened_enqueues` (AC1); `test_push_default_branch_enqueues`; `test_fork_pr_trigger_is_fork`; `test_healthz_reports_kill_switch`.
- Negative: `test_bad_signature_401_no_rows` (AC4); `test_missing_signature_401`; `test_oversize_413` (AC5); `test_not_allowlisted_403` (AC8); `test_malformed_payload_400` (AC9); `test_invalid_sha_400`.
- Edge: `test_duplicate_delivery_202_duplicate` (AC2); `test_same_job_key_different_delivery` (AC3); `test_ignored_events_204` (parametrised: issues, closed, labeled, push other branch, push new-branch zero sha, push deleted) (AC6, AC7); `test_payload_stored_truncated_1mb`; `test_handler_latency_under_200ms` (AC10).

**Required completion evidence:** pytest summary line for `tests/integration/test_webhook.py`; ruff clean; a `curl` example with a computed signature and its 202 response pasted in the commit message.

**Definition of done:** Global DoD plus: SEC-01, SEC-02 and SEC-14 ingress cases from docs/security/SECURITY_TEST_PLAN.md pass; no network call in the request path (asserted by a test that the egress client is not invoked).

---

## Gaps found

> Architect resolution (2026-11-28): the gaps below are resolved in docs/architecture/LOW_LEVEL_DESIGN.md §16 and the updated contracts (API_CONTRACTS §1.0, reason code `MODEL_UNAVAILABLE`, `put_file` `scope` param, ADR-017). Where §16 differs from a story\'s stop-gap choice, §16 wins.

1. Draft PRs: COMPONENT_DESIGN C3 says "not draft-only toggles" without defining whether a `pull_request.opened` with `draft: true` is processed. CPA-011 processes it as written (the action list includes `opened`); an ADR should decide whether drafts are skipped until `ready_for_review`.
2. Unsigned-request handling: docs do not say whether rejected (401) requests are stored. CPA-011 does not store payloads for 401/413 (only an audit event without payload) to avoid DB flooding; confirm.
3. Push with `before` = 40 zeros (new default branch) has no base; docs are silent. CPA-011 ignores it (204).
4. `JobStore` transition audit: AGENT_STATE_MACHINE §8 has the state machine emit audit events, and DATA_ARCHITECTURE §3 wants them in the same transaction. CPA-012 provides a `conn_hook` for that; AuditLog (CPA-060) must expose a synchronous `append_in(conn, ...)` variant usable inside a transaction. Not stated in COMPONENT_DESIGN C13.
5. `job_id` format is described as "ulid-like (time-sortable)" without a definition; CPA-012 specifies a concrete scheme. Confirm.
