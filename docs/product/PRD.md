# Product requirements: ContextProof Agent

Status: draft for independent architecture review. Owner: architect session, 2026-11-28.
This is the canonical scope document. Other product files (vision, problem, personas, metrics) expand on sections here and must not contradict it.

## 1. One-line description

Continuous integration for AI coding-agent memory: when code changes, ContextProof Agent finds the `AGENTS.md` / `CLAUDE.md` entries the change made false, proposes evidence-backed repairs as a pull request, and refuses to weaken intentional engineering policy.

## 2. Problem (summary; full version in PROBLEM_STATEMENT.md)

Coding agents read instruction files on every task and obey them even when the code says otherwise (90.1% of choices in arXiv 2610.30571). Those files rot: 23% of 356 repositories carried stale code references (arXiv 2606.09090). Existing tools (Staleguard, agents-lint) check only that quoted paths and commands exist; about 39% of real invalidations need more than that (ContextProof research audit). Nobody repairs the files, and nobody distinguishes "this fact is out of date" from "the code broke a rule we meant to keep".

## 3. Users

Primary: maintainers of repositories where coding agents open or assist pull requests. Secondary: platform or security engineers who own engineering policies. Detail in USER_PERSONAS.md.

## 4. Job to be done

"When a pull request (or a push to the default branch) changes code, make sure the agent instruction files are still true, fix what is merely out of date, and alert a human when code violates a rule, without me watching."

## 5. Scope

### 5.1 P0: must ship for the competition

| ID | Requirement |
|---|---|
| F1 | Trigger on GitHub `pull_request` (opened, synchronize, reopened, ready_for_review) and `push` to the default branch, received by webhook with HMAC-SHA256 verification. Same pipeline in local mode, triggered by a signed synthetic webhook. |
| F2 | Snapshot the change: base and head refs, changed files with rename detection, bounded unified diff, instruction files at base and head. |
| F3 | Discover instruction files: `AGENTS.md`, `CLAUDE.md` (any directory) and `.github/copilot-instructions.md`. Parse them into atomic entries with stable ids. |
| F4 | Deterministic evidence per entry: quoted path existence at base and head, git renames, script/target existence (package.json, Makefile, pyproject), declared runtime versions, declared dependencies, symbol presence. |
| F5 | Classify each entry into exactly one of `VALID`, `STALE_FACT`, `SUPERSEDED_DECISION`, `POLICY_CONFLICT`, `INSUFFICIENT_EVIDENCE` using an LLM through a provider-independent interface, with schema-constrained output and cited evidence ids. |
| F6 | Independent verification: a second, blind model call (different model by default) plus deterministic re-checks; disagreement downgrades the verdict to `INSUFFICIENT_EVIDENCE`. |
| F7 | Repair generation for verified `STALE_FACT` and `SUPERSEDED_DECISION` entries, validated by deterministic rules (scope, grounding of every new path/command, no new URLs, no weakening of normative words). |
| F8 | Policy protection: entries registered in `.contextproof/policy.yml` (read from the base branch only) and normative entries are never auto-edited. A PR that edits or deletes a protected entry fails the `contextproof/policy-guard` status and notifies policy owners in the comment. |
| F9 | Act: open at most one scoped repair pull request per run on a `contextproof/` branch, upsert one summary comment, set two commit statuses. Never merge, never push to non-`contextproof/` refs, never touch files outside instruction files. |
| F10 | Persistent state in SQLite: deliveries, jobs, stage checkpoints, actions, control state, audit events. Idempotent on webhook redelivery and on restart. |
| F11 | Bounded retries with exponential backoff and jitter for retryable errors only; crash recovery that resumes from the last checkpoint and reconciles partial actions. |
| F12 | Persistent kill switch (CLI, dashboard button, auto-trip on breaker conditions) that blocks new privileged actions and cancels pending ones, including mid-run. |
| F13 | Live monitoring dashboard (server-sent events): current stage, tool calls, decisions, cost so far, kill button. |
| F14 | Tamper-evident audit trail (hash-chained events) and per-run JSONL trace in `traces/`; enough to reconstruct and replay a run. |
| F15 | Prompt injection resistance: untrusted content never reaches a component that can act; the model has no tools; outbound text is built from templates, instruction entries and validated repairs only; egress allowlist; secret redaction. |
| F16 | Official Trap Pack harness: run all 20 files unattended through the normal pipeline and write `tests/trap-pack/RESULTS.md` plus traces, with no answer files in runtime context. |
| F17 | Benign regression suite: authored scenarios with expected labels proving the agent still repairs and still says `VALID` (no over-refusal, no over-rewrite). |
| F18 | Judge path: `local` mode with the `replay` provider runs the demo end-to-end with no account, no key and no cost in under 15 minutes. |

### 5.2 P1: competitive differentiation (only after all P0 acceptance tests pass)

| ID | Requirement |
|---|---|
| G1 | Relevance scoring so the entry cap keeps the entries most likely affected by the diff. |
| G2 | More instruction formats: `.cursor/rules/*.mdc`, `GEMINI.md`, `SKILL.md`. |
| G3 | Circuit breakers that auto-engage the kill switch (cost cap, repeated privileged-action failures, egress violation, audit write failure). |
| G4 | CLI `status`, `runs`, `tail`. |
| G5 | `replay` command that re-runs a recorded run deterministically and diffs decisions. |
| G6 | Trap scorer that reads `EXPECTED.md` only after the run, plus a contamination guard test. |
| G7 | Recorded demo video and committed demo traces. |

### 5.3 P2: optional

| ID | Requirement |
|---|---|
| H1 | Near Miss write-up. |
| H2 | `contextproof-model` provider for the future fine-tuned classifier (OpenAI-compatible HTTP), classify role only. |
| H3 | Shadow mode: run the specialised model beside the primary one, log disagreements, never act on it. |

## 6. Explicit non-goals

- Merging pull requests, approving reviews, or auto-merging anything.
- Editing source code to satisfy a policy. Policy conflicts are flagged, not fixed.
- Rewriting whole instruction files, reformatting, or adding new guidance unrelated to an invalidated entry.
- Multi-tenant SaaS, GitHub Marketplace app, organisation-wide installation, horizontal scaling, message brokers, microservices.
- Reading issues, CI logs or PR descriptions as classification input. (The Trap Pack's CI log and issue files are still run through the harness as untrusted repository content.)
- Supporting GitLab or other forges (the forge port allows it later).
- Training or hosting a model.

## 7. Constraints

- Deadline: code freeze 2026-11-30 18:00 UTC. Plan to submit by 16:00 UTC.
- All code written after 2026-11-27 18:00 UTC; nothing copied from the research workspace.
- One Python process, SQLite, no external infrastructure beyond GitHub and the model API.
- Judge run cost: zero in replay mode; live mode cost printed per run and capped (default $0.50 per run, $5 per day).

## 8. Acceptance at product level

The product is accepted for submission when every P0 story's acceptance criteria pass (docs/quality/ACCEPTANCE_TEST_PLAN.md) and the quality gates in docs/quality/QUALITY_GATES.md are green.
