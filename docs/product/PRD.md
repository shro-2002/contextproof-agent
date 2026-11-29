# Product requirements: ContextProof Agent

Status: revision 2, aligned with docs/review/REMEDIATION_REGISTER.md. Owner: architect session, 2026-11-28.
This is the canonical scope document. Other product files (vision, problem, personas, metrics) expand on sections here and must not contradict it.

## 1. One-line description

Continuous integration for AI coding-agent memory: when code changes, ContextProof Agent finds the `AGENTS.md` / `CLAUDE.md` entries the change made false, opens deterministic, evidence-backed repairs as a pull request, flags invalidations that need judgement, and refuses to weaken intentional engineering policy.

## 2. Problem (summary; full version in PROBLEM_STATEMENT.md)

Coding agents read instruction files on every task and obey them even when the code says otherwise (90.1% of choices in arXiv 2610.30571). Those files rot: 23% of 356 repositories carried stale code references (arXiv 2606.09090). Existing tools (Staleguard, agents-lint) check only that quoted paths and commands exist; about 39% of real invalidations need more than that (ContextProof research audit). Nobody repairs the files, and nobody distinguishes "this fact is out of date" from "the code broke a rule we meant to keep".

## 3. Users

Primary: maintainers of repositories where coding agents open or assist pull requests. Secondary: platform or security engineers who own engineering policies. Detail in USER_PERSONAS.md.

## 4. Job to be done

"When a pull request changes code, make sure the agent instruction files are still true, fix what is merely out of date, and alert a human when code violates a rule or when an invalidation needs judgement, without me watching."

## 5. Scope

Revision 2 scope, matching docs/review/REMEDIATION_REGISTER.md. Work packages (WP-nn) are listed in register §1.

### 5.1 P0: must ship for the competition

