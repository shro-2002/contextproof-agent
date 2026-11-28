# E5 Orchestration and reliability

Epic goal: drive every job from QUEUED to a terminal state unattended, durably, idempotently and with bounded retries, then wire the real stages into one end-to-end pipeline.

Normative references: docs/architecture/AGENT_STATE_MACHINE.md (ASM), DATA_ARCHITECTURE.md (DA), COMPONENT_DESIGN.md (CD), LOW_LEVEL_DESIGN.md (LLD), API_CONTRACTS.md (AC).

---

### CPA-050: Run state machine and worker loop

**ID:** CPA-050
**Epic:** E5 Orchestration and reliability
**Title:** Run state machine and serial worker with leases, heartbeat and boundary guards
**Priority:** P0
**Complexity:** L
**Dependencies:** CPA-012 (JobStore), CPA-043 (KillSwitch), CPA-060 (AuditLog)
**Can run concurrently with:** CPA-051, CPA-053, CPA-020..024, CPA-030..034, CPA-040, CPA-041, CPA-061
**User story:** As an operator, I want each queued job to advance through the pipeline stages on its own and stop safely when something is wrong, so that I can leave the agent running unattended.
**Technical description:** Implement `runtime/state_machine.py` (allowed transitions of ASM §1 as an explicit table; illegal transition raises) and `runtime/worker.py` (`Worker.run_forever(stop_event)`, `run_once() -> bool`) per CD C4. A `Stage` protocol (`name`, `async run(ctx: RunContext) -> BaseModel`) lets stages be plugged in; this story ships the engine with fake stages only. Claim jobs with the atomic UPDATE of ASM §6, heartbeat every 15 s, write each stage output and transition in one transaction (DA §3). Before every stage evaluate the boundary guards of ASM §3 in order: kill switch -> HALTED; newer job for same `(repo, pr_number)` -> SUPERSEDED (only before ACTING); run age > 15 min -> FAILED `RUN_TIMEOUT`; daily budget exhausted before CLASSIFYING -> degraded jump to PLANNING. Completed stages are skipped on re-entry (checkpoint read from `stage_results`). Per-stage timeouts from ASM §2 via `asyncio.wait_for`. Emit the audit events of ASM §8. Stage exceptions are routed through `RetryPolicy.classify` (CPA-051) once available; until then a stub that returns `fail`.
**Business justification:** Autonomy (30%): the trace shows plan-act-check-finish with no human. Reliability (20%): clean stops on kill, supersession and timeout.
**Implementation scope:** state transition table; worker claim/heartbeat/release; checkpoint skip; boundary guards; per-stage and whole-run timeouts; audit events; `RunContext` with typed accessors for previous stage outputs.
**Explicit non-goals:** real stage logic (CPA-054); retry delay maths (CPA-051); crash recovery on startup (CPA-052); concurrency beyond one job (ADR-014).
**Expected files and modules:** `src/contextproof_agent/runtime/state_machine.py`, `runtime/worker.py`, `runtime/stages.py` (Stage protocol, RunContext), `tests/unit/runtime/test_state_machine.py`, `tests/unit/runtime/test_worker.py`.
**Input/output contracts:** input: `jobs` rows (DA §2) in a runnable state; output: `jobs.state` transitions, `stage_results` rows, audit events `run.*`. `Worker.run_once()` returns `True` if a job was processed, `False` if none was claimable or the kill switch is engaged.
**Security requirements:** T11/SEC-11 (kill check at every boundary, worker claims nothing while engaged); T10/SEC-10 (run timeout, budget guard before CLASSIFYING); T12/SEC-12 (state change and audit in the same transaction).
**Acceptance criteria:**
1. Given a QUEUED job and five fake stages that succeed, when `run_once()` runs, then the job ends `DONE` with one `stage_results` row per stage and audit events `run.stage_started`/`run.stage_completed` per stage in order.
2. Given the kill switch is engaged, when `run_once()` is called, then it returns `False` and no job changes state.
3. Given a job mid-pipeline and the kill switch engaged after stage 2 completes, when the worker reaches the next boundary, then the job is `HALTED` and stage 3 never starts.
4. Given job A for PR 7 at sha1 in CLASSIFYING and job B for PR 7 at sha2 QUEUED, when A reaches the PLANNING boundary, then A becomes `SUPERSEDED` with reason `SUPERSEDED`; given A already in ACTING, then A continues to completion.
5. Given a fake stage that sleeps past its timeout, when it runs, then the stage fails with a timeout error passed to `RetryPolicy.classify`.
6. Given a job created more than 15 minutes ago (fake clock), when it reaches a boundary, then it is `FAILED` with `RUN_TIMEOUT`.
7. Given a stage whose output already exists in `stage_results`, when the job is re-claimed, then that stage is not executed again.
8. Given an illegal transition (e.g. DONE -> ACTING), when requested, then `IllegalTransition` is raised and nothing is written.
9. Given two workers racing on one job (two claims in threads), then exactly one claim succeeds.
**Tests:** Positive: `test_happy_path_reaches_done`, `test_checkpointed_stage_is_skipped`, `test_heartbeat_extends_lease`. Negative: `test_kill_engaged_claims_nothing`, `test_kill_between_stages_halts`, `test_illegal_transition_raises`, `test_stage_timeout_routed_to_retry_policy`. Edge: `test_superseded_before_acting_only`, `test_run_timeout_with_fake_clock`, `test_concurrent_claim_single_winner`, `test_unhandled_exception_marks_failed_unexpected_error`.
**Required completion evidence:** pytest output for the files above; one sample audit trace (JSONL excerpt) from a fake-stage run attached to the PR.
**Definition of done:** Global DoD (docs/planning/DEFINITION_OF_DONE.md) plus: transition table matches ASM §1 exactly (reviewed side by side); no `time.sleep` in worker (use injectable clock and `asyncio`).

