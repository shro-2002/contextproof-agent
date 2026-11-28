# Story audit

Reviewer: Claude Fable 5.2, independent review, 2026-11-28. All 42 stories in `docs/planning/stories/` were read in full, with DEPENDENCY_GRAPH.md, TASK_BREAKDOWN.md, IMPLEMENTATION_ROADMAP.md, RISK_REGISTER.md and HANDOFF_SONNET.md.

## 1. Overall judgement

The stories are unusually complete as documents: fixed fields, named tests, explicit non-goals, security mapping. Three structural problems outweigh that quality.

1. The plan integrates last. Twenty-five components are built against test doubles and meet for the first time in CPA-054, about 20 hours in.
2. The stories were not updated after the architect resolved their gaps, so several acceptance criteria now contradict the normative documents.
3. The P0 set is sized for more time than exists, and the one deliverable that cannot be skipped (the video) is labelled P1 and scheduled after optional work.

## 2. Findings

### STORY-01 · HIGH · Acceptance criteria contradict LLD §16, and "§16 wins" is left for each implementer to apply

- **Where:** every story file ends with "Where §16 differs from a story's stop-gap choice, §16 wins"; USER_STORIES.md repeats it.
- **Problem:** A Sonnet session implements the acceptance criteria and named tests in front of it. Asking four parallel sessions to cross-check 26 clarifications against their own criteria will produce different answers in different lanes.
- **Contradictions found:**

| Story text | Normative document |
|---|---|
| CPA-033 AC6: `ReplayMiss` and permanent errors give reason `SCHEMA_INVALID` | LLD §16 item 7: `MODEL_UNAVAILABLE` |
| CPA-040 AC6 and signature: a `policy_file_changed` **finding**; `guard_findings(..., policy_file_changed)` | §16 item 14: not a `GuardFinding`; `ExtractOutput.policy_file_changed_in_pr` |
| CPA-042: caps count `executed` and `attempted` | §16 item 10: also `cancelled` |
| CPA-042: `put_file` scope compares against base text with ranges from `RunContext` | §16 item 11: `scope` param, compare current head content |
| CPA-030 AC7: `settings.verifier_independent` | §16 item 8: not a setting; on `RunContext` |
| CPA-012: `job_id` is a 26-character ULID-style string | §16 item 4: `run_<13 digits>_<8 hex>` |
| CPA-011: a 401 writes an audit event | §16 item 2: 400, 401, 413 "are not stored" |
| E5 gap 1: `SKIPPED` runs set no status | §16 item 18: `contextproof/memory = success` (and see ARCH-07) |
| CPA-041: fork comment built from `new_file_contents` | §16 item 15: fenced unified diff, 4,000 characters |
| CPA-070: PR contains only the trap file | TRAP_PACK_TEST_PLAN §2: plus one genuine change |
| CPA-081: `tests/integration/test_live_github.py` | §16 item 24 and TEST_STRATEGY: `scripts/live_smoke.py` |
| CPA-080: three synthetic PRs | DEPLOYMENT_ARCHITECTURE §3: two |

- **Failure scenario:** Lane C implements `SCHEMA_INVALID` for replay misses as its criteria say; the report composer in lane D renders `MODEL_UNAVAILABLE` as §16 says; AT-07 fails at integration and nobody owns the fix.
- **Fix:** The architect edits the criteria in place (about 45 minutes) and deletes the "§16 wins" notice from each file. One source per rule.
- **Verify:** `grep -c "§16 wins" docs/planning/stories/*.md` returns 0; the twelve rows above read the same in story and contract.
- **Stories:** as listed.

### STORY-02 · CRITICAL · Integration is a single late event

