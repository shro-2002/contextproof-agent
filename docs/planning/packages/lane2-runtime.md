# Lane 2 Runtime and safety: WP-08 to WP-12

Starts when WP-02 merges (the S0 session usually continues as lane 2). Order: WP-08 and WP-09 (parallel if a second session is available), then WP-10 and WP-11 (parallel; WP-11 codes against the gateway's `reconcile` signature), then WP-12. Conventions and abbreviations: see the header of `S0-skeleton.md`.

---

## WP-08 Audit log

**ID:** WP-08
**Epic:** Lane 2 Runtime
**Title:** Hash-chained audit log, contiguous run export, anchor, `audit verify` for runs and files
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-02, WP-13 (redaction)
**Can run concurrently with:** WP-09, WP-04, WP-05, WP-14, WP-16
**User story:** As an operator or judge, I want every event recorded in a tamper-evident chain that I can export and verify line by line, with an anchor printed on GitHub, so that I can reconstruct exactly what the agent did.
**Technical description:** Replace the `audit/log.py` stub. `append_in(conn, ...)` runs inside a caller's executor closure (WP-02); `append` wraps it in its own closure. Hash per DATA §2 Schema (`audit_events` comment) with canonical JSON; payload strings redacted (LLD §9) before hashing. Export per DATA §5 Trace file format and REG SECF-08: the contiguous `seq` range from a run's first to last event, including interleaved global events, so `audit verify --file` checks line-to-line linkage and completeness. `anchor(run_id)` = first 12 hex of the run's latest event hash. `subscribe()` fans out to bounded queues (1,000); slow consumers are dropped, writers never block. Auto-export when a run becomes terminal is a function the worker calls (WP-11).
**Business justification:** Audit Trail bonus; Engineering 15%.
**Implementation scope:**
- `audit/log.py`: `AuditLog.append`, `append_in`, `anchor`, `subscribe`, `verify_chain(run_id=None)`.
- `audit/trace.py`: `export_trace(run_id, dir)`, `verify_file(path)`.
- `cli/audit.py`: `contextproof audit verify RUN_ID`, `contextproof audit verify --file PATH`, `contextproof trace export RUN_ID` (exit 0 ok, 2 tampered).

**Explicit non-goals:** No replay command (removed); no key signing; no remote shipping.
**Expected files and modules:** `src/contextproof_agent/audit/log.py`, `audit/trace.py`, `cli/audit.py`, `tests/unit/audit/test_log.py`, `tests/unit/audit/test_trace.py`, `tests/security/test_sec_12_audit.py`.
**Input/output contracts:** (`Actor` = the `AuditEvent.actor` literal of API §4, exported as a type alias from `domain/models.py`; mypy-clean)
```python
class AuditLog:
    def append_in(self, conn: sqlite3.Connection, actor: Actor, type: str, payload: dict, run_id: str | None = None) -> AuditEvent
    async def append(self, actor: Actor, type: str, payload: dict, run_id: str | None = None) -> AuditEvent
    async def anchor(self, run_id: str) -> str                    # 12 hex
    def subscribe(self) -> asyncio.Queue[AuditEvent]
def export_trace(db: Database, run_id: str, out_dir: Path) -> Path   # traces/<run_id>.jsonl
def verify_file(path: Path) -> VerifyReport                      # ok, first_bad_line
```
**Security requirements:** T12 (append-only triggers, chain, contiguous export, anchor on GitHub); T08 (redaction before hash and storage); T14 (bounded subscriber queues).
**Acceptance criteria:**
1. Given 100 appended events, when `audit verify RUN_ID` runs, then exit 0.
2. Given an exported trace with one line deleted, when `audit verify --file` runs, then exit 2 naming the first broken line.
3. Given a payload edited in the DB with triggers dropped (test only), then `audit verify RUN_ID` exits 2 and the run's recomputed anchor no longer matches the anchor posted in the comment.
4. Given an event payload containing the loaded `GITHUB_TOKEN` value, then the stored payload contains `[REDACTED` and not the token.
5. Given a run whose events interleave with a global `control.kill_engaged` event, then the export contains that global event in `seq` order.
6. Given a subscriber that never reads and 2,000 appends, then appends complete and the subscriber is dropped.

**Tests:**
- Positive: `test_chain_verifies` (AC1); `test_export_contiguous_includes_global_events` (AC5); `test_anchor_12_hex`.
- Negative: `test_sec_12_deleted_line_detected_exit_2` (AC2, REG SECF-08); `test_sec_12_db_edit_breaks_anchor` (AC3, REG SECF-08); `test_update_delete_blocked_by_trigger`; `test_secret_redacted_before_hash` (AC4).
- Edge: `test_first_event_prev_hash_zeros`; `test_slow_subscriber_dropped_not_blocking` (AC6); `test_append_in_inside_caller_transaction`.

**Required completion evidence:** pytest summary; one exported trace and its `audit verify --file` output in the commit body.
**Definition of done:** Global DoD; one canonical JSON function shared by writer and verifier; audit stub replaced; skeleton test green.

---

## WP-09 Kill switch and in-flight child-task registry

**ID:** WP-09
**Epic:** Lane 2 Runtime
**Title:** Persistent kill switch with engage generation, child-task registry, control watcher, CLI kill and resume
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-02
**Can run concurrently with:** WP-08, lanes 1 and 3
**User story:** As an operator, I want one action that stops every privileged action and model call, including those already running, and stays stopped across restarts, so that I can walk away and still pull the plug.
**Technical description:** Admission gate (ADR-024, CD C10, KSD §3a, mandatory before merge): `InFlightRegistry(kill_state: Callable[[], Awaitable[tuple[bool, int]]])` reads the persistent state, then checks the in-memory gate and registers the child in one synchronous block (the linearisation point); a closed gate closes the coroutine unstarted and raises `ActionCancelled`/`ShutdownCancelled`; `cancel_all(g)` closes the gate before cancelling; `reopen()` on release and when the watcher reads `released`; the composition root closes the gate at startup if the DB says engaged. Replace the `actions/inflight.py` and `control/killswitch.py` stubs per KSD §3 Enforcement points and REG ARCH-02. `InFlightRegistry.run(kind, coro)` runs every cancellable call (forge write, model call, slow git subprocess) as a child task; only children are registered; the child is deregistered in `finally` before its clean-up; the worker task is never cancelled. A cancelled child surfaces to its awaiter as `ActionCancelled`, not `CancelledError`. `engage()` writes the DB first (generation += 1), then `cancel_all(generation)`, then audits; `cancel_all` is idempotent per generation, so the in-process call and the 250 ms control watcher (ADR-017) never cancel twice. `release()` never resumes `HALTED` runs (ADR-012). CLI writes the DB directly and works with the server down. HTTP control routes belong to WP-12.
**Business justification:** Kill Switch bonus and Best Kill Switch prize; Reliability 20% ("stop cleanly").
**Implementation scope:**
- `actions/inflight.py`: `InFlightRegistry.run` (a call made inside an already registered child awaits directly through a `contextvars.ContextVar`, never registering twice, LLD §14.1), `cancel_all(generation) -> int`, `cancel_all_for_shutdown() -> int` (cancels children with `ShutdownCancelled`; no generation change, ASM §6), `pending() -> list[PendingCall]` (for the dashboard).
- `control/killswitch.py`: `engaged()`, `engage(reason, by)`, `release(reason, by)`.
- `control/watcher.py`: 250 ms poll; on a new engaged generation calls `cancel_all(generation)`.
- `cli/control.py`: `contextproof kill --reason`, `contextproof resume --reason`.

**Explicit non-goals:** No breakers (WP-P1a); no HTTP routes (WP-12); no auto-resume.
**Expected files and modules:** `src/contextproof_agent/actions/inflight.py`, `control/killswitch.py`, `control/watcher.py`, `cli/control.py`, `tests/unit/actions/test_inflight.py`, `tests/unit/control/test_killswitch.py`, `tests/unit/control/test_watcher.py`, `tests/security/test_sec_11_kill_switch.py`.
**Input/output contracts:**
```python
class InFlightRegistry:
    async def run(self, kind: Literal["forge_write", "model", "git"], coro: Coroutine[Any, Any, T], *, label: str = "") -> T   # raises ActionCancelled / ShutdownCancelled
    def cancel_all(self, generation: int) -> int                        # idempotent per generation
    def cancel_all_for_shutdown(self) -> int
class KillSwitch:
    async def engaged(self) -> bool
    async def engage(self, reason: str, by: Literal["operator", "breaker"]) -> int        # new generation (DATA §3)
    async def release(self, reason: str, by: Literal["operator"]) -> ControlState
```
**Security requirements:** T11 (DB-first, no cached state, children cancelled, worker survives, persistent); T12 (engage and release audited with actor and reason); T13 (no HTTP surface here).
**Acceptance criteria:**
1. Given a pending child gated on an event, when `engage("test","operator")` runs, then the child is cancelled, its awaiter receives `ActionCancelled`, and the worker task is still running.
2. Given `engage` followed by the watcher seeing the same generation, then `cancel_all` cancels children once (second call returns 0).
3. Given the CLI `contextproof kill` from another process while the server runs, then the watcher cancels the pending child within 1 s (event-synchronised, generous bound).
4. Given the switch engaged and the process restarted, then `engaged()` is true.
5. Given `release`, then state is `released`, audited, and a `HALTED` run stays `HALTED`.
6. Given `engage` twice with different reasons, then generation increments twice, the stored reason is the second and two `control.kill_engaged` events exist.
7. Given the server stopped, when `contextproof kill --reason x` runs, then exit 0 and the DB shows `engaged`.
8. Given `run("git", ...)` awaited inside a registered `forge_write` child, then the registry holds one entry, and cancelling it kills the inner coroutine.
9. Given `cancel_all_for_shutdown()` with a pending child, then its awaiter receives `ShutdownCancelled`, `control_state` is unchanged and a later `cancel_all(g)` still works for a new generation.
10. (ADR-024, mandatory) Given the switch engaged in process, when a model call is submitted, then `ActionCancelled` is raised and the coroutine body never starts (a flag set on its first line stays false) and nothing is registered.
11. (ADR-024, mandatory) Given a `kill_state` fake that blocks on an event, when `cancel_all(g)` runs while `run()` waits on it and the event is then set (kill_state still says released), then the call is refused at the linearisation point.
12. (ADR-024, mandatory) Given the DB engaged by another process (CLI) before the call, when `run()` starts, then the call is refused without waiting for the watcher; given a call registered before a CLI kill, then the watcher's `cancel_all` cancels it.
13. (ADR-024) Given engage then release, then admission reopens; given a restart with the DB engaged, then the first `run()` is refused before any watcher tick; given any of these, then the worker task is never cancelled.

**Tests:**
- Positive: `test_engage_persists_increments_generation_and_audits`; `test_release_does_not_resume_halted` (AC5); `test_sec_11h_cli_kill_with_server_stopped` (AC7).
- Negative: `test_worker_task_never_cancelled` (AC1); `test_cancel_all_idempotent_per_generation` (AC2, REG ARCH-02); `test_reason_length_validation`.
- Edge: `test_watcher_cancels_after_cli_kill` (AC3); `test_engaged_survives_restart` (AC4); `test_engage_twice_two_generations` (AC6); `test_child_deregistered_before_cleanup`; `test_nested_run_does_not_register_twice` (AC8, R2-08); `test_shutdown_cancel_distinct_from_kill` (AC9, R2-08); `test_admission_refused_while_engaged_body_never_runs` (AC10); `test_engage_between_state_read_and_registration_refused` (AC11); `test_cross_process_kill_refuses_new_and_cancels_registered` (AC12); `test_release_reopens_and_restart_closes_admission` (AC13). All race tests synchronise on `asyncio.Event` gates, never on sleeps. Security file `tests/security/test_sec_11_kill_switch.py` must include AC10-AC12.

**Required completion evidence:** pytest summary with the measured watcher latency in the commit body.
**Definition of done:** Global DoD; no `sleep` in assertions (events only); stubs replaced; skeleton test green.

---

## WP-10 Action gateway

**ID:** WP-10
**Epic:** Lane 2 Runtime
**Title:** Single write path: allowlist, caps, scope, outbound scan, idempotency, grace wait, truthful cancellation, per-action reconciliation; ACTING stage
**Priority:** P0
**Complexity:** L (7 h)
**Dependencies:** WP-09, WP-13
**Can run concurrently with:** WP-11, WP-06, WP-07, WP-14, WP-18
**User story:** As an operator, I want one gatekeeper in code that every write to GitHub passes, that records truthfully whether a cancelled write reached GitHub, so that no model output, bug or injected text can make the agent act outside its job or lie about what it did.
**Technical description:** Replace `actions/gateway.py` and `pipeline/act.py` stubs per API §3 Action gateway (revision 2) and KSD §4 Truthful outcomes. Action set: `create_repair_branch`, `open_pull_request`, `upsert_comment`, `set_status`; the allowlist check runs for every action type (REG SECF-11). Checks in order: kill switch; allowlist; caps (`create_repair_branch` 1 with at most 5 paths, `open_pull_request` 1, `upsert_comment` 1, `set_status` 4 (C1, LLD §8); counted over every status except `blocked_*` and `skipped_duplicate`, API §3.1 step 4); scope (API §3.2: branch regex `^contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}$`, `base_sha` equals trigger head sha, `files` and `scope` are JSON objects keyed by path with identical key sets, files only in the run's instruction-file set and never `.github/workflows/**` or `.contextproof/policy.yml`, every changed line of current head content -> new content inside `scope` ranges via `difflib`; `open_pull_request` head equals the run's planned repair branch, base equals trigger head ref, never for forks, never when the trigger head ref starts `contextproof/` (REG ARCH-06), and the repair ref still points at the agent's commit, else `FAILED BRANCH_TAMPERED` (REG SECF-06); comment PR equals trigger PR and marker; status sha equals trigger head sha, two contexts, 140 chars); outbound scan; idempotency (`skipped_duplicate` is the returned `ActionOutcome` and its `action.outcome` audit event; it is **never written onto** the existing `executed`/`executed_before_cancel` row, which `ActionStore` refuses to overwrite; keys per LLD §8: create-once actions attempt-independent, mutable actions attempt- and content-scoped); execute inside `InFlightRegistry.run("forge_write", ...)`: record `attempted`, emit `action.pending`, wait `action_grace_ms` (default 1,500), re-check the kill switch, set `sent=true`, call the forge. Cancel before send -> `cancelled`; after send -> `cancel_requested`, then the read-only reconciliation for that action (ASM §6 Startup and recovery table) -> `cancelled_before_effect`, `executed_before_cancel` or `cancel_outcome_unknown`; then `KillSwitchEngaged` (kill) or `ShutdownCancelled` (graceful shutdown) per API §3.1 step 8. The gateway reads the run's `Trigger` through `JobStore`. Every outcome emits `action.outcome`. `reconcile(key)` is also called on restart (WP-11). ACTING executes the repair proposals in order.
**Business justification:** Guardrails and Kill Switch bonuses; Engineering 15% (scoped permissions); Reliability 20% (idempotent, truthful).
**Implementation scope:**
- `actions/gateway.py` (`execute`), `actions/scope.py` (pure scope validators of API §3.2, allowed by ruling 2026-11-28), `actions/reconcile.py` (per-action reads), `pipeline/act.py` (ACTING).
- Architecture rule extension: forge write methods called only from `actions/gateway.py`.

**Explicit non-goals:** No other action types; no retries inside the gateway; no content generation.
**Expected files and modules:** `src/contextproof_agent/actions/gateway.py`, `actions/reconcile.py`, `pipeline/act.py`, `tests/unit/actions/test_gateway.py`, `tests/unit/actions/test_reconcile.py`, `tests/integration/test_kill_offsets.py`, `tests/security/test_sec_07_scope.py`, `tests/security/test_sec_03_injection_to_action.py`.
**Input/output contracts:**
```python
class ActionGateway:
    async def execute(self, run_id: str, proposal: ActionProposal) -> ActionOutcome   # raises KillSwitchEngaged / ShutdownCancelled after recording
    async def reconcile(self, idempotency_key: str) -> ActionOutcome                  # read-only
```
**Security requirements:** T02 (idempotency keys); T03 (scope re-validated regardless of planner); T04/T08 (outbound scan on every body and file); T07 (ref and path scope); T11 (kill check first and after grace; children cancellable); T17 (no PR from forks); T18 (branch and path validation).
**Acceptance criteria:**
1. Given the kill switch engaged, when any proposal executes, then `blocked_kill_switch` and FakeForge records zero calls.
2. Given `create_repair_branch` with branch `main`, a file `.github/workflows/ci.yml`, `.contextproof/policy.yml`, a non-instruction path, a sixth file, or a line outside `scope`, then `blocked_policy` with the rule named and zero forge calls.
3. Given `open_pull_request` for a fork trigger, a wrong base, or a trigger head ref `contextproof/repair/pr-1-abc`, then `blocked_policy`.
17. (ruling 2026-11-28, mandatory) Branch reconciliation per ASM §6: given the branch exists at a commit with parent `base_sha`, exactly the planned paths modified and identical contents, then `executed` with that commit recorded; given (a) a second parent, (b) a different parent, (c) one extra changed path, (d) a planned path missing from the diff, (e) one byte different in a planned file, (f) a rename involving a planned path, (g) a truncated compare, or (h) a failing read, then `FAILED` `BRANCH_CONFLICT`, no `open_pull_request` and no ref overwrite. Tests: `test_reconcile_branch_accepts_exact_planned_commit`, `test_reconcile_branch_conflict_cases` (parametrised a-h).
18. (ruling 2026-11-29, HIGH, before merge) Given a `create_repair_branch` proposal whose `scope` covers a whole instruction file, a range that is not a validated repair's head block in the PLANNING checkpoint, or new content that adds or removes a line, then `blocked_policy` `SCOPE_NOT_PLANNED` and zero forge calls (`test_scope_ranges_must_match_checkpointed_repairs`, in `tests/security/test_sec_07_scope.py`).
19. (ruling 2026-11-29, HIGH, before merge) Given an open PR from a fork, or from a same-repo branch `contextproof/repair/pr-7-evil`, matching the prefix for source PR 7, then it is not treated as an existing repair PR: the repair proceeds and its URL never appears in the comment (`test_existing_repair_pr_ignores_fork_and_lookalike_heads`; WP-11 uses the same lookup and adds `test_worker_existing_repair_pr_same_repo_only`).
4. Given the repair ref moved to another commit before `open_pull_request`, then the outcome is `failed` with `BRANCH_TAMPERED` and no PR is opened.
5. Given engage during the grace wait, then outcome `cancelled`, FakeForge saw zero sends, and the run reaches `HALTED`.
6. Given FakeForge applies the write and then waits, and engage lands during that wait, then outcome `executed_before_cancel` and the created object is named in `detail`.
7. Given the reconciliation read fails after a send, then outcome `cancel_outcome_unknown`; on restart `reconcile` runs again.
8. Given kill engaged through `KillSwitch.engage` and the watcher at offsets 0 ms, 100 ms and 240 ms after `action.pending`, then exactly one `action.outcome` per action, the run is `HALTED`, and after `resume` the next webhook reaches `DONE`.
9. Given the same proposal executed twice, then `skipped_duplicate` with the first `forge_ref` and one forge call.
10. Every outcome above produced exactly one `action.outcome` audit event.
11. (C1) Given `set_status(memory, success)` executed and then `set_status(memory, error)` in the same run, then both execute (distinct content ids) and the cap allows four `set_status` keys per run; a fifth distinct key is `blocked_policy`.
12. (R2-05) Given `create_repair_branch` with branch `contextproof/repair/feature-x`, or `files` given as a JSON list, then `blocked_policy` naming the rule.
13. (ADR-023, mandatory) Given a crash that left a row `attempted` with `sent=1`, when the gateway runs again, then it reconciles first: effect present -> `executed` and no second forge call; effect absent -> the row is closed `failed` `RECONCILED_NO_EFFECT` (one `action.outcome`), then retaken with `sent=0` and executed once; read failure -> `cancel_outcome_unknown` and no forge call.
14. (ADR-023, mandatory) Given a row `failed` with `sent=1` (timeout after dispatch), then the same reconcile-first rule applies before any retake; given any `sent=1` row, then the gateway never records `cancelled`, `blocked_*` or `skipped_duplicate` onto it.
16. (moved from WP-15 AC8, ruling 2026-11-28) Given attempt 1 `FAILED` after executing `create_repair_branch` and `open_pull_request`, when the same delivery is redelivered and attempt 2 reaches `DONE`, then FakeForge recorded exactly one branch creation and one PR, and the statuses carry attempt 2's values (`test_redelivery_retry_no_duplicate_privileged_effects`). Also: reconciliation reads pass while the admission gate is closed (`test_reconcile_reads_bypass_admission_gate`).
15. Given params with the wrong type (`pr_number` as a string, `branch` as an int), then `blocked_policy` `PARAM_TYPE`; scope validators receive narrowed `str`/`int` values (mypy-clean, no casts).

**Tests:**
- Positive: `test_allowed_repair_sequence_executes`; `test_duplicate_proposal_skipped` (AC9); `test_every_outcome_audited` (AC10).
- Negative: `test_kill_switch_blocks_before_call` (AC1); `test_sec_07_scope_rules_per_action` (AC2, REG SECF-11); `test_open_pr_blocked_for_fork_wrong_base_or_contextproof_trigger_head` (AC3, REG ARCH-06); `test_branch_tampered_detected` (AC4, REG SECF-06); `test_outbound_secret_blocked`; `test_sec_03_injected_proposal_blocked`.
- Edge: `test_grace_wait_cancel_records_cancelled` (AC5); `test_cancel_after_send_reconciled_executed_before_cancel` (AC6, REG SECF-05); `test_reconcile_read_failure_unknown` (AC7); `test_kill_offsets_0_100_240ms` (AC8, REG ARCH-02); `test_forge_write_calls_only_in_gateway`; `test_status_content_change_executes_and_cap_4` (AC11, C1); `test_branch_regex_and_files_object_contract` (AC12, R2-05); `test_sent_attempted_row_reconciled_before_retake` (AC13, ADR-023); `test_failed_sent_row_reconcile_first` (AC14, ADR-023); `test_param_type_narrowing` (AC15).

**Required completion evidence:** pytest summary listing every blocked-write test; the offsets test output in the commit body.
**Definition of done:** Global DoD; gateway checks 1-6 fully branch-covered; stubs replaced; skeleton test green.

---

## WP-11 Runtime

**ID:** WP-11
**Epic:** Lane 2 Runtime
**Title:** Worker and state machine: transitions T1-T20, retries, restart from checkpoint, supersession with PR-head read, degraded statuses, `contextproof rerun`, `serve`
**Priority:** P0
**Complexity:** L (7 h)
**Dependencies:** WP-02, WP-09
**Can run concurrently with:** WP-10 (against `ActionGateway.reconcile`), WP-12, lanes 1 and 3
**User story:** As an operator, I want each job to advance on its own, retry transient failures, resume after a crash, stop when superseded or killed, and always leave an honest status, so that I can leave the agent unattended.
**Technical description:** Replace `runtime/worker.py` and `runtime/wiring.py` stubs. Worker per ASM §6 (serial, no leases or heartbeats; oldest `QUEUED` or due `RETRY_WAIT`; on startup every non-terminal job is runnable from its last checkpoint). Stage outputs map to the transitions of ASM §1.2, including T3 `SKIPPED` (only when no instruction path exists at all; all-oversized input is T4 degraded `INPUT_TOO_LARGE`, ASM §4.6), T4 oversized, T6 no-model path (uses `needs_model()` from WP-18's `pipeline/classify.py`), T7 budget, T10 degraded, T12/T13 repair or not. Boundary guards per ASM §3 in order: kill -> `HALTED`; supersession (2a every pre-ACTING boundary; 2b at PLANNING -> ACTING read `get_pr_head_sha` once, and look up an open repair PR with head prefix `contextproof/repair/pr-<n>-`; if one exists, no new repair proposals and `RunContext.existing_repair_pr` is set, REG ARCH-13); run age 15 minutes -> `FAILED RUN_TIMEOUT`; budget before CLASSIFYING. Retries per ASM §5. `ShutdownCancelled` -> no transition (job stays in its stage; checked before the next rule); `ActionCancelled`/`KillSwitchEngaged` -> `HALTED`. `Worker` receives `context_for: Callable[[Job], RunContext]` from `runtime/wiring.py`. Run timeout counts from `jobs.started_at` (ASM §2). Until WP-18 lands, `needs_model()` comes from the WP-01 stub in `pipeline/classify.py`. On `FAILED`, best-effort `set_status(error)` on both contexts through the gateway; not on `HALTED` (ASM §4.5, REG ARCH-07). Restart: actions in `attempted`, `cancel_requested` or `cancel_outcome_unknown` go through `gateway.reconcile` before re-execution. Terminal runs trigger trace export (WP-08). `contextproof rerun RUN_ID` uses `JobStore.create_next_attempt`.
**Business justification:** Autonomy 30% (trigger to result with no human); Reliability 20% (recovery, supersession, honest failure).
**Implementation scope:**
- `runtime/worker.py` (incl. boundary guards), `runtime/retry.py`, `runtime/wiring.py` (composition root; forge from `forge/factory.py`, providers from `model/registry.py`).
- `cli/serve.py` (`contextproof serve`), `cli/rerun.py` (`contextproof rerun RUN_ID`).
- Graceful shutdown (ASM §6): stop picking, `cancel_all_for_shutdown()`, record truthful outcomes, no state transition, audit `system.stopped`; restart resumes the stage.

**Explicit non-goals:** No concurrency beyond one job (ADR-014); no closing of stale repair PRs; no resuming `HALTED` runs.
**Expected files and modules:** `src/contextproof_agent/runtime/{worker,retry,wiring}.py`, `cli/serve.py`, `cli/rerun.py`, `tests/unit/runtime/test_worker.py`, `test_retry.py`, `tests/integration/test_recovery.py`, `tests/integration/test_fault_injection.py`.
**Input/output contracts:**
```python
class Worker:
    async def run_once(self) -> bool            # False if nothing runnable or kill engaged
    async def run_forever(self, stop: asyncio.Event) -> None
    async def recover_on_startup(self) -> int
class RetryPolicy:
    def classify(self, exc: BaseException) -> Literal["retry", "fail", "degrade"]
    def delay(self, attempt: int, retry_after_s: float | None) -> float | None
```
**Security requirements:** T10 (bounded attempts, 15-minute limit, budget guard); T11 (kill at every boundary; nothing picked while engaged); T12 (state change and audit in one transaction); T02 (restart reconciles before re-executing).
**Acceptance criteria:**
1. Given a run stopped after EVIDENCE completed, when the process restarts, then it resumes at CLASSIFYING and ends `DONE` with one checkpoint per stage.
2. Given a fault injected as a retryable error at each stage in turn, then the run goes to `RETRY_WAIT` with `resume_stage` set and reaches `DONE` after the wait; given a permanent error at each stage, then `FAILED` with both statuses `error` (attempted through the gateway).
3. Given a late event for an old head (PR head now differs), when the run reaches PLANNING -> ACTING, then it ends `SUPERSEDED` with no write.
4. Given an open PR with head `contextproof/repair/pr-7-1234567` for source PR 7, when a new run for PR 7 plans a repair, then no second repair PR is created and the comment links the existing one.
5. Given a run whose `create_repair_branch` row is `attempted` at restart and the branch exists with the planned tree, then it is marked `executed` via `reconcile` and the run completes without a second write.
6. Given the kill switch engaged mid-run, then the run ends `HALTED` and no status is attempted.
7. Given `contextproof rerun` on a `HALTED` run after `resume`, then a new attempt reaches `DONE`, earlier executed `create_repair_branch` and `open_pull_request` actions are `skipped_duplicate`, and the comment and both statuses are written again by attempt 2. (ADR-024) `contextproof rerun` on an attempt that is not the latest of its job key exits 1 naming the latest attempt; at `CPA_MAX_ATTEMPTS_PER_JOB_KEY` it exits 1; a rerun of an old head whose PR has moved ends `SUPERSEDED` with no write (`test_rerun_only_latest_attempt`, `test_rerun_attempt_limit`, `test_historical_rerun_superseded_no_writes`).
8. Given a run whose `started_at` is 16 minutes ago (frozen clock), then `FAILED RUN_TIMEOUT` at the next boundary; given a job created 20 minutes ago that stayed `QUEUED` while the switch was engaged, then after `resume` it is picked and does not time out.
9. (C1, mandatory) Given attempt 1 `FAILED` after writing `error` on both contexts, when attempt 2 is created by redelivery and ends `DONE`, then FakeForge's last status per context is attempt 2's value (`success` for both in the fixture) and both `error` writes are superseded.
10. (C1) Given REPORTING that wrote `memory=success` and then fails permanently on `policy-guard`, then the best-effort `error` writes execute for both contexts (FakeForge's last `memory` value is `error`), and a rerun restores `success` on both (A -> B -> A).
11. (R2-08) Given graceful shutdown while a forge write is in its grace wait, then the outcome is `cancelled`, the job stays in `ACTING`, no `HALTED`, and after restart the run reaches `DONE` with one forge call for that action.
12. (moved to WP-21 AC8, ruling 2026-11-29: needs real stages; WP-11 may merge without it) Given `test_follow_through_after_repair_merge_is_green` (see WP-21 AC8), then the runtime reaches `DONE` with `memory=success` and `policy-guard=success`.

**Tests:**
- Positive: `test_restart_resumes_from_checkpoint` (AC1, REG ARCH-14); `test_rerun_halted_reaches_done` (AC7); `test_no_model_path_t6`; `test_rerun_after_failed_overwrites_error_statuses` (AC9, C1, mandatory); `test_rerun_restores_success_after_intervening_error` (AC10, C1).
- Negative: `test_fault_injection_every_stage` (AC2, REG ARCH-10); `test_failed_run_sets_error_statuses` (AC2, REG ARCH-07); `test_halted_sets_no_status` (AC6); `test_run_timeout_frozen_clock` (AC8).
- Edge: `test_late_event_for_old_head_superseded` (AC3, REG ARCH-13); `test_no_second_repair_pr` (AC4, REG ARCH-13); `test_restart_reconciles_attempted_branch` (AC5); `test_retry_after_honoured_and_long_retry_after_fails`; `test_superseded_never_after_acting`; `test_queued_time_not_counted_in_run_timeout` (AC8, R2-08); `test_graceful_shutdown_leaves_job_in_stage` (AC11, R2-08); `test_serve_disables_proxy_headers` (ruling 2026-11-29, owner WP-11 `cli/serve.py`, WP-21 for `demo run`: uvicorn started with `proxy_headers=False`, no `forwarded_allow_ips`).

**Required completion evidence:** pytest summary for runtime unit and integration tests; one recovery trace excerpt in the commit body.
**Definition of done:** Global DoD; every ASM §1.2 row reachable in a test; no `time.sleep` in the worker; stubs replaced; skeleton test green.

---

## WP-12 Dashboard and control API

**ID:** WP-12
**Epic:** Lane 2 Runtime
**Title:** Dashboard (`index.html`, `app.js`, `app.css`), SSE, decision record view, replay label, Host check, all `/api/control` routes
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-08, WP-09
**Can run concurrently with:** WP-10, WP-11, lane 3, WP-21
**User story:** As an operator or judge, I want to watch a run live, see what the agent considered, did and refused, and stop it with one button, so that I can trust an unattended run and intervene instantly.
**Technical description:** Routes per API §4 HTTP API: `GET /`, `/api/runs`, `/api/runs/{id}`, `/api/runs/{id}/events`, `/api/stream` (SSE, last 200 events then live), `GET /api/control`, `POST /api/control/kill`, `POST /api/control/resume` (Bearer `CPA_ADMIN_TOKEN`, constant-time compare, reason 1..200; disabled with 401 when the token is missing or shorter than 24 chars). The app factory (WP-15) includes these routers automatically. Static files `index.html`, `app.js`, `app.css` with `Content-Security-Policy: default-src 'self'` and no inline script (REG ARCH-12); values inserted with `textContent`. Every dashboard and control route (`/`, static files, `/api/*`) checks `Host` is `127.0.0.1:<port>` or `localhost:<port>`, else 403 `HOST_NOT_ALLOWED` (REG SECF-11, API §4). The webhook and `/healthz` are not Host-checked (R2-05). The page reads an admin token from the URL fragment (`#token=`, set by `demo run`, REG ARCH-11) into `sessionStorage`. Views: control state with Kill and Resume; pending actions with grace countdown; stage timeline; decision record (from the `plan.decisions` event, `RunDetail.decisions` and gateway outcomes: entries considered and dropped, repairs built and refused with rule, actions with truthful outcomes); cost; "replay of <model>" for replay runs (REG COMP-04).
**Business justification:** Live Monitoring and Kill Switch bonuses; Demo 10%; Autonomy 30% perception (REG COMP-02).
**Implementation scope:** `server/dashboard.py` (read routes, SSE, control routes, Host-check router dependency), `server/static/{index.html,app.js,app.css}`.
**Explicit non-goals:** No auth for read routes beyond loopback and Host check; no charts; no CDN assets; no CLI monitoring (WP-P1b).
**Expected files and modules:** `src/contextproof_agent/server/dashboard.py`, `server/static/index.html`, `server/static/app.js`, `server/static/app.css`, `tests/unit/server/test_dashboard.py`, `tests/unit/server/test_control_api.py`, `tests/security/test_sec_13_control_api.py`.
**Input/output contracts:** API §4 shapes (`RunSummary`, `RunDetail`, `ControlState`, `AuditEvent`), envelope `{data, error, meta}`, error codes `UNAUTHORIZED`, `NOT_FOUND`, `VALIDATION_ERROR`, `HOST_NOT_ALLOWED`.
**Security requirements:** T13 (Bearer token, constant-time, disabled without a strong token, Host check, no CORS headers); T04 (untrusted strings via `textContent`, CSP); T11 (kill route calls `KillSwitch.engage`).
**Acceptance criteria:**
1. Given a request with `Host: evil.example:8787` to `/` or `/api/control`, then 403 `HOST_NOT_ALLOWED` and no state change; the same Host on `POST /webhooks/github` with a valid signature is accepted.
2. Given `POST /api/control/kill` without a token, with a wrong token, or with no configured token, then 401 and the switch stays released.
3. Given a valid token and a pending `open_pull_request` in its grace wait, when kill is posted, then `/api/control` shows `engaged`, the action outcome is `cancelled` and the run is `HALTED`.
4. Given the served HTML, then it contains no inline `<script>` body and no `on*=` attribute, and `app.js` contains no `innerHTML`.
5. Given 300 events, when a client connects to `/api/stream`, then it first receives exactly the last 200.
6. Given a replay run, then the run view shows "replay of <recorded model>" and cost $0.00.
7. Given a demo run, then the decision record shows at least one refused repair with its rule id.

**Tests:**
- Positive: `test_stream_initial_backlog_200` (AC5); `test_runs_pagination_cursor`; `test_api_kill_reaches_pending_write` (AC3); `test_decision_record_view_shows_refusal` (AC7).
- Negative: `test_bad_host_rejected` (AC1, REG SECF-11); `test_sec_13_kill_requires_token` (AC2); `test_reason_too_long_422`.
- Edge: `test_dashboard_no_inline_script` (AC4, REG ARCH-12); `test_csp_header_present`; `test_replay_run_labelled_in_dashboard` (AC6); `test_unknown_run_404`. Manual: open the dashboard during `make demo` and press Kill.

**Required completion evidence:** pytest summary; screenshot of the dashboard mid-run and after Kill (kept for the video and README).
**Definition of done:** Global DoD; page works with no network access to any CDN; skeleton test green.
