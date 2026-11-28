# Component design

One section per component: public interface, collaborators, failure behaviour, owning work package (`docs/planning/packages/`). Types are defined in API_CONTRACTS.md; algorithms in LOW_LEVEL_DESIGN.md.

## C1. Settings and errors (`config.py`, `domain/errors.py`) - WP-01

- `load_settings(env: Mapping[str, str] | None = None) -> Settings` (LLD §13).
- Errors hierarchy: `ContextProofError` -> `ConfigError`, `ForgeError` (`ForgeRetryableError`, `ForgePermanentError`, `ForgeNotFound`), `ModelError` (`ModelRetryableError`, `ModelPermanentError`, `ModelRefusal`, `ModelOutputTruncated`, `ModelSchemaError`, `ReplayMiss`, `BudgetExceeded`), `PolicyViolation`, `EgressBlocked`, `KillSwitchEngaged`, `ActionCancelled`, `AuditWriteError`, `InvalidTransition`. Every error carries `code: str` and context fields; wrap lower-level errors with `raise ... from err`.

## C2. Store (`store/*`) - WP-02

- `Database(path)`: `migrate()`, `async write(op)`, `async read(op)`; single-thread write executor plus read-only connection on its own thread (DATA_ARCHITECTURE §3, ADR-018). No `asyncio` primitive guards the connection.
- `JobStore`: `create_or_get(trigger) -> (job_id, created: bool)` (attempt rules of AGENT_STATE_MACHINE §1.3), `rerun(run_id) -> job_id`, `next_runnable(now) -> Job | None`, `transition(job_id, to_state, *, stage_output=None, reason_code=None)` (accepts only the transition table of AGENT_STATE_MACHINE §1.2), `schedule_retry(job_id, stage, at)`, `latest_for_pr(repo, pr)`, `non_terminal() -> list[Job]`.
- `ActionStore`: `get(key)`, `mark_attempted(key, ...)`, `mark_sent(key)`, `mark_outcome(key, outcome)`.
- `ControlStore`: `get() -> ControlState` (read connection), `engage(reason, by) -> int` (new generation), `release(reason, by)`.
- Failure: SQLite errors raise; callers fail the run closed.

## C3. Webhook ingress (`server/webhook.py`) - WP-15

- Reads the raw body (max 5 MB) before JSON parsing; verifies `sha256=` HMAC with `hmac.compare_digest`. **No DB write before the signature is valid**: 400, 401 and 413 are counted in memory and logged to stderr at most once per 10 s.
- Event filter: `pull_request` with actions {`opened`, `synchronize`, `reopened`, `ready_for_review`}; draft PRs are processed like others. Ignored (204, delivery recorded `ignored`): every other event and action, all `push` events (push triggers are deferred), and the agent's own repair PRs: `pull_request.head.repo.full_name` equals `repository.full_name` **and** `pull_request.head.ref` matches `^contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}$`. Any other PR, including a fork or a same-repo branch merely named `contextproof/...`, is processed normally, so naming a branch cannot evade `policy-guard` (the gateway still refuses `open_pull_request` when the trigger head ref starts with `contextproof/`).
- Builds `Trigger` with strict validation (sha regex, repo regex). Repo not in allowlist -> 403, recorded `rejected` with `payload_json = "{}"`.
- Calls `JobStore.create_or_get`; returns 202 within 200 ms (no network calls in the request path).
- Emits `delivery.received`.

## C4. Worker and state machine (`runtime/*`) - WP-11

- `Worker(db, stages, killswitch, clock, context_for: Callable[[Job], RunContext])` (`context_for` built by `runtime/wiring.py`); `async recover_on_startup() -> int`; `async run_forever(stop_event)`, `async run_once() -> bool`. One job at a time; no leases or heartbeats.
- `Stage` protocol: `name: str`, `async run(ctx: RunContext) -> BaseModel`. `RunContext` exposes trigger, settings, previous stage outputs (typed accessors), audit logger, forge, providers, gateway, inflight registry, `verifier_independent`.
- `RetryPolicy.classify(exc) -> Literal["retry","fail","degrade","halt"]` and `delay(attempt, retry_after)`. `ActionCancelled` and `KillSwitchEngaged` map to `halt` (T19).
- `resume_on_startup()`: every non-terminal job is runnable from its last checkpoint (AGENT_STATE_MACHINE §6).
- Supersession guard and the PR-head read before ACTING (AGENT_STATE_MACHINE §3).
- On `FAILED`: best-effort `error` statuses through the gateway (AGENT_STATE_MACHINE §4.5).
- Failure: unhandled exception in a stage -> `FAILED` with `UNEXPECTED_ERROR`, traceback in audit (redacted), process keeps running.

