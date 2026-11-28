# Handoff: implementation (Claude Sonnet 5.5 sessions)

**Start only after the owner confirms R0 is closed** (architecture documents match `docs/review/REMEDIATION_REGISTER.md`).

## Your role

Implement one work package at a time, exactly as specified in `docs/planning/packages/`. You are not the architect: when the package and the cited documents are silent or disagree, stop and ask the owner. Do not invent architecture.

## Setup

```bash
cd /Users/shroddhaghosh/Desktop/Hackathons/contextproof-agent
uv sync          # after WP-01
```

One branch per package (`feature/wp-xx-short-name`) or one git worktree per lane. Never work in or modify `../Adaptive Intelligence Challenge/`.

## Sequence

1. **S0, one session, serial:** WP-01 (walking skeleton and the permanent gate test `tests/integration/test_skeleton_e2e.py`), then WP-02 (store). Gate S0 = WP-01 merged; record actual hours vs 3.5 h (calibration).
2. **Three lanes** (`docs/planning/EPICS.md`, `DEPENDENCY_GRAPH.md` §4):
   - Lane 1 Truth (`packages/lane1-truth.md`): WP-03, WP-04 + WP-05, WP-06 + WP-07, then WP-24 scenario authoring. Starts at Gate S0.
   - Lane 2 Runtime (`packages/lane2-runtime.md`): WP-08 + WP-09, WP-10 + WP-11, WP-12. Starts when WP-02 merges (usually the S0 session continues here).
   - Lane 3 Edges (`packages/lane3-edges.md`): WP-13, WP-14, WP-20 in one session; WP-17 probe, WP-16, WP-17, WP-15, WP-18, WP-19 in a second. Starts at Gate S0.
   A second session per lane is allowed only for packages listed as concurrent.
3. **Proof** (`packages/proof.md`) after Gate V1: WP-21, WP-22, WP-23, WP-24, WP-25, WP-26.
4. **P1** (`packages/P1.md`) only after every P0 acceptance criterion passes: WP-P1a, WP-P1b, WP-P1c, then WP-P1d only before the final recording.

Gate times, calibration and cut lines: `docs/planning/IMPLEMENTATION_ROADMAP.md`.

## File ownership

Every file has one owner package (`DEPENDENCY_GRAPH.md` §3). Edit only your package's files. WP-01 creates stubs at final paths with final signatures; replace bodies, never signatures. Add CLI commands as new `cli/<group>.py` modules (`register(subparsers)`) and HTTP routers as new `server/<name>.py` modules (`router`); never edit `cli/__init__.py` or `server/app.py` from another package. `config.py`, `domain/*`, `forge/base.py`, `model/provider.py` and `runtime/stages.py` are frozen after S0. `.env.example` and the status table belong to the merging session.

## Gate rules

- Merge to `main` as soon as QG G1, G2, **G2a (skeleton test)**, G3, G4 and G5 pass. Do not wait for the owner; the owner reviews gate summaries.
- Rebase and re-run the full suite before merging. The skeleton test is never skipped or weakened.
- Package branches never edit `docs/planning/USER_STORIES.md`; the merge commit updates the status row.
- Per package: write the named tests first, implement, run `uv run ruff check . && uv run ruff format --check . && uv run pytest -q`, commit with the package id and the required completion evidence in the body. Definition of done: `docs/planning/DEFINITION_OF_DONE.md`.
- Report each gate (S0, V1, V2, V3, Trap run, proof complete) to the owner with the pytest summary and one trace file.

## Model strategy

| Purpose | Model | Status |
|---|---|---|
| Runtime classifier | `claude-sonnet-5-5` | provisional, decided by the WP-24 bake-off at V2 |
| Runtime verifier | `claude-haiku-5-5` | provisional, decided by the WP-24 bake-off at V2 |
| Judge and CI path | replay of the recorded pair | free; labelled "replay of <model>" |
| Development: architecture | Claude Opus 5.5 | |
| Development: implementation | Claude Sonnet 5.5 | these sessions |
| Development: review | Claude Fable 5.2 | |

Models never write instruction text: they return labels, cited evidence ids and stale tokens; repairs are built by code from deterministic evidence and checked by validator rules R1-R10.

## Budget (live Claude use)

- **$15 total proposed, pending explicit owner approval** (OWN-3), for all live use: WP-17 probe, WP-24 bake-off, recording sessions, WP-23 Trap Pack run, WP-22 live smoke, WP-25 video takes.
- No live call before the owner approves the cap. Announce each live session to the owner first.
- Before each live session report cumulative spend with `contextproof spend` (sums `model_calls.cost_usd` across the databases used); stop at the cap. The per-run cap ($0.50) stays; a recording process may raise `CPA_MAX_DAILY_COST_USD` for itself only.
- Prompt versions and evidence format are frozen before the first recording; recorded fixtures are never edited by hand.

## Things that need the owner's explicit approval

- Any command that spends model credits (above).
- Creating GitHub repositories, tokens or webhooks, or pushing to any remote.
- Adding a dependency beyond ADR-016.
- Changing any normative contract in `docs/architecture/**` (architect, ADR entry).

## Never cut

Live GitHub run (WP-22), video (WP-25), judge replay path (WP-21), write gateway (WP-10), kill switch with truthful cancellation (WP-09, WP-10), audit trail (WP-08), first recorded Trap Pack run (WP-23), validator rules R9 and R10 (WP-06), submission documents (WP-26).

## Things you must never do

See AGENTS.md "Hard rules". In particular: never open the Trap Pack answers or trap files before the first recorded harness run; never give the model tools; never write to a forge outside the gateway; never let model text reach an instruction file or GitHub.
