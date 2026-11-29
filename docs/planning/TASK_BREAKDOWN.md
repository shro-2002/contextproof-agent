# Task breakdown and effort

Estimates are Claude Sonnet 5.5 hours including tests: **S = 1.5 h, M = 3.5 h, L = 7 h** (revised per REMEDIATION_REGISTER STORY-03). Owner time is extra. These are estimates, not measurements; the S0 calibration ratio (IMPLEMENTATION_ROADMAP §2) corrects them.

## 1. P0 by lane

| Lane | Packages (size) | Effort |
|---|---|---|
| S0 Skeleton (one session, serial) | WP-01 M, WP-02 M | 7 h |
| 1 Truth | WP-03 M, WP-04 M, WP-05 M, WP-06 L, WP-07 M | 21 h |
| 2 Runtime | WP-08 M, WP-09 M, WP-10 L, WP-11 L, WP-12 M | 24.5 h |
| 3 Edges | WP-13 M, WP-14 L, WP-15 S, WP-16 M, WP-17 M, WP-18 M, WP-19 S, WP-20 L | 31 h |
| Proof | WP-21 M, WP-22 M, WP-23 L, WP-24 L, WP-25 M, WP-26 S | 26 h |
| **P0 total** | 26 packages: S 3, M 16, L 7 | **109.5 h** |

Capacity check: from Gate S0 (Nov 28 ~16:30) to feature stop (Nov 30 12:00) is about 43.5 hours of wall clock. Three single-session lanes give about 130 session-hours, enough in total, but lane 3 (31 h) and the proof lane (26 h, mostly after V1) are long serial chains; the gate forecasts in IMPLEMENTATION_ROADMAP §1 assume a second session in lanes 1-3 overnight. Rebalance by moving WP-15 or WP-19 to whichever lane finishes first.

## 2. P1

| Package | Est. | Value order |
|---|---|---|
| WP-P1a breakers | 1.5 h | 1 (Best Kill Switch prize, reliability) |
| WP-P1b CLI `status`, `runs`, `tail` | 1.5 h | 2 (terminal monitoring, video) |
| WP-P1c Trap scorer and contamination test | 1.5 h | 3 (Trap Pack credibility) |
| WP-P1d extra formats, table rows, splitting | 1.5 h + re-recording | 4 (only before the final recording) |

## 3. Per-package task skeleton

1. Read the package, every document section it cites, AGENTS.md, and the register rows it names.
2. Write the named tests first (positive, negative, edge, SEC); see them fail.
3. Implement only in the files the package owns (DEPENDENCY_GRAPH §3); replace the WP-01 stub bodies without changing signatures.
4. `uv run ruff check . && uv run ruff format --check . && uv run pytest -q` (includes the skeleton test).
5. Commit with a conventional message and the package id, e.g. `feat(gateway): truthful cancellation outcomes [WP-10]`; paste the required completion evidence in the body.
6. Rebase, re-run gates, merge to `main`; the merge commit updates the status row.
7. If a document does not answer a question, stop and ask the owner; do not invent architecture.

## 4. Owner tasks (REMEDIATION_REGISTER §3)

| ID | Action | Needed by | Time |
|---|---|---|---|
| OWN-1 | Save the organiser eligibility message (screenshot or link) to `docs/competition/eligibility-answer.*` | before submission | 5 min |
| OWN-2 | Create the sandbox repository, fine-grained token, rulesets on `main` and `contextproof/**`; try `gh webhook forward` once | Nov 28, during S0 | 30 min |
| OWN-3 | Live spend cap approved ($20 total, 2026-11-28, raised from $15 to $20 on 2026-11-29); set `ANTHROPIC_API_KEY` in your own shell; approve or run the recording sessions (replay fixtures for the demo PRs and benign scenarios, after the bake-off picks the pair) | approval Nov 28 before the WP-17 probe; recording before V2 | 10 min + recording session |
| OWN-4 | Confirm runtime model availability on the account (Sonnet 5.5, Haiku 5.5); the WP-17 probe reports it | WP-17 day one | 5 min |
| OWN-5 | Register every team member; make the repository public at T-2h | Nov 30 | 15 min |

Other owner time: gate reviews (about 10 minutes each), video recording (WP-25, about 1 h), clean-machine timing (WP-21 AT-32, 20 min), form submission (15 min).

## 5. Live spend plan (estimates, not measurements)

Cap: **$20 total, approved by the owner on 2026-11-28, raised from $15 to $20 on 2026-11-29**. Report cumulative spend with `contextproof spend` before every live session; stop at the cap.

| Use | Estimate |
|---|---|
| WP-17 probe | < $0.25 |
| WP-24 bake-off (13 scenarios x 2 pairs; Opus only with headroom) | $1-2 (+ $1.5 with Opus) |
| OWN-3 recording, two cycles (3 demo PRs + 13 scenarios each) | $1-3 |
| WP-23 Trap Pack (23 runs, plus one re-run after fixes) | $2-5 |
| WP-22 live smoke and WP-25 video takes | $1-2 |
| **Total** | **about $6-12** |