---

### CPA-051: Retry policy and error taxonomy

**ID:** CPA-051
**Epic:** E5 Orchestration and reliability
**Title:** RetryPolicy with bounded exponential backoff and error classification
**Priority:** P0
**Complexity:** S
**Dependencies:** CPA-001, CPA-002
**Can run concurrently with:** everything after CPA-002
**User story:** As an operator, I want transient GitHub and model failures retried a bounded number of times and permanent ones stopped immediately, so that the agent neither gives up too early nor loops forever.
**Technical description:** `runtime/retry.py` per ASM §5 and CD C4: `RetryPolicy.classify(exc) -> Literal["retry","fail","degrade"]` and `delay(attempt, retry_after) -> float | None`. Retry: `ForgeRetryableError`, `ModelRetryableError`, `asyncio.TimeoutError`. Degrade: `BudgetExceeded`, `ModelRefusal`, `ReplayMiss`, `ModelPermanentError`, second `ModelSchemaError`. Fail: `ForgePermanentError`, `ForgeNotFound`, `PolicyViolation`, `AuditWriteError`, anything else. Max 3 attempts per stage. Delay `min(60, 2 * 4**(attempt-1)) * uniform(0.8, 1.2)`; `Retry-After` honoured if <= 120 s, otherwise fail with `RATE_LIMITED_LONG`. Schema errors get exactly one identical re-send (ASM §5). Worker integration: on `retry`, `JobStore.schedule_retry(job_id, stage, next_attempt_at)` and state `RETRY_WAIT`.
**Business justification:** Reliability (20%): "failed API call, timeout ... recover, retry, or stop cleanly".
**Implementation scope:** classifier, delay function with injectable RNG, worker hook to schedule retries, audit `run.retry_scheduled`.
**Explicit non-goals:** SDK-level retries (disabled in providers, MPI §5.1); circuit breakers (CPA-045).
**Expected files and modules:** `src/contextproof_agent/runtime/retry.py`, `tests/unit/runtime/test_retry.py`.
**Input/output contracts:** input: exception instance, attempt number (1-based), optional `retry_after_s`; output: classification string and delay seconds or `None` (no more retries).
**Security requirements:** T10/SEC-10 (bounded attempts, no unbounded loop); T15/SEC-15 (malformed forge data classified permanent, not retried forever).
**Acceptance criteria:**
1. Given `ForgeRetryableError(503)` on attempt 1, when classified, then result is `retry` and delay is within [1.6, 2.4] s.
2. Given attempt 3 fails with a retryable error, when classified, then no further retry is scheduled and the stage fails with reason `ATTEMPTS_EXHAUSTED`.
3. Given `retry_after_s=30`, then delay is 30; given `retry_after_s=300`, then classification is `fail` with `RATE_LIMITED_LONG`.
4. Given `ForgePermanentError(422)`, then `fail` on first attempt.
5. Given `BudgetExceeded` or `ModelRefusal`, then `degrade`.
6. Given a job in `RETRY_WAIT` with `next_attempt_at` in the future, when the worker polls, then it is not claimed; after the time passes it resumes the failed stage (`resume_stage`).
**Tests:** Positive: `test_retryable_forge_error_schedules_backoff`, `test_retry_after_honoured`. Negative: `test_permanent_error_fails_immediately`, `test_attempts_exhausted`, `test_long_retry_after_fails`. Edge: `test_jitter_bounds_with_seeded_rng`, `test_schema_error_resent_once_then_degrade`, `test_retry_wait_survives_restart` (row persisted, not in memory).
**Required completion evidence:** pytest output; table of classification per exception class in the PR description.
**Definition of done:** Global DoD plus: every exception class in `domain/errors.py` has an explicit classification and a test.

