# Handoff: implementation (Claude Sonnet 5.5)

**Do not start until the owner confirms the Fable review is closed.** The architect will update docs and ADRs with accepted review changes first.

## Your role

Implement one story at a time, exactly as specified. You are not the architect: when docs are silent or contradictory, stop and record the gap in the story's "Gaps found" section, then ask the owner.

## Setup

```bash
cd /Users/shroddhaghosh/Desktop/Hackathons/contextproof-agent
uv sync          # after CPA-001
```

Work on a branch per story (`feature/cpa-0xx-short-name`) or in a git worktree per lane. Never work in or modify `../Adaptive Intelligence Challenge/`.

## Order

1. CPA-001, then CPA-002 (one session, serial). These freeze `config.py` and `domain/models.py`.
2. Four parallel lanes (docs/planning/DEPENDENCY_GRAPH.md §3), each a separate session owning its directories:
   - Lane A: 010, 060, 043, 012, 050, 052
   - Lane B: 023, 024, 040, 041, 011
   - Lane C: 044, 030, 032, 031, 033, 034, 051, 061
   - Lane D: 053, 020, 021, 022, 042
   Respect each story's "Dependencies"; if a dependency is not merged yet, code against its documented interface with a test double and note it.
3. Integration session: 054 (Gate V), then 080, 070, 071, 081, then 082.
4. P1 only after every P0 acceptance criterion passes, in the order in TASK_BREAKDOWN.md §2.

## Per story

1. Read the story, every referenced doc section, AGENTS.md, and LOW_LEVEL_DESIGN.md §16.
2. Write the named tests first (positive, negative, edge, SEC-xx); see them fail.
3. Implement only in the story's "Expected files and modules".
4. `uv run pytest -q && uv run ruff check . && uv run ruff format --check .`
5. Commit with a conventional message including the story id; paste the "Required completion evidence" in the body; update `docs/planning/USER_STORIES.md` status in the same commit.
6. Global Definition of Done: docs/planning/DEFINITION_OF_DONE.md.

## Things that need the owner's explicit approval

- Any command that spends model credits: `@pytest.mark.live` tests, `CPA_RECORD_REPLAY=1`, the Trap Pack live run, live smoke runs. **Approved 2026-11-28: $25 total** for all live Claude use during the hackathon (replay-fixture recording, Trap Pack live run, live smoke tests, demo video takes). Sessions that record may set `CPA_MAX_DAILY_COST_USD=15` for that process only; the $0.50 per-run cap stays. Before each live session, report cumulative spend (`SELECT ROUND(SUM(cost_usd),2) FROM model_calls` plus spend from earlier databases) and stop at $25. Still announce each live session to the owner before running it.
- Creating GitHub repositories, tokens, webhooks or pushing to any remote.
- Adding a dependency not in ADR-016.
- Changing any normative contract (needs an ADR entry).

## Things you must never do

See AGENTS.md "Hard rules". In particular: never open the Trap Pack answers or trap files before the first recorded harness run; never give the model tools; never write outside the gateway.

## Gate V (end of integration story CPA-054)

Synthetic webhook to a repair PR in the local forge, with comment, statuses, a verified audit chain and the kill-switch cancellation test passing. Report Gate V status to the owner with the pytest summary and one trace file.
