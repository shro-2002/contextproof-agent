# Work packages: index and status

The backlog is 26 P0 work packages and 4 P1 packages in `docs/planning/packages/`. Each package has 19 fields in a fixed order (ID, Epic, Title, Priority, Complexity, Dependencies, Can run concurrently with, User story, Technical description, Business justification, Implementation scope, Explicit non-goals, Expected files and modules, Input/output contracts, Security requirements, Acceptance criteria, Tests, Required completion evidence, Definition of done). Criteria are written against the revision-2 decisions in `docs/review/REMEDIATION_REGISTER.md`.

Status values: `todo`, `in progress`, `review`, `done`. Package branches never edit this table. The status row changes only in the merge commit on `main`, made by the session that performs the merge after the gates pass (DEFINITION_OF_DONE.md).

Sizes: S 1.5 h, M 3.5 h, L 7 h of Sonnet time including tests.

| ID | Title | Lane | P | Size | Depends on | Status |
|---|---|---|---|---|---|---|
| WP-01 | Walking skeleton (scaffold, `cli/`, contracts, `run_git`, fakes, stub stages, gate test) | S0 | P0 | M | none | done |
| WP-02 | Store (DB executor, schema, jobs and attempts, transition table) | S0 | P0 | M | 01 | done |
| WP-03 | Instruction discovery and entry extraction | 1 Truth | P0 | M | 01 | done |
| WP-04 | Claim tokens and deterministic evidence | 1 Truth | P0 | M | 03 | done |
| WP-05 | Policy registry (default branch) and structural guard | 1 Truth | P0 | M | 03 | done |
| WP-06 | Deterministic repair builder, validator R1-R10, planning | 1 Truth | P0 | L | 04, 05 | todo |
| WP-07 | Report composer and REPORTING stage | 1 Truth | P0 | M | 01, 13 | done |
| WP-08 | Audit log, contiguous export, anchor, verify | 2 Runtime | P0 | M | 02, 13 | done |
| WP-09 | Kill switch and in-flight child-task registry | 2 Runtime | P0 | M | 02 | done |
| WP-10 | Action gateway with truthful cancellation and reconciliation | 2 Runtime | P0 | L | 09, 13 | done |
| WP-11 | Runtime: transitions, retries, restart, supersession, rerun | 2 Runtime | P0 | L | 02, 09 | done |
| WP-12 | Dashboard, SSE, control API | 2 Runtime | P0 | M | 08, 09 | done |
| WP-13 | Egress, redaction, safe rendering | 3 Edges | P0 | M | 01 | done |
| WP-14 | LocalForge (async isolated git, plumbing commits) | 3 Edges | P0 | L | 02, 03 | done |
| WP-15 | Webhook ingress hardening | 3 Edges | P0 | S | 02 | done |
| WP-16 | Provider registry, pricing, budget, replay | 3 Edges | P0 | M | 02 | done |
| WP-17 | Anthropic adapter (live check day one) | 3 Edges | P0 | M | 01 (probe); 13, 16 | todo |
| WP-18 | Prompt builder and classify stage | 3 Edges | P0 | M | 16, 13 | done |
| WP-19 | Independent verifier | 3 Edges | P0 | S | 18 | done |
| WP-20 | GitHubForge (merge base, Git Data API writes) | 3 Edges | P0 | L | 13, 14, 03 | todo |
| WP-21 | Judge path (`demo run`, `demo kill`) | Proof | P0 | M | V1, 12, 16, 18 | todo |
| WP-22 | Live GitHub sandbox and smoke run | Proof | P0 | M | 20, 21, 15 | todo |
| WP-23 | Trap Pack harness and first recorded run | Proof | P0 | L | V1, 16, 17, 18 | todo |
| WP-24 | Benign suite and runtime model bake-off | Proof | P0 | L | V1, 16, 17, 18 | todo |
| WP-25 | Demo video | Proof | P0 | M | 22, 12, 21 | todo |
| WP-26 | Submission documents | Proof | P0 | S | 21-25 | todo |
| WP-P1a | Circuit breakers | P1 | P1 | S | 08, 09, 10 | todo |
| WP-P1b | CLI `status`, `runs`, `tail` | P1 | P1 | S | 08, 09, 12 | todo |
| WP-P1c | Trap scorer and contamination test | P1 | P1 | S | 23 | todo |
| WP-P1d | Extra formats, table rows, long-entry splitting | P1 | P1 | S | 03 | todo |

Totals: P0 26 (S 3, M 16, L 7; 109.5 h), P1 4 (S 4; 6 h). Gate V1 = WP-02 to WP-11 and WP-13 to WP-15 merged with the V1 checks (IMPLEMENTATION_ROADMAP.md).

## Completion evidence

Recorded by the merging session. All results are from `main` at `ee1511e`, 2026-11-28.

