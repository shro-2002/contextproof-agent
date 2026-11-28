# Verification of revision 2

Reviewer: Claude Fable 5.2. Date: 2026-11-28, about 12:35 to 13:20 UTC.
Commits verified: `7c21611` (revision 2) and `becaa82` (spend cap), against the 52 findings raised at `6affc0c` and `docs/review/REMEDIATION_REGISTER.md`.

Method: read the current text of every normative document the register cites (LLD, MPI, DATA, ASM, API, KSD, ADRs, COMPONENT_DESIGN C10/C11), all 26 P0 packages, DEPENDENCY_GRAPH, IMPLEMENTATION_ROADMAP, DEMO_PLAN §1 and §3, the Trap Pack plan's variant table, QUALITY_GATES and THREAT_MODEL §5. The register's summaries were not taken on trust. No code, no architecture edits, no API spend; the Trap Pack contents and answers were not opened.

## Verdict

**APPROVED FOR IMPLEMENTATION**

No BLOCKER or CRITICAL finding remains open in the specification. Nothing below affects WP-01 or WP-02, so the skeleton session can start now.

Four conditions (C1 to C4) are new HIGH defects created by interactions between revision-2 fixes. Each is a few lines of specification. They must be patched **before Gate S0 releases the lanes**, because WP-03, WP-05, WP-06, WP-07, WP-10 and WP-11 would otherwise implement them. Estimated architect time: 30 to 40 minutes in total.

| | Count |
|---|---|
| Original findings confirmed resolved in the specification | 41 |
| Partially resolved (missing piece named below) | 9 |
| Deferred with justification, accepted | 2 (COMP-07, COMP-08) |
| Rejected | 0 |
| New defects from revision 2 | 8 (4 HIGH, 3 MEDIUM, 1 LOW) |

## 1. The six areas named in the brief

| Area | Result | Evidence |
|---|---|---|
| Replay hashing (ARCH-01) | **Resolved** | MPI §2.1: hash over `{role, model, prompt_version, schema_version, payload}`; `RequestMeta` (run id, nonce) outside the payload; payload models contain no ids or timestamps; refs and evidence ids deterministic (LLD §5.2). Fixtures store the request (MPI §5.2). Tests: `test_request_hash_stable_across_runs` (WP-18 AC1), release gate in QG G7 with a hostile gitconfig. One gap for non-OK paths: R2-07 |
| Cancellation-safe SQLite (ARCH-03) | **Resolved** | DATA §3 and ADR-018: one write thread, one closure per transaction, `BEGIN IMMEDIATE`, `shield` plus `asyncio.wait({fut})` before re-raise, separate read-only connection for kill-state reads. Test: `test_cancel_200_writers_chain_verifies` (WP-02 AC1) |
| Kill-switch cancellation model (ARCH-02) | **Resolved** | ADR-019, KSD §3, CD C10/C11: children only, deregistered before clean-up, `ActionCancelled` to the worker, `control_state.generation` makes `cancel_all` idempotent. Test: `test_kill_offsets_0_100_240ms` (WP-10 AC8) |
| Truthful kill outcomes (SECF-05) | **Resolved** | KSD §4, API §3.1 step 8, DATA §2 (`sent` flag, five cancellation statuses), invariant 11. `cancelled` is recorded only when nothing was sent; otherwise reconciliation decides. Tests: WP-10 AC5 to AC7 |
| Deterministic repair constraints (SECF-01) | **Resolved, and stronger than requested** | ADR-021: models return no repair text at all (`ModelVerdict` has `stale_tokens`, no `repair_text`). `build_substitution_repair` plus R9 and R10 (LLD §6); invariant 10. The injection channel is closed. A correctness gap in what counts as a valid replacement remains: C4 |
| Trusted policy source (SECF-04) | **Resolved** | ADR-008 revised, LLD §3.1, API §6: default branch tip always, carried on `Snapshot.policy_file`. Tests: WP-05 AC5, WP-14 AC3, WP-20 AC3 |
| Walking skeleton (STORY-02) | **Resolved** | WP-01 with stubs at final paths; `tests/integration/test_skeleton_e2e.py` is merge gate QG G2a; lanes start only after it is green |

