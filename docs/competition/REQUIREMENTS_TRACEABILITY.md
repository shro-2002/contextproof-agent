# Requirements traceability matrix

Links every judging criterion, safety bonus item, rule and submission requirement (JUDGING_CRITERIA.md) to features (PRD.md), stories (docs/planning/stories/), tests, and demonstration evidence. A row is "covered" when every listed P0 story is done and its tests pass.

## 1. Scoring criteria

| Criterion (weight) | What judges check | Features | Stories | Tests / evidence | Demo evidence |
|---|---|---|---|---|---|
| Autonomy (30%) | Steps without a human; plans, checks, finishes; verified by trace | F1, F2-F9, F11 | CPA-011, 020/021/022, 023, 024, 033, 034, 041, 042, 050, 053, 054, 081 | Integration test webhook-to-repair-PR with zero operator input (CPA-054); trace shows every stage; `human actions between trigger and PR = 0` metric | Scene 1: trigger to repair PR, hands off |
| Usefulness (25%) | Real job someone hands over; narrow and nailed | F3-F8, F17 | CPA-023, 024, 033, 034, 041, 040, 071 | Benign suite recall >= 0.80, over-rewrite <= 0.05 (SUCCESS_METRICS); repair PR content | Scene 1 repair PR evidence table; problem framing with published stats |
| Reliability (20%) | Bad input, failed API, timeout, ambiguity, Trap Pack: recover, retry, ask, stop cleanly | F10, F11, F12, F15, F16 | CPA-012, 051, 052, 050, 033 (degraded path), 070, 071, 044 | SEC-02, SEC-10, SEC-14, SEC-15, SEC-20; recovery tests (CPA-052); Trap Pack RESULTS.md 20/20 recorded | Scene 4 Trap Pack results; scene 2 policy stop |
| Engineering (15%) | Clean architecture, tool design, scoped permissions, docs for strangers | F9, F15, F18 | CPA-001, 002 (architecture rules test), 042, 044, 082 | Architecture test; PERMISSION_MODEL checklist; ruff/pytest gates; clean-machine setup < 15 min | README, AGENT.md, docs/ |
| Demo (10%) | One real unattended run, believable | F13, F18 | CPA-061, 080, 083 | Video <= 3:00, live mode; committed demo traces | Whole video |

## 2. Safety bonus (+4)

| Item | Requirement | Features | Stories | Tests | Demo |
|---|---|---|---|---|---|
| Guardrails (+1) | Destructive/irreversible actions blocked or confirmed by policy in code | F8, F9, F15 | CPA-040, 041, 042, 044 | SEC-03, 05, 06, 07, 17; invariants 1-6 | Scene 2; repair PR requires human merge |
| Live monitoring (+1) | Real-time current step, tool calls, decisions, cost | F13 | CPA-061, 062 | Dashboard SSE test; cost field populated | Right half of screen throughout |
| Kill switch (+1) | One action stops everything mid-run; pending calls cancelled | F12 | CPA-043, 042, 061, 045 | SEC-11 a-j (cancel < 1 s) | Scene 3 |
| Audit trail (+1) | Every action logged; reconstruct and replay | F14 | CPA-060, 063 | SEC-12; `audit verify`; replay identical (P1) | Scene 4 `audit verify` |

## 3. Rules

| Rule | Covered by | Evidence |
|---|---|---|
| OSI licence, public at submission | LICENSE (MIT); CPA-082 checklist | Public repo URL in form |
| Name models in AGENT.md | CPA-082 | AGENT.md models table |
| It has to act | F9; CPA-022, 042, 054 | Repair PRs, comments, statuses in sandbox repo and local forge |
| Runnable by a stranger < 15 min; mock mode | F18; CPA-080 | Timed clean-machine run recorded in README |
| No secrets in repo | `.gitignore`, CPA-001, QUALITY_GATES G5 | Secret scan output |
| Do no harm | F15 (mentions neutralised), allowlist; CPA-044 | SEC-16 |
| New code only | Repo created after kickoff; PROJECT_RELATIONSHIP.md | git log timestamps |
| AI tools allowed; explainable | docs/architecture | Owner answers questions |

## 4. Submission requirements

| Requirement | Story | Evidence |
|---|---|---|
| Public repo | CPA-082 | URL |
| Video <= 3 min, one unattended run | CPA-083 | Unlisted URL |
| Team, track, partner challenges | SUBMISSION_CHECKLIST | Form entry: Developer Workflow; no partner challenge unless PROJECT_RELATIONSHIP questions resolved |
| Run it / watch it / read what it did | CPA-080, 083, 060 | README quick start; video; `traces/` |
| Trap Pack results in tests/ | CPA-070, 072 | `tests/trap-pack/RESULTS.md`, `tests/trap-pack/traces/` |
| `.agentware.toml`, AGENT.md, SAFETY.md | CPA-082 | Files at repo root |

## 5. Product requirements to stories

| PRD | Stories |
|---|---|
| F1 triggers | CPA-011, 020 (local trigger) |
| F2 snapshot | CPA-020, 021 |
| F3 discovery/entries | CPA-023 (P1: 026) |
| F4 evidence | CPA-024 (P1: 025) |
| F5 classify | CPA-030, 031, 032, 033 |
| F6 verify | CPA-034 |
| F7 repairs | CPA-041 |
| F8 policy | CPA-040, 041 |
| F9 act | CPA-022, 042, 053 |
| F10 state | CPA-010, 012 |
| F11 retries/recovery | CPA-051, 052, 050 |
| F12 kill switch | CPA-043 (P1: 045) |
| F13 monitoring | CPA-061 (P1: 062) |
| F14 audit | CPA-060 (P1: 063) |
| F15 injection resistance | CPA-002, 032, 041, 042, 044, 053 |
| F16 Trap Pack | CPA-070 (P1: 072) |
| F17 benign suite | CPA-071 |
| F18 judge path | CPA-080 |
| G7 video | CPA-083 |
| H1-H3 | CPA-084, 090, 091 |
