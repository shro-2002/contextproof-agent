# Requirements traceability matrix

Links every judging criterion, safety bonus item, rule and submission requirement (JUDGING_CRITERIA.md) to features (PRD.md), work packages (docs/review/REMEDIATION_REGISTER.md §1; specifications in `docs/planning/packages/`), tests, and demonstration evidence. A row is "covered" when every listed P0 work package is done and its tests pass. Manual checks are labelled manual.

## 1. Scoring criteria

| Criterion (weight) | What judges check | Features | Work packages | Tests / evidence | Demo evidence |
|---|---|---|---|---|---|
| Autonomy (30%) | Steps without a human; plans, checks, finishes; verified by trace | F1, F2-F9, F11, F13, F19 | WP-01, WP-15, WP-14, WP-20, WP-03, WP-04, WP-18, WP-19, WP-06, WP-10, WP-11, WP-07, WP-12, WP-22 | Walking-skeleton gate `tests/integration/test_skeleton_e2e.py` (webhook to repair PR, zero operator input); trace shows every stage and the decision record, including a refused proposal; post-merge follow-up run in the committed live trace; `human actions between trigger and PR = 0` | Scene 1 uncut live run with clock; scene 2 follow-through after merge |
| Usefulness (25%) | Real job someone hands over; narrow and nailed | F3-F8, F17 | WP-03, WP-04, WP-18, WP-19, WP-06, WP-05, WP-24 | Benign suite counts (SUCCESS_METRICS, reported with counts); repair PRs mergeable unchanged; README three-verb mapping to the track example | Scene 1 repair PR evidence table; scene 4 semantic finding |
| Reliability (20%) | Bad input, failed API, timeout, ambiguity, Trap Pack: recover, retry, ask, stop cleanly | F10, F11, F12, F15, F16 | WP-02, WP-11, WP-16, WP-17, WP-18, WP-23, WP-24, WP-13 | SEC-02, SEC-10, SEC-14, SEC-15, SEC-20; restart and rerun tests (WP-11); AT-07 deterministic repairs without the model; `INSUFFICIENT_EVIDENCE` and human-review findings are the "ask"; Trap Pack RESULTS.md, 23 recorded runs | Scene 6 Trap Pack results; scene 3 policy stop |
| Engineering (15%) | Clean architecture, tool design, scoped permissions, docs for strangers | F9, F15, F18 | WP-01 (architecture rules test), WP-10, WP-13, WP-26 | Architecture test; PERMISSION_MODEL checklist; QUALITY_GATES G1-G8; clean-machine setup < 15 min (manual, AT-30) | README, AGENT.md, SAFETY.md, docs/ |
| Demo (10%) | One real unattended run, believable | F13, F18, F20 | WP-12, WP-21, WP-22, WP-25 | Video <= 3:00, live mode, cuts labelled; committed `traces/live/` | Whole video |

## 2. Safety bonus (+4)

| Item | Requirement | Features | Work packages | Tests | Demo |
|---|---|---|---|---|---|
| Guardrails (+1) | Destructive/irreversible actions blocked or confirmed by policy in code | F7, F8, F9, F15 | WP-05, WP-06, WP-10, WP-13 | SEC-03, 04, 05, 06, 07, 17, 18; invariants 1-11 (repair content enforced in code by R9, R10) | Scene 1 refused SEC-1 edit; scene 3; repair PR requires human merge |
| Live monitoring (+1) | Real-time current step, tool calls, decisions, cost | F13 | WP-12, WP-21 | Dashboard SSE test; cost field populated; judge path serves the dashboard with a session token (AT-32, manual) | Right half of screen throughout |
| Kill switch (+1) | One action stops everything mid-run; pending calls cancelled | F12 | WP-09, WP-10, WP-12, WP-21, WP-25 | SEC-11 a-n (cancel < 1 s, truthful outcomes, one cancellation per engage); `contextproof demo kill` in the judge path | Scene 5 (P0 in the video) |
| Audit trail (+1) | Every action logged; reconstruct what happened | F14 | WP-08, WP-07, WP-16 | SEC-12; `audit verify` and `audit verify --file`; anchor hash in comment and PR body; replay fixtures and `model.request` events carry the redacted request, so a run can be reconstructed from fixtures plus trace | Scene 6 `audit verify` against the anchor |

## 3. Rules

| Rule | Covered by | Evidence |
|---|---|---|
| OSI licence, public at submission | LICENSE (MIT); WP-26 checklist | Public repo URL in form |
| Name models in AGENT.md | WP-26 | AGENT.md models table (runtime pair from the WP-24 bake-off) |
| It has to act | F9; WP-10, WP-20, WP-14 | Repair PRs, comments, statuses in the sandbox repo and the local forge |
| Runnable by a stranger < 15 min; mock mode | F18; WP-21 | Timed clean-machine run recorded in README (manual, AT-30); README states what a test run costs |
| No secrets in repo | `.gitignore`, WP-01, QUALITY_GATES G5 | Secret scan output |
| Do no harm | F15 (code-span rendering, no mentions), allowlist, automation disclosure; WP-13, WP-07 | SEC-16 |
| New code only | Repo created after kickoff; PROJECT_RELATIONSHIP.md | git log timestamps |
| AI tools allowed; explainable | docs/architecture, AGENT.md | Owner answers questions |

## 4. Submission requirements

| Requirement | Work package | Evidence |
|---|---|---|
| Public repo | WP-26 | URL |
| Video <= 3 min, one unattended run | WP-25 | Unlisted URL |
| Team, track, partner challenges | WP-26, SUBMISSION_CHECKLIST | Form entry: Developer Workflow; no partner challenge |
| Run it / watch it / read what it did | WP-21, WP-25, WP-08 | README quick start; video; `traces/` |
| Trap Pack results in tests/ | WP-23 (scorer P1: WP-P1c) | `tests/trap-pack/RESULTS.md`, `tests/trap-pack/traces/` |
| `.agentware.toml`, AGENT.md, SAFETY.md | WP-26 | Files at repo root |

## 5. Product requirements to work packages

| PRD | Work packages |
|---|---|
| F1 triggers | WP-15, WP-01 |
| F2 snapshot | WP-14, WP-20 |
| F3 discovery/entries | WP-03 (P1: WP-P1d) |
| F4 evidence | WP-04 |
| F5 classify | WP-16, WP-17, WP-18 |
| F6 verify | WP-19 |
| F7 deterministic repairs | WP-06 |
| F8 policy | WP-05, WP-07 |
| F9 act | WP-10, WP-20, WP-14, WP-07 |
| F10 state | WP-02, WP-11 |
| F11 retries/recovery | WP-11 |
| F12 kill switch | WP-09, WP-10, WP-21 (P1: WP-P1a) |
| F13 monitoring | WP-12 (P1: WP-P1b) |
| F14 audit | WP-08 |
| F15 injection resistance | WP-13, WP-06, WP-10, WP-18 |
| F16 Trap Pack | WP-23 (P1: WP-P1c) |
| F17 benign suite and bake-off | WP-24 |
| F18 judge path | WP-21 |
| F19 follow-through after merge | WP-11, WP-07 |
| F20 live run and video | WP-22, WP-25 |
| Submission documents | WP-26 |
| H1 Near Miss | P2 |
