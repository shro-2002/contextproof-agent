# Agent state machine

Normative for `src/contextproof_agent/runtime/state_machine.py` and `runtime/worker.py`.

## 1. Run states

```mermaid
stateDiagram-v2
  [*] --> QUEUED: delivery accepted, job created
  QUEUED --> SNAPSHOTTING: worker claims lease
  SNAPSHOTTING --> EXTRACTING
  EXTRACTING --> SKIPPED: no instruction files at base or head
  EXTRACTING --> EVIDENCE
  EVIDENCE --> CLASSIFYING
  CLASSIFYING --> VERIFYING
  CLASSIFYING --> PLANNING: degraded (budget, refusal, schema failure after 1 repair attempt)
  VERIFYING --> PLANNING
  PLANNING --> ACTING
  ACTING --> REPORTING
  REPORTING --> DONE
  SNAPSHOTTING --> RETRY_WAIT: retryable error
  CLASSIFYING --> RETRY_WAIT
  VERIFYING --> RETRY_WAIT
  ACTING --> RETRY_WAIT
  REPORTING --> RETRY_WAIT
  RETRY_WAIT --> SNAPSHOTTING: backoff elapsed (resumes failed stage)
  SNAPSHOTTING --> FAILED: permanent error or attempts exhausted
  ACTING --> FAILED
  QUEUED --> SUPERSEDED: newer head_sha queued for same PR
  CLASSIFYING --> SUPERSEDED
  PLANNING --> SUPERSEDED
  note right of RETRY_WAIT: RETRY_WAIT returns to whichever stage failed
  state "any non-terminal" as ANY
  ANY --> HALTED: kill switch engaged (checked at every boundary and inside gateway)
  DONE --> [*]
  FAILED --> [*]
  HALTED --> [*]
  SKIPPED --> [*]
  SUPERSEDED --> [*]
```

Terminal states: `DONE`, `FAILED`, `HALTED`, `SKIPPED`, `SUPERSEDED`. A terminal run is never re-entered. A new delivery (new head sha) creates a new run.

`HALTED` is terminal by design: releasing the kill switch does **not** resume halted runs. The operator decides; the next push or synchronize re-triggers naturally. This is the fail-safe choice.

## 2. Stages

| Stage | Input (checkpoint read) | Output (checkpoint written) | Privileged? | Timeout | Retryable errors |
|---|---|---|---|---|---|
| SNAPSHOTTING | Trigger | Snapshot | No (reads only) | 60 s | ForgeRetryableError |
| EXTRACTING | Snapshot | entries (base and head), policy rules, policy-guard findings | No | 10 s | none (pure) |
| EVIDENCE | Snapshot, entries | evidence list, evaluated entry set (cap applied) | No | 60 s | ForgeRetryableError (tree/file reads) |
| CLASSIFYING | entries, evidence, snapshot | verdicts + usage | No | 120 s per call | ModelRetryableError |
| VERIFYING | verdicts (non-VALID or with repair) | verification results + usage | No | 120 s | ModelRetryableError |
| PLANNING | all of the above | final verdicts, repair validations, action proposals (ordered) | No | 10 s | none (pure) |
| ACTING | action proposals | action outcomes for repair actions (branch, files, PR) | **Yes** | 20 s per call | ForgeRetryableError |
| REPORTING | final verdicts, outcomes | outcomes for comment and statuses | **Yes** | 20 s per call | ForgeRetryableError |

Whole-run wall clock limit: 15 minutes, then `FAILED` with `RUN_TIMEOUT`.

## 3. Guards checked at every stage boundary (in order)

1. Kill switch engaged -> `HALTED` (audit `run.halted`).
2. A newer job exists for the same `(repo, pr_number)` with state not terminal or `DONE` -> `SUPERSEDED` (only before ACTING; once ACTING starts the run completes so actions are not half-done).
3. Run older than 15 minutes -> `FAILED`.
4. Daily budget exhausted before CLASSIFYING -> skip model stages, go to PLANNING degraded.

## 4. Degraded path

If CLASSIFYING cannot produce verdicts (BudgetExceeded, ModelRefusal, ModelSchemaError twice, ReplayMiss, ModelPermanentError):

