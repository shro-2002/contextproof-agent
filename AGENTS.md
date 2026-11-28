# Instructions for coding agents working in this repository

## Project

ContextProof Agent: a single-process Python 3.12 service (FastAPI + asyncio + SQLite) that checks AI instruction files against code changes and opens repair pull requests. Agentware 2026 submission; code freeze 2026-11-30 18:00 UTC.

## Before you write code

1. Read your story in `docs/planning/stories/`, every doc section it references, and `docs/architecture/LOW_LEVEL_DESIGN.md` §16 (clarifications that override older wording).
2. Contracts in `docs/architecture/API_CONTRACTS.md`, `MODEL_PROVIDER_INTERFACE.md`, `DATA_ARCHITECTURE.md` and `LOW_LEVEL_DESIGN.md` are normative. Do not change a name, field, type, rule or number without adding an ADR entry to `docs/architecture/ARCHITECTURE_DECISIONS.md`.
3. If the docs do not answer a question, stop and record the gap under the story's "Gaps found" section. Do not invent architecture.

## Commands

```bash
uv sync                      # install
uv run pytest -q             # all tests
uv run ruff check .          # lint
uv run ruff format .         # format
uv run contextproof serve    # run (after CPA-001)
make demo                    # judge path (after CPA-080)
```

## Hard rules

- MUST route every forge write (branch, file, PR, comment, status) through `actions/gateway.py`. No other module may call ForgePort write methods.
- MUST make HTTP requests only through `security/egress.py`; only `model/anthropic_provider.py` may import `anthropic`.
- NEVER give the model tools, and NEVER send PR titles, PR bodies, commit messages, issues or CI logs to the model.
- NEVER post model free text (rationale) to GitHub; outbound text comes from templates (`pipeline/report.py`).
- NEVER add code paths for merge, approve, close, delete, label or force-push.
- NEVER commit secrets. Secrets come from environment variables only. `.env` is git-ignored.
- NEVER copy code or data from the ContextProof research workspace (`../Adaptive Intelligence Challenge/`). All code here is new.
- NEVER open, extract or read `EXPECTED.md`, `manifest.json` or the files under `traps/` inside `tests/trap-pack/agentware-trap-pack.zip` before the first recorded harness run, and never copy Trap Pack text into `src/` or prompts (ADR-015). Only the harness (CPA-070) extracts `traps/`, and only the scorer (CPA-072) reads the answers, after the run.
- Use `subprocess` with argument lists, never shell strings. Use `yaml.safe_load` only.

## Conventions

- Python: snake_case, type hints everywhere, Pydantic v2 frozen models, typed errors from `domain/errors.py` with `raise ... from err`.
- Files under 300 lines; functions under 40 lines; no magic numbers (named constants).
- Tests mirror `src/` under `tests/unit/`; security tests in `tests/security/` named `test_sec_xx_*`.
- Commits: conventional commits with the story id, e.g. `feat(gateway): enforce ref scope [CPA-042]`; paste the story's completion evidence in the body. Commit often: a steady history shows the code is new.
- Update the story status in `docs/planning/USER_STORIES.md` in the completing commit.
