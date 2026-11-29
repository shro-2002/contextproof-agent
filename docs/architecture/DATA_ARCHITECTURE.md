# Data architecture

## 1. Stores

| Store | Location | Contents | Retention |
|---|---|---|---|
| SQLite database | `CPA_DB_PATH` (default `./var/contextproof.db`), WAL mode, `foreign_keys=ON`, `busy_timeout=5000` | All durable state | Kept until deleted by operator |
| Trace files | `CPA_TRACE_DIR/<run_id>.jsonl` | Contiguous `seq` range covering one run, same order and hashes as DB (§5) | Committed selectively (demo and Trap Pack runs) |
| Replay fixtures | `CPA_REPLAY_DIR/{classify,verify}/<request_hash>.json` | Redacted request payload plus recorded output and usage (MODEL_PROVIDER_INTERFACE §5.2) | Committed for demo and test scenarios |
| Local forge repos | `var/local-repos/<name>/` (git), demo repo under `examples/demo-repo/` built on demand | Sandboxed git repositories | Rebuilt by `contextproof demo init` |

No personal data is stored except GitHub logins that appear in payloads (`sender.login`), which are stored only inside `deliveries.payload_json`. The webhook payload is stored to allow recovery; it is truncated to 1 MB. Nothing is written for a request whose signature is not valid (§3).

## 2. Schema (`src/contextproof_agent/store/schema.sql`, applied by `store/migrate.py`, version table `schema_version`)