## 2. Conditions before lanes start (new HIGH defects)

### C1 (R2-01) · HIGH · Comment and status actions are skipped on a rerun, so stale `error` statuses stay on GitHub

- **Where:** LLD §8 (`idempotency_key` from `job_key`, target `sha:context` and `pr:<n>:summary`, "attempt-independent"); API §3.1 step 7 (`executed` -> `skipped_duplicate`); ASM §4.5 (best-effort `set_status(error)` on `FAILED`); WP-11 AC7 ("earlier executed actions are `skipped_duplicate`").
- **Problem:** ARCH-04 (reruns) and ARCH-07 (error statuses on failure) cancel each other. Attempt 1 fails and writes `error` on both contexts under keys `K1`, `K2`. Attempt 2 succeeds and proposes `set_status(success)` with the same keys. Step 7 skips both. The same happens inside one attempt when a run fails in REPORTING after the first status was written.
- **Failure scenario:** Anthropic is unavailable for a minute; the run fails; the owner redelivers the webhook; attempt 2 ends `DONE` and the dashboard shows success, while the pull request shows `contextproof/memory: error` permanently.
- **Fix:** For `upsert_comment` and `set_status` only, include a content hash in the idempotency target (`sha:context:<sha256(state|description)[:8]>`, `pr:<n>:summary:<sha256(body)[:8]>`). Same content is still deduplicated; new content executes. Raise the `set_status` cap to 4 per run (two contexts, two writes each). Keep attempt-independent keys for `create_repair_branch` and `open_pull_request`.
- **Verify:** `test_rerun_after_failed_overwrites_error_statuses`: attempt 1 `FAILED` with two `error` statuses, attempt 2 `DONE`, FakeForge's last status per context is the attempt-2 value.
- **Packages:** WP-07, WP-10, WP-11.

### C2 (R2-02) · HIGH · The follow-through run cannot turn green: entries the repair already fixed stay findings

- **Where:** LLD §2 last paragraph ("a base entry whose id is absent at head ... is `edited_in_pr`; it is still classified but never repaired"); LLD §7 (validator fails -> `STALE_FACT` / `REPAIR_INVALID`, human review); LLD §11 ("Findings = final `STALE_FACT` or `SUPERSEDED_DECISION`"); PRD F19; DEMO §3 scene 2 ("`contextproof/memory` turns green"). No package has an automated criterion for F19; WP-25 AC3 is manual.
- **Problem:** After the repair PR is merged into the source branch, the classification population is still the merge-base entries. The three repaired entries are stale at the merge base, are labelled `STALE_FACT`, fail R2 as `edited_in_pr`, and count as findings. With the demo's `block_on_stale: true` the status is `failure`; with the default it reads "3 entries need review" for ever.
- **Failure scenario:** Scene 2 of the video shows the status staying red after the merge. The defect is first seen at the rehearsal on Nov 29.
- **Fix (smallest):** `edited_in_pr` entries are not evaluated: no evidence, no model call, no finding; the comment lists them under "edited in this PR". Add an automated criterion to WP-21 (or the V1 gate): in local mode, advance the source branch to the repair commit, post a `synchronize` webhook, assert `memory=success`, `policy-guard=success`, no new repair PR.
- **Verify:** `test_follow_through_after_repair_merge_is_green`.
- **Packages:** WP-03, WP-06, WP-07, WP-21.

### C3 (R2-03) · HIGH · The structural guard fails the pull request because of the agent's own merged repair

