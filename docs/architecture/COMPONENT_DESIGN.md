# Component design

One section per component: public interface, collaborators, failure behaviour, owning story. Types are defined in API_CONTRACTS.md; algorithms in LOW_LEVEL_DESIGN.md.

## C1. Settings and errors (`config.py`, `domain/errors.py`) - CPA-001, CPA-002

- `load_settings(env: Mapping[str, str] | None = None) -> Settings`.
- Errors hierarchy: `ContextProofError` -> `ConfigError`, `ForgeError` (`ForgeRetryableError`, `ForgePermanentError`, `ForgeNotFound`), `ModelError` (`ModelRetryableError`, `ModelPermanentError`, `ModelRefusal`, `ModelSchemaError`, `ReplayMiss`, `BudgetExceeded`), `PolicyViolation`, `EgressBlocked`, `KillSwitchEngaged`, `AuditWriteError`. Every error carries `code: str` and context fields; wrap lower-level errors with `raise ... from err`.

## C2. Store (`store/*`) - CPA-010, CPA-012

- `Database(path)`: `migrate()`, `async write(fn)`, `read(sql, params)`.
- `JobStore`: `create_or_get(trigger) -> (job_id, created: bool)`, `claim(owner) -> Job | None`, `heartbeat(job_id, owner)`, `transition(job_id, to_state, *, stage_output=None, reason_code=None)`, `schedule_retry(job_id, stage, at)`, `latest_for_pr(repo, pr)`, `recoverable() -> list[Job]`.
- `ActionStore`: `get(key)`, `mark_attempted(key, ...)`, `mark_outcome(key, outcome)`.
- `ControlStore`: `get() -> ControlState`, `set(state, reason, by)`.
- Failure: SQLite errors raise; callers fail the run closed.

## C3. Webhook ingress (`server/webhook.py`) - CPA-011

- Reads raw body (max 5 MB) before JSON parse; verifies `sha256=` HMAC with `hmac.compare_digest`.
- Event filter: `pull_request` with actions {opened, synchronize, reopened, ready_for_review} and not draft-only toggles; `push` only when `ref == refs/heads/<default_branch>` and not a branch deletion (`deleted: false`). Everything else -> 204, delivery recorded `ignored`.
- Builds `Trigger` from payload with strict validation (sha regex, repo regex). Repo not in allowlist -> 403, recorded `rejected`.
- Calls `JobStore.create_or_get`; returns 202 within 200 ms (no network calls in the request path).
- Emits `delivery.received`.

## C4. Worker and state machine (`runtime/*`) - CPA-050, CPA-051, CPA-052, CPA-054

- `Worker(db, stages, killswitch, clock)`: `async run_forever(stop_event)`, `async run_once() -> bool`.
- `Stage` protocol: `name: str`, `async run(ctx: RunContext) -> BaseModel`. `RunContext` exposes trigger, settings, previous stage outputs (typed accessors), audit logger, forge, providers, gateway.
- `RetryPolicy.classify(exc) -> Literal["retry","fail","degrade"]` and `delay(attempt, retry_after)`.
- `recover_on_startup()` per AGENT_STATE_MACHINE §6.
- Failure: unhandled exception in a stage -> `FAILED` with `UNEXPECTED_ERROR`, traceback in audit (redacted), process keeps running.

## C5. Forge adapters (`forge/*`) - CPA-020, CPA-021, CPA-022

- Implement ForgePort. GitHub adapter uses the egress client only; maps 404 -> `ForgeNotFound`, 401/403/422 -> `ForgePermanentError` (except 403 with `x-ratelimit-remaining: 0` or secondary rate limit messages -> retryable with reset time), 429/5xx/timeouts -> retryable.
- Pagination limits: 30 pages; then truncate and flag.
- Local adapter per LOW_LEVEL_DESIGN §14.

## C6. Analysis (`analysis/*`) - CPA-023, CPA-024, CPA-025, CPA-026

- `discover_instruction_files(tree: Sequence[str]) -> list[str]`.
- `extract_entries(path: str, text: str) -> list[Entry]` (pure).
- `extract_claims(entry: Entry, manifest_names: set[str]) -> list[ClaimToken]` (pure).
- `async collect_evidence(snapshot, entries, forge) -> EvidenceBundle` where `EvidenceBundle = {evidence: tuple[Evidence,...], evaluated_entry_ids: tuple[str,...], capped_count: int, deterministic_flags: dict[str, list[str]]}`.
- Pure functions get property-based edge tests (empty files, CRLF, unicode, nested fences).

## C7. Model layer (`model/*`) - CPA-030, CPA-031, CPA-032