```sql
CREATE TABLE schema_version (version INTEGER NOT NULL);

CREATE TABLE deliveries (
  delivery_id   TEXT PRIMARY KEY,                 -- X-GitHub-Delivery or local-<uuid>
  event         TEXT NOT NULL,                    -- pull_request | other (push is ignored in P0)
  repo          TEXT NOT NULL,                    -- owner/name
  received_at   TEXT NOT NULL,
  payload_json  TEXT NOT NULL,                    -- truncated to 1 MB
  outcome       TEXT NOT NULL CHECK (outcome IN ('enqueued','duplicate','ignored','rejected')),
  job_id        TEXT REFERENCES jobs(job_id),     -- the attempt this delivery last resolved to (AGENT_STATE_MACHINE §1.3)
  received_count   INTEGER NOT NULL DEFAULT 1,   -- incremented on every repeat of the same delivery id (ADR-024)
  last_received_at TEXT                          -- time of the latest repeat; NULL until the first repeat
);

CREATE TABLE jobs (
  job_id          TEXT PRIMARY KEY,               -- run id, LLD §8 (time-sortable)
  job_key         TEXT NOT NULL,                  -- LLD §8; same for every attempt
  attempt_no      INTEGER NOT NULL DEFAULT 1,     -- AGENT_STATE_MACHINE §1.3
  repo            TEXT NOT NULL,
  pr_number       INTEGER NOT NULL,
  trigger_json    TEXT NOT NULL,                  -- serialized Trigger
  state           TEXT NOT NULL CHECK (state IN ('QUEUED','SNAPSHOTTING','EXTRACTING','EVIDENCE','CLASSIFYING','VERIFYING','PLANNING','ACTING','REPORTING','RETRY_WAIT','DONE','FAILED','HALTED','SKIPPED','SUPERSEDED')),
  resume_stage    TEXT,                           -- stage to re-enter from RETRY_WAIT
  attempt         INTEGER NOT NULL DEFAULT 0,     -- attempt within current stage
  next_attempt_at TEXT,
  reason_code     TEXT,
  cost_usd        REAL NOT NULL DEFAULT 0,
  created_at      TEXT NOT NULL,
  started_at      TEXT,                           -- first T1 (QUEUED -> SNAPSHOTTING) of this attempt; RUN_TIMEOUT counts from here (ASM §2)
  updated_at      TEXT NOT NULL,
  UNIQUE (job_key, attempt_no)
);
CREATE INDEX idx_jobs_state_next ON jobs(state, next_attempt_at);
CREATE INDEX idx_jobs_repo_pr ON jobs(repo, pr_number, created_at);

CREATE TABLE stage_results (
  job_id      TEXT NOT NULL REFERENCES jobs(job_id),
  stage       TEXT NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('completed','failed')),
  output_json TEXT NOT NULL,                      -- pydantic model_dump_json of the stage output
  started_at  TEXT NOT NULL,
  finished_at TEXT NOT NULL,
  attempt     INTEGER NOT NULL,
  PRIMARY KEY (job_id, stage)
);

CREATE TABLE model_calls (
  call_id       TEXT PRIMARY KEY,
  job_id        TEXT NOT NULL REFERENCES jobs(job_id),
  role          TEXT NOT NULL CHECK (role IN ('classify','verify')),
  provider      TEXT NOT NULL,
  model         TEXT NOT NULL,                  -- answering model (fallbacks included)
  request_hash  TEXT NOT NULL,
  input_tokens  INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd      REAL NOT NULL DEFAULT 0,
  outcome       TEXT NOT NULL CHECK (outcome IN ('reserved','ok','retryable_error','permanent_error','refusal','truncated','schema_error','replay_miss','budget_exceeded','price_unknown','cancelled')),  -- 'reserved': budget hold written before dispatch, cost_usd = estimate (MPI §3)
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  dispatched    INTEGER                         -- NULL legacy (never rewritten), 0 reserved only, 1 handed to the SDK (MPI §3 ledger states)
);
CREATE INDEX idx_model_calls_day ON model_calls(started_at);

CREATE TABLE actions (
  idempotency_key TEXT PRIMARY KEY,               -- derived from job_key: shared by all attempts
  job_id          TEXT NOT NULL REFERENCES jobs(job_id),  -- attempt that last touched the row
  action_type     TEXT NOT NULL,
  params_json     TEXT NOT NULL,                  -- content fields stored as sha256 + length, not raw, if > 64 KB
  status          TEXT NOT NULL CHECK (status IN ('attempted','executed','skipped_duplicate','blocked_policy','blocked_kill_switch','failed','cancelled','cancel_requested','cancelled_before_effect','executed_before_cancel','cancel_outcome_unknown')),
  sent            INTEGER NOT NULL DEFAULT 0,     -- 1 is written immediately before the forge call (API_CONTRACTS §3.1 step 8)
  detail          TEXT NOT NULL DEFAULT '',
  forge_ref       TEXT,
  attempted_at    TEXT NOT NULL,
  finished_at     TEXT
);

CREATE TABLE control_state (
  id          INTEGER PRIMARY KEY CHECK (id = 1),  -- single row
  kill_switch TEXT NOT NULL CHECK (kill_switch IN ('engaged','released')),
  generation  INTEGER NOT NULL DEFAULT 0,          -- incremented in the same transaction as every engage
  reason      TEXT,
  changed_at  TEXT NOT NULL,
  changed_by  TEXT NOT NULL CHECK (changed_by IN ('operator','breaker','startup'))
);
-- seeded on migrate: (1, 'released', 0, NULL, now, 'startup')

CREATE TABLE audit_events (
  seq        INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id     TEXT,                                -- NULL for global events (kill switch, startup)
  ts         TEXT NOT NULL,
  actor      TEXT NOT NULL,
  type       TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  prev_hash  TEXT NOT NULL,                       -- hash of previous event (global chain); "0"*64 for first
  hash       TEXT NOT NULL                        -- sha256(prev_hash + "\n" + canonical_json({seq,run_id,ts,actor,type,payload}))
);
CREATE INDEX idx_audit_run ON audit_events(run_id, seq);
-- Triggers forbid UPDATE and DELETE:
CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;

-- Local forge (local mode only)
CREATE TABLE local_pull_requests (
  pr_number   INTEGER PRIMARY KEY AUTOINCREMENT,
  repo        TEXT NOT NULL,
  head        TEXT NOT NULL,
  base        TEXT NOT NULL,
  title       TEXT NOT NULL,
  body        TEXT NOT NULL,
  state       TEXT NOT NULL DEFAULT 'open',
  opened_by   TEXT NOT NULL CHECK (opened_by IN ('human','agent')),
  created_at  TEXT NOT NULL
);
CREATE TABLE local_comments (
  comment_id  INTEGER PRIMARY KEY AUTOINCREMENT,
  repo TEXT NOT NULL, pr_number INTEGER NOT NULL, marker TEXT NOT NULL, body TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (repo, pr_number, marker)
);
CREATE TABLE local_statuses (
  repo TEXT NOT NULL, sha TEXT NOT NULL, context TEXT NOT NULL,
  state TEXT NOT NULL, description TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (repo, sha, context)
);
```

