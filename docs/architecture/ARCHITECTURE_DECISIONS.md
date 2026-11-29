# Architecture decision records

Format: context, decision, consequences. Status `Accepted` unless marked `Revised` (changed in revision 2 in response to the Fable review; the finding id is given). docs/review/REMEDIATION_REGISTER.md lists every finding and its resolution.

## ADR-001 Single process, SQLite, no broker
- Context: 57 hours to freeze; judges must run it in 15 minutes; one sandbox repository.
- Decision: one Python process (FastAPI + asyncio worker), SQLite in WAL mode for queue, state and audit.
- Consequences: no horizontal scaling (non-goal). Recovery is simple and testable. Upgrade path: Postgres + separate worker if ever multi-tenant.

## ADR-002 The model has no tools
- Context: the Trap Pack and real repositories put attacker-controlled text in front of the model. Tool access converts injection into action.
- Decision: classifier and verifier calls declare no tools; outputs are schema-validated proposals; actions are derived deterministically in PLANNING and executed only by the gateway.
- Consequences: autonomy lives in deterministic orchestration, which is deliberate and easier to audit. The model cannot fetch extra context on its own; the evidence engine must gather it.

## ADR-003 Deterministic action gateway as the only write path
- Decision: all forge writes go through `ActionGateway`, enforced by an architecture test that scans imports and calls.
- Consequences: one place for allowlist, scope, caps, idempotency, kill switch, truthful outcomes and audit. Guardrails live in code, not in the prompt.

## ADR-004 Two ports only: ForgePort and ModelProvider
- Decision: each has two P0 adapters (GitHub/Local, Anthropic/Replay). No other abstraction layers.
- Consequences: a later specialised model or GitLab support would each be one adapter. The specialised-model adapter is deferred and not implemented (MODEL_PROVIDER_INTERFACE §5.3).

## ADR-005 Local mode drives the same pipeline through signed synthetic webhooks
- Decision: local triggers POST to `/webhooks/github` with a real HMAC signature.
- Consequences: judge path and Trap Pack harness exercise ingestion, dedupe and signature code, not a side door.

## ADR-006 Replay provider keyed by a run-independent request hash (Revised: ARCH-01, MOD-08, COMP-04)
- Context: judges should not need an API key; "hardcoded outputs" score badly. Revision 1 hashed the whole request, including `run_id`, so every judge run missed.
- Decision: requests are split into `meta` (run id, nonce; never hashed) and `payload`. `request_hash = sha256(canonical_json({role, model, prompt_version, schema_version, payload}))`; the payload holds no run, job or delivery ids or timestamps, and refs and evidence ids are deterministic. Fixtures store the redacted request payload with the response. Any input change produces `ReplayMiss` and the run degrades visibly.
- Consequences: the same repository state replays on any machine; a judge can read what the model was asked. Replay runs are labelled "replay of <model>" in dashboard, comments and traces; the demo video and `traces/live/` use live runs only. Prompt or evidence changes invalidate fixtures by design (freeze before recording).

## ADR-007 Independent verifier; provisional Sonnet classifier and Haiku verifier (Revised: MOD-02, MOD-03)
- Decision: the verifier labels flagged entries itself; it receives entry and evidence but no proposed label, rationale, confidence or stale tokens; agreement is computed in code. Disagreement downgrades to `INSUFFICIENT_EVIDENCE`. No verifier, no model-sourced repair. Provisional runtime pair: classifier `claude-sonnet-5-5`, verifier `claude-haiku-5-5`; the pair is decided at Gate V2 by a bake-off on the benign scenarios (Sonnet vs Haiku as classifier, Opus only if budget allows), recorded in `tests/benign/RESULTS.md`, target trigger-to-PR <= 60 s live.
- Consequences: the verifier is a quality control against random classifier error, not a security boundary (both models read the same untrusted text); the security controls are ADR-002, ADR-003 and ADR-021. Cheap enough to run on every flagged entry.