## C5. Forge adapters (`forge/*`) - WP-14 (local), WP-20 (GitHub)

- Implement ForgePort (API_CONTRACTS §2.1). Base-side content is read at `merge_base_sha`; `list_tree` returns regular blobs only; the policy file and policy target files are read at the default branch tip.
- GitHub adapter uses the egress client only; maps 404 -> `ForgeNotFound` (or `None` from `read_file`), 401/403/422 -> `ForgePermanentError` (except 403 with `x-ratelimit-remaining: 0` or secondary rate limit messages -> retryable with reset time), 429/5xx/timeouts -> retryable. Pagination limit 30 pages, then truncate and flag. `create_repair_branch` uses the Git Data API (blobs, tree, commit with parent `base_sha`, then `POST git/refs`), so the branch appears only complete.
- Local adapter per LLD §14: every git call through `run_git()` (isolated environment, killed on cancellation), plumbing commits with `update-ref` compare-and-swap, no worktrees.

## C6. Analysis (`analysis/*`) - WP-03, WP-04

- `discover_instruction_files(tree: Sequence[str]) -> list[str]`.
- `extract_entries(path: str, text: str) -> list[Entry]` (pure).
- `extract_claims(entry: Entry, manifest_names: set[str]) -> list[ClaimTokenWithSpans]` (pure).
- `async collect_evidence(snapshot, entries, forge) -> EvidenceBundle` (LLD §5.2, cap §12).
- `replacement_value(evidence, token) -> str | None` (LLD §5.4, pure).
- Pure functions get property-based edge tests (empty files, CRLF, unicode, nested fences).

## C7. Model layer (`model/*`) - WP-16, WP-17, WP-18

- See MODEL_PROVIDER_INTERFACE.md.
- Signatures of the WP-18 package win where they differ from this list (ruling 2026-11-28): `build_classify_requests(snapshot, entries, bundle, settings, run_id)` and `build_verify_request(snapshot, entries, bundle, run_id, *, secrets)`.
- `build_classify_requests(snapshot, entries, evidence, settings, run_id) -> (list[ClassifyRequest], ref_map: dict[str, str])` (batches of <= 12; `run_id` and nonce go into `meta` only) and `build_verify_requests(...)` (no proposed labels).

## C8. Pipeline stages (`pipeline/*`) - WP-06, WP-07, WP-18, WP-19

- `classify(ctx) -> ClassifyStageOutput` (halves a batch on `ModelOutputTruncated`; skipped entirely when nothing changed, T6).
- `verify(ctx) -> VerifyStageOutput` (independent labels; agreement computed in code).
- `fuse(...) -> tuple[FinalVerdict, ...]` (pure, LLD §7).
- `build_substitution_repair(entry, stale_tokens, evidence, tokens) -> Repair | None` (pure, LLD §6.1).
- `plan(ctx) -> PlanOutput` (pure given inputs): final verdicts, repairs, validations, **repair proposals only**.
- `compose_comment(...) -> str`, `compose_repair_pr(...) -> (title, body)`, `compose_statuses(...) -> list[ActionProposal]` (pure, LLD §11), called in REPORTING with ACTING outcomes (and in PLANNING only for the repair PR body).

## C9. Policy (`policy/*`) - WP-05, WP-06

- `load_policy(text: str | None) -> PolicyLoadResult` (pure; `yaml.safe_load`; text from the default branch tip).
- `mark_entries(entries, rules) -> list[Entry]` (sets `protected`, `policy_rule_id`).
- `dangling_rules(rules, default_branch_entries) -> tuple[str, ...]`.
- `guard_findings(base_entries, head_entries, rules, *, base_texts, head_texts) -> list[GuardFinding]`: `deleted`, `modified`, `context` with `cause_entry_ids` (LLD §3.2). The exemption for code-proven repairs is applied in PLANNING (WP-06), not here.
- `validate_repair(entry, repair: Repair, evidence, label: Label | None) -> RepairValidation` (R1..R10, LLD §6.2; R4 from evidence head values, no tree access).