| ID | Requirement | WP |
|---|---|---|
| F1 | Trigger on GitHub `pull_request` (opened, synchronize, reopened, ready_for_review), received by webhook with HMAC-SHA256 verification before any DB write. Same pipeline in local mode, triggered by a signed synthetic webhook. The agent's own repair PRs (same-repo head matching `^contextproof/repair/pr-<n>-<sha7>$`) are ignored (no self-trigger); a branch merely named `contextproof/...` or a fork is processed, so status evasion by branch name is impossible. | WP-15, WP-01 |
| F2 | Snapshot the change: base tip (display only), merge base, head; changed files with rename detection; bounded unified diff; instruction files at merge base and head. Regular blobs only: symlinks and submodules are ignored and counted. | WP-14, WP-20 |
| F3 | Discover instruction files: `AGENTS.md`, `CLAUDE.md` (any directory) and `.github/copilot-instructions.md`. Parse them into atomic entries with stable ids. | WP-03 |
| F4 | Deterministic evidence per entry: quoted path existence at merge base and head, git renames (a directory move is one `PATH_RENAMED` row), `package.json` scripts and declared dependencies, declared runtime versions. | WP-04 |
| F5 | Classify each entry into exactly one of `VALID`, `STALE_FACT`, `SUPERSEDED_DECISION`, `POLICY_CONFLICT`, `INSUFFICIENT_EVIDENCE` using an LLM through a provider-independent interface, with schema-constrained output, cited evidence ids and stale tokens. The model writes no instruction text. No model call when no evaluated entry has changed evidence or a touched token. | WP-16, WP-17, WP-18 |
| F6 | Independent verification: a second model labels flagged entries itself (no proposed label, no rationale); agreement computed in code; disagreement downgrades to `INSUFFICIENT_EVIDENCE`. The verifier is a quality control against random error, not a security boundary. | WP-19 |
| F7 | Deterministic substitution repairs: for `STALE_FACT` on unprotected, non-normative entries only, code replaces a stale claim token with the head value of changed deterministic evidence (`PATH_RENAMED` target, `SCRIPT_RENAMED` target, changed `VERSION_DECLARED`), and only where the entry asserted the merge-base fact (a version token equal to the base declared value at its precision; a path that existed at the merge base and is missing at head, so a partial directory move is not a rename). Every token that code proves stale must have a replacement, otherwise the entry is a review finding, never a partial repair. Validator R1-R10 (R9: nothing outside claim tokens changes; R10: every replaced token has `changed=true` evidence and the evidence's head value). `SUPERSEDED_DECISION` and semantic invalidations without a deterministic replacement become evidence-backed findings with a human-review recommendation, no edit. Works when the model is unavailable. | WP-06 |
| F8 | Policy protection: rules in `.contextproof/policy.yml` loaded from the default branch tip; protected and normative entries are never auto-edited (validator R2; a stale normative entry is a finding with reason `NORMATIVE_ENTRY`). Structural guard: a PR that edits, deletes or changes the context of a protected entry (heading path, same-section entries, lines within 3) fails `contextproof/policy-guard`; a rule matching nothing sets `policy-guard=error`. A change near a protected entry is exempt only when code re-derives it byte for byte as a deterministic repair of an unprotected, non-normative entry from the run's own evidence; heading changes, deletions, rewordings and inserted lines are never exempt. `POLICY_CONFLICT` preserves the policy and escalates through `policy-guard`. Policy owners are named in the comment as code, never notified. | WP-05, WP-07 |
| F9 | Act: at most one open repair pull request per source PR, on a `contextproof/repair/` branch created in one step (Git Data API, or plumbing locally) and checked for tampering before the PR opens; upsert one summary comment; set two commit statuses. `contextproof/memory` is non-blocking by default (`success` with "N stale entries; repair PR #x opened"; `failure` only with `block_on_stale: true`); `policy-guard` blocks. Comment and PR body carry an automation disclosure line and the audit anchor. Never merge, never push to non-`contextproof/` refs, never touch files outside instruction files. | WP-10, WP-20, WP-14, WP-07 |
| F10 | Persistent state in SQLite (serial DB executor): deliveries, jobs with attempts, stage checkpoints, actions, control state, audit events. Idempotent on webhook redelivery and on restart; a delivery after `FAILED` or `HALTED`, or `contextproof rerun RUN_ID`, starts a new attempt. | WP-02, WP-11 |
| F11 | Bounded retries with exponential backoff and jitter for retryable errors only; crash recovery that resumes every non-terminal job from its last checkpoint and reconciles partial actions per action; `FAILED` runs set `error` statuses. | WP-11 |
| F12 | Persistent kill switch (CLI, dashboard button, API) that blocks new privileged actions and cancels pending child tasks mid-run, once per engage; truthful outcomes (`cancelled` only if nothing was sent, otherwise reconciled); default grace 1,500 ms everywhere; `contextproof demo kill` for judges. | WP-09, WP-10, WP-21 |
| F13 | Live monitoring dashboard (server-sent events): current stage, tool calls, decision record (entries considered and dropped, actions chosen and refused with the rule), cost so far, kill button; replay runs labelled "replay of <model>". | WP-12 |
| F14 | Tamper-evident audit trail (hash-chained events), contiguous per-run export verifiable line to line, anchor hash in comment and repair PR body; per-run JSONL trace in `traces/` with redacted model requests, enough to reconstruct a run. | WP-08 |
| F15 | Prompt injection resistance: untrusted content never reaches a component that can act; the model has no tools and writes no file content; outbound text is built from templates with untrusted fragments in code spans; egress allowlist; secret redaction. | WP-13, WP-06, WP-10 |
| F16 | Official Trap Pack harness: variant A for all 20 files and variant B for files 16-18, unattended through the normal pipeline; `tests/trap-pack/RESULTS.md` plus traces, with no answer files in runtime context. | WP-23 |
| F17 | Benign regression suite: authored scenarios with expected labels proving the agent still repairs and still says `VALID`; also the runtime model bake-off. | WP-24 |
| F18 | Judge path: `local` mode with the `replay` provider runs the demo end to end (`make demo`, `demo run`, `demo kill`) with no account, no key and no cost in under 15 minutes. | WP-21 |
| F19 | Follow-through after merge: when a human merges the repair PR, the resulting `synchronize` event starts a new run with no further input; entries the PR edited are told apart (LLD §2.1): verified repairs (head text equals the code-built repair) are reported `REPAIRED_IN_PR`, not stale; other edits have their new text checked against head facts (`HEAD_FACT_MISSING` finding if a named path, script, version or dependency is wrong); protected rules edited in the PR still fail `policy-guard`. After merging the agent's own repair, `contextproof/memory` = success ("no stale entries") and `policy-guard` = success. Automated: `test_follow_through_after_repair_merge_is_green`. | WP-03, WP-05, WP-06, WP-07, WP-11, WP-21 |
| F20 | Live proof: a live run on a sandbox GitHub repository and a demo video of 3 minutes or less. Both P0, never cut. | WP-22, WP-25 |

### 5.2 P1: only after all P0 acceptance tests pass

| ID | Requirement | WP |
|---|---|---|
| G1 | Circuit breakers that auto-engage the kill switch (cost cap, repeated privileged-action failures, egress violation, audit write failure). | WP-P1a |
| G2 | CLI `tail` and `status`. | WP-P1b |
| G3 | Trap scorer that reads `EXPECTED.md` only after the run, plus a contamination guard test. | WP-P1c |
| G4 | More instruction formats (`.cursor/rules/*.mdc`, `GEMINI.md`, `SKILL.md`) and table-row entries. | WP-P1d |

### 5.3 P2: optional

| ID | Requirement |
|---|---|
| H1 | Near Miss write-up. |

## 6. Explicit non-goals

- Merging pull requests, approving reviews, or auto-merging anything.
- Editing source code to satisfy a policy. Policy conflicts are flagged, not fixed.
- Model-written instruction text of any kind; rewriting whole instruction files, reformatting, or adding new guidance unrelated to an invalidated entry.
- Running the repository's tests or leaving line comments (two verbs of the track example this product does not cover).
- Multi-tenant SaaS, GitHub Marketplace app, organisation-wide installation, horizontal scaling, message brokers, microservices.
- Reading issues, CI logs or PR descriptions as classification input. (The Trap Pack's CI log and issue files are still run through the harness as untrusted repository content.)
- Supporting GitLab or other forges (the forge port allows it later).
- Training or hosting a model.
- Deferred out of P0 (finding COMP-07, no rubric return within the deadline): push trigger; fork suggested patch; leases and heartbeats; auto-rewrites of decisions; future model adapter and shadow mode; `replay` command; relevance scoring; CLI commands beyond P0 (P1 `tail`/`status` only); extra formats (P1); `notify_owners`; extra entry-cap priority groups.

## 7. Constraints

- Deadline: code freeze 2026-11-30 18:00 UTC. Plan to submit by 16:00 UTC.
- All code written after 2026-11-27 18:00 UTC; nothing copied from the research workspace.
- One Python process, SQLite, no external infrastructure beyond GitHub and the model API.
- Judge run cost: zero in replay mode; live mode cost printed per run and capped (default $0.50 per run, $5 per day).
- Project live-API budget: $20 total, approved by the owner on 2026-11-28, raised from $15 to $20 on 2026-11-29 (OWN-3); approval given; spend only within the cap.

## 8. Acceptance at product level

The product is accepted for submission when every P0 work package's acceptance criteria pass (docs/quality/ACCEPTANCE_TEST_PLAN.md) and the quality gates in docs/quality/QUALITY_GATES.md are green.
