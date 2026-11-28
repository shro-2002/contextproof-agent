# Task breakdown and effort

Estimates are Claude Sonnet 5.5 working hours including tests: S = 0.75 h, M = 2 h, L = 4.5 h (story complexity bands S <= 1 h, M 1-3 h, L 3-6 h). Owner review time is extra.

## 1. P0 by lane

| Lane | Stories (order) | Estimate |
|---|---|---|
| Foundation (serial, first) | CPA-001 S, CPA-002 S | 1.5 h |
| A Runtime and state | 010 M, 060 M, 043 M, 012 M, 050 L, 052 M | 14.5 h |
| B Analysis, policy, ingress | 023 M, 024 L, 040 M, 041 L, 011 M | 15 h |
| C Model and monitoring | 044 M, 030 M, 032 M, 031 M, 033 M, 034 M, 051 S, 061 M | 14.75 h |
| D Forge and gateway | 053 M, 020 L, 021 M, 022 M, 042 L | 15 h |
| Integration (serial, after lanes) | 054 L, then 080 M, 070 L, 071 M, 081 M (parallel where possible), 082 S | 4.5 h + about 6 h wall with parallelism + 0.75 h |
| **P0 total effort** | 32 stories | **about 76 Sonnet-hours; about 26 h wall clock with four lanes** |

Wall-clock check against the roadmap: R1 2 h + R2 15 h + R3 5 h + R4 10 h = 32 h, ending Nov 29 20:00 UTC, leaving 22 h for P1, packaging, video and buffer before freeze. Lane C is the heaviest; move CPA-061 to whichever lane finishes first.

## 2. P1 and P2

| Story | Est. | Value order |
|---|---|---|
| CPA-045 breakers | 0.75 h | 1 (Best Kill Switch prize, reliability) |
| CPA-062 CLI | 0.75 h | 2 |
| CPA-072 scorer + contamination guard | 0.75 h | 3 (Trap Pack credibility) |
| CPA-063 replay | 2 h | 4 (audit "replay" wording in rubric) |
| CPA-083 video | 0.75 h + human time | must happen; human-led |
| CPA-025 relevance | 0.75 h | 5 |
| CPA-026 formats | 0.75 h | 6 |
| CPA-084 Near Miss | 0.75 h | P2, after submission |
| CPA-090, CPA-091 | 2 h each | P2, likely after the hackathon |

## 3. Per-story task skeleton (applies to every story)

1. Read the story, the referenced doc sections and LLD §16.
2. Write the failing tests named in the story (positive, negative, edge, SEC-xx).
3. Implement in the files listed under "Expected files and modules" only.
4. Run `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format --check .`.
5. Paste the completion evidence into the commit body; update the status column in USER_STORIES.md.
6. If a doc gap blocks you, stop and record it under the story's "Gaps found"; do not invent architecture.

## 4. Human-only tasks (owner)

| Task | When | Time |
|---|---|---|
| Fable review triage | R0 | 1-2 h |
| Approve model spend for fixture recording (proposed cap $15); key available (confirmed 2026-11-28), set `ANTHROPIC_API_KEY` in your own shell or `.env` | before R3 | 5 min |
| Create sandbox repo, PAT, ruleset, webhook forwarder | R4 | 30 min |
| Eligibility confirmed by organisers (2026-11-28); optionally ask about the Adaption partner challenge and replay provider | today | 10 min |
| Record and upload video | R6 | 1 h |
| Clean-machine timing test | R6 | 20 min |
| Submit form | R7 | 15 min |