## ADR-008 Policy registry read from the default branch tip (Revised: SECF-04)
- Context: a PR could edit `.contextproof/policy.yml` to unprotect a rule; a PR into a non-default branch could rely on an unprotected copy of the policy on that branch.
- Decision: policy rules are always loaded from the tip of the repository's default branch, whatever the PR's base. Edits to the policy file in a PR are shown in the comment and never take effect for that run; the agent may never write the file.
- Consequences: changing protection requires a merged change to the default branch, reviewed by humans. A compromised default branch is out of scope.

## ADR-009 Outbound text is templated
- Decision: comments and PR bodies are composed from templates, instruction-file entries, evidence fields and validated repairs. Every untrusted fragment is rendered inside a code span (LLD §9). Model rationale is never posted. Comments and PR bodies say "Posted by ContextProof Agent (automation)".
- Consequences: injected text in diffs cannot be echoed to GitHub as links, mentions or HTML; explanations are less fluent but evidence-based.

## ADR-010 Commit statuses, not check runs
- Context: check runs require a GitHub App; a fine-grained PAT can write commit statuses.
- Decision: two statuses, `contextproof/memory` (non-blocking by default; `failure` only with `block_on_stale: true`) and `contextproof/policy-guard` (blocking for guard findings and `POLICY_CONFLICT`).
- Consequences: simpler setup for judges and the demo. A GitHub App with Checks is a later upgrade.

## ADR-011 Fine-grained PAT on one repository plus branch rulesets
- Decision: PAT with Contents RW, Pull requests RW, Commit statuses RW, Metadata R on one repository. Ruleset on `main` requires PRs; ruleset on `contextproof/**` restricts updates and deletions. No Workflows permission, so GitHub itself rejects pushes that touch `.github/workflows/`.
- Consequences: Contents RW is repository-wide at the token level; ref restriction to `contextproof/repair/*` is enforced by the gateway and by the rulesets (defence in depth).

## ADR-012 HALTED is terminal; reruns are new attempts
- Decision: releasing the kill switch does not resume halted runs. A later delivery for the same head, or `contextproof rerun RUN_ID`, creates a new attempt (`attempt_no + 1`) for a `FAILED` or `HALTED` job; action idempotency keys are attempt-independent.
- Consequences: fail-safe; no surprise actions after a kill, yet a failed or halted head can be processed again without a new commit.

## ADR-013 Exclude PR title, PR body and commit messages from model input
- Context: ContextProof research found commit subjects leak labels; they are also the cheapest injection vector.
- Decision: the request models forbid these fields (`extra="forbid"`).
- Consequences: slightly less context for decision changes ("migrate to pnpm" in a PR title); manifest evidence usually covers it, and decisions are reported, not edited (ADR-021).

## ADR-014 Serial worker, single process, no leases (Revised: ARCH-14)
- Decision: one job at a time in one process. No leases or heartbeats; on startup every non-terminal job is runnable from its last checkpoint. `ponytail:` per-repository concurrency only if throughput matters.
- Consequences: no locking complexity; running two server processes against one database is unsupported (documented). Superseded-run checks keep latency acceptable.

## ADR-015 Trap Pack contamination control
- Decision: the architect and implementers do not open trap files, `EXPECTED.md` or `manifest.json` before the first recorded harness run. The harness extracts only `traps/`. A contamination test (P1) fails if any 8-word sequence from trap files appears in `src/`.
- Consequences: honest results. Fixes after the first run are allowed and must keep both traces (Trap Pack rules).

## ADR-016 Python stdlib over extra dependencies where equivalent
- Decision: stdlib `sqlite3`, `hmac`, `hashlib`, `argparse`, `asyncio` subprocesses, `difflib`; dependencies limited to `fastapi`, `uvicorn`, `httpx`, `pydantic`, `anthropic`, `pyyaml`; dev: `pytest`, `pytest-asyncio`, `ruff`. Pin exact versions with `uv add` in WP-01.
- Consequences: smaller supply-chain surface; adding a dependency needs an ADR line.