- **Where:** DEPENDENCY_GRAPH.md §2 and §4 ("All of 020, 024, 034, 040, 041, 042, 050, 051, 053 before 054"); IMPLEMENTATION_ROADMAP.md R2 and R3; RISK R01 (rated high/high by the architect).
- **Problem:** Nothing runs end to end until nine stories have merged. Stage interfaces (`RunContext` accessors, checkpoint models, proposal ownership) are described informally (E3 gap 3, ARCH-16) and are first exercised together in CPA-054, which is sized at 4.5 hours. The defects in ARCH-01, ARCH-02, ARCH-06 and ARCH-10 are all of the kind that only an end-to-end run reveals.
- **Failure scenario:** Gate V is due on Nov 29 at 10:00 UTC. Lanes finish around 08:00 with green unit tests. The first end-to-end run fails on replay hashes, then on an illegal transition, then on comment construction. Each fix touches a "frozen" contract and two lanes. Gate V passes late on Nov 29, the Trap Pack run and live GitHub slip into Nov 30, and the video is recorded in the last three hours.
- **Fix:** Build a walking skeleton first, in one session, before lanes start: scaffold, contracts, database, worker with eight stub stages, `FakeForge`, `ScriptedProvider`, and one end-to-end test that posts a signed synthetic webhook and asserts a fake repair PR, comment and statuses. Lanes then replace one stub at a time and must keep that test green on every merge. CPA-054 stops being a story and becomes a standing gate.
- **Verify:** The skeleton test exists and passes before any lane starts; `main` never has it red.
- **Stories:** CPA-054 and all its dependencies; roadmap R1 to R3.

### STORY-03 · HIGH · The estimate of 76 Sonnet-hours is optimistic by roughly a factor of 1.5 to 2

- **Where:** TASK_BREAKDOWN.md §1 (S 0.75 h, M 2 h, L 4.5 h; 26 hours wall clock).
- **Assessment (judgement, not measurement):** Each story asks for 10 to 20 named tests across positive, negative and edge cases, security tests, completion evidence and a status update. A medium story at that depth is closer to 3 to 4 hours of agent time than 2, and a large one 6 to 8. The estimate has no line for integration debugging, for rework caused by the contradictions in STORY-01, or for merge conflicts (STORY-05). A realistic figure for the P0 set as written is 120 to 150 agent-hours, or 45 to 55 hours of wall clock in four lanes. About 54 hours remain from the planned start of R1 to freeze, before packaging and the video.
- **Human bottleneck:** R2 runs from 14:00 UTC on Nov 28 to 05:00 UTC on Nov 29, which is 19:30 to 10:30 in the owner's time zone. The plan has the owner "reviewing merges" for 25 stories through the night.
- **Fix:** Cut scope (section 4), integrate continuously (STORY-02), and let lanes merge on green gates without waiting for the owner, who reviews summaries at the checkpoints. Calibrate early: compare actual time for the skeleton with its estimate; if the ratio is above 1.5, apply the cut lines in section 6 at once, not at Gate V.
- **Stories:** all P0.

### STORY-04 · HIGH · The demo video is P1 and scheduled after optional features

- **Where:** CPA-083 (P1); IMPLEMENTATION_ROADMAP.md (R5 "Differentiate" before R6 "Package"); cut line 5 ("Live GitHub demo ... falls back to local mode").
- **Problem:** The video is one of three mandatory submission items, carries the Demo criterion (10%), and is what makes judges believe the Autonomy score (30%). The kill switch bonus says "show it working in your demo". The plan lists the live GitHub run as something that may be cut at all; for a Developer Workflow entry, a pull request appearing on github.com is the most persuasive ten seconds available.
- **Fix:** Make CPA-083 P0. Record a first complete take as soon as the live smoke run passes (target Nov 29, 14:00 UTC) and keep it as the fallback. Re-record on Nov 30 only if the product improved. Remove live GitHub from the cut lines.
- **Stories:** CPA-081, CPA-083.

### STORY-05 · MEDIUM · "Disjoint directories" is not true for at least eleven files

- **Where:** DEPENDENCY_GRAPH.md §3.

| Shared file | Stories that edit it | Lanes |
|---|---|---|
| `cli.py` | 001, 020, 043, 060, 054, 062, 063, 070, 071, 072, 080 | all |
| `docs/planning/USER_STORIES.md` (status column) | every story, "in the completing commit" | all |
| `server/app.py` | 011, 054, 061 | B, integration, C |
| `server/dashboard.py` | 043, 061, 091 | A, C |
| `actions/inflight.py` | 042, 043 ("creates it if CPA-042 has not") | D, A |
| `actions/gateway.py` | 042, 052 | D, A |
| `forge/base.py` | 002, 020, 021 | foundation, D |
| `store/control.py` | 010, 043 | A |
| `runtime/worker.py`, `runtime/stages.py` | 050, 052, 054 | A, integration |
| `pipeline/plan.py` | 041, 054 | B, D, integration |
| `tests/unit/test_architecture_rules.py` | 002, 042, 044 | foundation, D, C |
| `examples/replay/**` | 054, 071, 080 | integration |
| `config.py`, `domain/models.py` | "frozen" after 002, but the fixes in this review change both | all |

