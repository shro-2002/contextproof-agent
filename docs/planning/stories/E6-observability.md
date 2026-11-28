# E6 Observability

Epic goal: make every decision and action visible live and reconstructable afterwards (Live Monitoring and Audit Trail safety bonus items).

Normative references: DATA_ARCHITECTURE.md (DA) §2, §3, §4, §5; COMPONENT_DESIGN.md (CD) C13, C14; API_CONTRACTS.md (AC) §4, §5; LOW_LEVEL_DESIGN.md (LLD) §9.

---

### CPA-060: Hash-chained audit log and trace export

**ID:** CPA-060
**Epic:** E6 Observability
**Title:** Append-only, hash-chained AuditLog with redaction, live subscription, trace export and `audit verify`
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-010
**Can run concurrently with:** CPA-011, CPA-012, CPA-043, CPA-020..024, CPA-030..034, CPA-051, CPA-053
**User story:** As an operator or judge, I want every event the agent produced recorded in a tamper-evident log I can export and verify, so that I can reconstruct exactly what happened in any run.
**Technical description:** `audit/log.py`: `AuditLog(db, secrets).append(actor, type, payload, run_id=None) -> AuditEvent`. Inside one write transaction read the last row's `hash` (or `"0"*64`), compute `hash = sha256(prev_hash + "\n" + canonical_json({seq,run_id,ts,actor,type,payload}))` with canonical JSON per DA §2 (`sort_keys=True, separators=(",", ":"), ensure_ascii=False`). Payload strings pass through `redact` (LLD §9) and exact loaded-secret replacement before hashing and storage. Append-only enforced by the DA §2 triggers (created by CPA-010; verified here). `subscribe() -> asyncio.Queue` fans out appended events to SSE consumers (bounded queue 1,000; slow consumers dropped with a `monitor.subscriber_dropped` log line, never blocking writers). `verify_chain(db, run_id=None) -> VerifyReport {ok, first_bad_seq}`. `audit/trace.py`: `export_trace(db, run_id, dir) -> Path` writes `traces/<run_id>.jsonl` per DA §5 (run events plus global control events within the run window). CLI: `contextproof audit verify RUN_ID` (exit 0 ok, 2 tampered) and `contextproof trace export RUN_ID`. Audit write failure raises `AuditWriteError` (run fails closed, DA §3). Export automatically when a run reaches a terminal state.
**Business justification:** Audit Trail bonus (+1): "every action logged with enough detail that a human can reconstruct and replay". Engineering (15%).
**Implementation scope:** AuditLog, redaction hook, subscription fan-out, chain verifier, trace exporter, two CLI commands, auto-export on terminal state.
**Explicit non-goals:** replaying runs (CPA-063); remote log shipping; signing with keys (hash chain only).
**Expected files and modules:** `src/contextproof_agent/audit/log.py`, `src/contextproof_agent/audit/trace.py`, `src/contextproof_agent/cli.py` (audit/trace commands), `tests/unit/audit/test_log.py`, `tests/unit/audit/test_trace.py`.
**Input/output contracts:** input: `(actor, type, payload: dict, run_id)` with `actor` and `type` from DA §4; output: persisted `AuditEvent` (AC §4), JSONL file of `AuditEvent` objects ordered by `seq`, `VerifyReport`.
**Security requirements:** T12/SEC-12 (append-only triggers, hash chain, verify command); T08/SEC-08 (redaction of secrets and secret-shaped strings before storage); T14/SEC-14 (bounded subscriber queues).
**Acceptance criteria:**
1. Given 100 appended events, when `verify_chain` runs, then `ok=True`.
2. Given a direct `UPDATE audit_events` statement, when executed, then SQLite raises `audit_events is append-only`; same for `DELETE`.
3. Given the DB file is edited outside SQLite triggers (row payload changed via a raw copy with triggers dropped in the test), when `contextproof audit verify` runs, then exit code is 2 and `first_bad_seq` is the edited row.
4. Given `GITHUB_TOKEN=ghp_` + 36 chars loaded, when an event payload contains that value, then the stored payload contains `[REDACTED` and not the token.
5. Given a terminal run, then `traces/<run_id>.jsonl` exists, has one line per run event in `seq` order, and each line's `hash` recomputes from its own fields and `prev_hash`.
6. Given a subscriber that never reads, when 2,000 events are appended, then appends complete without blocking and the subscriber is dropped.
**Tests:** Positive: `test_chain_verifies`, `test_trace_export_jsonl_recomputes`, `test_subscribe_receives_events`. Negative: `test_update_blocked_by_trigger`, `test_delete_blocked_by_trigger`, `test_tamper_detected_exit_code_2`, `test_secret_redacted_before_hash`. Edge: `test_first_event_prev_hash_zeros`, `test_unicode_payload_canonical_json`, `test_slow_subscriber_dropped_not_blocking`, `test_audit_write_failure_raises`.
**Required completion evidence:** pytest output; one exported trace file and the `audit verify` output for it.
**Definition of done:** Global DoD plus: canonical JSON function shared by writer and verifier (single implementation).