## ADR-017 Server-side control watcher with engagement generations (Revised: ARCH-02)
- Context: `contextproof kill` from the CLI writes the database from another process and cannot cancel tasks inside the server. Revision 1 let the watcher cancel a second time after an in-process engage.
- Decision: the server polls `control_state` every 250 ms. Every engage increments `control_state.generation`. The watcher calls `InFlightRegistry.cancel_all(generation)` only for a generation newer than the last it saw, and `cancel_all` is idempotent per generation.
- Consequences: CLI kills reach running calls within about 250 ms; an API kill cancels exactly once; one cheap primary-key read per tick.

## ADR-018 Single-thread database executor (new: ARCH-03)
- Context: an `asyncio` lock released by a cancelled awaiter, plus a thread still running the transaction, let two transactions interleave on one connection.
- Decision: one `ThreadPoolExecutor(max_workers=1)` owns the write connection (`isolation_level=None`). Each DB operation is one synchronous closure that runs `BEGIN IMMEDIATE ... COMMIT/ROLLBACK` entirely inside that thread, never spanning an await. Callers await `asyncio.shield(fut)` and, if cancelled, wait for the closure to finish before re-raising. A read-only connection on its own thread serves dashboard and control-state reads (DATA_ARCHITECTURE §3).
- Consequences: transactions are atomic under cancellation; the audit chain cannot fork; a CLI kill is visible during a slow write. A pathological statement can block the write thread, bounded by `busy_timeout`.

## ADR-019 Cancellable work runs as registered child tasks (new: ARCH-02)
- Context: registering "the current task" registered the worker itself, so a kill cancelled the worker and could interrupt its own clean-up.
- Decision: every cancellable call (forge write, model call, git subprocess) runs through `InFlightRegistry.run(kind, coro)`, which creates a child task, registers it, awaits it, and deregisters it in `finally` before any clean-up. Only children are cancelled; the worker task never is. Awaiting a cancelled child raises the domain error `ActionCancelled`, which the gateway turns into a truthful outcome and the worker into `HALTED`.
- Consequences: exactly one `action.outcome` per action; the worker survives every kill and processes the next job after `resume`.

## ADR-020 Isolated git execution and plumbing commits (new: ARCH-08, ARCH-09, SECF-02, SECF-09)
- Context: git read the judge's global configuration (diff algorithm, prefixes, signing, hooks), repository hooks and drivers could run, worktree writes followed symlinks, and synchronous subprocesses blocked the event loop.
- Decision: every git process starts through `run_git()`: `asyncio.create_subprocess_exec`, killed and reaped on timeout or cancellation; `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0`, fixed author and committer; `-c core.hooksPath=/dev/null -c commit.gpgsign=false -c core.fsmonitor=false`; diffs with `--no-ext-diff --no-textconv --diff-algorithm=myers --src-prefix=a/ --dst-prefix=b/`. Commits are built with plumbing (`hash-object -w --no-filters`, temporary index, `write-tree`, `commit-tree`, `update-ref <ref> <new> <old>`); no worktrees. Trees are read with modes; only regular blobs count (LLD §14).
- Consequences: reproducible diffs and replay hashes on any machine; no user hooks, signing prompts or symlink writes; kill latency unaffected by slow git. Git version differences remain a risk (second-platform CI optional).

