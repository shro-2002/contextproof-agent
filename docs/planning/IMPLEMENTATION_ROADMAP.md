# Implementation roadmap

All times UTC. Freeze 2026-11-30 18:00; target submission 16:00. Architecture finished 2026-11-28 about 09:45.
The plan assumes up to four parallel Claude Sonnet 5.5 sessions (lanes in DEPENDENCY_GRAPH.md §3) plus one integration session, with the owner reviewing merges.

| Phase | Window | Goal | Stories | Exit gate |
|---|---|---|---|---|
| R0 Review | Nov 28 09:45 - 12:00 | Fable review; architect resolves findings; contracts frozen | none (docs) | Review findings closed or accepted; ADRs updated |
| R1 Foundation | Nov 28 12:00 - 14:00 | Skeleton and shared contracts | CPA-001, CPA-002 | `uv run pytest` and `ruff` green; architecture rules test exists |
| R2 Parallel lanes | Nov 28 14:00 - Nov 29 05:00 | Every component built and unit-tested in isolation | Lane A: 010, 060, 043, 012, 050; Lane B: 023, 024, 040, 041, 011; Lane C: 044, 030, 032, 031, 033, 034, 051, 061; Lane D: 053, 020, 021, 022, 042 | Each story's acceptance tests pass; SEC tests for each story pass |
| R3 Vertical slice | Nov 29 05:00 - 10:00 | End-to-end in local mode with replay provider | CPA-054, CPA-052 | **Gate V**: synthetic webhook -> repair PR in local forge, with comment, statuses, audit chain verified, kill switch test green |
| R4 Prove it | Nov 29 10:00 - 20:00 | Judge path, live GitHub, evaluation | CPA-080, CPA-081, CPA-071, CPA-070 (first Trap Pack run, live model, record mode) | `make demo` on clean clone < 15 min; live smoke trace; benign metrics meet targets; RESULTS.md committed |
| R5 Differentiate | Nov 29 20:00 - Nov 30 08:00 | P1 only if all P0 acceptance passes | CPA-045, 062, 072, 063, 025, 026 (in that order of value) | No P0 regression; quality gates green |
| R6 Package | Nov 30 08:00 - 14:00 | Docs, video, final runs | CPA-082, CPA-083; re-run Trap Pack if code changed (keep both traces) | SUBMISSION_CHECKLIST T-6h and T-3h done |
| R7 Submit | Nov 30 14:00 - 16:00 | Public repo, form | checklist T-2h | Form confirmation saved; 2 h buffer to freeze |

## Cut lines if behind schedule

Cut in this order, never cutting a P0 security control:

1. P2 entirely (CPA-084, 090, 091).
2. CPA-063 replay command, CPA-026 extra formats, CPA-025 relevance.
3. Trap Pack variant B.
4. CPA-062 CLI niceties (dashboard covers monitoring).
5. Live GitHub demo (CPA-081) falls back to local mode with the live model, stated openly in the video. Local mode still "acts" on a real git repository.

Never cut: gateway checks, kill switch with cancellation, audit chain, Trap Pack first run and honest RESULTS.md, benign suite, judge path.

## Daily checkpoints (owner)

- Nov 28 20:00: lanes report status; re-plan if any lane is more than 2 stories behind.
- Nov 29 10:00: Gate V decision. If missed by more than 3 hours, invoke cut line 2 immediately.
- Nov 29 20:00: P0 complete decision; start P1 only if yes.
- Nov 30 12:00: stop feature work.