- **Where:** LLD §3.2 rows 4 and 5 ("any entry added, modified or removed in the same section"; "any changed line within 3 lines above or below"); DEMO §1 (`AGENTS.md` layout); regression introduced by the SECF-03 fix.
- **Problem:** In the demo file, the repaired lines 6 and 7 ("HTTP handlers live in ...", "Use Node 18 ...") are within three lines of protected SEC-1 on line 9 and of the `.env` rule on line 10. After the merge, the follow-through run reports two `context` findings and sets `policy-guard=failure`. In any instruction file without headings, every entry shares one section, so every merged repair fails the guard.
- **Failure scenario:** Scene 2 shows `policy-guard` turning red on the PR whose only instruction-file change is the agent's repair.
- **Fix:** (a) Limit the proximity rule to lines in the same section as the protected entry. (b) Exempt a head entry that equals `build_substitution_repair()` of its merge-base entry computed from this run's evidence; that is a deterministic check, not trust in the commit's author.
- **Verify:** the C2 test asserts `policy-guard=success`; `test_guard_ignores_code_built_repair_in_same_section`; the three hostile-context scenarios of WP-24 still fail the guard.
- **Packages:** WP-05, WP-24.

### C4 (R2-04) · HIGH · A deterministic replacement does not require that the entry asserted the old fact

- **Where:** LLD §5.2 `PATH_RENAMED` row ("the token is a directory and every changed file under it is renamed to the same new directory prefix"); LLD §5.4 `VERSION_DECLARED` row; LLD §6.1 step 1; ASM §4.2 (model-free repair); PRD F8 ("protected and normative entries are never auto-edited") against LLD R2 and R3.
- **Problem:** Three gaps, all reachable with no model in the loop (ASM §4.2).
  1. *Version:* the replacement applies to any version token of that tool, whatever number it states. `.nvmrc` 18 -> 20 rewrites "Do not use Node 16 features" to "Node 20".
  2. *Directory:* two of ten files moved out of `src/api/` yield a directory rename row; "HTTP handlers live in `src/api/`" is rewritten although eight handlers remain there.
  3. *Partial repair:* the stale set is the model's `stale_tokens` plus tokens that have a replacement. A token that is deterministically stale without a replacement (script undefined, path missing) and that the model did not list is left in place, and the entry is reported as repaired while still false.
  Separately, PRD F8 forbids editing normative entries; LLD R2 does not.
- **Fix:** In LLD §5.4, a replacement exists only if the token asserted the base fact: version token equals the merge-base declared value at the token's precision; directory token has `PATH_EXISTS` `exists` at merge base and `missing` at head. In §6.1 step 1, add to the stale set every token with changed negative evidence (`PATH_EXISTS` exists -> missing, `SCRIPT_EXISTS` defined -> undefined); step 2 then returns `None`. Decide the normative rule in one place; recommended: R2 also rejects unprotected normative entries, which become findings.
- **Verify:** `test_version_token_not_matching_base_has_no_replacement`; `test_partial_directory_move_has_no_rename_row`; `test_partially_stale_entry_is_review_only`; `test_normative_entry_not_auto_edited`.
- **Packages:** WP-04, WP-06.

## 3. Other new defects (fix inside the named package; no gate)

### R2-05 · MEDIUM · Contract drift between packages and API_CONTRACTS, at lane boundaries

The precedence clause is gone, but nine statements again disagree with the frozen contract that WP-01 transcribes.

| Topic | Contract | Package text |
|---|---|---|
| `create_repair_branch` file data | API §3.2: `files` JSON object path -> content, `scope` JSON object; API §2.1: `files: dict[str, str]` | WP-06: JSON list of `{path, content, scope}`; WP-14: `files: Sequence[RepairFile]` (type not defined in any contract) |
| Repair branch regex | API §3.2: `^contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}$` | WP-10: `^contextproof/repair/[a-z0-9-]{1,60}$` |
| Child task kind | API §3.1, CD C10: `forge_write` | WP-09, WP-10: `forge` |
| Host check | API §4: every request, `403 HOST_NOT_ALLOWED` | LLD §1 and WP-12: dashboard and control routes only; WP-12 AC1 expects 400 |
| `validate_repair` | LLD §6.2 needs `Repair.substitutions` (R9, R10) | WP-06: `repair: str` |
| Head line mapping | LLD §6.3: unique exact block match in head | WP-06: "at merge-base lines if byte-identical at head" |
| `Database.read` | DATA §3: `read(op)` | WP-02: `read(sql, params)` |
| `notify_owners` | Removed (API §6, register) | WP-05 implementation scope still lists it |
| Spend cap | Approved (`becaa82`) | ROADMAP §4 and proof.md header: "$15 proposed, pending explicit owner approval" |