## C10. Action gateway, in-flight registry, reconciliation (`actions/*`) - WP-09 (registry), WP-10 (gateway)

- `ActionGateway(forge, action_store, control_store, audit, settings, inflight)`; `execute(run_id, proposal)` per API_CONTRACTS §3.1, including the `sent` flag, truthful cancellation statuses and per-action reconciliation (`actions/reconcile.py`, AGENT_STATE_MACHINE §6).
- `InFlightRegistry` (ADR-019):
  - `async run(kind: Literal["forge_write", "model", "git"], coro: Coroutine[Any, Any, T], *, label: str = "") -> T`: a call made inside an already registered child (`contextvars`) awaits directly without registering again (LLD §14.1). Otherwise it creates a **child** task with `asyncio.create_task`, registers it, and awaits it. If the child was cancelled by the registry, the awaiting caller receives `ActionCancelled(kind, generation)`, never a raw `CancelledError`. The child is deregistered in `finally` **before** any clean-up runs, so clean-up writes cannot be cancelled by a later `cancel_all`.
  - Admission (WP-09 ruling, ADR-024). The registry holds an admission gate (`closed_generation: int | None`, `shutting_down: bool`). `run()` performs, in order: (1) `await kill_state()` (read-only DB read of `control_state`, injected at construction); if engaged, close the gate for that generation; (2) **linearisation point**: one synchronous block with no `await` that checks the gate and, if open, creates and registers the child task. A closed gate refuses: the coroutine is closed unstarted (`coro.close()`) and `ActionCancelled` (or `ShutdownCancelled`) is raised. `cancel_all(g)` first closes the gate synchronously, then cancels registered children; `cancel_all_for_shutdown()` sets `shutting_down` then cancels. Therefore an `engage` ordered before the linearisation point refuses the call and one ordered after it cancels the registered child; no call escapes both. `reopen()` (called by `KillSwitch.release` after its DB write, and by the watcher when it reads `released`) opens the gate; at startup the composition root closes the gate if the DB says `engaged`. Forge writes are additionally admitted by the gateway's own kill checks (WP-10); the registry gate does not replace them. Reconciliation reads (ruling 2026-11-28): the read-only forge calls made by `actions/reconcile.py` (and the LocalForge git reads they trigger) must run even while halting (API §3.1 step 8, ASM §6), so they bypass the gate: they use `InFlightRegistry.run_reconcile(coro, *, timeout_s=10)`, which neither checks the gate nor registers the child (a kill cannot cancel it) and is bounded by its timeout. Only `actions/reconcile.py` may call it (architecture rule). Owner: WP-09 adds `run_reconcile`; WP-10 and WP-14 use it; required before WP-10 merges.
- `cancel_all(generation: int) -> int`: cancels registered children only and returns the count. Idempotent per generation: it records the last generation it handled and returns 0 for a generation already handled. The worker task is never registered and never cancelled by the kill switch.
- Kinds used: `forge_write` (gateway), `model` (classify and verify calls), `git` (LocalForge subprocesses outside a gateway child).
  - `cancel_all_for_shutdown() -> int`: cancels registered children with the shutdown reason; awaiters receive `ShutdownCancelled`; `control_state` and generations are untouched (AGENT_STATE_MACHINE §6).
- `ActionGateway` reads the run's `Trigger` through `JobStore` (action params carry no repo) and, on a kill-switch cancellation, raises `KillSwitchEngaged` after recording the outcome (API_CONTRACTS §3.1 step 8).

## C11. Kill switch and control watcher (`control/*`) - WP-09

- `KillSwitch(control_store, inflight, audit)`: `engaged() -> bool` (DB read through the read connection, every call), `engage(reason, by)`, `release(reason, by)`.
- `engage`: one DB closure sets `engaged`, increments `control_state.generation` and appends `control.kill_engaged`; then `inflight.cancel_all(generation)`. Engaging an engaged switch increments the generation again (and cancels anything started since).
- Control watcher (`control/watcher.py`, ADR-017): polls `control_state` every 250 ms; when it is `engaged` and its `generation` is greater than the last generation the watcher saw, it calls `inflight.cancel_all(generation)`. Because `cancel_all` is idempotent per generation, an in-process `engage` followed by the watcher tick cancels once. A CLI `contextproof kill` (another process) reaches running calls within about 250 ms.
- Breakers are P1 (WP-P1a); when added they engage through the same `engage(reason, by="breaker")`, which writes `control_state` first and tolerates a failing audit append (logs to stderr).