## ADR-021 Models never write instruction text (new: SECF-01)
- Context: model-written repair text was a privileged write into the file that steers every coding agent; a validator that checked new tokens against the PR's own head tree could not bound it.
- Decision: model outputs carry label, confidence, cited evidence, `stale_tokens`, rationale (audit only) and `untrusted_instruction_observed`; no repair text. Repairs are built by `build_substitution_repair()` for `STALE_FACT` only, replacing a claim token only with a deterministic head value from `changed=true` evidence (`PATH_RENAMED` target, `SCRIPT_RENAMED` new name, changed `VERSION_DECLARED` value). Validator rules R9 (nothing outside claim tokens changes) and R10 (each replacement comes from its changed evidence) enforce this independently (LLD §6). `SUPERSEDED_DECISION`, `POLICY_CONFLICT` and semantic `STALE_FACT` without a deterministic replacement (for example Jest replaced by Vitest, reported through `DEPENDENCY_DECLARED`) become findings with a human-review recommendation and no edit.
- Consequences: an injection can at worst mislabel an entry; it cannot add a sentence, a marker or a new instruction. Fewer entries are auto-repaired; decision rewrites are deferred. Residual risk: a rename the evidence misreads, visible as a one-token diff in a human-merged PR.

## ADR-022 Gate S0 contract corrections (new: Fable verification C1-C4, R2-05)
- Context: four interactions between revision-2 fixes (FABLE_VERIFICATION §2) and nine package-vs-contract drifts (R2-05) would have been implemented by the lanes.
- Decision: (1) Two idempotency-key families: create-once actions keep attempt-independent keys; `upsert_comment` and `set_status` keys include the attempt number and a content id; `set_status` cap 4 (LLD §8). (2) Unprotected entries edited in a PR are verified repairs, unresolved changes checked against head facts, or (if protected) still classified with the guard firing (LLD §2.1); new types `VerifiedRepair`, `PlanOutput.verified_repairs`, `PlanOutput.effective_guard_findings`, `GuardFinding.cause_entry_ids`. (3) The guard exempts only changes re-derived in code as deterministic repairs (LLD §3.2). (4) A replacement requires that the entry asserted the base fact; partial directory moves are not renames; every token code proves stale must be replaceable; normative entries are never auto-edited (LLD §5.4, §5.5, §6, R2). (5) Contract alignments: `create_repair_branch` `files` is `dict[str, str]` with a parallel `scope` object; child kind `forge_write`; Host check on dashboard and control routes only (403); `validate_repair` takes a `Repair`; `Database.read(op)`; `ModelUsage` defined in `domain/models.py`; `ShutdownCancelled`; `jobs.started_at`; COMMIT failure rolls back.
- Consequences: reruns always leave GitHub statuses matching the latest attempt; the follow-through run turns green after the agent's own repair is merged; the guard keeps catching hostile context changes; fewer entries are auto-repaired (normative ones and partial moves go to review). Details and tests: docs/review/S0_CONDITIONS_RESOLUTION.md.

## ADR-023 Gate S0 remediation: replace-proof audit and sent-row rules (new: S0 merge review)
- Context: the S0 merge review found that `INSERT OR REPLACE` bypassed the audit triggers, and that an action row already dispatched (`sent=1`) could be retaken or overwritten without first asking the forge what happened.
- Decision: (1) the write connection enables `recursive_triggers=ON`, verified at open (DATA §3). (2) A row with `sent=1` that is not `executed`/`executed_before_cancel` is never re-dispatched before read-only reconciliation (ASM §6), whatever its status (`attempted`, `cancel_requested`, `cancel_outcome_unknown`, `failed`). Effect present -> `executed` (or `executed_before_cancel` if the row was in a cancel state). Effect absent -> the row is first closed as `failed` with detail `RECONCILED_NO_EFFECT` (one `action.outcome` for that dispatch), then retaken (`mark_attempted` resets `sent=0`). Read failure -> `cancel_outcome_unknown`, no retake. `ActionStore` refuses `mark_attempted` on `sent=1` rows in `attempted`, `cancel_requested` or `cancel_outcome_unknown`, and refuses `cancelled`, `blocked_policy`, `blocked_kill_switch` or `skipped_duplicate` onto any `sent=1` row.
- Consequences: a dispatched write can never be recorded as "not sent" or silently repeated; one extra forge read per retaken row.