Fix: one pass over the packages, 15 minutes. The first row matters most: three lanes (WP-06, WP-10, WP-14 and WP-20) meet on that one parameter. Recommended Host rule: dashboard and control routes only; the webhook is authenticated by HMAC and may arrive through a tunnel.

### R2-06 · MEDIUM · Semantic detection survives, but it is measured by one scenario and gated by tokens

- **Where:** ASM §4.1 (T6); WP-24 scenario list; LLD §5.1.
- **Assessment:** See section 4. Of 13 benign scenarios, about four depend on a model's judgement; the bake-off rule "within one entry of the best" cannot separate models on that sample and will always select the cheapest pair. T6 skips the model for a whole run when no entry has changed evidence or a touched token, so an entry written in prose without a code-span token is evaluated only when some other entry trips the gate.
- **Fix:** Add three model-discriminating scenarios before the bake-off: a touched file whose entry is still true (expect `VALID`); a decision superseded with token evidence, for example package manager changed (expect `SUPERSEDED_DECISION`, no edit); a fact made false without a rename, for example a default changed in a file the entry names (expect `STALE_FACT`, review only). State the T6 limit in README "honest limits".
- **Packages:** WP-24, WP-26.

### R2-07 · MEDIUM · Recorded runs that hit truncation or a refusal retry cannot be replayed

- **Where:** MPI §5.1 (halving; "Haiku role: retry once with the classifier model"); MPI §5.2 ("written ... after a successful live call").
- **Problem:** Replay asks for the full batch first. If the recording truncated and succeeded on halves, no fixture exists for the full batch and the judge run degrades with `ReplayMiss`. A verifier answer obtained on retry with another model is stored under a hash the replay never computes. The refusal rule is also written per model name; if the bake-off selects Haiku as classifier, "retry with the classifier model" retries the same model.
- **Fix:** Record a marker fixture (`{"outcome": "truncated"}`) for a truncated batch so replay raises `ModelOutputTruncated` and follows the same halving. Store a retried answer under the original request hash with `recorded_model` set to the answering model. Phrase the refusal rule by capability: server-side fallback where the model supports it, otherwise one retry on the other role's model.
- **Packages:** WP-16, WP-17. The V2 gate (zero `ReplayMiss` from a fresh clone) will expose this if it occurs.

### R2-08 · LOW · Smaller points

| Item | Where | Note |
|---|---|---|
| Graceful shutdown cancels children; `ActionCancelled` -> `HALTED` (terminal) | ASM T19, WP-11 "Graceful shutdown" | A Ctrl-C mid-run should leave the job in its stage for restart, not halt it. Give shutdown its own cancellation reason |
| Nested child registration | LLD §14.1 ("each call is a cancellable child task"), WP-14 AC6 | `run_git` inside a registered forge write should not register again; cancelling the outer child already kills the process |
| 15-minute limit counts from `created_at` | ASM §3 guard 3 | A job queued while the switch is engaged fails with `RUN_TIMEOUT` on resume. Count from the first stage start |
| `COMMIT` failure leaves the transaction open | DATA §3 `_run_tx` | Roll back on a failed commit |
| `needs_model()` is owned by WP-18 but called by WP-11 before V2 | WP-11, DEPENDENCY_GRAPH | The WP-01 stub must export it |

## 4. Does meaningful semantic detection survive the narrower repair scope?

**Yes.** Narrowing applies to what is edited, not to what is detected.

- All five labels remain in the classifier and verifier contracts (MPI §2).
- `SUPERSEDED_DECISION`, `POLICY_CONFLICT` and `STALE_FACT` without a deterministic replacement are reported with cited evidence and a human-review recommendation (LLD §7, reason `NO_DETERMINISTIC_REPAIR`); `POLICY_CONFLICT` still fails `policy-guard`.
- `DEPENDENCY_DECLARED` evidence was kept so the Jest-to-Vitest case is reported (LLD §5.2), with a demo branch (`feature/swap-test-runner`, DEMO §1), a video scene (DEMO §3 scene 4), a judge-path criterion (WP-21 AC2) and a benign scenario (WP-24 item 13).
- The deterministic lane and the semantic lane are now cleanly separated, which is a better product statement than revision 1: code fixes what code can prove; the model finds what a linter cannot; a human decides wording.