- **Fix:** Make `cli` a package with one module per command group, discovered automatically, so stories add files and do not edit a shared one. The owner (or the merging session) updates the status table; stories do not. Give `server/dashboard.py` to one story. Decide the owner of `inflight.py` (CPA-042). Use three lanes, not four (section 5).
- **Stories:** as listed.

### STORY-06 · MEDIUM · Several stories are not atomic

| Story | What it bundles |
|---|---|
| CPA-020 | Forge reads, forge writes, diff-excerpt builder shared with GitHub, a CLI command, webhook-secret resolution |
| CPA-042 | Gateway, in-flight registry, reconciliation (also in CPA-052) |
| CPA-043 | Kill switch, CLI commands, HTTP endpoints in the dashboard module (also in CPA-061), server poller |
| CPA-054 | Eight stage adapters, server wiring, `serve` command, integration tests, and a paid live recording session that needs owner approval |
| CPA-081 | Setup guide, opt-in test, a live run by a human, a permissions investigation |
| CPA-024 | Six token kinds across eleven manifest formats, evidence checks, entry cap |

- **Fix:** Apply the trims in section 4. Move paid recording into an explicit owner-approved task with its own checklist entry.

### STORY-07 · MEDIUM · Acceptance criteria that cannot be measured reliably

| Criterion | Problem | Replace with |
|---|---|---|
| CPA-011 AC10: handler median under 200 ms | Timing assertion in CI | "No network call in the request path" (already asserted) |
| CPA-043 DoD: mid-run kill test passes 10 consecutive times | Admits flakiness instead of removing it | Event-synchronised test with the offsets in ARCH-02 |
| CPA-023 AC9, CPA-024 T14: completes under 1 s / 100 ms | Machine dependent | Linear-time argument plus a generous bound (10 s) |
| CPA-071 AC2: recall >= 0.80 and so on, exit 4 blocks submission | About six stale entries in 12 scenarios; one miss moves recall by 17 points. QUALITY_GATES G7 blocks submission; DEFINITION_OF_DONE says disclose the shortfall | Report the metrics with counts. Keep one hard gate: zero edits to protected entries |
| CPA-080 AC1, AC6: under 5 minutes, under 15 minutes | Manual and environment dependent | Keep as a manual check; add the hostile-gitconfig run from ARCH-08 |

### STORY-08 · MEDIUM · Stories that still contain an undecided design question

| Story | Open decision |
|---|---|
| CPA-070 | Where model request bodies come from (MOD-08); whether the genuine change is part of the fixture (SECF-10) |
| CPA-080 | Whether the server keeps running after `demo run`; how a judge gets an admin token (ARCH-11) |
| CPA-061 | Inline script against the stated CSP (ARCH-12) |
| CPA-041, CPA-053 | Who creates the comment and status proposals (ARCH-16) |
| CPA-063 | Evidence read cache is not persisted (its own gap 1) |
| CPA-024 | Number of `PATH_RENAMED` rows for a directory token |
| CPA-012, CPA-050 | Which transitions are legal (ARCH-10) |

## 3. All 42 stories

Verdicts: **keep** (as is or with the listed change), **trim** (reduce scope), **merge**, **defer** (to P1), **cut** (not for this competition).

