# Definition of done

## Global (every work package)

1. All acceptance criteria of the package pass, shown by the named automated tests (or a manual check where the package marks one as manual).
2. QG G1 and G2: `uv run ruff check .`, `uv run ruff format --check .` and `uv run pytest -q` pass in full, not only the new tests.
3. **QG G2a skeleton gate:** `tests/integration/test_skeleton_e2e.py` passes on the branch after rebase and on `main` after the merge. It is never skipped, weakened or marked expected-to-fail; a package that cannot keep it green does not merge.
4. QG G3 and G4: `tests/unit/test_architecture_rules.py` and the security tests (SEC-xx) named by the package pass.
5. Positive, negative and edge tests listed in the package exist; every "Required verification test" the register assigns to the package exists under that name.
6. Edits only in files the package owns (DEPENDENCY_GRAPH §3); WP-01 stub signatures unchanged. No contract change in `docs/architecture/**` without an architect ADR entry (QG G6).
7. No secrets, tokens or real personal data in code, fixtures, traces or commit messages (QG G5).
8. No Trap Pack file text, `EXPECTED.md` or `manifest.json` content in `src/`, prompts or tests other than WP-23's synthetic zip and WP-P1c (ADR-015).
9. Models never write instruction text; no model free text (rationale, concerns) reaches GitHub (ADR-009, ADR-021).
10. Errors are typed (`domain/errors.py`), carry context, are never swallowed; external calls have timeouts.
11. Audit events specified for the component are emitted.
12. Committed on `feature/wp-xx-...` with a conventional message containing the package id and the required completion evidence in the body; merged to `main` on green gates without waiting for the owner.
13. **No status-table edits by lanes:** the branch does not touch `docs/planning/USER_STORIES.md`. The status row changes only in the merge commit on `main` (or a `chore(status)` commit directly after it), made by the session performing the merge.
14. Live model use only as announced to the owner, with cumulative spend reported before and after, within the approved cap.

## Gate S0 (in addition)

- WP-01 merged; skeleton test green on `main`; every stub module exists at its final path with its final signature; calibration ratio reported (IMPLEMENTATION_ROADMAP §2).

## Release (submission)

1. All 26 P0 packages done, or cut per IMPLEMENTATION_ROADMAP §3 with the cut stated in README; nothing on the never-cut list missing.
2. QG G1-G8 green; skeleton test green on the submitted commit.
3. `docs/competition/SUBMISSION_CHECKLIST.md` complete, including the WP-26 final audit table.
4. Benign results committed with counts and the hard gate at zero protected edits; shortfalls stated in README.
5. Trap Pack RESULTS.md committed with honest outcomes; first-run results unedited in history.