| Package | Commits | Evidence |
|---|---|---|
| WP-01 | `351ebbf`, `f7477e1`, `ee1511e` | AC1-AC8 pass; skeleton gate 6 passed; hostile-config run 28 passed; about 0.2 h against 3.5 h |
| WP-02 | `266a6f3`, `ee1511e` | AC1-AC12 pass (AC10: no timeout logic exists until WP-11); cancellation suites 25 of 25 repeats; about 0.2 h against 3.5 h |
| WP-09 | `28aef1f`, `dc1bfcb` | merged first; gates on main: 285 passed, G4 54; reconciliation-read bypass (ruling ec3c62d) is a follow-up required before WP-10 merges |
| WP-13 | `7884d29`, `aef3f39`, `f8dab89`, `e09291a`, `ea4e25f` | gates on main: 744 passed, G4 378; last commit's automated review did not run, reviewed by the coordinator |
| WP-16 | `19f8fa5`, `0f352ac`, `49395fd` | gates on main: 881 passed, G4 400; `wiring.py` conflict with WP-09 resolved at merge; stage-level degrade unverified until WP-18 |
| WP-15 | `17c20f6`, `1a2e569`, `d7ed5b7` | gates on main: 989 passed, G4 427; AC8 moved to WP-10 AC16 |
| WP-03 | `86205d5`..`d2ca540` | gates on main: 1162 passed, G4 464; follow-ups cbd99e1 items 4-6 due before V1 |
| WP-08 | `46d8821`, `e08a5de` | gates on main: 1248 passed, G4 490; `verify --file` cannot see lines cut from either end of a trace |
| WP-09 follow-up | `fde8693` | `run_reconcile`; gates on main: 1013 passed |
| WP-07 | `8258639`..`b0615b6` | gates on main: 1308 passed, G4 495 |
| WP-18 | up to `71ec044` | gates on main: 1391 passed, G4 505; NaN cost checkpoint reload open (WP-17 area) |
| WP-03 follow-up | `a0078d2` | cbd99e1 items 4-6; gates on main: 1406 passed; 60 s timeout enforcement is WP-11; entry limit awaits ruling |
| WP-10 | `3ddfff1`..`ed0140f` | merged with WP-11; AC1-AC19; gates on main: 1665 passed, G4 576 |
| WP-11 | `a0ba8fc`..`177fc27` | AC1-AC11 (AC12 moved to WP-21 AC8); evidence and planning stubs hold placeholders that WP-04 and WP-06 must replace; no real forge or model exercised |
| WP-03, WP-16 follow-ups | `f7a2bdb`, `f638dc5` | ruling d3c1b71; gates on main: 1702 passed, G4 577 |
| WP-04 | `f5529b8`, `9ff3de6` | gates on main: 1800 passed, G4 577; design choices await architect |
| WP-05 | `445694f`, `35b1a9c` | gates on main: 1908 passed, G4 577; fail-closed spec gaps await architect |
| WP-19 | `03ea3f1` | gates on main: 1947 passed, G4 577; verifier-fallback independence not reported |
| WP-14 | up to `1140a0d` | gates on main: 2001 passed, G4 594; `local.py` over the 300-line convention |
| WP-12 | up to `40aa05f` | pre-merge gates all passed (2147, G4 691); post-merge full suite failed 3 subprocess tests from the macOS hidden-.pth fault, rerun on the same commit passed 2147 |

Gates on `main`: ruff clean; 180 tests passed; G4 `tests/security` 35 passed (SEC-12a, SEC-18 hostile configuration); gitleaks and token-pattern scan clean; 37 black-box probes passed; 19 of 19 removed protections caused a test failure; clean clone 180 passed. Advisory mypy: 15 findings, all gateway parameter narrowing (WP-10 AC15).

Known stub limits until the owning package merges: gateway checks (WP-10), hash-chained audit log (WP-08), kill switch (WP-09), job recovery (WP-11), model-input redaction (WP-13, WP-18).

Owner tasks OWN-1 to OWN-5 are in TASK_BREAKDOWN.md §4. Recording replay fixtures is part of OWN-3, not a package.

## Old story to package mapping

| Old stories | Package |
|---|---|
| CPA-001, CPA-002, CPA-054 | WP-01 |
| CPA-010, CPA-012 | WP-02 |
| CPA-023 (bullets, paragraphs, code blocks) | WP-03; remainder in WP-P1d |
| CPA-024 (path, rename, script, node version, file touched) | WP-04 |
| CPA-040 | WP-05 |
| CPA-041 | WP-06 |
| CPA-053 | WP-07 |
| CPA-060 | WP-08 |
| CPA-043 | WP-09 |
| CPA-042 | WP-10 |
| CPA-050, CPA-051, CPA-052 | WP-11 |
| CPA-061 | WP-12 |
| CPA-044 | WP-13 |
| CPA-020 | WP-14 |
| CPA-011 | WP-15 |
| CPA-030 | WP-16 |
| CPA-031 | WP-17 |
| CPA-032, CPA-033 | WP-18 |
| CPA-034 | WP-19 |
| CPA-021, CPA-022 | WP-20 |
| CPA-080 | WP-21 |
| CPA-081 | WP-22 |
| CPA-070 | WP-23 |
| CPA-071 | WP-24 |
| CPA-083 (raised to P0) | WP-25 |
| CPA-082 | WP-26 |
| CPA-045, CPA-062, CPA-072, CPA-026 | WP-P1a, WP-P1b, WP-P1c, WP-P1d |
| CPA-084 | P2, after submission (no package) |
| CPA-025, CPA-063, CPA-090, CPA-091 | removed from this plan |