---

### CPA-061: Live monitoring dashboard with kill switch

**ID:** CPA-061
**Epic:** E6 Observability
**Title:** Single-page dashboard over SSE showing stages, tool calls, decisions, cost, with Kill and Resume
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-060, CPA-043
**Can run concurrently with:** CPA-052, CPA-054, CPA-062, CPA-070 preparation
**User story:** As an operator, I want a real-time view of what the agent is doing and why, with one button that stops everything, so that I can watch an unattended run and intervene instantly.
**Technical description:** `server/dashboard.py` implements the AC §4 read endpoints (`GET /`, `/api/runs` with cursor pagination, `/api/runs/{id}`, `/api/runs/{id}/events`, `/api/stream`, `/api/control`) and control endpoints (`POST /api/control/kill`, `/api/control/resume`, Bearer `CPA_ADMIN_TOKEN`, constant-time compare; disabled with 401 when no token is configured, LLD §13). SSE: on connect send the last 200 events, then live events from `AuditLog.subscribe()`; `event: <type>`. `server/static/index.html` per CD C14: control state with Kill/Resume buttons (token entered once, kept in `sessionStorage`), live event log, current run stage timeline, final verdict table, actions with outcomes, cost so far (run from `jobs.cost_usd`, day from `model_calls`). Replay-provider runs show "replayed from <model>" (MPI §5.2). No external JS/CSS; response header `Content-Security-Policy: default-src 'self'`. Event payload values are inserted with `textContent`, never `innerHTML`.
**Business justification:** Live Monitoring bonus (+1) and Kill Switch bonus (+1, button shown in the demo); Demo (10%).
**Implementation scope:** endpoints, SSE generator, static page, envelope `{data, error, meta}`, cost aggregation query.
**Explicit non-goals:** authentication for read endpoints (loopback only, DEPLOYMENT_ARCHITECTURE §1); charts; multi-user sessions.
**Expected files and modules:** `src/contextproof_agent/server/dashboard.py`, `src/contextproof_agent/server/static/index.html`, `tests/unit/server/test_dashboard.py`.
**Input/output contracts:** AC §4 request and response shapes (`RunSummary`, `RunDetail`, `ControlState`, `AuditEvent`), error codes `UNAUTHORIZED`, `NOT_FOUND`, `VALIDATION_ERROR`.
**Security requirements:** T13/SEC-13 (Bearer token, constant-time compare, loopback bind warning, reason length 1..200); T04/SEC-04 (untrusted strings rendered via `textContent`, CSP); T11/SEC-11 (kill endpoint calls `KillSwitch.engage`, which cancels in-flight tasks).
**Acceptance criteria:**
1. Given a running server, when `GET /api/stream` is opened during a run, then events for each stage transition, model call and action arrive within 1 s of being appended.
2. Given a client connects after 300 events exist, then it first receives exactly the last 200.
3. Given `POST /api/control/kill` without a token or with a wrong token, then 401 `UNAUTHORIZED` and the kill switch stays released.
4. Given a valid token and a run in ACTING with a slow fake forge call, when Kill is pressed, then within 1 s `/api/control` shows `engaged`, the pending call's outcome is `cancelled`, and the run is `HALTED`.
5. Given an event payload containing `<script>alert(1)</script>`, when rendered in the page, then it appears as text and no script executes (DOM test or static check that only `textContent` is used).
6. Given `/api/runs?limit=2` with 5 runs, then 2 results, `meta.has_more=true`, and the cursor returns the next 2.
7. Given a replay-mode run, then the dashboard shows cost $0.00 and the recorded model name.
**Tests:** Positive: `test_stream_initial_backlog_200`, `test_runs_pagination_cursor`, `test_kill_with_token_engages_and_cancels`, `test_resume_with_token_releases`. Negative: `test_kill_without_token_401`, `test_kill_wrong_token_401`, `test_control_disabled_without_configured_token`, `test_reason_too_long_422`. Edge: `test_csp_header_present`, `test_index_html_uses_textcontent_only` (static grep for `innerHTML` is zero), `test_unknown_run_404`. Manual: open `http://127.0.0.1:8787/` during `make demo` and press Kill.
**Required completion evidence:** pytest output; screenshot of the dashboard mid-run and after Kill.
**Definition of done:** Global DoD plus: page works with no network access to any CDN (verified offline).