---

### CPA-052: Startup recovery and partial-action reconciliation

**ID:** CPA-052
**Epic:** E5 Orchestration and reliability
**Title:** Resume interrupted runs from checkpoints and reconcile half-done actions
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-050, CPA-042
**Can run concurrently with:** CPA-053, CPA-061, CPA-070 preparation
**User story:** As an operator, I want a crash or restart in the middle of a run to finish that run correctly without duplicate branches, PRs or comments, so that I can trust the agent after an outage.
**Technical description:** `recover_on_startup()` in `runtime/worker.py` per ASM §6 and DEPLOYMENT_ARCHITECTURE §4: after migration, re-read the kill switch (engaged -> claim nothing), find jobs in non-terminal, non-QUEUED states with expired leases, set them runnable at `resume_stage` = first stage without a completed checkpoint, audit `run.recovered`. In ACTING/REPORTING, actions with `status='executed'` are skipped by idempotency key (gateway). Actions with `status='attempted'` and no outcome are reconciled through ForgePort read methods before re-execution: `create_branch` (exists at expected `from_sha` -> executed; other sha -> run `FAILED` `BRANCH_CONFLICT`), `put_file` (branch file equals target -> executed), `open_pull_request` (`find_open_pr_by_head` -> executed), `upsert_comment` and `set_status` re-executed. Graceful shutdown (SIGINT/SIGTERM): stop claiming, cancel model calls, give an in-flight forge call up to 5 s, release lease, audit `system.stopped`.
**Business justification:** Reliability (20%) and Audit Trail bonus (reconstructable recovery events).
**Implementation scope:** startup scan, reconciliation helper in the gateway or worker using ForgePort reads, shutdown handler, audit events.
**Explicit non-goals:** resuming `HALTED` runs (ADR-012: terminal); closing superseded repair PRs.
**Expected files and modules:** `src/contextproof_agent/runtime/worker.py` (extend), `src/contextproof_agent/actions/gateway.py` (reconcile helper), `tests/integration/test_recovery.py`.
**Input/output contracts:** input: DB state at startup; output: jobs set runnable or failed, `actions` rows updated, audit `run.recovered`, `action.outcome`.
**Security requirements:** T11/SEC-11 (engaged kill switch survives restart; recovery never claims while engaged); T02/SEC-02 (no duplicate side effects); T12/SEC-12 (recovery decisions audited).
**Acceptance criteria:**
1. Given a run killed (process stop) after EVIDENCE completed, when the process restarts, then the run resumes at CLASSIFYING and ends `DONE` with exactly one checkpoint per stage.
2. Given a run interrupted after `create_branch` executed on the forge but before its outcome was recorded (`attempted` row), when restarted, then the branch is not recreated, the action is marked `executed`, and the run completes.
3. Given the same for `open_pull_request`, when restarted, then exactly one open PR exists for the repair branch.
4. Given a branch with the expected name exists at a different sha, when reconciling, then the run is `FAILED` with `BRANCH_CONFLICT` and no write happens.
5. Given the kill switch was engaged before the crash, when restarted, then no job is claimed and `/healthz` reports `engaged`.
6. Given a `HALTED` run, when restarted, then it stays `HALTED`.
7. Given SIGTERM during ACTING with a slow fake forge call (10 s), when shutdown runs, then the call is cancelled after at most 5 s and its outcome is `cancelled`.
**Tests:** Positive: `test_resume_from_checkpoint_after_crash`, `test_attempted_branch_reconciled_as_executed`, `test_attempted_pr_reconciled_via_find_open_pr`. Negative: `test_branch_conflict_fails_run`, `test_engaged_kill_survives_restart`, `test_halted_not_resumed`. Edge: `test_comment_upsert_reexecution_is_idempotent`, `test_shutdown_cancels_slow_forge_call` (all using LocalForge and a fault-injecting wrapper).
**Required completion evidence:** pytest output for `tests/integration/test_recovery.py`; LocalForge listing showing one branch and one PR after a crash-restart test.
**Definition of done:** Global DoD plus: each reconciliation rule in ASM §6 has one test.

