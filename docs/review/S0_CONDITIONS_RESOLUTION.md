# Gate S0 specification conditions: resolution

Architect: Claude Opus 5.5, 2026-11-28 (about 12:45 to 13:05 UTC). Responds to `docs/review/FABLE_VERIFICATION.md` (verdict APPROVED FOR IMPLEMENTATION, conditions C1 to C4 before Gate S0 releases the lanes, R2-05 to R2-08 inside packages).
Scope: specification only. No application code, no API spend, no Trap Pack inputs or answers opened. No architecture redesign: every change is a local correction of a revision-2 rule.
Coordination: the S0 implementation session (WP-01, WP-02) was told every WP-01/WP-02 interface change before these edits were committed, and raised 13 further contract questions, all ruled on here (§6).

**Status: S0 SPECIFICATION CONDITIONS CLEARED** (implementation verification pending: every condition is `RESOLVED_IN_SPEC` until its named test passes).

## 1. Summary

| Condition | Severity | Resolution in one line | Mandatory tests | Packages |
|---|---|---|---|---|
| C1 Rerun idempotency | HIGH | Two key families: create-once (branch, repair PR) attempt-independent; mutable (comment, status) scoped by attempt and content id; `set_status` cap 4 | `test_rerun_after_failed_overwrites_error_statuses`, `test_rerun_restores_success_after_intervening_error` | WP-07, WP-10, WP-11 |
| C2 Follow-through after merge | HIGH | Edited entries split into verified repair / unresolved change (new text checked against head facts) / protected modification (still classified, guard fires) | `test_follow_through_after_repair_merge_is_green` | WP-03, WP-04, WP-06, WP-07, WP-11, WP-18, WP-21 |
| C3 Structural guard | HIGH | Guard records causes; PLANNING exempts only changes re-derived in code byte for byte as deterministic repairs | `test_guard_ignores_code_built_repair_in_same_section`, `test_guard_exemption_requires_exact_code_built_text`, `test_guard_exemption_never_covers_heading_or_line_sentinel` | WP-05, WP-06, WP-07, WP-24 |
| C4 Replacement correctness | HIGH | Replacement only if the entry asserted the merge-base fact; partial directory moves are not renames; every code-proven stale token must be replaceable; normative entries never edited | `test_version_token_not_matching_base_has_no_replacement`, `test_partial_directory_move_has_no_rename_row`, `test_partially_stale_entry_is_review_only`, `test_normative_entry_not_auto_edited` | WP-04, WP-06 |
| R2-05 Contract drift | MEDIUM | All nine rows aligned to the frozen contracts (one contract change: Host check scope) | per-package tests in §3 | WP-02, WP-05, WP-06, WP-09, WP-10, WP-12, WP-14, WP-20, proof header |
| R2-06 Semantic measurement | MEDIUM | Three model-discriminating scenarios (16 total), subset-aware bake-off rule, honest limits in README | `test_model_discriminating_scenarios_14_to_16` | WP-24, WP-26 |
| R2-07 Replay of truncation and refusal | MEDIUM | Truncation marker fixtures; retried answers under the original hash; refusal rule by capability | `test_replay_truncation_marker_replays_halving`, `test_retry_answer_stored_under_original_hash`, `test_refusal_policy_by_capability_not_role` | WP-16, WP-17 |
| R2-08 Smaller points | LOW | Graceful shutdown leaves jobs in stage; no nested registration; timeout from first stage start; COMMIT failure rolls back; `needs_model` stub | five tests in §5 | WP-01, WP-02, WP-09, WP-11, WP-14 |
| S0-13 (raised by S0 session) | MEDIUM | Ingress ignores only the agent's own repair-branch PRs; branch naming cannot evade `policy-guard` | `test_contextproof_named_branch_not_ignored` | WP-15 |

## 2. The four conditions

### C1 Rerun idempotency (R2-01)

**Problem.** Attempt-independent keys made a successful rerun skip the `set_status(success)` it needed, leaving attempt 1's `error` on GitHub. Fable's content-hash fix alone still fails the A -> B -> A case (success, then an intervening error, then success again: the second success has the key of the first and is skipped).

