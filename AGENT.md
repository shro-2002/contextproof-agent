# AGENT.md (Agentware submission sheet)

This sheet states the track, job, architecture, tools, permissions and models of ContextProof Agent as built on 2026-11-30.

## Track

Developer Workflow.

## Job

When a pull request changes code, keep the repository's AI instruction files true: repair entries the change made false where evidence proves the fix, report the invalidations that need judgement, and flag edits that undermine a protected rule. From webhook to repair PR, no human acts. A human only merges.

In the live GitHub run on 2026-11-30, repair PR #2 was created 28 s after PR #1 by GitHub `created_at` (29 s to the agent's recorded API confirmation), with no human input in between (see [README.md](README.md#evidence)).

## Architecture (summary)

Single Python process: webhook ingress -> durable job queue (SQLite, serial database executor) -> state machine (snapshot, extract, evidence, classify, verify, plan, act, report) -> action gateway -> GitHub or the local forge. Full design: [docs/architecture/SYSTEM_ARCHITECTURE.md](docs/architecture/SYSTEM_ARCHITECTURE.md).

**Deterministic orchestration is deliberate.** The model never selects an action and never writes file text. Autonomy here means the job completes unattended and stops itself when unsure. The dashboard and each trace show the plan as a decision record: entries considered and dropped, actions chosen, and actions refused with the rule that refused them.

| Package | Role |
|---|---|
| `src/contextproof_agent/server/` | Webhook ingress (HMAC), dashboard, control API |
| `src/contextproof_agent/runtime/` | Worker, state machine, retries |
| `src/contextproof_agent/analysis/`, `pipeline/` | Entries, evidence, planning, repair building, report |
| `src/contextproof_agent/model/` | Anthropic and replay providers (no tools) |
| `src/contextproof_agent/policy/` | Policy registry and structural guard |
| `src/contextproof_agent/actions/` | Action gateway, scope checks, kill reconciliation |
| `src/contextproof_agent/control/` | Kill switch |
| `src/contextproof_agent/audit/` | Hash-chained audit log and trace export |
| `src/contextproof_agent/forge/` | GitHub REST adapter and local git forge |

## Tools and actions

| Action | Through | Limits |
|---|---|---|
| Read PR files, file contents, trees, merge base | GitHub REST (read) | Allowlisted repository only; regular blobs only (symlinks and submodules ignored) |
| `create_repair_branch` | Action gateway | One step via the Git Data API (blobs, tree, commit, ref); only `contextproof/repair/*`; 1 per run; at most 5 instruction files; only code-built token substitutions; never workflows or the policy file; ref re-checked before the PR opens |
| `open_pull_request` | Action gateway | 1 open repair PR per source PR, based on the source PR's branch; never for forks or the agent's own PRs (recognised by branch name, see [SAFETY.md](SAFETY.md#residual-risks) risk 10); never merges |
| `upsert_comment` | Action gateway | 1 per PR; templated text; untrusted fragments in code spans; automation disclosure; audit anchor |
| `set_status` | Action gateway | `contextproof/memory` (non-blocking by default) and `contextproof/policy-guard`; 2 per run |

Every write waits a cancellable grace period (`CPA_ACTION_GRACE_MS`, default 1,500 ms) so the kill switch can stop it before it is sent.

The model has no tools. It returns schema-validated labels, cited evidence ids and stale tokens. Deterministic code builds and authorises every action. A model label can add a finding for a human, or suppress one: a classifier `VALID` is final even when deterministic evidence shows the entry is stale ([SAFETY.md](SAFETY.md#residual-risks) risk 12).

## Permissions

Fine-grained GitHub personal access token on one sandbox repository: Contents read and write, Pull requests read and write, Commit statuses read and write, Metadata read. Nothing else. This is the exact set used in the live run. Because fine-grained tokens act as the user, PRs and comments appear under the token owner's username; each carries "Posted by ContextProof Agent (automation)". Details: [docs/security/PERMISSION_MODEL.md](docs/security/PERMISSION_MODEL.md).

## Models used

Runtime (what the agent calls):

| Role | Provider | Model id | Notes |
|---|---|---|---|
| Classifier | Anthropic | `claude-sonnet-5-5` | Structured output, no tools. Used in both live runs |
| Verifier (independent quality control) | Anthropic | `claude-haiku-5-5` | Labels flagged entries without seeing the classifier's label; not a security boundary. If it refuses, the retry uses the classifier's model. Used in both live runs |
| Judge path | Replay | Recorded outputs of the two models above | $0; labelled "replay of <model> (recorded, $0, not live)"; exact-request match only |
| Test harness | Scripted | Fixed answers | Labelled "SCRIPTED ... not a live model run"; used by the Gate V1 acceptance harness |

The planned model bake-off (`tests/benign/RESULTS.md`) has no results in this repository (unknown). The pair above is the provisional pair that ran live.

Development (who built it): Claude Opus for architecture, Claude Sonnet for implementation, Claude Fable for independent review.

## What a judge needs

Python 3.12 or later, git and uv. No keys for the judge path (`uv run contextproof demo run --exit-when-done`, `uv run contextproof demo kill`). Live path: an Anthropic API key and a GitHub account with a sandbox repository ([docs/LIVE_SETUP.md](docs/LIVE_SETUP.md)).

## Relationship disclosure

The label taxonomy and some evaluation lessons come from the same author's separate research project for the Adaptive Intelligence Challenge (Adaption). No code or data is shared; all code here was written after Agentware kickoff. The owner asked the organisers on 2026-11-28 and was told the project is eligible if built in the 72-hour window (owner's report; the message is not archived in this repository). We do not enter the Adaption partner challenge. Details: [docs/competition/PROJECT_RELATIONSHIP.md](docs/competition/PROJECT_RELATIONSHIP.md).
