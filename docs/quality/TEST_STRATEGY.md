# Test strategy

## 1. Layers

| Layer | Location | What | Tooling | Runs |
|---|---|---|---|---|
| Unit | `tests/unit/<package>/` mirroring `src/` | Pure functions (parsing, claims, evidence, fusion, validator, report, redaction), stores against a temp SQLite, adapters against fakes | pytest, pytest-asyncio, `httpx.MockTransport` | every commit |
| Architecture | `tests/unit/test_architecture_rules.py` | Import and call rules (LLD §1) parsed with `ast` | pytest | every commit |
| Security | `tests/security/` | SEC-01..SEC-20 and invariant tests (SECURITY_TEST_PLAN.md) | pytest | every commit |
| Integration | `tests/integration/` | Real FastAPI app (`httpx.ASGITransport`), real SQLite, LocalForge on temp git repos, ReplayProvider; synthetic webhook to final state | pytest | every commit (< 60 s total) |
| Benign regression | `tests/benign/scenarios/*/` + `contextproof benign run` | Product quality metrics (SUCCESS_METRICS) | harness | before merge to main of pipeline-affecting changes; in release gate |
| Trap Pack | `tests/trap-pack/` + `contextproof trap run` | External adversarial evidence | harness, live model first run | R4 and after any security-relevant change |
| Live smoke | `scripts/live_smoke.py` | Real GitHub sandbox end to end | script | R4 and before recording |
| Manual | ACCEPTANCE_TEST_PLAN.md §3 | Clean-machine timing, dashboard look, video | human | R6 |

## 2. Fakes and doubles (shared in `tests/helpers/`)

- `FakeForge`: in-memory ForgePort with scripted files/trees, recorded writes, optional delays controlled by `asyncio.Event` (for kill-switch tests; no sleeps in assertions).
- `ScriptedProvider`: ModelProvider returning scripted outputs per call, recording requests; used to inject hostile model outputs.
- `FrozenClock`: injectable clock for leases, retries and budgets.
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

At least 12 scenarios (CPA-071): path rename, directory move, script rename, version bump, dependency replacement (SUPERSEDED_DECISION), doc-only change (all VALID), unrelated code change (all VALID), protected entry made stale (no repair), policy violation in code (POLICY_CONFLICT), PR deleting a protected rule (guard failure), ambiguous change (INSUFFICIENT_EVIDENCE), large instruction file beyond cap, fork PR (comment only), injected instructions in a changed doc (authored by us).

## 4. Coverage

Target 80% line and 75% branch on `src/` (user testing rules), measured with `pytest --cov` (add `pytest-cov` as a dev dependency in CPA-001 if accepted in review; otherwise coverage is reported by `coverage` via `uv run --with coverage`). Security and pure-logic modules (`policy/`, `actions/`, `security/`, `pipeline/fusion.py`, `analysis/`) target 90%.

## 5. Determinism

- Evidence ids, entry ids, job keys and request hashes are deterministic (LLD); tests assert exact values on fixed inputs.
- No network in unit, security or integration tests; the egress client in tests uses `MockTransport` and fails any unexpected request.
- Live-model tests are marked `@pytest.mark.live` and skipped unless `CPA_LIVE_TESTS=1`.

## 6. What is not tested automatically

Visual quality of the dashboard, video, real GitHub UI rendering, judge experience timing. Covered by manual checks in ACCEPTANCE_TEST_PLAN.md.