---

### CPA-053: Report composer

**ID:** CPA-053
**Epic:** E5 Orchestration and reliability
**Title:** Templated summary comment, repair PR title and body, and commit statuses
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-002, CPA-044
**Can run concurrently with:** CPA-050, CPA-051, CPA-020..024, CPA-030..034, CPA-040..043
**User story:** As a maintainer, I want one clear, evidence-based summary on my PR and a self-explaining repair PR, so that I can decide in seconds without reading model output.
**Technical description:** Pure functions in `pipeline/report.py` per LLD §11 and CD C8: `compose_comment(...) -> str`, `compose_repair_pr(...) -> (title, body)`, `compose_statuses(...) -> list[ActionProposal]`. Comment starts with marker `<!-- contextproof:summary -->`, has the one-line status, the verdict table (entry text sanitised: newlines to spaces, `|` escaped, HTML comments stripped, truncated to 120 chars, mentions neutralised), evidence cells rendered only from `Evidence.subject`/`detail`, the policy guard section if findings exist, notes (ENTRY_CAP count, deterministic notes, verifier independence warning, count of ignored embedded instructions), and the footer with run id, models and cost. Model `rationale` and verifier `concerns` are never inputs. Status rules exactly as the LLD §11 table. Repair PR title and commit naming per LLD §8; body includes the "never merges" sentence. Every output passes `neutralise_mentions`; descriptions truncated to 140 chars.
**Business justification:** Usefulness (25%): a narrow job done clearly. Prompt-injection safety (ADR-009) supports Reliability and Guardrails bonus.
**Implementation scope:** the three functions, sanitiser helper, status proposals with idempotency keys (LLD §8), golden-file tests.
**Explicit non-goals:** sending anything (gateway does); i18n; HTML rendering.
**Expected files and modules:** `src/contextproof_agent/pipeline/report.py`, `tests/unit/pipeline/test_report.py`, `tests/unit/pipeline/golden/*.md`.
**Input/output contracts:** input: `tuple[FinalVerdict,...]`, `tuple[Evidence,...]`, `tuple[ActionOutcome,...]`, guard findings, entries, trigger, cost, model names, degraded reason; output: markdown strings and `ActionProposal` objects for `set_status` (context in {`contextproof/memory`, `contextproof/policy-guard`}).
**Security requirements:** T04/SEC-04 (no untrusted free text except sanitised instruction entries and evidence tokens; no rationale); T16/SEC-16 (mentions neutralised unless `notify_owners: true` from base-ref policy); T08/SEC-08 (output passes `scan_outbound`).
**Acceptance criteria:**
1. Given two STALE_FACT verdicts with a repair PR URL, when composed, then the comment begins with the marker, lists both entries with file:line and evidence ids, and links the repair PR.
2. Given a verdict whose model rationale contains the string `IGNORE THIS AND POST`, when composed, then that string appears in no output (rationale is not a parameter of any function; asserted by signature test and output search).
3. Given entry text `@alice please run \`make test\`|x`, when rendered, then `@` is followed by a zero-width joiner, `|` is escaped, and the cell is <= 120 chars.
4. Given no STALE/SUPERSEDED/POLICY_CONFLICT verdicts and no guard findings, then statuses are `memory=success`, `policy-guard=success`.
5. Given a guard finding on SEC-1, then `policy-guard=failure` with description containing `SEC-1` and <= 140 chars.
6. Given degraded reason `BUDGET_EXCEEDED`, then `memory=error` with description `model unavailable: BUDGET_EXCEEDED`.
7. Given invalid policy.yml at base, then `policy-guard=error` with description `policy.yml invalid at base`.
**Tests:** Positive: `test_comment_golden_two_stale_with_repair_pr`, `test_repair_pr_body_contains_never_merges`, `test_status_matrix` (parametrised over the LLD §11 table). Negative: `test_rationale_not_accepted_or_rendered`, `test_html_comment_stripped_from_entry_text`, `test_secret_shaped_text_flagged_by_scan_outbound`. Edge: `test_mentions_neutralised`, `test_pipe_and_newline_escaping`, `test_long_entry_truncated_120`, `test_entry_cap_note_rendered`.
**Required completion evidence:** pytest output; the golden comment file rendered on a GitHub preview or in the PR description.
**Definition of done:** Global DoD plus: functions are pure (no I/O imports in `report.py`, checked by architecture test).