| ID | Now | Verdict | Required change or reason |
|---|---|---|---|
| CPA-001 | P0 S | keep, merge with 002 | CLI as a package; shared git-environment helper (ARCH-08) |
| CPA-002 | P0 S | keep | Really M. Lenient wire models (MOD-01); `list_tree` regular blobs only (SECF-02); `merge_base_sha` on `Snapshot` (ARCH-05); no `run_id` in hashed models (ARCH-01) |
| CPA-010 | P0 M | keep | Dedicated database thread, shielded writes, read connection (ARCH-03) |
| CPA-012 | P0 M | trim, merge into 010 | No leases or heartbeat (ARCH-14); rerun after `FAILED`/`HALTED` (ARCH-04); explicit transition table (ARCH-10) |
| CPA-011 | P0 M | trim | `pull_request` only; ignore `contextproof/` heads (ARCH-06); no audit row on 401 (ARCH-15); drop AC10 |
| CPA-020 | P0 L | keep | Plumbing commits, isolated git environment, async subprocess, no symlinks (ARCH-08, ARCH-09, SECF-02) |
| CPA-021 | P0 M | keep, merge with 022 | Merge base from compare endpoint (ARCH-05); drop push support |
| CPA-022 | P0 M | keep | Verify branch contents before opening the PR (SECF-06) |
| CPA-023 | P0 M | trim | Bullets, paragraphs, code blocks. Table rows and 2,000-character splitting to P1 |
| CPA-024 | P0 L | trim to M | Path, rename, script (`package.json`), version (node), file-touched. Dependencies, symbols, Makefile, justfile, pyproject, go.mod, Cargo to P1 |
| CPA-025 | P1 S | cut | Changes entry order, which invalidates every fixture; no rubric value |
| CPA-026 | P1 S | defer | Only if all proof work is done |
| CPA-030 | P0 M | keep | New hash definition (ARCH-01); store request payload (MOD-08) |
| CPA-031 | P0 M | keep, do early | The live compatibility check is the riskiest external unknown; run it on day one. `max_tokens`, batching, refusal handling (MOD-01, MOD-05) |
| CPA-032 | P0 M | keep, merge with 033 | |
| CPA-033 | P0 M | keep | Fix AC6; batch entries; halve on truncation |
| CPA-034 | P0 M | keep; first P0 to drop if late | Independent labelling (MOD-03). With R9 and R10 in place the verifier is a quality aid, not a safety control |
| CPA-040 | P0 M | keep | Policy from default branch (SECF-04); context findings and dangling rules (SECF-03); merge base (ARCH-05); fix AC6 |
| CPA-041 | P0 L | keep | Rules R9 and R10; auto-repair `STALE_FACT` only (SECF-01); drop fork suggested-patch; proposal ownership (ARCH-16) |
| CPA-042 | P0 L | keep | Child tasks (ARCH-02); truthful cancellation outcome (SECF-05); allowlist for every action; reconciliation leaves this story |
| CPA-043 | P0 M | keep | No double cancellation; HTTP endpoints move to CPA-061 |
| CPA-044 | P0 M | keep | Code-span rendering replaces the zero-width joiner (SECF-07); SDK HTTP client (MOD-07) |
| CPA-045 | P1 S | keep as first P1 | Budget and egress breakers only; supports the Best Kill Switch prize |
| CPA-050 | P0 L | keep, absorb 051 and 052 | Explicit transitions; restart resumes from the last checkpoint |
| CPA-051 | P0 S | merge into 050 | Retry on truncation with a smaller batch, not the same request |
| CPA-052 | P0 M | trim, merge into 050 | Idempotent adapter semantics (branch exists at same sha, file already equal, PR already open) replace a reconciliation module. SIGTERM grace handling to P1 |
| CPA-053 | P0 M | keep | Builds comment and status proposals in REPORTING; audit anchor in footer (SECF-08) |
| CPA-054 | P0 L | restructure | Becomes the walking skeleton plus a standing gate (STORY-02). Recording is a separate owner-approved task |
| CPA-060 | P0 M | keep | Contiguous export (SECF-08) |
| CPA-061 | P0 M | keep | Separate script file (ARCH-12); owns all `/api/control` routes |
| CPA-062 | P1 S | defer | `tail` is useful on screen in the video; optional |
| CPA-063 | P1 M | cut | Two hours, depends on data nobody stores; recorded fixtures plus traces already answer "reconstruct and replay" |
| CPA-070 | P0 L | keep | Genuine change in every fixture; variant B for files 16 to 18 (SECF-10) |
| CPA-071 | P0 M | trim | Eight scenarios; metrics reported with counts; one hard gate (STORY-07). Add the three guard-context scenarios from SECF-03 |
| CPA-072 | P1 S | keep P1 | Scorer only; needed to write the honest "meaning" column |
| CPA-080 | P0 M | keep | Server stays up; session admin token; `demo kill`; fresh database (ARCH-04, ARCH-11) |
| CPA-081 | P0 M | keep, never cut | Owner creates the sandbox repository and token on Nov 28, in parallel with the build |
| CPA-082 | P0 S | keep | |
| CPA-083 | P1 S | **raise to P0** | STORY-04 |
| CPA-084 | P2 S | after submission | |
| CPA-090 | P2 M | cut from this plan | No rubric value; also keeps the Adaption relationship simple |
| CPA-091 | P2 M | cut from this plan | Same |

