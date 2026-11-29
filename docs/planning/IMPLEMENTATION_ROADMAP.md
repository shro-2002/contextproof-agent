# Implementation roadmap

All times UTC. Code freeze 2026-11-30 18:00; target submission 16:00. Revision 2 of the plan, written 2026-11-28 about 11:00 against `docs/review/REMEDIATION_REGISTER.md`. The owner is in IST (UTC+5:30): owner actions are placed in the owner's daytime where possible.

## 1. Gates

"Target" is the register's gate time (FABLE_REVIEW §7, STORY_AUDIT §6). "Forecast" is the earliest time the revised estimates allow with two sessions per lane where the package files permit (about six concurrent Sonnet sessions overnight); it is shown so that slippage is visible from the start, not discovered at the gate.

| Gate | Target | Forecast | Exit check (all required) |
|---|---|---|---|
| R0 closed | Nov 28 13:00 | 13:00 | Architect documents match the register; this backlog published |
| **S0 skeleton** | Nov 28 17:00 | 16:30 | WP-01 merged; skeleton test (QG G2a) green on `main`; calibration ratio recorded. WP-02 follows in the same session |
| **V1 local** | Nov 29 02:00 | Nov 29 07:00 | WP-02 to WP-11 and WP-13 to WP-15 merged; on LocalForge with ScriptedProvider: signed webhook -> repair branch commit, repair PR, comment, two statuses; `test_kill_offsets_0_100_240ms` green; `audit verify` exits 0; `test_restart_resumes_from_checkpoint` green; SEC tests of merged packages green |
| **V2 judge path + bake-off** | Nov 29 08:00 | 13:00 | WP-12, WP-16, WP-17, WP-18 (WP-19 unless cut) and WP-21 merged; WP-24 bake-off table committed and pair confirmed; OWN-3 recording committed; `make demo` from a fresh clone with a hostile gitconfig: three `DONE` runs, 0 `ReplayMiss`; `demo kill` truthful |
| **V3 live + first video take** | Nov 29 14:00 | 17:00 | WP-20 and WP-22 merged; live smoke trace in `traces/live/`; first complete video take saved (WP-25) |
| **Trap run** | Nov 29 16:00 | 19:00 | Commit tagged `trap-run-1`; WP-23 first recorded run (23 runs) committed before any fix |
| **Proof complete** | Nov 29 22:00 | Nov 30 02:00 | WP-24 suite results with the chosen pair; trap-motivated fixes with both traces kept; WP-P1c only if time |
| Hardening | Nov 30 00:00-08:00 | 02:00-12:00 | P1 in value order (WP-P1a, WP-P1b, WP-P1c; WP-P1d only before the final recording); second-platform clean clone (optional); no change that alters request hashes after the final recording |
| **Feature stop** | Nov 30 12:00 | 12:00 (fixed) | Docs final (WP-26); video re-recorded only if the product improved |
| **Public** | Nov 30 14:00 | 14:00 (fixed) | QG G5 secret scan of full history clean; repository public (OWN-5) |
| **Submit** | Nov 30 16:00 | 16:00 (fixed) | Form submitted; two hours of buffer to freeze |

With one session per lane, the same estimates put V1 near Nov 29 17:00 and leave no hardening window; in that case cut lines 1-3 apply at S0.

## 2. Calibration (after S0)

1. When WP-01 merges, record `ratio = actual hours / 3.5`.
2. If `ratio > 1.5`, apply cut lines 1, 2 and 3 immediately (REG STORY-03), then re-forecast.
3. Otherwise multiply the remaining forecast durations by `ratio` and publish the new forecast in the S0 status note.
4. At every later gate: if a gate is missed by more than 2 hours against the current forecast, apply the next cut line at once. Feature stop, public and submit times never move.

## 3. Cut lines (in order)

| # | Cut | Effect |
|---|---|---|
| 1 | All P1 (WP-P1a breakers, WP-P1b CLI, WP-P1c scorer and contamination test, WP-P1d formats) | No P0 impact |
| 2 | Bake-off narrowed: Sonnet vs Haiku classifier on six scenarios, no Opus | Model choice on less data; disclosed in RESULTS.md |
| 3 | WP-19 verifier (only with R9 and R10 merged) | VERIFYING stub returns `failed=true`; AGENT_STATE_MACHINE §4.3 applies; deterministic repairs survive |
| 4 | Benign suite down to six scenarios: path rename, script rename, docs-only, protected entry made stale, dangling rule, Jest to Vitest | Fewer counted metrics; hard gate kept |
| 5 | Dashboard decision-record view; the decision record stays in the trace and comment | Weaker on-screen planning evidence |

Never cut: live GitHub run (WP-22), video (WP-25), judge replay path (WP-21), write gateway (WP-10), kill switch with truthful cancellation (WP-09, WP-10), audit trail (WP-08), first recorded Trap Pack run (WP-23), the R9 and R10 validator rules (WP-06), submission documents (WP-26).

## 4. Working rules

- Lanes merge to `main` on green gates without waiting for the owner (DEPENDENCY_GRAPH §4). The owner reviews gate summaries.
- Freeze before recording (REG MOD-06): prompt versions and evidence format are frozen before the first OWN-3 recording; two recording cycles are budgeted. A later change to extraction, evidence or prompts needs the owner's go-ahead and a re-recording slot.
- Live model use (WP-17 probe, WP-24 bake-off, OWN-3 recording, WP-23, WP-22, WP-25) is announced to the owner first with cumulative spend from `contextproof spend`, and stops at the approved cap ($20 total, approved by the owner on 2026-11-28, raised from $15 to $20 on 2026-11-29, commit `becaa82`).

## 5. Owner checkpoints

| When (UTC) | Owner action |
|---|---|
| Nov 28 13:00-17:00 | OWN-2 sandbox repository, token, rulesets, `gh webhook forward` tried once; OWN-3 decision on the $20 cap and key in own shell (needed for the WP-17 probe) | (cap raised from $15 to $20 by the owner on 2026-11-29)
| Nov 28 ~17:00 | S0 calibration note; confirm or apply cuts |
| Nov 29 ~03:30 (09:00 IST) | Read overnight lane summaries; V1 status |
| Nov 29 ~11:00-12:30 | Approve the WP-24 bake-off; confirm the pair; run or approve the OWN-3 recording session |
| Nov 29 ~17:00 | Record the first video take (V3) |
| Nov 29 ~19:00 | Approve the Trap Pack live run |
| Nov 30 12:00 | Feature stop; OWN-1 eligibility evidence in place |
| Nov 30 14:00 / 16:00 | OWN-5 public repository; submit |
