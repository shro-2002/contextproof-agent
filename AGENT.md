# AGENT.md (Agentware submission sheet; draft, finalised in WP-26)

## Track

Developer Workflow.

## Job

When a pull request changes code, keep the repository's AI instruction files true: repair entries the change made false where evidence proves the fix, report the invalidations that need judgement, and flag code or edits that undermine a protected rule. Trigger to repair PR runs with no human; a human only merges, and the agent then re-checks on its own.

## Architecture (summary)

Single Python process: webhook ingress -> durable job queue (SQLite, serial DB executor) -> state machine (snapshot, extract, evidence, classify, verify, plan, act, report) -> action gateway -> GitHub. Full design: docs/architecture/SYSTEM_ARCHITECTURE.md.

**Deterministic orchestration is deliberate.** The model never selects an action and never writes file text. Autonomy here means the job completes unattended, checks its own work after the merge, and stops itself when unsure. The dashboard and each trace show the plan as a decision record: entries considered and dropped, actions chosen, and actions refused with the rule that refused them.

## Tools and actions

| Action | Through | Limits |
|---|---|---|
| Read PR files, file contents, trees, merge base | GitHub REST (read) | allowlisted repository only; regular blobs only (symlinks and submodules ignored) |
| Create repair branch | Action gateway | one step via the Git Data API (blobs, tree, commit, ref); only `contextproof/repair/*`; 1 per run; at most 5 instruction files; only code-built token substitutions; never workflows or policy file; ref re-checked before the PR opens |
| Open pull request | Action gateway | 1 open repair PR per source PR, never for forks or the agent's own PRs, never merges |
| Upsert summary comment | Action gateway | 1 per PR, templated text, untrusted fragments in code spans, automation disclosure, audit anchor |
| Set commit status | Action gateway | `contextproof/memory` (non-blocking by default), `contextproof/policy-guard` |

Every write waits a cancellable 1,500 ms grace period, so the kill switch can stop it before it is sent.

The model has no tools. It returns schema-validated labels, cited evidence ids and stale tokens; deterministic code decides everything after that.

## Permissions

Fine-grained GitHub token on one sandbox repository: Contents RW, Pull requests RW, Commit statuses RW, Metadata R. Nothing else. Details: docs/security/PERMISSION_MODEL.md.

## Models used

Runtime (what the agent calls):

| Role | Provider | Model id | Notes |
|---|---|---|---|
| Classifier | Anthropic | `claude-sonnet-5-5` (provisional) | structured output, no tools; server-side fallback enabled |
| Verifier (independent, quality control) | Anthropic | `claude-haiku-5-5` (provisional) | labels flagged entries itself; not a security boundary; refusal retried once with the classifier model |
| Judge / CI path | Replay | recorded outputs of the above | free, labelled "replay of <model>"; exact-request match only |

The runtime pair is decided by a bake-off on the benign scenarios at Gate V2 (WP-24); results in `tests/benign/RESULTS.md`. This table is updated to the chosen pair before submission.

Development (who built it): Claude Opus for architecture, Claude Sonnet for implementation, Claude Fable for independent review.

## What a judge needs

Python 3.12+, git, uv. No keys for the replay path (`make demo`, `contextproof demo kill`). Live path: Anthropic API key (any paid tier) and a GitHub account with a sandbox repository.

## Relationship disclosure

The label taxonomy and some evaluation lessons come from the same author's separate research project for the Adaptive Intelligence Challenge (Adaption). No code or data is shared; all code here was written after Agentware kickoff. We do not enter the Adaption partner challenge. Details: docs/competition/PROJECT_RELATIONSHIP.md.
