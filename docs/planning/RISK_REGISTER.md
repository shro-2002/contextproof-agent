# Risk register

Likelihood and impact: H/M/L. Owner is the human owner unless stated. Revision 2 (2026-11-28).

| ID | Risk | L | I | Mitigation | Trigger / contingency |
|---|---|---|---|---|---|
| R01 | Integration defects found late | M | H | Walking skeleton first (WP-01); permanent skeleton gate QG G2a; every package replaces a stub against a running pipeline; stage contracts frozen after S0 | Skeleton test red on `main`: stop merges until green |
| R02 | Eligibility challenge over the related Adaption project | L | H | Organisers confirmed 2026-11-28; PROJECT_RELATIONSHIP.md; no shared code or data; OWN-1 archives the answer; disclosure in the form; no opt-in to the Adaption challenge | If organisers object, decide before submission |
| R03 | Replay mode perceived as "hardcoded outputs" | M | M | Fixtures keyed by request hash over payload only (ARCH-01) and stored with the redacted request (MOD-08); dashboard, comment and trace say "replay of <model>"; video and `traces/live/` from live runs only (COMP-04) | Judge asks: point to fixtures with requests and the live traces |
| R04 | Revised estimates still optimistic; gates slip | H | H | Scope cut to 26 packages; calibration at S0 (ratio > 1.5 triggers cuts); ordered cut lines; lanes merge without waiting; second sessions overnight | Gate missed by > 2 h: next cut line |
| R05 | Semantic misclassification (low recall or false findings) | M | M | Deterministic evidence; repairs only from evidence (R9, R10); semantic cases become findings, never edits; bake-off measures the pair | Report counts honestly in RESULTS.md |
| R06 | SDK parameters differ from the docs (`effort`, server-side fallback placement, `output_format`) | M | M | WP-17 live probe on day one; adapter adjusts; architect notified | Omit unsupported parameter; record ADR note |
| R07 | Fine-grained token cannot post PR comments without an extra permission | M | L | WP-22 verifies live and records it | Add the narrowest extra permission; document |
| R08 | `gh webhook forward` unavailable or unstable | M | M | OWN-2 tries it on Nov 28; smee documented as a public relay | Record the live scene with smee; disclose |
| R09 | Live spend exceeds the cap | L | M | **$20 total, approved by the owner on 2026-11-28, raised from $15 to $20 on 2026-11-29**; `contextproof spend` before every live session; per-run cap $0.50; record with the cheapest pair that passes the bake-off; two recording cycles budgeted; freeze before recording | At 80% of the cap: stop and ask the owner; drop Opus from the bake-off and the Trap re-run first |
| R10 | Trap Pack contamination by implementers opening answers | M | H (credibility) | ADR-015 rules in AGENTS.md and CLAUDE.md; harness extracts `traps/**` only; scorer and contamination test after the first run (WP-P1c) | If it happens, disclose in RESULTS.md |
| R11 | Kill-switch tests flaky or cancellation not truthful | M | M | Child tasks only, generation-idempotent cancel (ARCH-02); `sent` flag and per-action reconciliation (SECF-05); event-synchronised tests at 0/100/240 ms offsets, no sleeps in assertions; cancellation-safe DB executor (ARCH-03) | A flaky run is a defect to fix, never a retry |
| R12 | Runtime models unavailable on the owner's account or a model id changes | L | H | OWN-4 check through the WP-17 probe on day one; provider-independent registry; bake-off includes both Sonnet and Haiku | Switch the pair through `.env`; re-record; disclose |
| R13 | GitHub API rate limits during the demo | L | M | < 60 calls per run; retries honour `Retry-After` | Pause and re-record |
| R14 | Clean-machine setup exceeds 15 minutes | M | M | `make demo` from a fresh clone at V2; hostile gitconfig test; README prerequisites; manual AT-32 timing | `pip install -e .` fallback documented |
| R15 | Owner unavailable at night; decisions block lanes | M | H | Lanes merge on green gates; owner decisions batched at checkpoints in IST daytime (IMPLEMENTATION_ROADMAP §5) | Lanes continue with the next independent package |
| R16 | Committed secret | L | H (disqualification) | `.gitignore`; QG G5 on every merge; token expiry <= 30 days; committed traces scanned with `scan_outbound` | Rotate immediately; rewrite history before going public |
| R17 | Model provider outage during recording or video | L | M | Deterministic repairs still work (MOD-04); degraded path is visible and honest | Record later; never present replay as live |
| R18 | Late change to extraction, evidence or prompts invalidates fixtures | M | M | Freeze before the first recording (MOD-06); P1d only before the final recording | Re-record within the cap or revert the change |
| R19 | Shared-file conflicts between lanes | M | M | One owner per file; `cli/` and `server/` registration by new modules; factories by import string; status table only in merge commits (STORY-05) | Owning lane makes the change; others wait |