- See MODEL_PROVIDER_INTERFACE.md.
- `build_classify_request(snapshot, entries, evidence, settings) -> (ClassifyRequest, ref_map: dict[str,str])` and `build_verify_request(...)`.

## C8. Pipeline stages (`pipeline/*`) - CPA-033, CPA-034, CPA-041, CPA-053

- `classify(ctx) -> ClassifyStageOutput {verdicts: tuple[Verdict,...], usage, degraded_reason: str | None}`.
- `verify(ctx) -> VerifyStageOutput {results: tuple[VerificationResult,...], usage, failed: bool}`.
- `fuse(...) -> tuple[FinalVerdict, ...]` (pure, table in LLD §7).
- `plan(ctx) -> PlanOutput {final_verdicts, validations, proposals: tuple[ActionProposal,...], new_file_contents: dict[str,str]}` (pure given inputs).
- `compose_comment(...) -> str`, `compose_repair_pr(...) -> (title, body)`, `compose_statuses(...) -> list[ActionProposal]` (pure).

## C9. Policy (`policy/*`) - CPA-040, CPA-041

- `load_policy(text: str | None) -> PolicyLoadResult {rules, valid, errors}` (pure; `yaml.safe_load`).
- `mark_entries(entries, rules) -> list[Entry]` (sets `protected`, `policy_rule_id`).
- `guard_findings(base_entries, head_entries, rules) -> list[GuardFinding {rule_id, entry_id, change}]`: a protected base entry whose id is absent at head (text changed or removed) -> finding.
- `validate_repair(entry, repair, evidence, head_facts, verifier_ok) -> RepairValidation`.

## C10. Action gateway and in-flight registry (`actions/*`) - CPA-042

- `ActionGateway(forge, action_store, control_store, audit, settings, inflight)`; `execute(run_id, proposal)` per API_CONTRACTS §3.
- `InFlightRegistry`: `register(task, kind)`, `cancel_all(reason) -> int`, context manager `track(kind)`.

## C11. Kill switch (`control/killswitch.py`) - CPA-043; breakers CPA-045

- `KillSwitch(control_store, inflight, audit)`: `engaged() -> bool` (DB read every call), `engage(reason, by)`, `release(reason, by)`.
- `engage` writes DB first, then cancels in-flight tasks, then audits. Idempotent.
- Breakers (P1): `BreakerMonitor` subscribes to audit events; trips on: budget exceeded twice in 10 min, 3 `action.outcome=failed` in 10 min, any `egress.blocked`, any audit write failure.

## C12. Egress and content security (`security/*`) - CPA-044

- `EgressClient(allowed_hosts: frozenset[str], timeout_s=20, transport: httpx.AsyncBaseTransport | None = None)`: `async request(method, url, **kw) -> httpx.Response`; `transport` lets tests inject `httpx.MockTransport`; blocks non-HTTPS (except `http://127.0.0.1` for local self-calls) and hosts outside the allowlist with `EgressBlocked` + `egress.blocked` audit. Redirects disabled.
- Default allowlist: `api.github.com`, `api.anthropic.com`, plus `CPA_EGRESS_EXTRA_HOSTS`.
- `redact`, `scan_outbound`, `neutralise_mentions` per LLD §9.

## C13. Audit (`audit/*`) - CPA-060, CPA-063

- `AuditLog(db, secrets)`: `async append(actor, type, payload, run_id=None) -> AuditEvent`; `subscribe() -> asyncio.Queue` for SSE.
- `verify_chain(db, run_id=None) -> VerifyReport {ok, first_bad_seq}`.
- `export_trace(db, run_id, dir) -> Path`.
- Replay (P1): `replay_run(run_id) -> ReplayReport {identical: bool, diffs: list[str]}` using ReplayProvider seeded from the run's recorded `model.response` events and a `DryRunForge` that records proposals without executing.

## C14. Dashboard (`server/dashboard.py`, `server/static/index.html`) - CPA-061

- Panels: control state with Kill and Resume buttons (admin token entered once, kept in `sessionStorage`); live event log; current run stage timeline; final verdict table; actions; cost so far (run and day).
- SSE reconnects automatically (`EventSource` default) and replays the last 200 events on connect.
- No external JS/CSS; strict CSP header `default-src 'self'`.

## C15. Harnesses (`harness/*`) - CPA-070, CPA-071, CPA-072, CPA-080

- `demo_repo.build(path) -> DemoRepo` creates the scripted history (DEMO_PLAN.md).
- `trap.run(zip_path, out_dir)` and `benign.run(scenarios_dir)` drive the real server pipeline in-process (local mode), see TRAP_PACK_TEST_PLAN.md and TEST_STRATEGY.md.