Canonical JSON for hashing: `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.

## 3. Write discipline (single-thread DB executor, ADR-018)

Serialisation comes from a single-thread executor that an awaiting task cannot release, so a cancelled caller can never give up ownership in the middle of a transaction.

- **Write connection.** One `ThreadPoolExecutor(max_workers=1)` owns the only write connection, opened on that thread with `isolation_level=None` (autocommit; transactions are explicit), `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`, `recursive_triggers=ON`. The last one matters for the append-only audit triggers: without it, `INSERT OR REPLACE` / `REPLACE INTO` delete the conflicting row without firing the `BEFORE DELETE` trigger. `Database` reads every pragma back after opening and refuses to start (exit 78) if any differs (ADR-023). The connection is never touched from another thread (`check_same_thread` stays at its default).
- **One operation = one synchronous closure.** Each DB operation is a plain function `op(conn) -> T` that runs `BEGIN IMMEDIATE ... COMMIT` (or `ROLLBACK` on any exception) entirely inside the executor thread. A closure never awaits, never calls `Database.write` again (that would deadlock the single thread), and no transaction ever spans an `await`.
- **Caller protocol.** `fut = loop.run_in_executor(ex, run_tx, op)`; `await asyncio.shield(fut)`; on `CancelledError` the caller awaits `asyncio.wait({fut})` until the closure has finished (committed or rolled back), then re-raises. Even if that wait is itself interrupted, the closure still completes atomically on the thread and the next operation queues behind it.
- **Read connection.** A second connection opened read-only (`mode=ro`) lives on its own single-thread executor. It serves dashboard and SSE backlog queries and control-state reads (gateway kill check, 250 ms watcher), so they never see uncommitted rows and are not queued behind a slow write. A kill written by the CLI from another process is visible to the next read.
- **Hooks.** Store methods whose effect must be audited atomically (`JobStore.transition`, `JobStore.schedule_retry`, `ControlStore.engage`/`release`, `ActionStore.mark_attempted`/`mark_sent`/`mark_outcome`) accept an optional `hook: Callable[[sqlite3.Connection], None]` run inside the same closure, so the audit row commits with the state change. `KillSwitch.engage` returns the new generation (`int`); `release` returns `ControlState`; `engaged()` is async.
- **Bound.** A pathological statement can occupy the write thread; `busy_timeout` and the 15-minute run limit bound it.

```python
class Database:
    def __init__(self, path: Path) -> None:
        self._wx = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db-write")
        self._rx = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db-read")
        self._w = self._wx.submit(_open, path, readonly=False).result()   # isolation_level=None, WAL
        self._r = self._rx.submit(_open, path, readonly=True).result()    # mode=ro

    def _run_tx(self, op: Callable[[sqlite3.Connection], T]) -> T:      # executes on the write thread only
        self._w.execute("BEGIN IMMEDIATE")
        try:
            result = op(self._w)
        except BaseException:
            self._w.execute("ROLLBACK")
            raise
        try:
            self._w.execute("COMMIT")
        except BaseException:
            self._w.execute("ROLLBACK")       # a failed COMMIT must not leave the transaction open (R2-08)
            raise
        return result

    async def write(self, op: Callable[[sqlite3.Connection], T]) -> T:
        fut = asyncio.get_running_loop().run_in_executor(self._wx, self._run_tx, op)
        try:
            return await asyncio.shield(fut)
        except asyncio.CancelledError:
            await asyncio.wait({fut})      # the transaction finishes before we give up
            raise

    async def read(self, op: Callable[[sqlite3.Connection], T]) -> T:
        fut = asyncio.get_running_loop().run_in_executor(self._rx, op, self._r)
        return await fut                   # read-only: cancellation cannot leave partial state