Result: 32 P0 stories become 26 work packages (five merges, one promotion, CPA-054 restructured), with nine trimmed.

## 4. Scope removed from P0 across stories

| Removed | Saves work in | Why it is safe |
|---|---|---|
| `push` trigger (compare endpoint, statuses without a PR, repair PR to default branch) | 011, 021, 041, 053, 054 | The demo, the Trap Pack and the brief's example are all pull requests |
| Fork "suggested repair" diff | 041, 053 | Fork PRs still get comment and statuses; the sandbox has no forks |
| Leases, heartbeats, reconciliation module | 012, 050, 052 | Single process; idempotent adapters cover restart |
| Auto-repair of `SUPERSEDED_DECISION` | 041, 071 | Label and report it; removes the unbounded prose channel (SECF-01) |
| Evidence kinds beyond path, rename, npm script, node version | 024 | The three demo repairs and most real staleness use these |
| Table-row entries, long-entry splitting | 023 | Rare; add after proof work |

## 5. Lanes

Three lanes after the skeleton, each merging to `main` on green gates.

| Lane | Packages in order |
|---|---|
| 1. Truth path | 023, 024, 040, 041, 053, then scenario authoring for 071 |
| 2. Runtime and safety | 010+012, 060, 043, 042, 050 (+051, 052), 061 |
| 3. Edges | 044, 020, 011, 030, 031 (live check first), 032+033, 034, then 021+022 |
| Proof (after Gate V1) | 080, 081, 070, 071, 083, 082 |

## 6. Realistic critical path and timeline (UTC)

Critical path: `skeleton (001, 002, 010, stubs) -> 020 -> 023 -> 024 -> 041 -> 042 -> local end-to-end -> 030/031 recording -> 080 -> 021/022 -> 081 -> 083`. The Trap Pack run (070) and docs (082) hang off the local end-to-end gate.

| When | Gate | Content |
|---|---|---|
| Nov 28, by 12:30 | R0 closed | Architect resolves ARCH-01, ARCH-02, ARCH-03, ARCH-10, SECF-01 and STORY-01 in the documents; applies section 3 trims |
| Nov 28, 16:30 | **S0 skeleton** | One session: scaffold, contracts, database thread, worker with stub stages, fakes, end-to-end skeleton test green |
| Nov 28, in parallel | Owner | Sandbox repository, fine-grained token, `gh webhook forward` tried once, API key in the shell, every team member registered |
| Nov 29, 02:00 | **V1 local** | Real stages with a scripted provider: webhook to repair commit, comment, statuses; kill test; audit verify; all on LocalForge |
| Nov 29, 08:00 | **V2 judge path** | Anthropic provider live; model bake-off (MOD-02); fixtures recorded once; `make demo` from a fresh clone with a hostile gitconfig, zero replay misses |
| Nov 29, 14:00 | **V3 live** | GitHub adapter; live smoke run; **first complete video take saved** |
| Nov 29, 16:00 | Trap run | Tag the commit; first Trap Pack run with the live model; commit RESULTS.md before any fix |
| Nov 29, 22:00 | Proof complete | Benign results; trap-motivated fixes with both traces; scorer |
| Nov 30, 00:00 to 08:00 | Hardening | Breakers, dashboard polish, second-platform clean clone. No change that alters request hashes after the final recording |
| Nov 30, 12:00 | Feature stop | Docs final; video re-recorded only if better |
| Nov 30, 14:00 | Public | Secret scan of history; repository public |
| Nov 30, 16:00 | Submit | Two hours of buffer |

Cut lines, in order, if a gate is missed by more than two hours: (1) CPA-062, CPA-026, CPA-072 contamination test; (2) Trap Pack variant B beyond files 16 to 18; (3) the verifier stage (CPA-034), provided R9 and R10 are in; (4) benign suite down to six scenarios; (5) breakers. Never cut: live GitHub run, video, first Trap Pack run with honest results, gateway, kill switch with truthful cancellation, audit chain, judge path.
