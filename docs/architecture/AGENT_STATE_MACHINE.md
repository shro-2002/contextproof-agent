# Agent state machine

Normative for `src/contextproof_agent/runtime/state_machine.py` and `runtime/worker.py`. `JobStore.transition` accepts exactly the transitions of §1.2 and raises `InvalidTransition` for anything else.

## 1. Run states and transitions

### 1.1 States

| Group | States |
|---|---|
| Waiting | `QUEUED`, `RETRY_WAIT` |
| Stages (in pipeline order) | `SNAPSHOTTING`, `EXTRACTING`, `EVIDENCE`, `CLASSIFYING`, `VERIFYING`, `PLANNING`, `ACTING`, `REPORTING` |
| Terminal | `DONE`, `FAILED`, `HALTED`, `SKIPPED`, `SUPERSEDED` |

"Non-terminal" means Waiting plus Stages. "Pre-ACTING" means `QUEUED`, `SNAPSHOTTING` through `PLANNING`, and `RETRY_WAIT` whose `resume_stage` is one of those stages.

### 1.2 Transition table (complete)

| # | From | To | Condition |
|---|---|---|---|
| T1 | `QUEUED` | `SNAPSHOTTING` | Worker picks the job (oldest runnable first) |
| T2 | `SNAPSHOTTING` | `EXTRACTING` | Snapshot checkpoint written |
| T3 | `EXTRACTING` | `SKIPPED` | No instruction path at merge base or head, oversized ones included (§4.6) |
| T4 | `EXTRACTING` | `REPORTING` | `Snapshot.changeset_too_large`: guard already evaluated; degraded (`CHANGESET_TOO_LARGE`). Also when every instruction file is incomplete (§4.6): degraded (`INPUT_TOO_LARGE`) |
| T5 | `EXTRACTING` | `EVIDENCE` | Otherwise |
| T6 | `EVIDENCE` | `PLANNING` | No evaluated entry has `changed=true` evidence or a touched token: no model call, all entries `VALID` with source `deterministic` (§4.1) |
| T7 | `EVIDENCE` | `PLANNING` | Daily or run budget exhausted (guard 4): degraded `BUDGET_EXCEEDED` |
| T8 | `EVIDENCE` | `CLASSIFYING` | Otherwise |
| T9 | `CLASSIFYING` | `VERIFYING` | At least one verdict is `STALE_FACT`, `SUPERSEDED_DECISION` or `POLICY_CONFLICT` |
| T10 | `CLASSIFYING` | `PLANNING` | No such verdict, or degraded (§4.2) |
| T11 | `VERIFYING` | `PLANNING` | Verification checkpoint written (including `failed=true`) |
| T12 | `PLANNING` | `ACTING` | At least one repair proposal, and the PR-head read (§3 guard 2b) matches the trigger |
| T13 | `PLANNING` | `REPORTING` | No repair proposals |
| T14 | `ACTING` | `REPORTING` | All repair proposals have an outcome |
| T15 | `REPORTING` | `DONE` | Comment and status outcomes recorded |
| T16 | any Stage | `RETRY_WAIT` | Retryable error (§5); `resume_stage` := that stage, `next_attempt_at` persisted |
| T17 | `RETRY_WAIT` | the stage in `resume_stage` | `next_attempt_at` reached |
| T18 | any non-terminal | `FAILED` | Permanent error, attempts exhausted, unexpected exception, or run older than 15 minutes |
| T19 | any non-terminal | `HALTED` | Kill switch engaged (boundary guard 1, or `ActionCancelled`/`KillSwitchEngaged` raised inside a stage). `ShutdownCancelled` is excluded: graceful shutdown makes no transition (§6) |
| T20 | any Pre-ACTING state | `SUPERSEDED` | §3 guard 2 |

There is no other transition. `ACTING`, `REPORTING`, and `RETRY_WAIT` resuming one of them, are never superseded: once writes begin the run finishes them. `EXTRACTING` and `PLANNING` are pure and have no retryable errors in practice; T16 still applies to them for uniformity.

### 1.3 Terminal states and attempts

