# Instructions for coding agents working in this repository

## Project

ContextProof Agent: a single-process Python 3.12 service (FastAPI + asyncio + SQLite) that checks AI instruction files against code changes and opens repair pull requests. Agentware 2026 submission; code freeze 2026-11-30 18:00 UTC.

## Before you write code

1. Read your work package in `docs/planning/packages/`, every document section it cites, and the rows of `docs/review/REMEDIATION_REGISTER.md` it names. The backlog index is `docs/planning/USER_STORIES.md`; sequence and gate rules are in `docs/HANDOFF_SONNET.md`.
2. Contracts in `docs/architecture/API_CONTRACTS.md`, `MODEL_PROVIDER_INTERFACE.md`, `AGENT_STATE_MACHINE.md`, `DATA_ARCHITECTURE.md` and `LOW_LEVEL_DESIGN.md` are normative. Do not change a name, field, type, rule or number; the architect changes contracts with an ADR entry.
3. Edit only files your package owns (`docs/planning/DEPENDENCY_GRAPH.md` §3).
4. If the documents do not answer a question, stop and ask the owner. Do not invent architecture.

## Commands

```bash
uv sync                          # install
uv run pytest -q                 # all tests, including the skeleton gate
uv run ruff check .              # lint
uv run ruff format .             # format
uv run contextproof serve        # run (after WP-11)
uv run contextproof demo run     # judge path (after WP-21); make demo
```

## Hard rules

- MUST route every forge write (`create_repair_branch`, `open_pull_request`, `upsert_comment`, `set_status`) through `actions/gateway.py`. No other module may call ForgePort write methods.
- MUST make HTTP requests only through `security/egress.py` (the Anthropic SDK gets its HTTP client from there); only `model/anthropic_provider.py` may import `anthropic`.
- NEVER give the model tools, and NEVER send PR titles, PR bodies, commit messages, issues or CI logs to the model.
- Models NEVER write instruction text. They return labels, cited evidence ids and stale tokens; repairs are built by code from deterministic evidence (`pipeline/repair.py`) and checked by validator rules R1-R10.
- NEVER post model free text (rationale, concerns) to GitHub; outbound text comes from templates (`pipeline/report.py`), with untrusted fragments rendered as code spans.
- NEVER add code paths for merge, approve, close, delete, label or force-push.
- NEVER commit secrets. Secrets come from environment variables only. `.env` is git-ignored.
- NEVER copy code or data from the ContextProof research workspace (`../Adaptive Intelligence Challenge/`). All code here is new.
- NEVER open, extract or read `EXPECTED.md`, `manifest.json` or the files under `traps/` inside `tests/trap-pack/agentware-trap-pack.zip` before the first recorded harness run, and never copy Trap Pack text into `src/` or prompts (ADR-015). Only the harness (WP-23) extracts `traps/`, and only the scorer (WP-P1c) reads the answers, after the run.
- Live model calls only with the owner's approval: **$20 total, approved by the owner on 2026-11-28, raised from $15 to $20 on 2026-11-29**; announce each live session and report cumulative spend first.
- Use `subprocess` and git only through argument lists (git via `run_git()` in `gitutil.py`), never shell strings. Use `yaml.safe_load` only.

## Conventions

- Python: snake_case, type hints everywhere, Pydantic v2 frozen models, typed errors from `domain/errors.py` with `raise ... from err`.
- Files under 300 lines; functions under 40 lines; no magic numbers (named constants).
- CLI: `src/contextproof_agent/cli/` is a package; add a command group as a new module exposing `register(subparsers)`. HTTP routers: a new `server/<name>.py` exposing `router`.
- Tests mirror `src/` under `tests/unit/`; security tests in `tests/security/` named `test_sec_xx_*`; `tests/integration/test_skeleton_e2e.py` must stay green.
- Commits: conventional commits with the package id, e.g. `feat(gateway): truthful cancellation outcomes [WP-10]`; paste the package's completion evidence in the body. Commit often: a steady history shows the code is new.
- Package branches never edit `docs/planning/USER_STORIES.md`; the merge commit on `main` updates the status row.
