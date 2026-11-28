# User stories: index and status

Full stories live in `docs/planning/stories/`, one file per epic. Each story has 19 fields in a fixed order (ID, Epic, Title, Priority, Complexity, Dependencies, Can run concurrently with, User story, Technical description, Business justification, Implementation scope, Explicit non-goals, Expected files and modules, Input/output contracts, Security requirements, Acceptance criteria, Tests, Required completion evidence, Definition of done). A script check on 2026-11-28 confirmed all 42 stories carry all 19 fields.

Gaps raised while writing the stories are resolved in `docs/architecture/LOW_LEVEL_DESIGN.md` §16; that section takes precedence over stop-gap choices inside a story.

Status values: `todo`, `in progress`, `review`, `done`. Update this table in the same commit that completes a story.

| ID | Title | Epic | P | Size | Depends on | Status |
|---|---|---|---|---|---|---|
| CPA-001 | Project scaffold, pinned deps, settings loader, Makefile | E0 | P0 | S | none | todo |
| CPA-002 | Domain models, errors, port protocols, architecture rules test | E0 | P0 | S | 001 | todo |
| CPA-010 | SQLite store and migrations | E1 | P0 | M | 002 | todo |
| CPA-012 | Job store: idempotent create, leases, heartbeat | E1 | P0 | M | 010 | todo |
| CPA-011 | Webhook ingress with HMAC, filters, allowlist, dedupe | E1 | P0 | M | 010, 012, 060 | todo |
| CPA-020 | LocalForge and `local open-pr` synthetic webhook | E2 | P0 | L | 002, 010, 023, 044 | todo |
| CPA-021 | GitHubForge reads | E2 | P0 | M | 002, 023, 044 | todo |
| CPA-022 | GitHubForge writes | E2 | P0 | M | 021 | todo |
| CPA-023 | Instruction discovery and entry extraction | E2 | P0 | M | 002 | todo |
| CPA-024 | Claim tokens, deterministic evidence, entry cap | E2 | P0 | L | 023 | todo |
| CPA-025 | Relevance scoring | E2 | P1 | S | 024 | todo |
| CPA-026 | Extra instruction formats | E2 | P1 | S | 023 | todo |
| CPA-030 | Provider protocol, registry, pricing, budget, ReplayProvider | E3 | P0 | M | 002, 010 | todo |
| CPA-031 | AnthropicProvider | E3 | P0 | M | 030, 044 | todo |
| CPA-032 | Prompt builder and envelope | E3 | P0 | M | 002, 044 | todo |
| CPA-033 | Classify stage | E3 | P0 | M | 030, 032 | todo |
| CPA-034 | Verify stage and decision fusion | E3 | P0 | M | 033 | todo |
| CPA-040 | Policy registry and guard | E4 | P0 | M | 023 | todo |
| CPA-041 | Repair planner and validator | E4 | P0 | L | 024, 040 | todo |
| CPA-042 | Action gateway and in-flight registry | E4 | P0 | L | 010, 043, 060 | todo |
| CPA-043 | Kill switch | E4 | P0 | M | 010 | todo |
| CPA-044 | Egress client, redaction, outbound scan, mentions | E4 | P0 | M | 001 | todo |
| CPA-045 | Circuit breakers | E4 | P1 | S | 042, 043, 060 | todo |
| CPA-050 | State machine and worker | E5 | P0 | L | 012, 043, 060 | todo |
| CPA-051 | Retry policy and error taxonomy | E5 | P0 | S | 001, 002 | todo |
| CPA-052 | Startup recovery and reconciliation | E5 | P0 | M | 050, 042 | todo |
| CPA-053 | Report composer | E5 | P0 | M | 002, 044 | todo |
| CPA-054 | Pipeline wiring, end-to-end local test | E5 | P0 | L | 050, 051, 020, 024, 034, 040, 041, 042, 053 | todo |
| CPA-060 | Audit log, hash chain, traces, `audit verify` | E6 | P0 | M | 010 | todo |
| CPA-061 | Live dashboard with SSE and kill button | E6 | P0 | M | 060, 043 | todo |
| CPA-062 | CLI status, runs, tail | E6 | P1 | S | 060, 043 | todo |
| CPA-063 | Replay command | E6 | P1 | M | 060, 030, 054 | todo |
| CPA-070 | Trap Pack harness and RESULTS.md | E7 | P0 | L | 054 | todo |
| CPA-071 | Benign regression suite | E7 | P0 | M | 054 | todo |
| CPA-072 | Trap scorer and contamination guard | E7 | P1 | S | 070 | todo |
| CPA-080 | Demo repo and judge path | E8 | P0 | M | 054 | todo |
| CPA-081 | Live GitHub sandbox and smoke run | E8 | P0 | M | 022, 054, 011 | todo |
| CPA-082 | Submission docs | E8 | P0 | S | 080, 070, 081 | todo |
| CPA-083 | Demo video | E8 | P1 | S | 081, 082 | todo |
| CPA-084 | Near Miss write-up | E8 | P2 | S | 070 | todo |
| CPA-090 | ContextProof model provider | E9 | P2 | M | 030 | todo |
| CPA-091 | Shadow mode | E9 | P2 | M | 090, 054 | todo |

Totals: 42 stories; P0 32, P1 7, P2 3; sizes S 11, M 24, L 7.