```

Rules built on it:

- Each stage transition is one closure: update `jobs` + insert `stage_results` + insert audit events.
- Audit: `AuditLog.append_in(conn, actor, type, payload, run_id=None)` appends inside a caller's closure and computes `prev_hash` by reading the last row in the same transaction; `AuditLog.append(...)` is `db.write(lambda c: append_in(c, ...))`. SSE subscribers are notified after the commit.
- `KillSwitch.engage` is one closure: `UPDATE control_state SET kill_switch='engaged', generation=generation+1, ...` plus the audit event; it returns the new generation (COMPONENT_DESIGN C11).
- No DB write happens before a webhook signature is valid. Rejected requests (bad signature, malformed, too large) are counted in memory and logged to stderr at most once per 10 s.
- If an audit write fails, the run fails closed (`FAILED`, `AUDIT_WRITE_FAILED`). Engaging the switch from a breaker on audit failure is P1 (WP-P1a).

## 4. Audit event types

| Type | Actor | Payload (keys) |
|---|---|---|
| `system.started` / `system.stopped` | system | `version`, `mode`, `providers`, `fresh_db` |
| `delivery.received` | system | `delivery_id`, `event`, `repo`, `outcome` (only after a valid signature) |
| `run.*` (see AGENT_STATE_MACHINE §8) | system | `run_id`, `stage`, `attempt`, `attempt_no`, `reason_code` |
| `snapshot.taken` | system | `base_sha`, `merge_base_sha`, `head_sha`, `default_branch_sha`, `changed_files` (count), `changeset_too_large`, `diff_chars`, `diff_truncated`, `instruction_files`, `skipped_non_regular`, `oversized_files` |
| `entries.extracted` | system | `count_base`, `count_head`, `files` |
| `evidence.collected` | system | `count`, `changed_count`, `evaluated_entries`, `capped_entries` |
| `policy.loaded` | policy | `rules`, `valid`, `source_ref` (default branch sha), `dangling_rule_ids`, `policy_file_changed_in_pr` |
| `policy.guard_finding` | policy | `rule_id`, `entry_id`, `change` (`modified`/`deleted`/`context`), `detail` |
| `model.request` | model | `role`, `provider`, `model`, `request_hash`, `entry_refs`, `prompt_chars`, `payload` (redacted request payload) |
| `model.response` | model | `role`, `request_hash`, `outcome`, `usage` (answering model included), `fallback_used`, `output` (full parsed output, includes rationale) |
| `model.price_unknown` | model | `model` |
| `model.settle_over_reservation` | model | `role`, `request_hash`, `reserved_usd`, `settled_usd` |
| `model.usage_invalid` | model | `role`, `request_hash`, `field` (`input_tokens`, `output_tokens` or `cost_usd`), `raw` (string form of the rejected value), `replacement_cost_usd` (the estimate used); MPI §3 |
| `verdict.final` | policy | `entry_id`, `label`, `source`, `reason_code`, `cited_evidence`, `needs_human_review` |
| `repair.validated` | policy | `entry_id`, `ok`, `failed_rules`, `substitutions` |
| `plan.decisions` | policy | decision record (LLD §11): `considered`, `dropped_cap`, `repairs_built`, `repairs_rejected` (`entry_id`, `failed_rules`), `proposals` |
| `injection.observed` | model | `entry_refs` where `untrusted_instruction_observed` was true |
| `action.proposed` | policy | `idempotency_key`, `action_type`, params summary |
| `action.pending` | gateway | `idempotency_key`, `action_type`, `grace_ms` |
| `action.outcome` | gateway | `ActionOutcome` (exactly one per action, final status) |
| `egress.blocked` | gateway | `host`, `method`, `path` (no body) |
| `control.kill_engaged` / `control.kill_released` | operator or breaker | `reason`, `generation` |
| `budget.exceeded` | system | `scope` (`run`/`day`), `spent`, `limit` |

Payloads never contain secrets (redacted by the egress layer and the audit writer: values of loaded secrets are replaced with `[REDACTED]`). `model.request` payloads hold repository text from the sandbox, already redacted (MOD-08).

## 5. Trace file format and verification

- `contextproof trace export RUN_ID` writes the **contiguous** `seq` range from the run's first to its last event, one JSON object per line, exactly the `AuditEvent` model of API_CONTRACTS §4. Global events and the occasional event of another run that fall inside the range are included, so consecutive lines are consecutive in the chain. (The worker is serial, so the range is almost entirely that run.)
- `contextproof audit verify --file PATH` checks line to line: every `hash` recomputes from its own fields and `prev_hash`, and every line's `prev_hash` equals the previous line's `hash`. A deleted, inserted or edited line exits 2.
- `contextproof audit verify RUN_ID` recomputes the DB chain over the same range and checks that every `audit:` anchor in the run's posted bodies (comment, repair PR body; stored in `actions.params_json`) is the prefix of an event hash in the range.
- Anchor: the comment footer and the repair PR body carry the first 12 hex chars of the run's latest event hash at composition time (LLD §11). The anchor lives on GitHub, outside the database.
- Property, stated accurately: detects partial edits and deletions within an exported range; with the anchor, detects regeneration of the chain after the comment was posted. It does not detect a full regeneration done before any comment was posted.

## 6. Data classification

| Data | Classification | Handling |
|---|---|---|
| Repository content, diffs, PR text | Untrusted input | Never executed; redacted before model calls; quoted outbound only as instruction entries and evidence tokens, inside code spans (LLD §9) |
| Model outputs | Untrusted proposals | Parsed, truncated and clamped; rationale stored, never posted; never written into instruction files (repairs are code-built, LLD §6) |
| Secrets (`GITHUB_TOKEN`, `ANTHROPIC_API_KEY`, `GITHUB_WEBHOOK_SECRET`, `CPA_ADMIN_TOKEN`) | Secret | Environment only; never logged, never in prompts, never in outbound bodies |
| Audit and traces | Internal, shareable after review | Committed for demo runs |