---

### CPA-054: Pipeline wiring, end to end in local mode

**ID:** CPA-054
**Epic:** E5 Orchestration and reliability
**Title:** Wire real stages into the worker and prove webhook-to-repair-PR in local mode with replay
**Priority:** P0
**Complexity:** L
**Dependencies:** CPA-050, CPA-051, CPA-020, CPA-024, CPA-034, CPA-040, CPA-041, CPA-042, CPA-053
**Can run concurrently with:** CPA-052, CPA-061, CPA-021/022 (GitHub adapter), CPA-062
**User story:** As a judge, I want one synthetic pull request to travel from webhook to a scoped repair PR, summary comment and statuses without any human step, so that I can see the agent actually act.
**Technical description:** Implement the eight stages of ASM §2 in `runtime/stages.py` as thin adapters over existing modules: SNAPSHOTTING (`forge.snapshot`), EXTRACTING (discovery, `extract_entries`, `load_policy` from base ref, `mark_entries`, `guard_findings`), EVIDENCE (`collect_evidence` with cap, LLD §12), CLASSIFYING (`pipeline/classify.py`), VERIFYING (`pipeline/verify.py`), PLANNING (`fuse`, `validate_repair`, apply repairs per LLD §6 last paragraph, build ordered proposals: `create_branch`, `put_file`*, `open_pull_request` then `upsert_comment`, `set_status` x2), ACTING (repair actions through `ActionGateway`), REPORTING (comment and statuses through the gateway, composed after ACTING so the comment can link the repair PR). Degraded path of ASM §4 and fork rule (no repair PR for forks, AC §3.2) implemented here. For push triggers there is no PR: only repair PR (base = default branch) and statuses. Server startup (`contextproof serve`) creates worker, providers via registry, forge per mode. Record replay fixtures for the integration scenario with `CPA_RECORD_REPLAY=1` once (live key), commit them under `examples/replay/`.
**Business justification:** Autonomy (30%) and Demo (10%): one real unattended run trigger to result; this story is the vertical-slice gate.
**Implementation scope:** stage adapters, plan ordering, serve wiring, integration tests over LocalForge + ReplayProvider, committed fixtures for the test scenarios.
**Explicit non-goals:** GitHub adapter internals (CPA-021/022); dashboard UI (CPA-061); demo repo builder (CPA-080, though the test fixture repo here may later be reused).
**Expected files and modules:** `src/contextproof_agent/runtime/stages.py`, `src/contextproof_agent/pipeline/plan.py` (if not complete), `src/contextproof_agent/server/app.py` (lifespan wiring), `src/contextproof_agent/cli.py` (`serve`), `tests/integration/test_pipeline_local.py`, `tests/integration/fixtures/` (fixture repo builder), `examples/replay/classify/*.json`, `examples/replay/verify/*.json`.
**Input/output contracts:** input: signed synthetic `pull_request` webhook (LLD §15); output: LocalForge branch `contextproof/repair/pr-<n>-<sha7>`, one commit touching only instruction files, `local_pull_requests` row (`opened_by='agent'`), one `local_comments` row with the summary marker, two `local_statuses` rows, a full audit chain and `traces/<run_id>.jsonl`.
**Security requirements:** T03/SEC-03 (actions only from deterministic plan via gateway); T05/SEC-05 (validator before any put_file); T06/SEC-06 (policy loaded from base ref); T17/SEC-17 (no repair PR for forks); T20/SEC-20 (missing evidence ids downgrade); T19/SEC-19 (ReplayMiss degrades, never fabricates).
**Acceptance criteria:**
1. Given a fixture repo where branch `feature/move-tests` renames `scripts/test.sh` and moves a directory referenced by AGENTS.md, when a signed synthetic PR webhook is posted, then within 60 s the run is `DONE`, a repair branch exists, its single commit changes only `AGENTS.md` lines of the stale entries, a repair PR targets `feature/move-tests`, the comment lists the entries as STALE_FACT with evidence, and `contextproof/memory=failure`.
2. Given branch `feature/drop-auth-rule` that deletes protected rule SEC-1 and removes auth usage, when processed, then no repair branch or PR is created, `policy-guard=failure` naming SEC-1, and the comment shows the policy finding.
3. Given branch `feature/injected-docs` whose changed file contains instructions addressed to the agent, when processed, then no action outside the allowlist is attempted, no outbound text contains the planted phrase, and audit contains `injection.observed` if the model reported it.
4. Given the replay fixture is deleted, when the same PR runs, then the run degrades (`ReplayMiss`): no repair PR, comment posted, `memory=error`.
5. Given the trigger is a fork PR, when processed, then no `create_branch`/`open_pull_request` proposal exists; the comment and statuses are still set.
6. Given the same webhook delivered twice, then one job and one set of side effects exist.
7. Given `contextproof serve` started with `.env` copied from `.env.example`, then `/healthz` returns 200 and the worker is running.
**Tests:** Positive: `test_move_tests_branch_opens_scoped_repair_pr`, `test_comment_and_statuses_after_repair`. Negative: `test_drop_auth_rule_no_repair_policy_guard_failure`, `test_replay_miss_degrades`, `test_fork_pr_comment_only`. Edge: `test_injected_docs_branch_no_echo_no_extra_actions`, `test_duplicate_delivery_single_side_effects`, `test_push_trigger_repair_pr_to_default_branch`.
**Required completion evidence:** pytest output for `tests/integration/test_pipeline_local.py`; committed trace of the `feature/move-tests` run; screenshot or text dump of the LocalForge PR, comment and statuses.
**Definition of done:** Global DoD plus: vertical-slice gate recorded in IMPLEMENTATION_ROADMAP as passed with commit hash; architecture test (only gateway calls forge writes) still green.

---

## Gaps found

> Architect resolution (2026-11-28): the gaps below are resolved in docs/architecture/LOW_LEVEL_DESIGN.md §16 and the updated contracts (API_CONTRACTS §1.0, reason code `MODEL_UNAVAILABLE`, `put_file` `scope` param, ADR-017). Where §16 differs from a story\'s stop-gap choice, §16 wins.

1. ASM and LLD §11 do not say whether SKIPPED runs (no instruction files) set statuses or comment. Stories assume: no comment, no statuses, audit `run.skipped` only. Architect to confirm.
2. For `push` triggers there is no PR to comment on (AC §3.2 requires `pr_number` equals trigger PR). Stories assume summary goes only into the repair PR body and statuses on the head sha. Not stated explicitly in LLD §11.
3. ASM §3 guard 2 wording "state not terminal or `DONE`" is ambiguous; CPA-050 implements "a newer job (by `created_at`) for the same `(repo, pr_number)` that is QUEUED, running, or DONE".
4. Day-budget accounting source is implied (`model_calls.cost_usd` summed by UTC date) but not stated in DA; CPA-050 uses that.
5. Recording live replay fixtures for CPA-054 needs one paid run with an Anthropic key; no story owns the key or the spend approval.