## ADR-024 Parallel-integration contract rulings (new: WP-03, WP-09, WP-13, WP-15, WP-16 review)
- Context: integration review of five lane branches found fail-open or contradictory behaviour: private-key bodies surviving redaction and an unrestricted HTTP loopback (WP-13); a model call admitted after the kill switch engaged (WP-09); unknown models priced at zero (WP-16); same-delivery redelivery both required and forbidden to retry (WP-15 vs AT-13); oversized instruction input analysable as clean (WP-03).
- Decision: (1) redact whole private-key blocks in every PEM, OpenSSH, PGP and PuTTY form, failing closed on incomplete blocks, before any truncation (LLD §9); loopback only to `127.0.0.1:<CPA_PORT>` on clients built with `loopback_port`, none on forge or SDK clients (CD C12). (2) `InFlightRegistry` admission gate: persistent-state read, then one synchronous check-and-register as the linearisation point; `cancel_all` closes the gate before cancelling; release reopens; startup closes from the DB (CD C10, KSD §3a). (3) Fail-closed, reserving budget admission: unpriced models never dispatch unless `CPA_EXTRA_MODEL_PRICES` prices them; reservations are written atomically before dispatch (MPI §3, §4; DATA `model_calls.outcome`). (4) Delivery, job, attempt and action identities separated; a same-id redelivery retries only a `FAILED`/`HALTED` latest attempt, within `CPA_MAX_ATTEMPTS_PER_JOB_KEY`; `rerun` only on the latest attempt; supersession protects stale heads (ASM §1.3). (5) Incomplete instruction input (over 200 KB, refused over 1 MB, beyond 20 files, entries over 2,000 chars) is never `VALID`, never repaired, never `SKIPPED`; `memory=error`; `policy-guard=error` when a protected rule's file is incomplete and no finding is provable (LLD §2.2, ASM §4.6); new fields `Snapshot.oversized_files`, `ExtractOutput.incomplete_files`, `ExtractOutput.incomplete_rule_ids`, reason `INPUT_TOO_LARGE`. (6) WP-03 owns `tests/security/test_sec_14_instruction_limits.py` and `tests/security/test_sec_18_instruction_paths.py` as mandatory QG G4 files.
- Consequences: every limit now degrades visibly instead of passing silently; one extra read-only DB query per model call; unknown models need an explicit owner price; a failed run can be retried with GitHub's Redeliver button without duplicate branches or PRs. Details: docs/review/INTEGRATION_RULINGS.md.

## ADR-025 Anthropic adapter invocation, effort, ledger states, verifier independence (new: WP-17 review, 2026-11-29)
- Context: the WP-17 live probe (anthropic 0.125.0) showed `messages.parse` validates the text before `stop_reason` is readable, so truncation surfaced as a schema error; effort was accepted but unspecified; failed calls kept worst-case reservations; verifier independence was set only at startup; the live cap rose to $20.
- Decision: (1) the adapter uses `with_raw_response.create` with `output_config.format` (body identical to `messages.parse`), reads `stop_reason` before validating (MPI §5.1). (2) Effort `low` for both roles, frozen with `PROMPT_VERSION`, revisited only by the WP-24 bake-off. (3) `VerifyStageOutput.independent` computed per run from configured and answering models; reporting uses it. (4) `from_settings` receives the runtime's egress client and audit log; the runtime closes egress. (5) Project live cap $20 (owner, 2026-11-29). (6) `model_calls.dispatched` separates reserved, dispatched and settled spend; reservations are released only when non-dispatch is committed; legacy rows are never rewritten. (7) Fallback parameter compatibility is verified live; fallback behaviour and refusal handling remain stub-tested.
- Consequences: truncation halving works live; held spend from failed-before-send calls no longer counts against the cap; reports state honestly when the verifier was not independent; changing effort invalidates fixtures by rule.