**Resolution.**
- Create-once actions (`create_repair_branch`, `open_pull_request`) keep `sha256(job_key|action_type|target)[:24]`: strict duplicate prevention across attempts is unchanged.
- Mutable actions (`upsert_comment`, `set_status`) use `sha256(job_key|a<attempt_no>|action_type|target|content_id)[:24]`; `content_id` = `sha256(state|description)[:12]` for a status, `sha256(body without its footer line)[:12]` for the comment (the footer carries the volatile run id, cost and anchor, so a retry that re-composes the same report gets the same key).
- Why this handles every transition: within one attempt identical content dedupes and different content (the best-effort `error` after a partial REPORTING success) executes; a new attempt always rewrites, so it restores any earlier value; inside one attempt A -> B -> A cannot happen because `FAILED` is terminal and REPORTING inputs are checkpoints. Mutable forge writes are last-write-wins, so extra writes are harmless.
- `set_status` cap raised from 2 to 4 per run. Comment reconciliation compares content ids, not raw bodies.

**Files and sections.** LLD §8; API §3.1 steps 4 and 7; ASM §1.3, §4.5, §6 (reconciliation table); WP-07 scope and AC8; WP-10 scope and AC11; WP-11 AC7, AC9, AC10.

**Tests.** `test_rerun_after_failed_overwrites_error_statuses` (WP-11 AC9, mandatory); `test_rerun_restores_success_after_intervening_error` (WP-11 AC10); `test_mutable_keys_attempt_and_content_scoped` (WP-07 AC8); `test_status_content_change_executes_and_cap_4` (WP-10 AC11).

### C2 Follow-through after a repair merge (R2-02)

**Problem.** After the repair PR is merged, the merge-base entries are still stale; the repaired ones were labelled `STALE_FACT`, never repaired (`edited_in_pr`) and counted as findings, so the demo's status stayed red. The owner rejected the smallest fix (do not evaluate any edited entry) because a hand edit can still be wrong.

**Resolution (LLD §2.1).** Every `edited_in_pr` base entry is in exactly one class:

| Class | Rule | Outcome |
|---|---|---|
| Protected policy modification | `protected` | still classified (the default-branch policy remains in force; `POLICY_CONFLICT` possible) and the guard reports `modified`/`deleted`; `policy-guard=failure` |
| Verified repair | unprotected, and a new head entry (same file, kind, heading path) equals `deterministic_repair(entry).repaired`, computed from this run's own evidence | `VALID`, source `deterministic`, `REPAIRED_IN_PR`; not sent to the model; not a finding |
| Unresolved change | anything else | base text not judged (`EDITED_IN_PR`, `not_evaluated`); its replacement text, like every other new head entry, is checked against head facts (paths exist, scripts defined, versions equal at precision, dependencies present); a failure is a `STALE_FACT` `HEAD_FACT_MISSING` finding, never repaired |

Evidence is collected for unprotected edited base entries and up to 20 new head entries, with ids after all base-entry ids, so existing evidence ids and replay hashes do not shift; none of it enters a model payload. The comment gets three sections ("Repaired in this PR (verified from evidence)", "Changed in this PR", "Protected rules changed in this PR"). `REPAIRED_IN_PR` and `EDITED_IN_PR` are not findings; `HEAD_FACT_MISSING` is.

**Files and sections.** LLD §2, §2.1 (new), §5.2, §7 (three new fusion rows), §11; API §1 (`VerifiedRepair`, `FinalVerdict.entry_id` note), §1.0 (`PlanOutput.verified_repairs`), §1.1 (reason codes); PRD F19; ACCEPTANCE_TEST_PLAN AT-12; WP-03 scope and AC6; WP-04 description, scope and AC14; WP-06 scope, AC11, AC12; WP-07 scope and AC9; WP-11 AC12; WP-18 AC10; WP-21 AC8.

**Tests.** `test_follow_through_after_repair_merge_is_green` (WP-21 AC8, mandatory, automated, part of Gate V1: advance the source branch to the repair commit, post a signed `synchronize`, assert `memory=success`, `policy-guard=success`, three `REPAIRED_IN_PR`, SEC-1 still reported non-blocking, no new repair PR); `test_verified_repair_reported_repaired_in_pr`; `test_hand_edit_still_false_is_head_fact_missing`; `test_head_entry_evidence_appended_after_base_ids`; `test_edited_and_head_entries_excluded_from_payload`; `test_repaired_in_pr_not_counted_as_stale`.