## C12. Egress and content security (`security/*`) - WP-13

- `EgressClient(allowed_hosts: frozenset[str], timeout_s=20, transport: httpx.AsyncBaseTransport | None = None, *, loopback_port: int | None = None)`: `async request(method, url, **kw) -> httpx.Response`; `transport` lets tests inject `httpx.MockTransport`; blocks hosts outside the allowlist with `EgressBlocked` + `egress.blocked` audit. Redirects disabled. Loopback (WP-13 ruling, ADR-024): plain HTTP is allowed **only** when `loopback_port` is set, and then only to exactly `http://127.0.0.1:<loopback_port>` (host literal `127.0.0.1`, explicit port equal to `loopback_port`, no userinfo); `localhost`, `::1`, other `127.x` addresses, other ports, HTTPS to loopback and any loopback request from a client built without `loopback_port` are blocked. The clients used by GitHubForge and the Anthropic SDK are built without it; only the local self-call client (`contextproof local open-pr`, `demo` webhooks) passes `loopback_port=settings.port`. Allowlisted public hosts are HTTPS on the default port 443 only (an explicit other port is blocked).
- `sdk_http_client() -> httpx.AsyncClient`: same allowlist transport, passed to the Anthropic SDK as `http_client=` (MODEL_PROVIDER_INTERFACE §5.1).
- Default allowlist: `api.github.com`, `api.anthropic.com`, plus `CPA_EGRESS_EXTRA_HOSTS`.
- `redact`, `scan_outbound`, `code_span` per LLD §9.

## C13. Audit (`audit/*`) - WP-08

- `AuditLog(db, secrets)`: `append_in(conn, actor, type, payload, run_id=None) -> AuditEvent` (inside a DB closure), `async append(...)`, `subscribe() -> asyncio.Queue` for SSE, `async anchor(run_id) -> str` (first 12 hex of the run's latest event hash; WP-08).
- `verify_chain(db, run_id) -> VerifyReport {ok, first_bad_seq, anchors_ok}` over the run's contiguous `seq` range; `verify_file(path) -> VerifyReport` line to line (DATA_ARCHITECTURE §5).
- `export_trace(db, run_id, dir) -> Path` (contiguous range).

## C14. Dashboard (`server/dashboard.py`, `server/static/`) - WP-12

- Served as `index.html` + `app.js` + `app.css`, same origin; header `Content-Security-Policy: default-src 'self'`; no inline script or style; no external JS/CSS (`test_dashboard_no_inline_script`).
- Every dashboard and control route (`/`, static files, `/api/*`) checks the `Host` header (`127.0.0.1:<port>` or `localhost:<port>`), else 403 `HOST_NOT_ALLOWED`. The webhook and `/healthz` are not Host-checked (API_CONTRACTS §4).
- Panels: control state with Kill and Resume buttons; live event log; current run stage timeline with pending actions and their grace countdown; final verdict table; actions with truthful outcome statuses; decision record (entries considered and dropped, repairs rejected with rule ids, actions refused with the check); cost so far (run and day); model label, "replay of <model>" for replayed calls.
- Admin token: entered once and kept in `sessionStorage`; `contextproof demo run` serves the page with its session token pre-filled.
- SSE reconnects automatically (`EventSource` default) and replays the last 200 events on connect.
- Owns all `/api/control` routes.

## C15. Harnesses and judge path (`harness/*`, `cli/demo.py`) - WP-21, WP-23, WP-24

- `demo_repo.build(path) -> DemoRepo` creates the scripted history with fixed author and dates (DEMO_PLAN.md).
- `demo run`: fresh DB unless `--keep-state`; session admin token printed and pre-filled; three demo PRs; keeps serving until Ctrl-C (`--exit-when-done` for CI); grace 1,500 ms (DEPLOYMENT_ARCHITECTURE §3).
- `demo kill`: starts one demo run and engages the switch while its first write is pending; prints the outcome.
- `trap.run(zip_path, out_dir)` and `benign.run(scenarios_dir)` drive the real server pipeline in-process (local mode), see TRAP_PACK_TEST_PLAN.md and TEST_STRATEGY.md.