- every evaluated entry gets `INSUFFICIENT_EVIDENCE` with the matching reason code;
- deterministic flags still apply (an entry whose quoted path existed at base and is missing at head with no rename gets a `deterministic_flag` note in the comment, never a repair);
- PLANNING produces comment and status actions only (no branch, no PR);
- `contextproof/memory` status = `error` with description "model unavailable: <reason>".

If VERIFYING fails, all non-VALID verdicts are downgraded to `INSUFFICIENT_EVIDENCE` with reason `VERIFIER_DISAGREED`, and no repairs are opened. Rule: **no verifier, no repair**.

## 5. Retry policy (`runtime/retry.py`)

- Applies only to errors classified retryable.
- Max attempts per stage: 3 (initial + 2 retries).
- Delay: `min(60, 2 * 4**(attempt-1)) * uniform(0.8, 1.2)` seconds -> about 2 s, 8 s.
- `Retry-After` header honoured if <= 120 s; if larger, the stage fails permanently with `RATE_LIMITED_LONG`.
- During RETRY_WAIT the job's `next_attempt_at` is persisted; the worker picks the job up again when due. A restart does not lose the wait.
- Schema failures get exactly one repair attempt: the same request re-sent once (temperature is not used; the request is identical). Then degraded path.

## 6. Leases and recovery (`runtime/worker.py`)

- One worker coroutine processes one job at a time (serial; `ponytail:` upgrade to per-repo concurrency only if throughput matters).
- Claim: atomic `UPDATE jobs SET lease_owner=?, lease_expires_at=now+120s WHERE id=(SELECT id FROM jobs WHERE state IN (runnable) AND (next_attempt_at IS NULL OR next_attempt_at<=now) AND (lease_expires_at IS NULL OR lease_expires_at<now) ORDER BY created_at LIMIT 1)`.
- Heartbeat every 15 s extends the lease.
- On startup: jobs in a non-terminal, non-QUEUED state with an expired lease are resumed from their last completed stage checkpoint. Startup also re-reads the kill switch; if engaged, the worker does not claim jobs.
- Partial ACTING recovery: actions with a recorded `executed` outcome are skipped via idempotency key. An action with an `attempted` record but no outcome is reconciled before re-execution:
  - `create_branch`: if branch exists at the expected `from_sha` -> mark executed; if it exists at another sha -> `FAILED` (`BRANCH_CONFLICT`), no overwrite.
  - `put_file`: if file on the branch already equals target content -> executed.
  - `open_pull_request`: `find_open_pr_by_head` -> executed if found.
  - `upsert_comment`: always safe (marker-based upsert).
  - `set_status`: always safe (last write wins).

## 7. Kill switch interaction (see security/KILL_SWITCH_DESIGN.md)

- Boundary check (guard 1) stops new stages.
- The gateway re-reads the kill state immediately before each privileged call.
- Privileged calls run as tasks registered in `InFlightRegistry`; engaging the kill switch cancels them (`asyncio.Task.cancel()`), their outcome is recorded `cancelled`, and the run goes to `HALTED`.
- Model calls are also registered and cancelled (they are not privileged but cost money).

## 8. Audit events emitted by the state machine

`run.created`, `run.stage_started`, `run.stage_completed`, `run.stage_failed`, `run.retry_scheduled`, `run.degraded`, `run.superseded`, `run.halted`, `run.failed`, `run.done`, `run.skipped`, `run.recovered`.
Each carries `{run_id, stage, attempt, reason_code?, duration_ms?}`.

## 9. Idempotency summary

| Duplicate | Handling |
|---|---|
| Same `X-GitHub-Delivery` redelivered | `deliveries` primary key; 202 with `duplicate: true`, no new job |
| Different delivery, same job key (e.g. `reopened` then `synchronize` at same head sha) | `jobs.job_key` unique; returns existing job |
| Crash mid-ACTING | per-action idempotency keys + reconciliation (§6) |
| Second run for same PR at a new head sha | New run; branch name contains head sha, so it opens a new repair PR; the single summary comment per PR (marker `<!-- contextproof:summary -->`) is updated in place. The older repair PR is left for humans (P1 could close superseded repair PRs; not in scope). |
