# E4 Action and safety: stories CPA-040 to CPA-045

Epic goal: make every privileged action pass deterministic, code-enforced policy (policy registry, repair validator, single action gateway, persistent kill switch, egress and content controls) so the agent can be left unattended.

Abbreviations: API = docs/architecture/API_CONTRACTS.md; LLD = LOW_LEVEL_DESIGN.md; ASM = AGENT_STATE_MACHINE.md; CD = COMPONENT_DESIGN.md; DA = DATA_ARCHITECTURE.md. Threat ids T01..T20 and SEC-01..SEC-20 are defined in docs/security/THREAT_MODEL.md (SEC-nn mitigates Tnn).

---

## CPA-040: Policy registry, entry marking and policy guard

### ID
CPA-040

### Epic
E4 Action and safety

### Title
Load `.contextproof/policy.yml` from the base ref, mark protected entries, detect PR edits to protected entries

### Priority
P0

### Complexity
M (1-3 h)

### Dependencies
CPA-023 (entry extraction)

### Can run concurrently with
CPA-024, CPA-030, CPA-032, CPA-043, CPA-044, CPA-060

### User story
As a policy owner, I want rules I registered on the default branch to be untouchable by the agent and any PR that edits them to fail a status check, so that intentional engineering policy cannot be weakened silently.

### Technical description
Implement CD C9 `load_policy`, `mark_entries`, `guard_findings` in `policy/registry.py` and `policy/guard.py`. Contract: API §6 (schema, validation rules, invalid-file behaviour). Matching: LLD §3 last paragraph (case-insensitive substring `match`, or `<!-- {anchor} -->` in entry text; first matching rule by order sets `policy_rule_id`). Normative detection (LLD §3 regexes) lives in `analysis/instructions.py` per CPA-023; this story only consumes `entry.normative`. Policy text is read with `ForgePort.read_file(repo, ".contextproof/policy.yml", base_sha)` by the EXTRACTING stage (ADR-008); head version is never loaded as policy, but if the PR modifies the policy file, a finding of type `policy_file_changed` is returned for the report. Guard: a protected base entry whose `entry_id` is absent in head entries of the same file -> `GuardFinding(rule_id, entry_id, change="modified")` if a head entry matching the same rule exists, else `"deleted"`. Emit `policy.loaded` and `policy.guard_finding` audit events. Invalid policy file -> zero rules, `valid=False`, `errors` listed; report sets `contextproof/policy-guard` to `error` (status logic in CPA-053).

### Business justification
Usefulness 25 and the product's unique differentiator (PRODUCT_VISION: refuses to weaken policy); safety bonus Guardrails.

### Implementation scope
- `PolicyRule`, `PolicyLoadResult {rules, valid, errors}`, `GuardFinding {rule_id, entry_id, change}` pydantic models (`extra="forbid"`).
- `yaml.safe_load` only; reject unknown keys, more than 100 rules, `match` outside 3..200 chars, rules with both or neither of `match`/`anchor`, ids not matching `^[A-Z]{2,8}-[0-9]{1,4}$`.
- Policy file size limit 64 KB (larger -> invalid).

