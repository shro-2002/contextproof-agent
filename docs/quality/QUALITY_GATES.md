# Quality gates

A gate is a check that blocks merge to `main` (G1-G6, including G2a) or blocks submission (G7-G8). Commands assume `uv`.

| Gate | Check | Command | Blocks |
|---|---|---|---|
| G1 Lint and format | Ruff lint and format clean | `uv run ruff check . && uv run ruff format --check .` | merge |
| G2 Tests | Full unit, architecture, security and integration suites pass; the integration suite also runs once with a hostile `HOME/.gitconfig` fixture (pager, external diff, textconv, `commit.gpgsign`, `core.hooksPath`) and must give identical results | `uv run pytest -q` | merge |
| G2a Walking skeleton | `tests/integration/test_skeleton_e2e.py`: signed webhook to repair PR, comment and statuses through the real runtime with FakeForge and ScriptedProvider. Exists before any lane starts (WP-01) and stays green permanently; every work package replaces stubs while it stays green; never red on `main` | `uv run pytest -q tests/integration/test_skeleton_e2e.py` | merge |
| G3 Architecture rules | Gateway-only writes; egress-only `httpx`; provider-only `anthropic`; no Trap Pack text in `src/` (P1 contamination test) | part of G2 | merge |
| G4 Security tests | Runs every `tests/security/test_sec_*.py` and `test_invariants.py` file of the packages merged so far. Each SEC row (SECURITY_TEST_PLAN) and each invariant 1-11 (THREAT_MODEL §5) becomes mandatory when its owner package merges; from Gate S0 that is SEC-12a (WP-02) and SEC-18 hostile git configuration (WP-01). A missing `tests/security/` directory, or a merged owner package whose `test_sec_*` file is absent, fails the gate; zero collected tests also fails | `uv run pytest -q tests/security` (pytest exit 5, no tests collected, counts as failure) | merge |
| G5 Secrets | No secrets in tree or history | `git log -p \| grep -nE "ghp_[A-Za-z0-9]{36}\|github_pat_[A-Za-z0-9_]{60,}\|sk-ant-[A-Za-z0-9_-]{20,}\|AKIA[0-9A-Z]{16}"` returns nothing (full token shapes, so the docs naming the prefixes do not match); `gitleaks detect` if available | merge |
| G6 Contracts | Changes to API_CONTRACTS, MODEL_PROVIDER_INTERFACE, DATA_ARCHITECTURE or LLD come with an ADR entry | review checklist | merge |
| G7 Release acceptance | ACCEPTANCE_TEST_PLAN §1-§2 pass; `make demo` on a fresh clone reports 0 `ReplayMiss`, also with the hostile `HOME/.gitconfig`; PERMISSION_MODEL §6 checklist done | `uv run pytest -q && uv run contextproof benign run && make demo` | submission |
| G8 Packaging | SUBMISSION_CHECKLIST complete; clean-machine time recorded; video linked; repo public | manual | submission |

Optional automation: a GitHub Actions workflow running G1, G2 and G5 on push. If added, its file must not be writable by the agent (the agent's token has no Workflows permission anyway).

## Coverage gate

Reported, not blocking, until submission (time pressure); target 80% line / 75% branch, 90% on security modules. Shortfalls are listed in README "honest limits".

## Dependency hygiene

`uv lock` committed; `uv run --with pip-audit pip-audit` before submission; any high or critical finding fixed or documented.