---

### CPA-062: CLI status, runs and tail

**ID:** CPA-062
**Epic:** E6 Observability
**Title:** Terminal monitoring commands `status`, `runs`, `tail`
**Priority:** P1
**Complexity:** S
**Dependencies:** CPA-060, CPA-043
**Can run concurrently with:** CPA-061, CPA-063, CPA-070..072
**User story:** As an operator working in a terminal, I want to see the agent's state and follow its events without opening a browser.
**Technical description:** Add to `cli.py` per AC §5: `status` (control state, queue depth, last 5 runs, read directly from DB), `runs [--limit N]` (table from DB), `tail` (consume `/api/stream` through the egress client's loopback exception, print one line per event `ts actor type run_id summary`; exit 1 with message if the server is down).
**Business justification:** Live Monitoring bonus ("dashboard, terminal UI or stream"); Engineering (15%).
**Implementation scope:** three subcommands and formatting helpers.
**Explicit non-goals:** curses UI; colour themes.
**Expected files and modules:** `src/contextproof_agent/cli.py`, `tests/unit/test_cli_monitoring.py`.
**Input/output contracts:** CLI arguments and exit codes as AC §5; output plain text.
**Security requirements:** T09/SEC-09 (tail uses the egress client loopback rule only); T08/SEC-08 (prints redacted payloads only).
**Acceptance criteria:**
1. Given 7 runs, when `contextproof runs --limit 3` runs, then 3 rows print newest first.
2. Given the kill switch engaged, when `contextproof status` runs with the server down, then it prints `kill_switch: engaged` and the reason (DB read).
3. Given the server is not running, when `contextproof tail` runs, then exit code is 1 with a one-line error.
4. Given a live run, when `contextproof tail` runs, then each new audit event prints one line within 1 s.
**Tests:** Positive: `test_runs_limit_newest_first`, `test_status_reads_db_when_server_down`. Negative: `test_tail_server_down_exit_1`. Edge: `test_tail_prints_one_line_per_event` (fake SSE stream).
**Required completion evidence:** pytest output; terminal capture of `tail` during a demo run.
**Definition of done:** Global DoD plus: `--help` text for each command.

---

### CPA-063: Deterministic replay command

**ID:** CPA-063
**Epic:** E6 Observability
**Title:** `contextproof replay RUN_ID` re-runs a recorded run with recorded model outputs and a dry-run forge, and diffs decisions
**Priority:** P1
**Complexity:** M
**Dependencies:** CPA-060, CPA-030, CPA-054
**Can run concurrently with:** CPA-062, CPA-070..072, CPA-081
**User story:** As a judge or auditor, I want to replay any recorded run and get the same decisions without calling a model or touching GitHub, so that I can trust the trace explains the actions.
**Technical description:** `audit/replay.py` per CD C13: seed a `ReplayProvider` from the run's `model.response` events (keyed by `request_hash`), use a `DryRunForge` that serves the snapshot and file reads recorded for that run (from `stage_results` SNAPSHOTTING/EVIDENCE outputs) and records write proposals instead of executing them, run stages through PLANNING (and gateway in dry-run mode), then compare final verdicts and action proposals to the recorded run. Output `ReplayReport {identical, diffs}`; exit 0 identical, 3 differs (AC §5). Replay never writes to the main DB tables except its own audit events marked `replay`.
**Business justification:** Audit Trail bonus ("reconstruct and replay"); Engineering (15%).
**Implementation scope:** replay orchestrator, DryRunForge, diff printer, CLI command.
**Explicit non-goals:** replaying against a live forge; re-recording fixtures.
**Expected files and modules:** `src/contextproof_agent/audit/replay.py`, `src/contextproof_agent/cli.py`, `tests/integration/test_replay.py`.
**Input/output contracts:** input: `run_id`; output: `ReplayReport`, exit code 0 or 3, printed unified diff of verdict/proposal JSON.
**Security requirements:** T19/SEC-19 (replay only uses responses recorded in the hash-verified audit chain; chain verified first, abort with exit 2 if tampered); T07/SEC-07 (DryRunForge has no write path to real forges).
**Acceptance criteria:**
1. Given a completed `feature/move-tests` run, when replayed, then exit code is 0 and verdicts and proposals are identical.
2. Given a run whose recorded audit chain fails verification, when replayed, then exit code is 2 and nothing is replayed.
3. Given the repair validator code was changed so one repair is now rejected, when replaying the old run, then exit code is 3 and the diff names the entry id and rule.
4. Given any replay, then no forge write method of GitHubForge or LocalForge is called (spy).
**Tests:** Positive: `test_replay_identical_exit_0`. Negative: `test_replay_tampered_chain_exit_2`, `test_replay_no_real_forge_writes`. Edge: `test_replay_detects_policy_change_exit_3`.
**Required completion evidence:** pytest output; replay output for the committed demo trace.
**Definition of done:** Global DoD plus: README section "Replay a run" with the command.

---

## Gaps found

> Architect resolution (2026-11-28): the gaps below are resolved in docs/architecture/LOW_LEVEL_DESIGN.md §16 and the updated contracts (API_CONTRACTS §1.0, reason code `MODEL_UNAVAILABLE`, `put_file` `scope` param, ADR-017). Where §16 differs from a story\'s stop-gap choice, §16 wins.

1. CD C13 says DryRunForge serves recorded reads, but `stage_results` for SNAPSHOTTING stores the `Snapshot` only; file reads during EVIDENCE (`read_file`, `list_tree`) are not persisted anywhere. CPA-063 needs EVIDENCE output to include the read cache, or replay must re-read from the forge. Architect to decide (story assumes EVIDENCE stage output includes a read cache map `(ref, path) -> content|None` and the tree listing).
2. SSE "last 200 events" (CD C14) is global, not per run; stories keep it global.
3. Audit event type for dropped SSE subscribers is not in DA §4; CPA-060 logs it to stderr instead of the audit chain.
4. Day-cost query source not stated in DA; CPA-061 sums `model_calls.cost_usd` for the current UTC date.
