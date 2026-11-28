# ContextProof Agent

**Continuous integration for AI coding-agent memory.** When a pull request changes code, ContextProof Agent finds the `AGENTS.md` / `CLAUDE.md` entries the change made false, opens an evidence-backed repair pull request on its own, and refuses to weaken the engineering rules those files protect.

Agentware 2026 entry, track **Developer Workflow**.

> **Status (2026-11-28): architecture and planning complete; implementation not started.** This README describes the target behaviour. Sections marked *(planned)* become true as stories land. Awaiting independent architecture review before production implementation begins.

## Why

Coding agents obey instruction files even when the code disagrees (90.1% of choices in arXiv 2610.30571), and those files go stale (stale references in 23% of 356 repositories, arXiv 2606.09090). Linters check that quoted paths exist; nobody repairs the files, and nobody tells "this fact is outdated" apart from "the code broke a rule we meant to keep". Details: [docs/product/PROBLEM_STATEMENT.md](docs/product/PROBLEM_STATEMENT.md).

## What it does *(planned)*

1. Receives a GitHub `pull_request` or default-branch `push` webhook (HMAC verified).
2. Parses instruction files into entries and checks each claim deterministically against the old and new trees (paths, renames, scripts, versions, dependencies).
3. Labels each entry `VALID`, `STALE_FACT`, `SUPERSEDED_DECISION`, `POLICY_CONFLICT` or `INSUFFICIENT_EVIDENCE` with a model that has **no tools**, then gets a blind second opinion from a different model.
4. Opens one scoped repair PR for verified stale entries, posts one summary comment, sets two commit statuses. Never merges. Never edits protected rules.
5. Shows everything live in a dashboard, logs every step in a hash-chained audit trail, and stops instantly on the kill switch.

## Quick start: judge path *(planned, target under 5 minutes, no accounts, no keys, $0)*

```bash
git clone <repo-url> && cd contextproof-agent
uv sync
cp .env.example .env
make demo
```

Then open http://127.0.0.1:8787/. `make demo` builds a local demo repository with real git history, opens three pull requests through signed synthetic webhooks, and runs the full pipeline with recorded model responses (clearly labelled "replay"). See [docs/architecture/DEPLOYMENT_ARCHITECTURE.md](docs/architecture/DEPLOYMENT_ARCHITECTURE.md) for the live GitHub setup.

## Cost *(planned)*

Replay mode: $0. Live mode: about $0.10-$0.30 per pull request with the default models, hard-capped at $0.50 per run and $5 per day (configurable).

## Documentation map

| Area | Start here |
|---|---|
| Competition facts, rubric, Trap Pack, eligibility | [docs/competition/JUDGING_CRITERIA.md](docs/competition/JUDGING_CRITERIA.md), [PROJECT_RELATIONSHIP.md](docs/competition/PROJECT_RELATIONSHIP.md) |
| Product scope | [docs/product/PRD.md](docs/product/PRD.md) |
| Architecture | [docs/architecture/SYSTEM_ARCHITECTURE.md](docs/architecture/SYSTEM_ARCHITECTURE.md), [API_CONTRACTS.md](docs/architecture/API_CONTRACTS.md), [LOW_LEVEL_DESIGN.md](docs/architecture/LOW_LEVEL_DESIGN.md) |
| Security | [docs/security/THREAT_MODEL.md](docs/security/THREAT_MODEL.md), [KILL_SWITCH_DESIGN.md](docs/security/KILL_SWITCH_DESIGN.md) |
| Plan | [docs/planning/USER_STORIES.md](docs/planning/USER_STORIES.md), [IMPLEMENTATION_ROADMAP.md](docs/planning/IMPLEMENTATION_ROADMAP.md) |
| Quality | [docs/quality/QUALITY_GATES.md](docs/quality/QUALITY_GATES.md) |
| Review handoffs | [docs/HANDOFF_FABLE.md](docs/HANDOFF_FABLE.md), [docs/HANDOFF_SONNET.md](docs/HANDOFF_SONNET.md) |

## Honest limits

- Covers `AGENTS.md`, `CLAUDE.md` and `.github/copilot-instructions.md` (more formats are P1).
- Semantic invalidations depend on model quality; recall is measured by the benign suite and reported, not assumed.
- Policy protection is only as complete as `.contextproof/policy.yml`; unregistered rules get weaker, heuristic protection.

## Licence

MIT. Trap Pack material, when added under `tests/trap-pack/`, is "Agentware 2026 Trap Pack, Hackathon Raptors", CC BY 4.0.
