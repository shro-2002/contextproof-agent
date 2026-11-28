# Dependency graph and critical path

## 1. Graph (P0 solid, P1/P2 dashed)

```mermaid
flowchart LR
  001[CPA-001 scaffold] --> 002[CPA-002 contracts]
  001 --> 044[CPA-044 egress+redact]
  001 --> 051[CPA-051 retry]
  002 --> 051
  002 --> 010[CPA-010 store]
  002 --> 023[CPA-023 entries]
  002 --> 030[CPA-030 providers+replay]
  002 --> 032[CPA-032 prompts]
  002 --> 053[CPA-053 report]
  044 --> 032
  044 --> 053
  044 --> 021[CPA-021 GitHub reads]
  044 --> 031[CPA-031 Anthropic]
  010 --> 012[CPA-012 jobs]
  010 --> 043[CPA-043 kill switch]
  010 --> 060[CPA-060 audit]
  010 --> 020[CPA-020 LocalForge]
  023 --> 020
  044 --> 020
  023 --> 021
  010 --> 030
  012 --> 011[CPA-011 webhook]
  010 --> 011
  060 --> 011
  023 --> 024[CPA-024 evidence]
  023 --> 040[CPA-040 policy]
  024 --> 041[CPA-041 repair planner]
  040 --> 041
  030 --> 031
  030 --> 033[CPA-033 classify]
  032 --> 033
  033 --> 034[CPA-034 verify+fusion]
  043 --> 042[CPA-042 gateway]
  060 --> 042
  010 --> 042
  021 --> 022[CPA-022 GitHub writes]
  012 --> 050[CPA-050 state machine]
  043 --> 050
  060 --> 050
  050 --> 052[CPA-052 recovery]
  042 --> 052
  060 --> 061[CPA-061 dashboard]
  043 --> 061
  050 --> 054[CPA-054 pipeline wiring]
  051 --> 054
  020 --> 054
  024 --> 054
  034 --> 054
  040 --> 054
  041 --> 054
  042 --> 054
  053 --> 054
  054 --> 070[CPA-070 Trap harness]
  054 --> 071[CPA-071 benign suite]
  054 --> 080[CPA-080 demo/judge path]
  022 --> 081[CPA-081 live GitHub]
  054 --> 081
  011 --> 081
  080 --> 082[CPA-082 submission docs]
  070 --> 082
  081 --> 082
  024 -.-> 025[CPA-025 relevance]
  023 -.-> 026[CPA-026 formats]
  042 -.-> 045[CPA-045 breakers]
  043 -.-> 045
  060 -.-> 045
  060 -.-> 062[CPA-062 CLI]
  043 -.-> 062
  060 -.-> 063[CPA-063 replay]
  030 -.-> 063
  054 -.-> 063
  070 -.-> 072[CPA-072 scorer]
  081 -.-> 083[CPA-083 video]
  082 -.-> 083
  070 -.-> 084[CPA-084 Near Miss]
  030 -.-> 090[CPA-090 CP model]
  090 -.-> 091[CPA-091 shadow]
  054 -.-> 091
```

## 2. Critical path

`CPA-001 -> CPA-002 -> CPA-010 -> CPA-060 -> CPA-042 -> CPA-054 -> CPA-080 -> CPA-070 -> CPA-082`

Estimated Sonnet effort on the path: S + S + M + M + L + L + M + L + S, about 16 to 22 hours of serial work. CPA-054 is the integration point; it cannot start until nine stories are merged, so the parallel lanes must finish within the R1 window (IMPLEMENTATION_ROADMAP.md).

Near-critical chains (one story of slack):
- `001 -> 002 -> 023 -> 024 -> 041 -> 054`
- `001 -> 002 -> 030 -> 033 -> 034 -> 054` (plus `044 -> 032`)
- `010 -> 012 -> 050 -> 054`

## 3. Concurrency lanes (after CPA-002 merges)

Each lane can be a separate Claude Sonnet 5.5 session. Lanes touch disjoint directories, so they can work in parallel worktrees without file conflicts. Shared files (`domain/models.py`, `config.py`) are frozen after CPA-002; changes need an ADR line and a coordinated merge.

| Lane | Directory ownership | Stories in order |
|---|---|---|
| A Runtime and state | `store/`, `audit/`, `control/`, `runtime/` | 010, 060, 043, 012, 050, 052 (after 042) |
| B Analysis, policy, ingress | `analysis/`, `policy/`, `server/webhook.py` | 023, 024, 040, 041, 011 |
| C Model and monitoring | `security/`, `model/`, `pipeline/classify.py`, `pipeline/verify.py`, `pipeline/fusion.py`, `runtime/retry.py`, `server/dashboard.py` | 044, 030, 032, 031, 033, 034, 051, 061 |
| D Forge and gateway | `forge/`, `actions/`, `pipeline/report.py`, `pipeline/plan.py` (with lane B for 041) | 053 first, then 020 and 021 (after 023 and 044), 022, 042 (after 043 and 060) |
| Integration (single session) | `runtime/stages.py`, `harness/`, `cli.py`, `server/app.py` | 054, then 080, 070, 071, 081 in parallel, then 082 |

Lane estimates are in TASK_BREAKDOWN.md (about 13 to 15 Sonnet-hours each). `server/app.py` (app factory) is created in CPA-011 and extended by CPA-061; coordinate those two merges.

## 4. Merge order constraints

1. 001, 002 first (blocking everything).
2. 010 before any store user.
3. 060 and 043 before 042.
4. All of 020, 024, 034, 040, 041, 042, 050, 051, 053 before 054.
5. 054 before any harness or demo story.