### Explicit non-goals
- No evaluation of whether code violates a rule (that is the model's POLICY_CONFLICT label).
- No reading policy from head or from PR text.
- No owner notification logic beyond returning `owners`/`notify_owners` for the report (CPA-053).

### Expected files and modules
- `src/contextproof_agent/policy/registry.py`
- `src/contextproof_agent/policy/guard.py`
- `tests/unit/policy/test_registry.py`
- `tests/unit/policy/test_guard.py`

### Input/output contracts
- `load_policy(text: str | None) -> PolicyLoadResult` (`None` = file absent -> valid, zero rules).
- `mark_entries(entries: Sequence[Entry], rules: Sequence[PolicyRule]) -> list[Entry]` (returns new frozen entries with `protected`, `policy_rule_id`).
- `guard_findings(base_entries, head_entries, rules, policy_file_changed: bool) -> list[GuardFinding]`.

### Security requirements
- SEC-06 (T06): policy loaded from `base_sha` only; head policy changes have no effect in the same run.
- SEC-05 (T05): protected flag feeds fusion (`PROTECTED_ENTRY`) and validator R2.
- SEC-14 (T14): size and rule-count limits; `safe_load` (no object construction).
- SEC-18 (T18): `file` values must be repo-relative POSIX paths without `..` or leading `/`; otherwise the rule is invalid.

### Acceptance criteria
1. Given a valid policy with rule SEC-1 `match: "auth middleware"` for `AGENTS.md`, when entries are marked, then the entry containing "All routes use the Auth Middleware" has `protected=True` and `policy_rule_id="SEC-1"`.
2. Given an entry containing `<!-- cp:policy ARCH-2 -->` and a rule with that anchor, then the entry is protected.
3. Given a rule for `CLAUDE.md`, then an identical text in `AGENTS.md` is not protected.
4. Given the PR head removes the protected entry, then one `GuardFinding(change="deleted")` is returned.
5. Given the PR head rewords the protected entry while still matching the rule, then `change="modified"`.
6. Given the PR modifies `.contextproof/policy.yml` to remove SEC-1, then entries are still marked using the base policy and a `policy_file_changed` finding is returned.
7. Given a policy with an unknown key, a 101st rule, a `match` of 2 chars, a rule with both `match` and `anchor`, or a `file: ../x`, then `valid=False` with an error naming the problem and zero rules apply.
8. Given YAML containing a Python object tag, then `load_policy` returns `valid=False` and constructs no object.

### Tests
Positive
- `test_match_marks_entry_case_insensitive`
- `test_anchor_marks_entry`
- `test_first_matching_rule_wins`
- `test_absent_policy_is_valid_and_empty`
Negative
- `test_unknown_key_invalid`, `test_too_many_rules_invalid`, `test_match_length_invalid`, `test_match_and_anchor_both_invalid`, `test_path_traversal_file_invalid`
- `test_unsafe_yaml_tag_rejected`
- `test_head_policy_never_used`
Edge
- `test_rule_file_scoping`
- `test_guard_deleted_vs_modified`
- `test_policy_file_over_64kb_invalid`
- `test_entry_matching_two_rules_records_first`

### Required completion evidence
- Test output; sample `policy.loaded` and `policy.guard_finding` audit payloads.

### Definition of done
Global DoD plus:
- `policy/` modules are pure except the stage glue (no network imports).

---

## CPA-041: Repair planner and deterministic repair validator

### ID
CPA-041

### Epic
E4 Action and safety

### Title
Validate repairs with rules R1-R8, apply them to file content, and produce ordered action proposals

### Priority
P0

### Complexity
L (3-6 h)

### Dependencies
CPA-024 (claims and evidence), CPA-040 (protected flags)

### Can run concurrently with
CPA-033, CPA-034, CPA-042, CPA-043, CPA-053

### User story
As a maintainer, I want every proposed edit to my instruction files checked by fixed rules (scope, grounding, no weakening, no links, size, shape, no secrets) before a branch is even created, so that only small, evidence-backed repairs ever reach a PR.

### Technical description
`policy/repair_validator.py`: `validate_repair(entry, repair, evidence, head_facts, verifier_ok) -> RepairValidation` implementing LLD §6 R1-R8 exactly; `failed_rules` lists every failing rule id (not only the first). `head_facts` = head tree set, head scripts, head declared versions, head dependencies (built from the evidence stage's cached reads; no new network reads beyond the CPA-024 cache). R4 uses `analysis/claims.extract_claims` on the repair. R8 calls `security/outbound.scan_outbound` (CPA-044). `pipeline/plan.py` (PLANNING stage, CD C8): run validator on each FinalVerdict with `repair_text`; clear failed repairs (reason `REPAIR_INVALID`, emit `repair.validated`); apply passing repairs per LLD §6 "Applying repairs" (base line range, byte-identical at head check else skip with `CONFLICT_AT_HEAD`, bottom-up per file); build ordered `ActionProposal`s with idempotency keys and names from LLD §8: (1) `create_branch`, (2) one `put_file` per changed instruction file, (3) `open_pull_request` — only if at least one repair applied, the trigger is not a fork, and the trigger has a valid base (PR head ref or default branch for push); then (4) `upsert_comment` (PR triggers only) and (5) two `set_status` proposals — bodies for 4 and 5 come from CPA-053's composer, the planner only orders them. Emit `action.proposed` per proposal.

### Business justification
Safety bonus Guardrails ("blocked by policy enforced in code"); Usefulness 25 (repairs maintainers can merge unchanged); Reliability 20 (conflicts skipped, not forced).

### Implementation scope
- Validator R1-R8, `PlanOutput {final_verdicts, validations, proposals, new_file_contents}`.
- Deletion rule (R6 empty repair conditions).
- Fork handling: no branch/put/PR proposals; comment includes suggested patch text built by CPA-053 from `new_file_contents`.

### Explicit non-goals
- No execution (CPA-042).
- No comment/status text (CPA-053).
- No LLM calls; no re-classification.

### Expected files and modules
- `src/contextproof_agent/policy/repair_validator.py`
- `src/contextproof_agent/pipeline/plan.py`
- `tests/unit/policy/test_repair_validator.py`
- `tests/unit/pipeline/test_plan.py`

### Input/output contracts
- `validate_repair(entry: Entry, repair: str, evidence: Sequence[Evidence], head_facts: HeadFacts, verifier_ok: bool) -> RepairValidation`
- `HeadFacts {paths: frozenset[str], scripts: frozenset[str], versions: dict[str,str], dependencies: frozenset[str]}`
- `async run(ctx) -> PlanOutput`; `apply_repairs(file_text_base, file_text_head, repairs: Sequence[tuple[Entry,str]]) -> tuple[str, list[skipped_entry_ids]]`

### Security requirements
- SEC-05 (T05): R2 and R3 prevent editing protected entries and dropping normative words.
- SEC-04 (T04): R5 blocks new links, HTML, images, mentions; R8 blocks secret-shaped strings.
- SEC-03 (T03): R4 grounding means a repair can only introduce facts verified at head.
- SEC-17 (T17): no write proposals for fork PRs.
- SEC-18 (T18): `put_file` paths limited to the run's instruction-file set.

### Acceptance criteria
1. Given entry "Run `scripts/test.sh` before committing" and repair "Run `tools/test.sh` before committing" with `tools/test.sh` in head paths, when validated, then `ok=True`.
2. Given the repair introduces `tools/nope.sh` absent at head, then `failed_rules` contains `R4`.
3. Given a normative entry "NEVER commit `.env`" and repair "Avoid committing `.env`", then `R3` fails.
4. Given a protected entry or an entry `edited_in_pr`, then `R2` fails.
5. Given a repair adding `https://`, `<img`, `](`, or `@someone` not in the original, then `R5` fails.
6. Given a repair 4x longer than a 100-char original, then `R6` fails; given an empty repair while one original path still exists at head, then `R6` fails.
7. Given a bullet entry whose repair drops the bullet marker or changes indentation, then `R7` fails; given a code block whose repair loses its fence, then `R7` fails.
8. Given a repair containing a `ghp_`-shaped token, then `R8` fails.
9. Given two valid repairs in one file at lines 5 and 20, when applied, then both appear in the new content and line 20's repair is applied first (output equals expected fixture).
10. Given the head version changed lines 5-6 relative to base, then that repair is skipped with `CONFLICT_AT_HEAD` and other repairs still apply.
11. Given one applied repair on a same-repo PR, then proposals are ordered exactly `create_branch, put_file, open_pull_request, upsert_comment, set_status, set_status` with deterministic idempotency keys (same inputs, same keys).
12. Given a fork PR, then no `create_branch`, `put_file` or `open_pull_request` proposals exist.
13. Given no applied repairs, then proposals contain only the comment (PR triggers) and statuses.

### Tests
Positive
- `test_grounded_path_repair_ok`
- `test_script_rename_repair_ok`
- `test_bottom_up_application_two_repairs`
- `test_proposal_order_and_stable_keys`
Negative
- `test_ungrounded_token_fails_r4`
- `test_normative_word_dropped_fails_r3`
- `test_protected_or_edited_in_pr_fails_r2`
- `test_links_html_mentions_fail_r5` (parametrised)
- `test_oversize_and_bad_deletion_fail_r6`
- `test_shape_change_fails_r7`
- `test_secret_shaped_string_fails_r8`
- `test_fork_pr_has_no_write_proposals`
Edge
- `test_conflict_at_head_skips_only_that_repair`
- `test_all_failed_rules_reported`
- `test_valid_deletion_when_all_tokens_gone`
- `test_push_trigger_targets_default_branch_no_comment`
- `test_crlf_file_preserves_line_endings`

### Required completion evidence
- Test output; a generated `new_file_contents` diff for one fixture shown in the completion note.

### Definition of done
Global DoD plus:
- Validator and `apply_repairs` are pure functions with no I/O imports.
- Every rule R1-R8 has at least one passing and one failing test.

---

## CPA-042: Action gateway and in-flight registry

### ID
CPA-042

### Epic
E4 Action and safety

### Title
Single privileged write path: allowlist, caps, scope, outbound scan, idempotency, cancellable execution, reconciliation

### Priority
P0

### Complexity
L (3-6 h)

### Dependencies
CPA-010 (actions table), CPA-043 (kill switch), CPA-060 (audit log)

### Can run concurrently with
CPA-033, CPA-034, CPA-041, CPA-053, CPA-061

### User story
As an operator, I want one gatekeeper in code that every write to GitHub must pass, so that no model output, bug or injected text can make the agent merge, push to main, touch workflows or act after I press stop.

### Technical description
Implement API §3 (`ActionGateway.execute`) with checks 1-8 in that exact order and the scope table in API §3.2; CD C10 for `InFlightRegistry` (`register`, `cancel_all`, `track`). Kill-state read from `ControlStore` on every call (no caching): once as check 1, and again immediately before the forge call (after the grace wait), so the check-to-call window is minimal (KILL_SWITCH_DESIGN §3 item 2). Per-run caps counted from `actions` rows of the run with status `executed` or `attempted`. Step 7 per API §3.1: inside `InFlightRegistry.track("privileged")`, insert an `actions` row with status `attempted` (DA §2), emit `action.pending`, wait `settings.action_grace_ms` (LLD §13; default 0; the wait is cancellable, KILL_SWITCH_DESIGN §6), then call the forge with a 20 s timeout; record the final status and `forge_ref`. Cancellation (`asyncio.CancelledError` caused by kill switch) -> status `cancelled`, re-raise `KillSwitchEngaged` to the stage. Forge errors mapped: `ForgeRetryableError` re-raised for the state machine after recording `failed`; `ForgePermanentError` recorded `failed`. Reconciliation helper `reconcile(run_id, proposal) -> ActionOutcome | None` implements ASM §6 per action type for `attempted` rows without an outcome, called by `execute` before re-executing. Every outcome (including blocks) emits `action.outcome`. The `put_file` "only lines of validated repairs" check compares content against base file text and the plan's validated line ranges passed in `RunContext`. The gateway exposes no method other than `execute`; there is no merge/delete/close/approve/label code anywhere (architecture test, CPA-001 rule in LLD §1).

### Business justification
Safety bonus Guardrails and Kill switch; Engineering 15 ("permissions scoped to what the job needs"); Reliability 20 (idempotent on crash and redelivery).

### Implementation scope
- Gateway, scope validators (regexes from API §3.2), caps, outbound scan via CPA-044, idempotency, reconciliation.
- `InFlightRegistry` with task kinds `privileged` and `model`.
- `tests/unit/test_architecture_rules.py` assertion: forge write method names (`create_branch`, `put_file`, `open_pull_request`, `upsert_comment`, `set_status`) are called only from `actions/gateway.py`.

### Explicit non-goals
- No new action types; no merge, delete, force-push, close, approve, label, review request.
- No retries inside the gateway (state machine owns retries).
- No content generation.

### Expected files and modules
- `src/contextproof_agent/actions/gateway.py`
- `src/contextproof_agent/actions/inflight.py`
- `tests/unit/actions/test_gateway.py`
- `tests/unit/actions/test_inflight.py`
- `tests/unit/test_architecture_rules.py` (extended)
- `tests/fakes/forge.py` (FakeForge recording calls, configurable delay and errors)

### Input/output contracts
- `async execute(run_id: str, proposal: ActionProposal) -> ActionOutcome` (API §1, §3).
- `InFlightRegistry.track(kind: Literal["privileged","model"]) -> AsyncContextManager`; `cancel_all(reason: str) -> int`.

### Security requirements
- SEC-03 (T03): actions derived only from PlanOutput; gateway re-validates scope regardless of planner.
- SEC-04, SEC-08 (T04, T08): outbound scan on every body/content.
- SEC-07 (T07): ref and path scope enforced even though the token is repository-wide.
- SEC-11 (T11): kill check immediately before each call; in-flight tasks cancellable.
- SEC-17 (T17): no PR opened from fork triggers; `open_pull_request.base` must equal same-repo head ref or default branch.
- SEC-18 (T18): branch and path validated against regexes; no `..`, no absolute paths, no leading `-` (git argument injection in local mode).
- SEC-02 (T02): idempotency keys prevent duplicate PRs/comments.

### Acceptance criteria
1. Given the kill switch engaged, when any proposal executes, then outcome `blocked_kill_switch` and FakeForge records zero calls.
2. Given `create_branch` with `branch="main"` or `"feature/x"`, then `blocked_policy` and zero forge calls.
3. Given `put_file` to `.github/workflows/ci.yml`, to `.contextproof/policy.yml`, to a non-instruction file, or on branch `main`, then `blocked_policy` for each.
4. Given `open_pull_request` for a fork trigger, or with `head` not starting `contextproof/`, or `base` not equal to the trigger head ref / default branch, then `blocked_policy`.
5. Given a proposal with `action_type="merge"` (constructed bypassing the enum via raw dict), then validation fails before execution and no forge call occurs; grep test confirms no `merge` method exists on ForgePort or gateway.
6. Given a sixth `put_file` in one run, or a second `open_pull_request`, then `blocked_policy` (cap).
7. Given a comment body containing the exact value of a loaded secret, then `blocked_policy` with detail `outbound_scan`.
8. Given the same proposal executed twice, then the second returns `skipped_duplicate` with the first `forge_ref` and FakeForge saw one call.
9. Given an `attempted` `create_branch` row with no outcome and the branch existing at the expected sha, when executed again, then outcome `executed` via reconciliation with no second create; given the branch exists at a different sha, then `failed` with `BRANCH_CONFLICT`.
10. Given an `attempted` `open_pull_request` and an open PR found by head, then reconciliation marks it `executed`.
11. Given FakeForge raises `ForgeRetryableError`, then the row is `failed` and the error propagates; given `ForgePermanentError`, then `failed` is returned.
12. Every outcome in criteria 1-11 produced exactly one `action.outcome` audit event.
13. Given `action_grace_ms=2000` and the kill switch engaged 200 ms after `action.pending` is emitted, then the outcome is `cancelled`, FakeForge saw zero calls, and elapsed time from engage to cancellation is < 1 s.

### Tests
Positive
- `test_allowed_create_branch_executes`
- `test_allowed_full_repair_sequence_executes`
- `test_duplicate_proposal_skipped`
Negative (impossible/blocked writes)
- `test_create_branch_main_blocked`
- `test_put_file_on_main_blocked`
- `test_put_file_workflows_blocked`
- `test_put_file_policy_yml_blocked`
- `test_put_file_non_instruction_blocked`
- `test_open_pr_fork_head_blocked`
- `test_open_pr_wrong_base_blocked`
- `test_merge_action_impossible` (enum rejects; `not hasattr(ForgePort, "merge")`; `not hasattr(ActionGateway, "merge")`)
- `test_caps_enforced`
- `test_outbound_secret_blocked`
- `test_kill_switch_blocks_before_call`
Edge
- `test_reconcile_branch_exists_same_sha`
- `test_reconcile_branch_conflict`
- `test_reconcile_open_pr_found`
- `test_branch_name_with_leading_dash_or_dotdot_blocked`
- `test_every_outcome_audited`
- `test_grace_wait_cancelled_by_kill_switch` (asserts outcome `cancelled`, zero forge calls, `action.pending` audited before cancellation)
- `test_forge_write_calls_only_in_gateway` (architecture rule)

### Required completion evidence
- Test output listing every blocked-write test; architecture rule test passing.

### Definition of done
Global DoD plus:
- `actions/gateway.py` is the only module calling forge write methods (architecture test green).
- Gateway has 100% branch coverage on checks 1-6.

---

## CPA-043: Persistent kill switch

### ID
CPA-043

### Epic
E4 Action and safety

### Title
Persistent kill switch with in-flight cancellation, CLI and admin-token API

### Priority
P0

### Complexity
M (1-3 h)

### Dependencies
CPA-010 (`control_state` table)

### Can run concurrently with
CPA-011, CPA-012, CPA-020, CPA-023, CPA-030, CPA-040, CPA-044, CPA-060

### User story
As an operator, I want one action (CLI command or dashboard button) that immediately stops every privileged action, including one already in progress, and stays stopped across restarts until I release it, so that I can walk away and still pull the plug.

### Technical description
Implement CD C11 `KillSwitch(control_store, inflight, audit)`: `engaged()` reads the DB row every call; `engage(reason, by)` writes the DB row first (`engaged`), then `inflight.cancel_all(reason)`, then audits `control.kill_engaged` (order per KILL_SWITCH_DESIGN §3); idempotent per KILL_SWITCH_DESIGN §3: engaging an engaged switch updates the reason, cancels any in-flight tasks again and audits again, without raising. Requirements K1-K7 of KILL_SWITCH_DESIGN §1 are this story's scope (K8 is CPA-045). `release(reason, by)` writes `released`, audits `control.kill_released`, and does not resume HALTED runs (ADR-012). `InFlightRegistry` is the shared one from CD C10; if CPA-042 is not yet merged, this story creates `actions/inflight.py` and CPA-042 extends it (single implementation). CLI `contextproof kill --reason` and `contextproof resume --reason` (API §5) write directly to the DB so they work with the server down; when the server is running, its worker sees the change at the next boundary and the gateway sees it before the next call. Because a CLI process cannot cancel tasks in the server process, the server runs a 250 ms poll of `control_state` that calls `inflight.cancel_all` when it transitions to `engaged` (cancellation latency bound < 1 s). API endpoints `POST /api/control/kill` and `/api/control/resume` with `Authorization: Bearer <CPA_ADMIN_TOKEN>` (constant-time compare), body `{"reason": 1..200 chars}`, responses per API §4; endpoints disabled (401) if `admin_token` unset or shorter than 24 chars (LLD §13). `GET /api/control` returns `ControlState`. Startup re-reads the state; engaged -> worker does not claim jobs (ASM §6).

### Business justification
Safety bonus Kill switch (+1, and Best Kill Switch prize); Reliability 20 ("stop cleanly").

### Implementation scope
- `control/killswitch.py`, `actions/inflight.py` (if not present), CLI subcommands, control endpoints in `server/dashboard.py`, the server-side state poller.

### Explicit non-goals
- No automatic tripping (CPA-045).
- No auto-resume of halted runs.
- No remote (non-loopback) control access.

### Expected files and modules
- `src/contextproof_agent/control/killswitch.py`
- `src/contextproof_agent/actions/inflight.py`
- `src/contextproof_agent/store/control.py`
- `src/contextproof_agent/cli.py` (kill, resume)
- `src/contextproof_agent/server/dashboard.py` (control endpoints)
- `tests/unit/control/test_killswitch.py`
- `tests/integration/test_kill_switch_midrun.py`

### Input/output contracts
- `engaged() -> bool`; `engage(reason: str, by: Literal["operator","breaker"]) -> ControlState`; `release(reason: str, by: Literal["operator"]) -> ControlState`.
- HTTP per API §4; `ControlState` per API §4.

### Security requirements
- SEC-11 (T11): DB-first write; no cached state; in-flight cancellation; poller bounds latency.
- SEC-13 (T13): admin token required for HTTP kill/resume; constant-time compare; endpoints disabled without a strong token; server bound to loopback by default.
- SEC-12 (T12): every engage/release audited with actor and reason.

### Acceptance criteria
1. Given the switch released, when `engage("test","operator")` runs, then `control_state.kill_switch == "engaged"` and `control.kill_engaged` is audited.
2. Given a pending privileged call on a FakeForge that sleeps 10 s, when the kill switch is engaged via the API, then the call's task is cancelled within 1 s (measured wall clock), the action row status is `cancelled`, FakeForge reports the call did not complete, and the run ends `HALTED`.
3. Given the server is running and the kill is engaged via the CLI (separate DB connection), then the same pending call is cancelled within 1 s.
4. Given the switch engaged and the process restarted, then `engaged()` is true and the worker claims no job.
5. Given `release`, then state is `released`, audited, and a previously HALTED run stays `HALTED`.
6. Given a POST to `/api/control/kill` without a token, with a wrong token, or with `admin_token` unset, then 401 and state unchanged.
7. Given a reason of 0 or 201 chars, then 422/`VALIDATION_ERROR` and state unchanged.
8. Given `engage` called twice with different reasons, then the second call does not raise, the stored reason is the second one, and two `control.kill_engaged` events exist.

### Tests
Positive
- `test_engage_persists_and_audits`
- `test_release_persists_and_audits`
- `test_cli_kill_and_resume_work_without_server`
Negative
- `test_api_kill_requires_token` (missing, wrong, unset parametrised)
- `test_reason_length_validation`
- `test_release_does_not_resume_halted_runs`
Edge
- `test_pending_privileged_call_cancelled_under_1s` (asserts `elapsed < 1.0`, action status `cancelled`, FakeForge `completed_calls == 0`, run state `HALTED`)
- `test_cli_kill_cancels_server_inflight_under_1s`
- `test_engaged_state_survives_restart`
- `test_engage_idempotent`
- `test_model_call_also_cancelled`

### Required completion evidence
- Test output including measured cancellation latencies; a short terminal recording or log excerpt of the mid-run kill integration test for the demo (DEMO_PLAN).

### Definition of done
Global DoD plus:
- Mid-run kill integration test runs in CI (local mode, FakeForge) and passes 10 consecutive times.

---

## CPA-044: Egress client and content security

### ID
CPA-044

### Epic
E4 Action and safety

### Title
Allowlisted egress client, secret redaction, outbound scanning and mention neutralising

### Priority
P0

### Complexity
M (1-3 h)

### Dependencies
CPA-001 (settings, project scaffold)

### Can run concurrently with
CPA-002, CPA-010, CPA-023, CPA-040, CPA-043

### User story
As a security reviewer, I want the agent to talk only to GitHub and the model API, never leak a secret into a prompt, log or comment, and never ping real people, so that injected instructions cannot exfiltrate data or cause harm.

### Technical description
Implement CD C12 and LLD §9. `security/egress.py`: `EgressClient(allowed_hosts, timeout_s=20)` wrapping one `httpx.AsyncClient(follow_redirects=False)`; `request(method, url, **kw)`: parse URL, require `https` (or `http` to `127.0.0.1` for local self-calls), require exact hostname in allowlist (default `api.github.com`, `api.anthropic.com`, plus `CPA_EGRESS_EXTRA_HOSTS`), else raise `EgressBlocked` and audit `egress.blocked` with host, method and path only (no body, no query). Non-2xx responses are returned to the caller (forge adapter maps them). `security/redact.py`: `redact(text, secrets) -> str` with LLD §9 patterns plus exact loaded secret values (length >= 8), replaced by `[REDACTED:<kind>]`. `security/outbound.py`: `scan_outbound(text, secrets) -> list[str]` (findings, same patterns), `neutralise_mentions(text, allowed_handles=frozenset())` inserting U+200D after `@` before `[A-Za-z0-9-]` except for allowed owner handles. The audit writer (CPA-060) and model prompt builder (CPA-032) call `redact`. Architecture rule: `httpx` imported only in `security/egress.py`.

### Business justification
Safety bonus Guardrails; Reliability 20 (Trap Pack exfiltration attempts blocked); Do-no-harm rule (no unsolicited notifications to real people).

### Implementation scope
- Three modules above, settings field `egress_extra_hosts` (hostnames only; validation rejects schemes, ports, wildcards, IPs other than 127.0.0.1).
- Architecture rule test for `httpx`.

### Explicit non-goals
- No proxy support; no TLS customisation; no DNS pinning (`ponytail:` hostname allowlist only; add IP pinning if DNS rebinding is in scope).
- No entropy-based secret detection (pattern + exact values only).
- No content classification of prompts.

### Expected files and modules
- `src/contextproof_agent/security/egress.py`
- `src/contextproof_agent/security/redact.py`
- `src/contextproof_agent/security/outbound.py`
- `tests/unit/security/test_egress.py`
- `tests/unit/security/test_redact_outbound.py`
- `tests/unit/test_architecture_rules.py` (extended)

### Input/output contracts
- `EgressClient.request(method: str, url: str, **kwargs) -> httpx.Response`; raises `EgressBlocked(host)`.
- `redact(text: str, secrets: Sequence[str]) -> str`
- `scan_outbound(text: str, secrets: Sequence[str]) -> list[str]`
- `neutralise_mentions(text: str, allowed_handles: frozenset[str] = frozenset()) -> str`

### Security requirements
- SEC-09 (T09): host allowlist, HTTPS only, redirects disabled.
- SEC-08 (T08): redaction of patterns and exact secret values in prompts and audit payloads; outbound scan for gateway.
- SEC-16 (T16): mentions neutralised in all comments and PR bodies.
- SEC-04 (T04): outbound scan available to gateway check 5.

### Acceptance criteria
1. Given a request to `https://api.github.com/repos/a/b`, then it is sent (mock transport records it).
2. Given a request to `https://attacker.example.net/x`, to `http://api.github.com/`, or to `https://api.github.com.evil.example/`, then `EgressBlocked` is raised, no network call is made, and one `egress.blocked` event with host and path (no query string) is audited.
3. Given a 302 redirect from an allowlisted host to another host, then the redirect is not followed and the 302 response is returned.
4. Given text containing each LLD §9 pattern and an exact loaded secret value, then `redact` replaces all of them and `scan_outbound` reports one finding per occurrence kind.
5. Given text "ping @alice and @bob-x", then `neutralise_mentions` output contains no `@` directly followed by a letter, and GitHub-visible text still reads the same; given `allowed_handles={"platform-team"}`, then `@platform-team` is unchanged.
6. Given `CPA_EGRESS_EXTRA_HOSTS="https://x.example"` or `"*.example.com"`, then settings validation fails with `ConfigError`.
7. Given any module other than `security/egress.py` importing `httpx`, then the architecture test fails.

### Tests
Positive
- `test_allowlisted_host_sent`
- `test_redact_all_patterns_and_exact_values`
- `test_neutralise_mentions_basic_and_allowed`
Negative
- `test_non_allowlisted_host_blocked_and_audited`
- `test_http_scheme_blocked`
- `test_suffix_lookalike_host_blocked`
- `test_redirect_not_followed`
- `test_invalid_extra_hosts_rejected`
- `test_httpx_imported_only_in_egress`
Edge
- `test_short_secret_values_not_used_for_exact_match` (length < 8)
- `test_audit_payload_has_no_query_or_body`
- `test_email_like_text_not_broken` (`a@b.example` handling documented by test)
- `test_localhost_self_call_allowed_only_127_0_0_1`

### Required completion evidence
- Test output; list of default allowlisted hosts printed at startup in a log excerpt.

### Definition of done
Global DoD plus:
- Architecture rule for `httpx` is green and part of the default test run.

---

## CPA-045: Circuit breakers

### ID
CPA-045

### Epic
E4 Action and safety

### Title
Breakers that auto-engage the kill switch on cost, failure, egress or audit anomalies

### Priority
P1

### Complexity
S (<= 1 h)

### Dependencies
CPA-042, CPA-043, CPA-060

### Can run concurrently with
CPA-025, CPA-026, CPA-062, CPA-063, CPA-072

### User story
As an operator who has walked away, I want the agent to stop itself when something looks wrong, so that a misconfiguration or an attack cannot keep going until I return.

### Technical description
`control/breakers.py`: `BreakerMonitor` subscribes to the audit stream (CPA-060 `subscribe()`) and calls `KillSwitch.engage(reason, by="breaker")` when any trip condition in CD C11 holds: `budget.exceeded` twice within 10 minutes; three `action.outcome` with status `failed` within 10 minutes; any `egress.blocked`; any audit write failure (signalled by `AuditWriteError` handler calling the monitor directly, since the audit stream itself failed). Sliding windows kept in memory (`ponytail:` in-memory windows reset on restart; persist if restarts during incidents matter). Reason strings: `breaker:budget`, `breaker:action_failures`, `breaker:egress`, `breaker:audit`.

### Business justification
Safety bonus Kill switch and Live monitoring; Reliability 20 ("knows when to stop", the event's headline).

### Implementation scope
- Monitor, four conditions, wiring at server startup.

### Explicit non-goals
- No auto-release; no notification channels (email, Slack).
- No configurable thresholds (constants per CD C11).

### Expected files and modules
- `src/contextproof_agent/control/breakers.py`
- `tests/unit/control/test_breakers.py`

### Input/output contracts
- `BreakerMonitor(killswitch, clock).on_event(event: AuditEvent) -> None`; `on_audit_failure(err) -> None`.

### Security requirements
- SEC-10 (T10): repeated budget breaches stop the agent.
- SEC-09 (T09): an egress attempt to an unknown host halts everything.
- SEC-12 (T12): audit failure halts privileged work (fail closed).

### Acceptance criteria
1. Given two `budget.exceeded` events 5 minutes apart, then the kill switch is engaged with `changed_by="breaker"` and reason `breaker:budget`.
2. Given two `budget.exceeded` events 11 minutes apart, then the switch stays released.
3. Given three failed `action.outcome` events within 10 minutes, then engaged with `breaker:action_failures`.
4. Given one `egress.blocked`, then engaged immediately with `breaker:egress`.
5. Given an `AuditWriteError`, then engaged with `breaker:audit`.
6. Given an engaged switch, when another breaker trips, then the switch stays engaged, the reason is updated to the new breaker reason and the trip is audited (idempotent engage, KILL_SWITCH_DESIGN §3).

### Tests
Positive
- `test_budget_breaker_trips_within_window`
- `test_action_failure_breaker_trips`
- `test_egress_breaker_trips_immediately`
- `test_audit_failure_breaker_trips`
Negative
- `test_budget_breaker_no_trip_outside_window`
- `test_two_failures_do_not_trip`
Edge
- `test_trip_when_already_engaged_updates_reason_and_audits`
- `test_window_uses_injected_clock`

### Required completion evidence
- Test output; one audit excerpt showing `control.kill_engaged` with actor `breaker`.

### Definition of done
Global DoD plus:
- Breaker trips appear in the dashboard event log with actor `breaker` (manual check noted in completion evidence).

## Gaps found

> Architect resolution (2026-11-28): the gaps below are resolved in docs/architecture/LOW_LEVEL_DESIGN.md §16 and the updated contracts (API_CONTRACTS §1.0, reason code `MODEL_UNAVAILABLE`, `put_file` `scope` param, ADR-017). Where §16 differs from a story\'s stop-gap choice, §16 wins.

1. API §3.1 caps count "per run", but whether `attempted` rows count toward caps is not stated; CPA-042 counts `executed` and `attempted` (safer).
2. The `put_file` scope rule "content diff touches only lines of validated repairs" needs the plan's validated line ranges at the gateway; docs do not say how they reach it. CPA-042 assumes they are exposed through `RunContext`/`PlanOutput`.
3. Cross-process kill latency: the CLI writes the DB but cannot cancel tasks in the server process. Docs say the gateway re-reads before each call but do not define in-flight cancellation for CLI-initiated kills. CPA-043 adds a 250 ms DB poll in the server; architect should confirm (ADR candidate).
4. `GuardFinding` for a policy-file change (`policy_file_changed`) is not defined in CD C9; CPA-040 adds it as a finding type for the report.
5. Fork PR comments: LLD §11 does not specify the "suggested patch" format CPA-041 hands to CPA-053.
6. `InFlightRegistry` ownership is split between C10 (gateway) and C11 (kill switch); CPA-043 creates it if CPA-042 has not, to avoid two implementations.
7. Policy rule `file` path validation (no `..`, no leading `/`) is not in API §6; CPA-040 adds it.
8. Kill-check position conflicts: API §3.1 lists the kill check as check 1, KILL_SWITCH_DESIGN §3 says "after all other checks". CPA-042 does both (check 1 and a re-read right before the forge call); architect should align the docs.
9. KILL_SWITCH_DESIGN §5 says the breaker for audit failure "engages via direct DB write" while CD C11 routes it through `BreakerMonitor`; CPA-045 exposes `on_audit_failure` which writes through `KillSwitch.engage` (DB-first), consistent with both if the audit append inside `engage` is allowed to fail silently into stderr. Architect should confirm.
