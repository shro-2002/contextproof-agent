# AGENT.md (Agentware submission sheet; draft, finalised in CPA-082)

## Track

Developer Workflow.

## Job

When a pull request (or a push to the default branch) changes code, keep the repository's AI instruction files true: repair entries the change made false, and flag code that violates a protected rule. Trigger to repair PR runs with no human; a human only merges.

## Architecture (summary)

Single Python process: webhook ingress -> durable job queue (SQLite) -> state machine (snapshot, extract, evidence, classify, verify, plan, act, report) -> action gateway -> GitHub. Full design: docs/architecture/SYSTEM_ARCHITECTURE.md.

## Tools and actions

| Action | Through | Limits |
|---|---|---|
| Read PR files, file contents, trees | GitHub REST (read) | allowlisted repository only |
| Create branch | Action gateway | only `contextproof/repair/*`, 1 per run |
| Commit file | Action gateway | only instruction files of the run, only validated lines, max 5, never workflows or policy file |
| Open pull request | Action gateway | 1 per run, never for forks, never merges |
| Upsert summary comment | Action gateway | 1 per PR, templated text, mentions neutralised |
| Set commit status | Action gateway | `contextproof/memory`, `contextproof/policy-guard` |

The model has no tools. It returns schema-validated labels and repair proposals that deterministic code checks before anything happens.

## Permissions

Fine-grained GitHub token on one sandbox repository: Contents RW, Pull requests RW, Commit statuses RW, Metadata R. Nothing else. Details: docs/security/PERMISSION_MODEL.md.

## Models used

| Role | Provider | Model id | Notes |
|---|---|---|---|
| Classifier | Anthropic | `claude-opus-5-5` | structured output, no tools |
| Verifier (blind) | Anthropic | `claude-sonnet-5-5` | different model by design |
| Judge / CI path | Replay | recorded outputs of the above | free, labelled "replay"; exact-request match only |

## What a judge needs

Python 3.12+, git, uv. No keys for the replay path. Live path: Anthropic API key (any paid tier) and a GitHub account with a sandbox repository.

## Relationship disclosure

The label taxonomy and some evaluation lessons come from the same author's separate research project for the Adaptive Intelligence Challenge (Adaption). No code or data is shared; all code here was written after Agentware kickoff. Details: docs/competition/PROJECT_RELATIONSHIP.md.