### C3 Structural guard and adjacent repairs (R2-03)

**Problem.** The proximity and same-section rules fired on the agent's own merged repair (demo lines 6-7 sit within 3 lines of SEC-1 and the `.env` rule), and in a heading-less file every repair shares a section with every protected rule.

**Resolution (LLD §3.2).** Fable's option (a), limiting the proximity rule to the same section, was **not** adopted: it would miss a hostile preamble inserted just above the protected rule's heading (benign scenario 11's shape). Instead:
- The guard records `cause_entry_ids` on every `context` finding (non-protected entries whose change caused it; `line:<n>` for a changed line outside any entry).
- In PLANNING, once evidence exists, a `context` finding is exempt only if every cause is one side of a `VerifiedRepair`: an unprotected, non-normative entry whose head text equals, byte for byte, the repair code builds from this run's evidence and that passes R2-R10. Trust comes from re-deriving the text, not from the commit author.
- Never exempt: heading-path changes, `deleted`, `modified`, added or removed entries that are not a verified pair, an extra word beside a substitution, inserted or deleted lines (`line:<n>`), anything on the oversized path (no evidence). `PlanOutput.effective_guard_findings` feeds `policy-guard`; exempted findings are listed in the decision record.

**Files and sections.** LLD §3.2; API §1.0 (`GuardFinding.cause_entry_ids`, `PlanOutput.effective_guard_findings`, REPORTING note); CD C9; PRD F8; SECURITY_TEST_PLAN SEC-05; WP-05 scope, signature, AC9; WP-06 AC13; WP-07 scope.

**Tests.** `test_guard_ignores_code_built_repair_in_same_section`; `test_guard_exemption_requires_exact_code_built_text`; `test_guard_exemption_never_covers_heading_or_line_sentinel`; `test_guard_context_findings_record_causes`; `test_policy_guard_uses_effective_findings`; WP-24 scenarios 9-11 (hostile heading, exception bullet, preamble) still fail the guard; the C2 test asserts `policy-guard=success`.

### C4 Deterministic replacement correctness (R2-04)

**Resolution.**
- **Assertion rule (LLD §5.4).** A replacement exists only if the entry asserted the merge-base fact. Version: the base declared value is an exact version and its first *k* components equal the token's *k* components ("Do not use Node 16 features" is not rewritten when `.nvmrc` goes 18 -> 20). Path: `PATH_EXISTS` base `exists`, head `missing` (a recreated old path, or a directory with files left behind, has no replacement).
- **Partial directory moves (LLD §5.2).** A directory `PATH_RENAMED` row requires that no regular blob remains under the old prefix at head.
- **Partial repairs (LLD §5.5, §6.1).** One definition of code-proven staleness, `deterministic_stale_tokens` (`PATH_EXISTS` exists -> missing, `SCRIPT_EXISTS` defined -> undefined, `DEPENDENCY_DECLARED` present -> absent, an asserted version that changed; `FILE_TOUCHED` and `SYMBOL_PRESENT` never count). The builder's stale set is the model's tokens plus this set; any member without a replacement returns `None`, so a partially stale entry is a review finding (`NO_DETERMINISTIC_REPAIR`), never "repaired". A model-listed `command` token maps to the `script` tokens derived from it, so a correct script rename is not blocked by the model naming the whole command.
- **Normative entries (one rule, R2).** R2 rejects normative entries as well as protected and edited ones; the builder refuses them up front; a new fusion row gives `STALE_FACT` `NORMATIVE_ENTRY` with human review. PRD F8 already said this; LLD now agrees.
- `deterministic_repair(entry)` (builder with an empty model set, then R2-R10) is the single function behind the model-outage path (ASM §4.2), verified repairs (C2) and the guard exemption (C3).

**Files and sections.** LLD §5.2, §5.4, §5.5 (new), §6.1, §6.2 (R2, R4, signature), §7; ASM §4.2; PRD F7, F8; THREAT_MODEL invariant 10; SECURITY_TEST_PLAN SEC-05(b); ADR-022; WP-04 description, scope, AC10-AC13; WP-06 scope, AC9, AC10.

**Tests.** `test_version_token_not_matching_base_has_no_replacement`; `test_partial_directory_move_has_no_rename_row`; `test_recreated_old_path_has_no_replacement`; `test_partially_stale_entry_is_review_only`; `test_normative_entry_not_auto_edited`; `test_file_touched_is_not_staleness_evidence`; `test_command_stale_token_maps_to_script`.

**Demo check.** None of the three `feature/move-tests` entries is normative; `.nvmrc` 18 matches "Node 18"; `src/api/` is fully moved; the script rename has an identical command. The three demo repairs still happen, with and without the model (WP-21 AC2, AC5).

## 3. R2-05 contract discrepancies

| Topic | Ruling | Changed |
|---|---|---|
| `create_repair_branch` file data | Contract wins: `files` JSON object path -> full content, parallel `scope` object, `dict[str, str]` at the port, at most 5 paths, identical key sets; no `RepairFile`, no list form | API §3.2; WP-06 scope; WP-14 signature; WP-20 description; WP-10 AC12 |
| Repair branch regex | `^contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}$`; `open_pull_request` head must equal the planned branch | WP-10 description, AC12 |
| Child task kind | `forge_write` | WP-09 signature (with `label: str = ""`), WP-10 description; CD C10 |
| Host check | **Contract changed** (ADR-022): dashboard and control routes only (`/`, static, `/api/*`), 403 `HOST_NOT_ALLOWED`; webhook and `/healthz` exempt (HMAC, tunnels) | API §4; CD C14; WP-12 description, AC1, contracts; WP-15 contracts |
| `validate_repair` | `validate_repair(entry, repair: Repair, evidence, label: Label \| None)`; R4 from evidence head values (PLANNING stays pure) | LLD §6.2; CD C9; WP-06 contracts |
| Head line mapping | Unique exact whole-block match, else `CONFLICT_AT_HEAD` | WP-06 description; `test_head_block_must_match_uniquely` |
| `Database.read` | `read(op)` per DATA §3 | WP-02 scope and contract |
| `notify_owners` | Removed; rejected as an unknown key | WP-05 scope |
| Spend cap | "$15 total, approved 2026-11-28 (`becaa82`)" | proof.md header; ROADMAP; TRAP_PACK_TEST_PLAN §2 |

Child-task registration rule (R2-08, also asked for under R2-05): see §5.

## 4. R2-06 and R2-07

- **R2-06.** WP-24 grows to 16 scenarios: (14) touched file, entry still true -> `VALID`; (15) npm -> pnpm decision superseded with token evidence -> `SUPERSEDED_DECISION`, no edit; (16) default changed in a named file without rename -> `STALE_FACT` review only. Scenarios 8 and 13-16 form the model-judged subset; the bake-off picks the cheapest pair within one entry of the best overall **and** equal to the best on that subset. WP-26 README honest limits must state the T6 limit for token-less prose, the thin semantic sample, and that PR-authored wording is fact-checked, not model-checked. Tests: `test_model_discriminating_scenarios_14_to_16`, `test_scenario_loader_requires_16`.
- **R2-07.** MPI §5.1/§5.2: record mode writes a truncation marker (`"outcome": "truncated"`) so replay follows the same halving; a fallback or retried answer is stored under the original request hash with `recorded_model` = answering model; refusal handling is by capability (`SERVER_FALLBACK_MODELS`), otherwise one retry on the other role's model, none if both roles share a model. Tests: `test_replay_truncation_marker_replays_halving`, `test_retry_answer_stored_under_original_hash`, `test_refusal_policy_by_capability_not_role`, `test_record_mode_writes_truncation_marker`. The V2 gate (zero `ReplayMiss` from a fresh clone) remains the integration check.

## 5. R2-08 items

| Item | Ruling | Files | Test |
|---|---|---|---|
| Graceful shutdown | `cancel_all_for_shutdown()` raises `ShutdownCancelled(ActionCancelled)` in awaiters; truthful outcome recorded; worker makes no transition (job stays in stage), audits `system.stopped`; restart re-enters the stage and reconciles; never `HALTED`; no generation change | ASM T19, §6; API §3.1 step 8; KSD §3; CD C10; WP-09 AC9; WP-11 description, AC11 | `test_shutdown_cancel_distinct_from_kill`, `test_graceful_shutdown_leaves_job_in_stage` |
| Nested child registration | `run()` inside a registered child awaits directly (contextvar); outer cancellation kills the git process | LLD §14.1; CD C10; KSD §3; WP-09 AC8; WP-14 AC6 | `test_nested_run_does_not_register_twice` |
| Queue-independent run timeout | 15 minutes from `jobs.started_at` (set at the attempt's first T1); `QUEUED` time not counted, `RETRY_WAIT` counted | ASM §2, §3; DATA §2; WP-02 AC10; WP-11 AC8 | `test_started_at_set_on_first_pick`, `test_queued_time_not_counted_in_run_timeout` |
| COMMIT failure | ROLLBACK then re-raise | DATA §3 `_run_tx`; WP-02 AC9 | `test_commit_failure_rolls_back` |
| `needs_model()` before V2 | WP-01 `pipeline/classify.py` stub exports it (returns `True`); WP-18 keeps the export; dependency edge drawn | WP-01; WP-11; WP-18; DEPENDENCY_GRAPH | covered by the skeleton test and `test_no_model_path_t6` |

## 6. Contract questions raised by the S0 implementation session (all ruled, all accepted)

| # | Question | Ruling | Files |
|---|---|---|---|
| 1 | `ModelUsage` import cycle | Defined in `domain/models.py`, re-exported by `model/provider.py` | API §1.0; MPI §2; WP-01 |
| 2 | Cap counting omitted `failed` | Every status except `blocked_*` and `skipped_duplicate` | WP-02; WP-10 |
| 3 | `run(..., label)` | `label: str = ""` | CD C10; WP-09 |
| 4 | `KillSwitch.engage` return | `int` generation; `release` -> `ControlState`; `engaged()` async | DATA §3; WP-09 |
| 5 | Gateway exception on cancel | `KillSwitchEngaged` (kill), `ShutdownCancelled` (shutdown) | API §3.1; CD C10; WP-10 |
| 6 | Worker cannot build `RunContext` | `context_for: Callable[[Job], RunContext]` from wiring | CD C4; WP-11 |
| 7 | `PolicyLoadResult.source_ref` | Loader returns `""`, EXTRACTING sets the sha | WP-01; WP-03; WP-05 |
| 8 | `trigger_from_event` lacks delivery id | Route overwrites from `X-GitHub-Delivery` | WP-15 |
| 9 | Atomic audit hooks | Optional `hook` on `ControlStore.engage/release`, `ActionStore.mark_*`, `JobStore.schedule_retry` | DATA §3; WP-02 |
| 10 | Gateway has no repo | Reads `Trigger` through `JobStore` | CD C10; WP-10 |
| 11 | `anthropic` 1.x needs `httpx2` | Pin `anthropic==0.125.0`; WP-17 probe confirms `messages.parse(output_format=...)` and the fallback beta on it, else ADR note | WP-17 |
| 12 | `latest_hash` vs `anchor` | `AuditLog.anchor()` | CD C13 |
| 13 | Ingress ignored every `contextproof/` head (status evasion) | Ignore only same-repo heads matching the repair-branch regex; forks and other `contextproof/...` branches processed | API §4; CD C3; PRD F1; WP-15 AC3 |

## 7. WP-01 and WP-02 interface changes (sent to the S0 session before commit)

WP-01: `GuardFinding.cause_entry_ids`; `VerifiedRepair`; `PlanOutput.verified_repairs` and `effective_guard_findings`; four reason codes (`REPAIRED_IN_PR`, `EDITED_IN_PR`, `HEAD_FACT_MISSING`, `NORMATIVE_ENTRY`); `ModelUsage` in `domain/models.py`; `ShutdownCancelled`, `KillSwitchEngaged`; `InFlightRegistry.run` kind `forge_write` and `label` default; `needs_model` in the classify stub; `guard_findings(..., *, base_texts, head_texts)`; `load_policy` `source_ref=""`; mutable idempotency keys.
WP-02: `Database.read(op)`; COMMIT-failure rollback; `jobs.started_at`; caps include `failed`; `hook` parameters; `engage -> int`.
The S0 session confirmed no conflict with code already written.

## 8. Implementation package dependencies

| Package | Depends on (new or changed by this pass) | Why |
|---|---|---|
| WP-01 | none | Transcribes the corrected API §1/§1.0 and errors; exports `needs_model` stub |
| WP-02 | WP-01 | `started_at`, `read(op)`, rollback, hooks |
| WP-03 | WP-01 | `new_head_entries`; passes file texts to the guard |
| WP-04 | WP-03 | Evidence for edited and new head entries; assertion rule; `deterministic_stale_tokens`; `head_fact_failures` |
| WP-05 | WP-03 | `cause_entry_ids`; texts in the signature |
| WP-06 | WP-04, WP-05 | `deterministic_repair`, verified repairs, guard exemption, `NORMATIVE_ENTRY`, contract-shaped params |
| WP-07 | WP-06 (contract only) | Mutable keys; edited-entry sections; `effective_guard_findings` |
| WP-09 | WP-02 | `forge_write`, nested registration, shutdown cancel |
| WP-10 | WP-09, WP-13 | Cap 4, regex, files object, `KillSwitchEngaged`/`ShutdownCancelled` |
| WP-11 | WP-02, WP-09, WP-01 stub (`needs_model`) | Rerun status tests, shutdown, timeout from `started_at` |
| WP-12 | WP-08, WP-09 | Host check scope, 403 |
| WP-14, WP-20 | as before | `files: dict[str, str]`; WP-14 nested git under `forge_write` |
| WP-15 | WP-02 | Narrowed self-trigger ignore |
| WP-16, WP-17 | as before | Truncation marker, original-hash storage, refusal by capability |
| WP-18 | WP-16, WP-13 | Payload excludes edited and head entries; keeps `needs_model` export |
| WP-21 | Gate V1 (incl. WP-04, WP-05, WP-06, WP-07, WP-11) | `test_follow_through_after_repair_merge_is_green` |
| WP-24 | WP-06, WP-07, WP-18 | 16 scenarios, subset-aware bake-off |
| WP-26 | WP-24 | Honest-limits text |

No cycle introduced; no P0 package depends on P1. The only new edge is WP-01 stub -> WP-11 (`needs_model`).

## 9. Remaining risks

1. **Semantic staleness inside a verified repair.** A verified repair proves the substituted tokens; wording around them ("avoid ES2023 features" next to a Node bump) is not re-checked in the follow-up run. Same limit as the original repair.
2. **PR-authored instruction text is fact-checked, not model-checked.** `HEAD_FACT_MISSING` catches wrong paths, scripts, versions and dependencies; a semantically wrong hand edit with valid tokens passes. Stated in README honest limits (WP-26).
3. **Fewer auto-repairs.** Normative entries ("Always run `npm run lint`") and partial directory moves now go to human review. Deliberate; measured by the benign suite.
4. **Exemption residue.** A PR could stage a genuine rename so that a one-token factual substitution near a protected rule is exempt. The change is true at head by construction and is shown in the decision record; no semantic or normative text can be introduced that way.
5. **Repair-shaped branch names.** Ingress ignores a same-repo PR whose head matches `contextproof/repair/pr-<n>-<sha7>`; a human with push access could name a branch that way to skip checks. Mitigation: the OWN-2 ruleset restricting creation of `contextproof/**` refs to the agent's token (to be confirmed in WP-22's LIVE_SETUP); no author check in P0.
6. **SDK pin.** `anthropic==0.125.0` may lack `messages.parse(output_format=...)` or the fallback beta; the WP-17 day-one probe decides, with an ADR note if a workaround is needed.
7. **Semantic evaluation sample** is five model-judged scenarios; the bake-off can still tie. Reported with counts, not percentages.
8. **Evidence cost.** Head-entry evidence shares the 200-read budget; a PR rewriting many entries may leave some unchecked (counted in the comment, never silently passed as checked).

## 10. Verdict

**S0 SPECIFICATION CONDITIONS CLEARED.** C1-C4 and the first row of R2-05 are resolved in the specification with named, mandatory tests; R2-05 to R2-08 are folded into their packages; the 13 implementation questions are ruled. Lanes may start at Gate S0 once WP-01 is green. Commit hash: see the commit that adds this file (reported to the owner).