Two limits to state honestly (R2-06): the evidence for semantic accuracy is thin until more scenarios exist, and token-less prose entries depend on the T6 gate.

## 5. Plan consistency and feasibility

- **Count and estimate:** 26 P0 packages; 3 S, 16 M, 7 L at 1.5, 3.5 and 7 hours = 109.5 agent-hours, as the register states.
- **Graph:** no cycle; no P0 package depends on P1; critical path and the two 17.5-hour chains to V1 are stated correctly. One missing edge: WP-11 uses `needs_model()` from WP-18 (R2-08).
- **Ownership:** one owner per file, `cli/` and server routers by discovery, status table edited only at merge. This removes the conflicts raised in STORY-05.
- **Gates:** the roadmap prints a forecast beside each target and admits the slip (V1 forecast Nov 29 07:00 against a 02:00 target, with about six sessions). With one session per lane it applies cut lines 1 to 3 at S0. Fixed times at the end are unchanged. This is honest and workable; it is also tight. The owner's decision on session count (register §6 item 2) is needed at S0.
- **Never-cut list:** live GitHub run, video, judge path, gateway, kill switch with truthful outcomes, audit trail, first Trap Pack run, R9 and R10. Intact.
- **Missing test:** PRD F19 (follow-through) has no automated criterion (C2).

## 6. Status of the 52 original findings

`C` confirmed, `P` partial (missing piece), `D` deferred and accepted.

| Id | | Id | | Id | | Id | |
|---|---|---|---|---|---|---|---|
| ARCH-01 | C | ARCH-14 | C | SECF-01 | C | STORY-01 | P (R2-05) |
| ARCH-02 | C | ARCH-15 | C | SECF-02 | C | STORY-02 | C |
| ARCH-03 | C | ARCH-16 | C | SECF-03 | P (C3) | STORY-03 | C |
| ARCH-04 | P (C1) | ARCH-17 | P (R2-05) | SECF-04 | C | STORY-04 | C |
| ARCH-05 | C | MOD-01 | C | SECF-05 | C | STORY-05 | C |
| ARCH-06 | C | MOD-02 | C | SECF-06 | C | STORY-06 | C |
| ARCH-07 | P (C1) | MOD-03 | C | SECF-07 | C | STORY-07 | C |
| ARCH-08 | C | MOD-04 | P (C4, R2-06) | SECF-08 | C | STORY-08 | C |
| ARCH-09 | C | MOD-05 | P (R2-07) | SECF-09 | C | COMP-01 | C |
| ARCH-10 | C | MOD-06 | C | SECF-10 | C | COMP-02 | P (C2, C3) |
| ARCH-11 | C | MOD-07 | C | SECF-11 | P (R2-05) | COMP-03 | C |
| ARCH-12 | C | MOD-08 | C | | | COMP-04 | C |
| ARCH-13 | C | | | | | COMP-05 | C |
| | | | | | | COMP-06 | C |
| | | | | | | COMP-07 | D |
| | | | | | | COMP-08 | D |

Every HIGH finding has either a confirmed resolution with a named test or, for ARCH-04, ARCH-07, SECF-03 and COMP-02, an explicit gate in conditions C1 to C3.

## 7. Conclusion

- **Verdict:** APPROVED FOR IMPLEMENTATION.
- **Remaining blockers:** none.
- **Start now:** WP-01, then WP-02.
- **Before lanes start (Gate S0):** patch C1 (LLD §8, API §3.1 step 4 and step 7), C2 (LLD §2, §7, §11; add a test to WP-21), C3 (LLD §3.2 rows 4 and 5), C4 (LLD §5.2, §5.4, §6.1, R2; PRD F8), and the first row of R2-05 (API §3.2 against WP-06 and WP-14).
- **During the build:** R2-05 remainder, R2-06, R2-07, R2-08 inside their packages.
