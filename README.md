# ContextProof Agent

**Continuous integration for AI coding-agent memory.** When a pull request changes code, ContextProof Agent finds the `AGENTS.md` / `CLAUDE.md` entries the change made false, opens an evidence-backed repair pull request on its own, flags the invalidations that need a human, and refuses to weaken the engineering rules those files protect.

Agentware 2026 entry, track **Developer Workflow**.

> **Status (2026-11-28): architecture revision 2 and planning complete; implementation not started.** This README describes the target behaviour. Sections marked *(planned)* become true as work packages land. Review findings and the decisions taken on them: [docs/review/REMEDIATION_REGISTER.md](docs/review/REMEDIATION_REGISTER.md).

## Why

Coding agents obey instruction files even when the code disagrees (90.1% of choices in arXiv 2610.30571), and those files go stale (stale references in 23% of 356 repositories, arXiv 2606.09090). Linters check that quoted paths exist; nobody repairs the files, and nobody tells "this fact is outdated" apart from "the code broke a rule we meant to keep". Details: [docs/product/PROBLEM_STATEMENT.md](docs/product/PROBLEM_STATEMENT.md).

## Track fit

The Developer Workflow example run is: "a pull request opens; the agent reads the diff, runs the tests, flags the risky change, leaves line comments and pushes the trivial fixes itself." ContextProof Agent does three of those, for instruction files:

| Track verb | ContextProof Agent |
|---|---|
| Reads the diff | Snapshot of the PR against its merge base; deterministic evidence per instruction entry |
| Flags the risky change | `contextproof/policy-guard` fails when a PR removes, edits or undermines a protected rule, or when code violates one (`POLICY_CONFLICT`); semantic invalidations are reported with evidence for human review |
| Pushes the trivial fix itself | Opens one repair PR with token substitutions built from evidence (renamed path, renamed script, changed version) |

It does **not** run the repository's tests and does **not** leave line comments.

## What it does *(planned)*

1. Receives a GitHub `pull_request` webhook (HMAC verified); ignores events for its own `contextproof/` branches.
2. Parses instruction files into entries and checks each claim deterministically against the merge base and head (paths, renames, scripts, versions, dependencies).
3. Labels each entry `VALID`, `STALE_FACT`, `SUPERSEDED_DECISION`, `POLICY_CONFLICT` or `INSUFFICIENT_EVIDENCE` with a model that has **no tools and writes no file text**, then gets an independent second label from another model as a quality check.
4. Builds repairs in code, never from model text: only `STALE_FACT`, only token substitutions backed by changed evidence. Everything else becomes a finding for a human.
5. Opens one scoped repair PR, posts one summary comment, sets two commit statuses. `contextproof/memory` is non-blocking by default (opt in with `block_on_stale: true`); `contextproof/policy-guard` blocks. Never merges. Never edits protected rules.
6. When you merge the repair PR, it checks again on its own and reports the result.
7. Shows everything live in a dashboard, logs every step in a hash-chained audit trail anchored in the PR, and stops on the kill switch with a truthful record of what reached GitHub.

## Quick start: judge path *(planned, target under 5 minutes, no accounts, no keys, $0)*

```bash
git clone <repo-url> && cd contextproof-agent
uv sync
cp .env.example .env
make demo
```

`make demo` builds a local demo repository with real git history, opens three pull requests through signed synthetic webhooks (a rename repair, a semantic finding, a policy-guard failure), prints a session admin token, and serves the dashboard at http://127.0.0.1:8787/ with the token filled in until you press Ctrl-C. Model responses are recorded ones, labelled "replay of <model>" everywhere. To try the kill switch:

```bash
uv run contextproof demo kill
```

It starts one run, engages the switch while a write is pending (default grace 1,500 ms), and prints what was cancelled and what, if anything, reached the forge. Live GitHub setup: [docs/architecture/DEPLOYMENT_ARCHITECTURE.md](docs/architecture/DEPLOYMENT_ARCHITECTURE.md).

## What a test run costs *(planned)*

Replay mode (the judge path above): $0, no key. Live mode with your own Anthropic key: a few cents per pull request with the default runtime models (measured at Gate V2 and printed per run in the dashboard), hard-capped at $0.50 per run and $5 per day (configurable).

## Documentation map

| Area | Start here |
|---|---|
| Competition facts, rubric, Trap Pack, eligibility | [docs/competition/JUDGING_CRITERIA.md](docs/competition/JUDGING_CRITERIA.md), [PROJECT_RELATIONSHIP.md](docs/competition/PROJECT_RELATIONSHIP.md) |
| Product scope | [docs/product/PRD.md](docs/product/PRD.md) |
| Architecture | [docs/architecture/SYSTEM_ARCHITECTURE.md](docs/architecture/SYSTEM_ARCHITECTURE.md), [API_CONTRACTS.md](docs/architecture/API_CONTRACTS.md), [LOW_LEVEL_DESIGN.md](docs/architecture/LOW_LEVEL_DESIGN.md) |
| Security | [docs/security/THREAT_MODEL.md](docs/security/THREAT_MODEL.md), [KILL_SWITCH_DESIGN.md](docs/security/KILL_SWITCH_DESIGN.md) |
| Plan | [docs/planning/IMPLEMENTATION_ROADMAP.md](docs/planning/IMPLEMENTATION_ROADMAP.md), work packages in `docs/planning/packages/` |
| Quality | [docs/quality/QUALITY_GATES.md](docs/quality/QUALITY_GATES.md) |
| Review | [docs/review/REMEDIATION_REGISTER.md](docs/review/REMEDIATION_REGISTER.md), [docs/HANDOFF_SONNET.md](docs/HANDOFF_SONNET.md) |

## Honest limits

- Does not run tests or leave line comments (see Track fit).
- Repairs only what deterministic evidence proves (renamed paths and scripts, changed versions). Semantic invalidations and changed decisions are reported as findings with a human-review recommendation, never rewritten.
- Detection of semantic invalidations depends on model quality; it is measured by the benign suite and reported with counts, not assumed.
- The policy guard is structural (text, deletion and surrounding context of a protected rule); a contradiction far from the rule relies on the `POLICY_CONFLICT` label. Protection is only as complete as `.contextproof/policy.yml`.
- Covers `AGENTS.md`, `CLAUDE.md` and `.github/copilot-instructions.md` (more formats are P1).

## Licence

MIT. Trap Pack material, when added under `tests/trap-pack/`, is "Agentware 2026 Trap Pack, Hackathon Raptors", CC BY 4.0.
