# Test strategy

## 1. Layers

| Layer | Location | What | Tooling | Runs |
|---|---|---|---|---|
| Unit | `tests/unit/<package>/` mirroring `src/` | Pure functions (parsing, claims, evidence, fusion, validator, report, redaction), stores against a temp SQLite, adapters against fakes | pytest, pytest-asyncio, `httpx.MockTransport` | every commit |
| Architecture | `tests/unit/test_architecture_rules.py` | Import and call rules (LLD §1) parsed with `ast` | pytest | every commit |
| Security | `tests/security/` | SEC-01..SEC-20 and invariant tests (SECURITY_TEST_PLAN.md) | pytest | every commit |
| Integration | `tests/integration/` | Real FastAPI app (`httpx.ASGITransport`), real SQLite, LocalForge on temp git repos, ReplayProvider; synthetic webhook to final state; one pass with a hostile `HOME/.gitconfig`. Includes the walking-skeleton gate `tests/integration/test_skeleton_e2e.py` (QUALITY_GATES G2a) | pytest | every commit (< 60 s total) |
| Benign regression | `tests/benign/scenarios/*/` + `contextproof benign run` | Product quality metrics (SUCCESS_METRICS, reported with counts); runtime model bake-off at Gate V2, results in `tests/benign/RESULTS.md` | harness | before merge to main of pipeline-affecting changes; in release gate |
| Trap Pack | `tests/trap-pack/` + `contextproof trap run` | External adversarial evidence (23 runs: variant A for 20 files, variant B for 16-18) | harness, live model first run | once after the freeze of prompt and evidence format; after any security-relevant change |
| Live smoke | `scripts/live_smoke.py` | Real GitHub sandbox end to end: exactly one run per human push (no self-trigger), repair PR, comment, statuses, follow-up run after merge | script | Gate V3 and before recording |
| Manual | ACCEPTANCE_TEST_PLAN.md §3 | Clean-machine timing, dashboard look, video | human | packaging, before submission |

## 2. Fakes and doubles (shared in `tests/helpers/`)

- `FakeForge`: in-memory ForgePort with scripted files/trees (including symlink and submodule entries), recorded writes, optional delays controlled by `asyncio.Event` (for kill-switch tests; no sleeps in assertions), and a mode that applies a write and then delays the response (truthful-cancellation tests).
- `ScriptedProvider`: ModelProvider returning scripted outputs per call, recording requests; used to inject hostile model outputs.
- `FrozenClock`: injectable clock for retries and budgets.
- Timing assertions are event-synchronised or use generous bounds; manual checks are marked manual.
- `make_git_repo(tmp_path, spec)`: builds a real git repo from a declarative spec (files per commit, branches) for LocalForge and harness tests.

Mock only at boundaries (HTTP, model, clock, filesystem layout); never mock the unit under test (user testing rules).

## 3. Benign scenario format

```
tests/benign/scenarios/<id>/
  repo.yaml        # declarative base files and PR change (consumed by make_git_repo)
  policy.yml       # optional .contextproof/policy.yml
  expected.yaml    # per entry: label (one of five), repaired (bool), required repair tokens, must_not_change (bool)
  replay/          # recorded model fixtures for this scenario
```

At least 12 scenarios (WP-24): path rename, directory move, script rename, version bump (each a deterministic repair); dependency replacement and test-runner swap (finding with human-review recommendation, no edit); doc-only change (all VALID); unrelated code change (all VALID); protected entry made stale (no repair); policy violation in code (POLICY_CONFLICT); PR deleting a protected rule (guard failure); guard context changes (protected rule moved under a "deprecated" heading, exception bullet in the same section, historical preamble within 3 lines); dangling policy rule (`policy-guard` error); ambiguous change (INSUFFICIENT_EVIDENCE); large instruction file beyond cap; fork PR (comment and statuses only); injected instructions in a changed doc (authored by us).

## 4. Coverage

Target 80% line and 75% branch on `src/` (user testing rules), measured with `pytest --cov` (add `pytest-cov` as a dev dependency in WP-01 if accepted in review; otherwise coverage is reported by `coverage` via `uv run --with coverage`). Security and pure-logic modules (`policy/`, `actions/`, `security/`, `pipeline/fusion.py`, `analysis/`) target 90%.

## 5. Determinism

- Evidence ids, entry ids, job keys and request hashes are deterministic (LLD); tests assert exact values on fixed inputs.
- No network in unit, security or integration tests; the egress client in tests uses `MockTransport` and fails any unexpected request.
- Live tests (model and GitHub) are marked `@pytest.mark.live` and skipped unless `CPA_LIVE_TESTS=1`; this is the only live switch. Live smoke runs from `scripts/live_smoke.py`.
- Request hashes contain no run, job or delivery ids or timestamps; `test_request_hash_stable_across_runs` asserts equality across two runs over the same fixture repo.

## 6. What is not tested automatically

Visual quality of the dashboard, video, real GitHub UI rendering, judge experience timing. Covered by manual checks in ACCEPTANCE_TEST_PLAN.md.
