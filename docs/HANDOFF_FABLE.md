# Handoff: Fable 5.2 verification of revision 2

## Your role

Verify that revision 2 closes the 52 findings of your first review (commit `6affc0c`). This is a verification pass, not a new review: confirm or reject each resolution. Do not edit architecture or planning documents; write results to `docs/review/FABLE_VERIFICATION.md`. Do not write code, open the Trap Pack contents or answers, or spend API credit.

Time box: about 60 minutes. Implementation (walking skeleton WP-01) starts when you return APPROVED or APPROVED WITH NOTES.

## Inputs

1. `docs/review/REMEDIATION_REGISTER.md`: one row per finding with status, documents changed, resolution, responsible work package, required verification test and remaining risk. It is also the binding decision sheet for revision 2.
2. The revised documents named in each row.
3. `docs/planning/packages/` (26 P0 work packages replacing the 42 stories) and `docs/planning/DEPENDENCY_GRAPH.md` (critical path, lanes, file ownership).

## Checks, in priority order

| # | Check | Pass condition |
|---|---|---|
| 1 | ARCH-01 replay hash | Hash input is exactly `{role, model, prompt_version, schema_version, payload}`; payload has no run, job, delivery ids, nonces or timestamps; fixture format stores the request |
| 2 | ARCH-02 kill switch | Only child tasks are registered and cancelled; engage generation prevents double cancellation; clean-up after deregistration |
| 3 | ARCH-03 database | No transaction spans an `await`; executor serialises; cancelled caller waits for its closure to finish before re-raising; read connection separate |
| 4 | SECF-01 repairs | Model schemas contain no repair text; repairs are code-built token substitutions for `STALE_FACT`; R9 and R10 are deterministic and testable; decisions and semantic cases are findings only |
| 5 | ARCH-10 | Transition table is complete and matches retry, supersede, halt and fail rules in every package that cites it |
| 6 | STORY-01, STORY-02 | No precedence disclaimers; the twelve contradictions read consistently; skeleton gate test is a permanent merge gate (QG G2a) |
| 7 | Remaining HIGH | ARCH-04 to ARCH-09, ARCH-11, MOD-01, MOD-02, SECF-02 to SECF-05, STORY-03, STORY-04, COMP-01, COMP-02 each traceable to a package criterion and test |
| 8 | Feasibility | 26 packages, three lanes, revised estimates and gates fit before 2026-11-30 16:00 UTC with the stated cut lines; never-cut list intact |
| 9 | Differentiation preserved | Five-way classification kept; semantic invalidation demo (Jest to Vitest) present; policy conflicts escalated; follow-through after merge in the demo |
| 10 | Budget and models | One budget figure ($15 total, approved by the owner on 2026-11-28); runtime pair provisional pending the bake-off; verifier not treated as a security boundary |

## Output format

For each finding id: `CONFIRMED`, `PARTIAL` (with the missing piece) or `REJECTED` (with evidence). Then any new defect introduced by revision 2 (id `R2-nn`, severity). End with a verdict: APPROVED, APPROVED WITH NOTES, or REVISIONS REQUIRED.