A terminal run is never re-entered. A later delivery with the same `job_key` (LLD §8) is handled by `JobStore.create_or_get`:

| Latest job for the key | Result |
|---|---|
| `DONE`, `SKIPPED`, `SUPERSEDED` | Absorbed: existing job returned, no new job |
| `FAILED`, `HALTED` | New job with `attempt_no = previous + 1` (unique `(job_key, attempt_no)`), unless `attempt_no` would exceed `CPA_MAX_ATTEMPTS_PER_JOB_KEY` (default 5): then absorbed, audited `run.attempt_limit` |
| Non-terminal | Absorbed |

Identity layers (WP-15 ruling, ADR-024). Nothing below can create a second privileged effect, because effects are bounded by action keys, not by deliveries or attempts.

| Layer | Identity | Rule |
|---|---|---|
| Webhook delivery | `X-GitHub-Delivery` (GitHub's Redeliver button **reuses** it) | One `deliveries` row per id; a repeat updates `received_count`/`last_received_at` and points `job_id` at the attempt it resolved to. It never parses or enqueues anything by itself: it is resolved through the job key below |
| Logical job | `job_key` = repo, PR, head sha (LLD §8) | Same key, any delivery: the table above |
| Attempt | `(job_key, attempt_no)` = `job_id` | Created only by the table above or by `contextproof rerun` |
| Action | Create-once keys (attempt-independent) and mutable keys (attempt and content scoped), LLD §8 | Create-once effects never repeat across attempts; mutable effects are last-write-wins |

So a same-id redelivery after `FAILED`/`HALTED` retries (new attempt, 202 `duplicate:false`, new `job_id`); a same-id redelivery while the job is non-terminal, `DONE`, `SKIPPED` or `SUPERSEDED` is a duplicate (202 `duplicate:true`, existing `job_id`).

Historical reruns: `contextproof rerun RUN_ID` accepts only the **latest** attempt of its `job_key` and only if it is `FAILED` or `HALTED` (otherwise exit 1 naming the latest attempt). Redelivering an old delivery for an old head sha resolves to that old `job_key`; a resulting attempt, like a rerun, re-reads the PR head at PLANNING -> ACTING (§3 guard 2b) and ends `SUPERSEDED` with no writes if the PR has moved on. Supersession, not the CLI, is what protects against acting on stale heads.

`contextproof rerun RUN_ID` creates the next attempt for a `FAILED` or `HALTED` run through the same function (API_CONTRACTS §5). Create-once actions (`create_repair_branch`, `open_pull_request`) have attempt-independent keys, so an earlier attempt's branch or repair PR is skipped as a duplicate and covered by reconciliation (§6). Mutable actions (`upsert_comment`, `set_status`) have keys that include the attempt number and a content id (LLD §8), so a successful rerun overwrites the `error` statuses and comment an earlier failed attempt left.

`HALTED` is terminal by design: releasing the kill switch does **not** resume halted runs (ADR-012). The operator re-triggers with a push, a redelivery or `contextproof rerun`.

## 2. Stages

| Stage | Input (checkpoint read) | Output (checkpoint written) | Privileged? | Timeout | Retryable errors |
|---|---|---|---|---|---|
| SNAPSHOTTING | Trigger | `Snapshot` (merge base, regular blobs only, policy file at default branch tip) | No (reads) | 60 s | `ForgeRetryableError` |
| EXTRACTING | Snapshot | `ExtractOutput`: entries (merge base and head), policy rules, guard findings, dangling rules | No | 60 s (CPU work runs in a worker thread so the event loop, watcher and kill switch stay responsive; ruling 2026-11-29) | none (pure) |
| EVIDENCE | Snapshot, entries | `EvidenceBundle` (cap applied) | No | 60 s | `ForgeRetryableError` |
| CLASSIFYING | entries, evidence, snapshot | `ClassifyStageOutput` (batches of at most 12 entries) | No | 120 s per call | `ModelRetryableError` |
| VERIFYING | flagged verdicts | `VerifyStageOutput` (independent labels) | No | 120 s per call | `ModelRetryableError` |
| PLANNING | all of the above | `PlanOutput`: final verdicts, code-built repairs, validations, **repair proposals only** (`create_repair_branch`, `open_pull_request`) | No | 10 s | none (pure) |
| ACTING | repair proposals | outcomes for repair actions | **Yes** | 20 s per call | `ForgeRetryableError` |
| REPORTING | final verdicts, ACTING outcomes, guard findings | composes and executes `upsert_comment` and `set_status` x2; their outcomes | **Yes** | 20 s per call | `ForgeRetryableError` |

PLANNING never builds the comment or statuses; REPORTING builds them from final verdicts and ACTING outcomes, so the comment can link the repair PR (LLD §11).

Whole-run wall clock limit: 15 minutes from `jobs.started_at` (set by the attempt's first T1 transition to SNAPSHOTTING; time spent `QUEUED`, for example while the kill switch is engaged, does not count), then `FAILED` with `RUN_TIMEOUT`. Time in `RETRY_WAIT` does count.

## 3. Guards checked at every stage boundary (in order)

1. Kill switch engaged -> `HALTED` (audit `run.halted`).
2. Supersession, Pre-ACTING only:
   a. Another job for the same `(repo, pr_number)` has a different `head_sha`, a later `created_at`, and a state not in {`FAILED`, `HALTED`, `SKIPPED`, `SUPERSEDED`} -> `SUPERSEDED`. Checked at every boundary before ACTING, so superseded runs stop spending.
   b. At the PLANNING -> ACTING boundary only: read the PR head once (`ForgePort.get_pr_head_sha`); if it differs from `trigger.head_sha` -> `SUPERSEDED`. This catches late or redelivered events for an old head.
3. More than 15 minutes since `jobs.started_at` -> `FAILED` (`RUN_TIMEOUT`). Not checked for `QUEUED` jobs.
4. Before CLASSIFYING: daily or run budget exhausted -> skip model stages, PLANNING degraded (T7).

## 4. No-model and degraded paths

### 4.1 Nothing changed (T6)

If no evaluated entry has `changed=true` evidence and none has a `FILE_TOUCHED` token with value `touched:*`, the model is not called. Every evaluated entry gets `VALID`, source `deterministic`, reason `NO_CHANGED_EVIDENCE`. This is completed analysis (`contextproof/memory=success`).

### 4.2 Classifier unavailable

If CLASSIFYING cannot produce verdicts (`BudgetExceeded` -> `BUDGET_EXCEEDED`; `ModelRefusal` after fallback -> `MODEL_REFUSED`; `ModelSchemaError` after its one repeat -> `SCHEMA_INVALID`; `ReplayMiss`, `ModelPermanentError` or exhausted retries -> `MODEL_UNAVAILABLE`):

- every evaluated entry gets `INSUFFICIENT_EVIDENCE` with that reason code, except the next rule;
- an entry for which `deterministic_repair(entry)` exists (LLD §6.1: unprotected, non-normative, not edited in the PR, its deterministic stale set (LLD §5.5) non-empty and every token in it replaceable under the assertion rule of LLD §5.4, R2 to R10 pass) gets `STALE_FACT`, source `deterministic`, reason `DETERMINISTIC_REPAIR`, and that repair. `FILE_TOUCHED` rows never block this rule. Model outages therefore still produce substitution repairs;
- `DETERMINISTIC_PATH_MISSING` entries get a comment note, never an edit;
- `contextproof/memory=error` ("model unavailable: <reason>"), even when a deterministic repair PR is opened, because analysis did not complete.

### 4.3 Verifier unavailable or disagreeing

Model-sourced labels need verifier agreement. Rule: **no verifier, no model-sourced repair**.

- Verifier answered with a different label: the entry is `INSUFFICIENT_EVIDENCE` (`VERIFIER_DISAGREED`), no repair (LLD §7).
- VERIFYING failed (`failed=true`): every model-flagged entry is downgraded the same way, except that the deterministic rule of §4.2 applies to them, so rename-only repairs survive a verifier outage. `contextproof/memory=error` as in §4.2.

### 4.4 Oversized change set (T4)

More than 3,000 changed files: SNAPSHOTTING still reads instruction files at merge base and head (they come from the tree, not from the changed-file list) and sets `changeset_too_large`. EXTRACTING evaluates the policy guard as usual, then the run goes to REPORTING: `policy-guard` carries the guard result, `contextproof/memory=error` ("change set too large to analyse"), and the comment says so.

### 4.6 Incomplete instruction input (LLD §2.2)

An instruction file over 200 KB, refused by the forge (over 1 MB) or beyond the 20-file limit makes the analysis incomplete. EXTRACTING still evaluates the guard on everything it can read. If at least one complete instruction file exists the run continues normally, but `contextproof/memory=error` ("instruction input too large to analyse: <path>") and no entry of an incomplete file is repaired. If every instruction file is incomplete, the run goes EXTRACTING -> REPORTING (T4, degraded `INPUT_TOO_LARGE`). `policy-guard` is `failure` on any proven guard finding, else `error` when a protected rule's file is incomplete. Oversized input is never `SKIPPED` and never `success`.

### 4.5 Failed runs

On `FAILED`, the worker makes a best-effort `set_status(error)` on both contexts through the gateway (subject to caps; outcome audited; a failure here is logged and ignored). These writes carry their own content id, so they execute even if REPORTING had already written `success` for a context in the same attempt; the `set_status` cap of 4 covers both. A later successful attempt overwrites them (LLD §8, `test_rerun_after_failed_overwrites_error_statuses`). Not on `HALTED`: the engaged switch blocks writes. Rule (LLD §11): `success` is set only when analysis completed.

## 5. Retry policy (`runtime/retry.py`)

- Applies only to errors classified retryable.
- Max attempts per stage: 3 (initial + 2 retries).
- Delay: `min(60, 2 * 4**(attempt-1)) * uniform(0.8, 1.2)` seconds -> about 2 s, 8 s.
- `Retry-After` honoured if <= 120 s; if larger, the stage fails permanently with `RATE_LIMITED_LONG`.
- During RETRY_WAIT the job's `next_attempt_at` and `resume_stage` are persisted; a restart does not lose the wait.
- Model output truncated (`stop_reason == "max_tokens"`): not a retry of the same request. The classify or verify step re-sends that batch split in two halves (MODEL_PROVIDER_INTERFACE §5.1); a single-entry batch that still truncates gives that entry `INSUFFICIENT_EVIDENCE` (`SCHEMA_INVALID`).
- Other schema failures get exactly one repeat of the identical request, then the degraded path.

## 6. Startup and recovery (`runtime/worker.py`)

- One worker coroutine processes one job at a time (serial; ADR-014). There are no leases or heartbeats: the process is the only worker.
- Pick: the oldest job (`created_at`) whose state is `QUEUED`, or `RETRY_WAIT` with `next_attempt_at <= now`.
- On startup: every non-terminal job is runnable from its last completed stage checkpoint (`stage_results`); a job found in a Stage state re-enters that stage. Startup re-reads the kill switch; if engaged, the worker does not pick jobs.
- Partial ACTING or REPORTING recovery: actions with status `executed` or `executed_before_cancel` are skipped via idempotency key. An action row in `attempted`, `cancel_requested` or `cancel_outcome_unknown`, **or any row with `sent=1` that is not executed (including `failed` after a timeout following dispatch)**, is reconciled (read-only) before anything is re-executed (ADR-023). "Re-execute" below means: close the old dispatch as `failed` with detail `RECONCILED_NO_EFFECT` (one `action.outcome`), then retake the row with `sent=0`. A read failure records `cancel_outcome_unknown` and does not re-execute:

| Action | Reconciliation read | Effect present -> | Effect absent -> |
|---|---|---|---|
| `create_repair_branch` | `get_ref_sha(branch)`; `get_commit(sha)` for parents; `compare_paths(base_sha, sha)`; `read_file(path, ref=sha)` per planned path (ruling 2026-11-28, replaces the tree-sha comparison, which ForgePort cannot compute) | `executed` only if **all** hold: the commit has exactly one parent and it is `base_sha`; `compare_paths` succeeded (not truncated) and its path set equals the planned `files` key set exactly, with every status `modified` (no add, remove or rename); every planned path's content at the commit equals the planned content byte for byte. Anything else, including a read failure after the ref exists, -> `FAILED` (`BRANCH_CONFLICT`), no overwrite, no PR | re-execute |
| `open_pull_request` | `find_open_pr_by_head(branch)` | `executed` | re-execute |
| `upsert_comment` | `find_comment_by_marker` and compare of the content id (body without its footer line, LLD §8) | `executed` if content ids equal | re-execute (upsert is safe) |
| `set_status` | `get_status(sha, context)` | `executed` if state and description equal | re-execute (last write wins) |

The same per-action reconciliation runs immediately after a cancellation that arrived after the request was sent, even while halting (API_CONTRACTS §3.1 step 8).

Graceful shutdown (Ctrl-C, SIGTERM): the worker stops picking jobs, then cancels in-flight children with the shutdown reason (`InFlightRegistry.cancel_all_for_shutdown()`, which does not touch `control_state` or its generation). Awaiters receive `ShutdownCancelled` (a subclass of `ActionCancelled`); the gateway records the truthful outcome (`cancelled`, or `cancel_requested` then reconciliation) and re-raises it; the worker checks `ShutdownCancelled` **before** `ActionCancelled`/`KillSwitchEngaged`, makes **no** state transition (the job stays in its stage, non-terminal), audits `system.stopped` and exits. On restart the job re-enters its stage and reconciles actions as above. Shutdown never produces `HALTED`.

## 7. Kill switch interaction (security/KILL_SWITCH_DESIGN.md)

- Boundary guard 1 stops new stages.
- The gateway re-reads the kill state immediately before each privileged call (first check and again after the grace wait).
- Every cancellable call (forge write, model call, slow git subprocess) runs as a **child task** through `InFlightRegistry.run(kind, coro)` (COMPONENT_DESIGN C10). Engaging the switch cancels registered children only; the worker task is never cancelled. Awaiting a cancelled child raises the domain error `ActionCancelled` in the worker, which records the truthful outcome and transitions the run to `HALTED` (T19).
- `control_state.generation` makes cancellation idempotent per engagement: the in-process `engage()` and the 250 ms watcher both call `cancel_all(generation)`, and only the first call for a generation cancels anything (ADR-017, ADR-019).

## 8. Audit events emitted by the state machine

`run.created`, `run.stage_started`, `run.stage_completed`, `run.stage_failed`, `run.retry_scheduled`, `run.degraded`, `run.superseded`, `run.halted`, `run.failed`, `run.done`, `run.skipped`, `run.recovered`.
Each carries `{run_id, stage, attempt, attempt_no, reason_code?, duration_ms?}`.

## 9. Idempotency summary

| Duplicate | Handling |
|---|---|
| Same `X-GitHub-Delivery` redelivered | Resolved through the job key (§1.3): latest attempt `FAILED`/`HALTED` -> next attempt (202 `duplicate:false`, attempt limit applies); otherwise 202 `duplicate:true`, no new job. Never a second `deliveries` row |
| Different delivery, same `job_key` | §1.3: absorbed, or a new attempt after `FAILED`/`HALTED` |
| Crash mid-ACTING or mid-REPORTING | Per-action idempotency keys plus reconciliation (§6) |
| Second run for the same PR at a new head sha | New run. If an open repair PR for this source PR already exists (head prefix `contextproof/repair/pr-<n>-`), no second one is opened: the repair proposals get `skipped_duplicate` with detail `EXISTING_REPAIR_PR` and the comment links the existing PR (LLD §8). The single summary comment (marker `<!-- contextproof:summary -->`) is updated in place. Stale earlier repair PRs are left for humans. |
| PR opened by the agent itself (head ref starts `contextproof/`) | Ignored at ingress (204); gateway also refuses `open_pull_request` for such a trigger (API_CONTRACTS §3.2) |
