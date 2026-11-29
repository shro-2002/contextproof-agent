# Dependency graph, critical path, file ownership and lanes

## 1. Graph (P0 solid, P1 dashed, gates as hexagons, owner tasks as rounded boxes)

```mermaid
flowchart LR
  W01[WP-01 skeleton] --> W02[WP-02 store]
  W01 --> W03[WP-03 entries]
  W01 --> W13[WP-13 egress+render]
  W01 --> W17[WP-17 Anthropic]
  W02 --> W08[WP-08 audit]
  W02 --> W09[WP-09 kill switch]
  W02 --> W11[WP-11 runtime]
  W01 -. needs_model stub .-> W11
  W02 --> W14[WP-14 LocalForge]
  W02 --> W15[WP-15 ingress]
  W02 --> W16[WP-16 providers+replay]
  W03 --> W04[WP-04 evidence]
  W03 --> W05[WP-05 policy+guard]
  W03 --> W14
  W03 --> W20[WP-20 GitHubForge]
  W04 --> W06[WP-06 repair+plan]
  W05 --> W06
  W13 --> W07[WP-07 report]
  W13 --> W08
  W13 --> W10[WP-10 gateway]
  W13 --> W17
  W13 --> W18[WP-18 classify]
  W13 --> W20
  W09 --> W10
  W09 --> W11
  W08 --> W12[WP-12 dashboard]
  W09 --> W12
  W14 --> W20
  W16 --> W17
  W16 --> W18
  W18 --> W19[WP-19 verifier]
  W06 --> V1{{V1 local}}
  W07 --> V1
  W10 --> V1
  W11 --> V1
  W14 --> V1
  W15 --> V1
  V1 --> W21[WP-21 judge path]
  W12 --> W21
  W16 --> W21
  W18 --> W21
  V1 --> W23[WP-23 Trap Pack]
  W17 --> W23
  V1 --> W24[WP-24 benign+bake-off]
  W17 --> W24
  W24 --> REC(OWN-3 recording)
  REC --> V2{{V2 judge path}}
  W21 --> V2
  W20 --> W22[WP-22 live GitHub]
  V2 --> W22
  W15 --> W22
  O2(OWN-2 sandbox) --> W22
  O3(OWN-3 approval+key) --> W17
  O3 --> W24
  O3 --> W23
  W22 --> V3{{V3 live + first take}}
  W12 --> W25[WP-25 video]
  V3 --> W25
  W25 --> W26[WP-26 submission]
  W23 --> W26
  W24 --> W26
  W08 -.-> P1a[WP-P1a breakers]
  W10 -.-> P1a
  W12 -.-> P1b[WP-P1b CLI]
  W23 -.-> P1c[WP-P1c scorer]
  W03 -.-> P1d[WP-P1d formats]
```

WP-17 step 1 (live probe) needs only WP-01 and OWN-3; the adapter needs WP-13 and WP-16.

## 2. Critical path

`WP-01 -> WP-03 -> WP-04 -> WP-06 -> V1 local -> WP-16/WP-17/WP-18 + WP-24 bake-off + OWN-3 recording -> WP-21 release (V2) -> WP-20 -> WP-22 (V3) -> WP-25 first take`

Two chains tie at 17.5 h to V1 and both are critical:
- Truth chain: WP-01 (3.5) -> WP-03 (3.5) -> WP-04 (3.5) -> WP-06 (7).
- Safety chain: WP-01 (3.5) -> WP-02 (3.5) -> WP-09 (3.5) -> WP-10 (7), with WP-11 (7) in parallel to WP-10.

Near-critical: WP-01 -> WP-02 -> WP-14 (14 h, then WP-20 7 h for V3); WP-13 -> WP-16 -> WP-17 -> WP-18 (needed by V2).

Differences from the path proposed in the revision brief, forced by dependencies: WP-03 precedes WP-14 (the snapshot fills instruction files through `discover_instruction_files`), and WP-06 does not feed WP-10 (the gateway does not use the validator), so WP-10 sits on the safety chain, not after WP-06. WP-20 has no dependency on WP-21; it is placed before WP-22 because V3 needs it, and lane 3 builds it before V2.

## 3. File ownership

Rule: every file has exactly one owner package. Only the owner edits it. WP-01 creates stubs at final paths with final signatures; the listed owner replaces the body. Files marked "frozen after S0" change only through the merging session with an ADR line (QG G6). P1 packages may edit a merged P0 owner's file. `docs/planning/USER_STORIES.md` status rows are changed only by the merge commit on `main`.

### 3.1 `src/contextproof_agent/`

| Path | Owner | Created by |
|---|---|---|
| `__init__.py`, `config.py` (frozen after S0) | WP-01 | WP-01 |
| `domain/models.py`, `domain/errors.py` (frozen after S0) | WP-01 | WP-01 |
| `forge/base.py` (ForgePort, frozen after S0), `gitutil.py` | WP-01 | WP-01 |
| `model/provider.py` (MPI §2 types, frozen after S0) | WP-01 | WP-01 |
| `runtime/stages.py` (Stage, RunContext; frozen after S0) | WP-01 | WP-01 |
| `pipeline/snapshot.py` | WP-01 | WP-01; exception (ruling 2026-11-29): WP-14 adds the `snapshot.taken` audit emission |
| `cli/__init__.py` (discovery, `main`, `--version`) | WP-01 | WP-01 |
| `store/schema.sql`, `store/migrate.py` | WP-02 | WP-02 |
| `store/db.py`, `store/jobs.py`, `store/actions.py`, `store/control.py` | WP-02 | WP-01 stub |
| `runtime/state_machine.py` (transition table) | WP-02 | WP-01 stub |
| `analysis/instructions.py` | WP-03 | WP-03 |
| `pipeline/extract.py` | WP-03 | WP-01 stub |
| `analysis/claims.py`, `analysis/evidence.py` (incl. entry cap) | WP-04 | WP-04 |
| `pipeline/evidence.py` | WP-04 | WP-01 stub |
| `policy/registry.py`, `policy/guard.py` | WP-05 | WP-01 stub; `incomplete_rules()` already added to `policy/registry.py` by the ADR-024 follow-up (`a92924e`), WP-05 keeps it |
| `pipeline/repair.py`, `policy/repair_validator.py` | WP-06 | WP-06 |
| `pipeline/plan.py`, `pipeline/fusion.py` | WP-06 | WP-01 stub |
| `pipeline/report.py`, `pipeline/reporting.py` | WP-07 | WP-01 stub |
| `audit/log.py` | WP-08 | WP-01 stub |
| `audit/trace.py`, `cli/audit.py` | WP-08 | WP-08 |
| `actions/inflight.py`, `control/killswitch.py` | WP-09 | WP-01 stub |
| `control/watcher.py`, `cli/control.py` | WP-09 | WP-09 |
| `actions/gateway.py`, `pipeline/act.py` | WP-10 | WP-01 stub |
| `actions/scope.py` | WP-10 | WP-10 (ruling 2026-11-28: pure scope validators split from the gateway; may not call `ForgePort` write methods) |
| `actions/reconcile.py` | WP-10 | WP-10 |
| `runtime/worker.py`, `runtime/wiring.py` | WP-11 | WP-01 stub; ADR-024 exception: WP-09 (admission gate: inject `kill_state`, close at startup) and WP-16 (budget guard wiring) may each make a minimal edit to `runtime/wiring.py`, coordinated by the integration coordinator |
| `runtime/retry.py`, `cli/serve.py`, `cli/rerun.py` | WP-11 | WP-11 |
| `server/dashboard.py` (incl. `/api/control` routes and Host check), `server/static/index.html`, `server/static/app.js`, `server/static/app.css` | WP-12 | WP-12 |
| `security/egress.py`, `security/redact.py`, `security/outbound.py` (incl. `code_span`) | WP-13 | WP-13 |
| `forge/local.py`, `forge/diff_excerpt.py`, `forge/factory.py`, `cli/local.py` | WP-14 | WP-14 |
| `server/app.py` (router auto-discovery), `server/webhook.py` | WP-15 | WP-01 stub |
| `model/registry.py` | WP-16 | WP-01 stub |
| `model/pricing.py`, `model/replay_provider.py` (incl. `request_hash`, fixture writer), `cli/spend.py` | WP-16 | WP-16 |
| `model/anthropic_provider.py` | WP-17 | WP-17 |
| `model/prompts.py` | WP-18 | WP-18 |
| `pipeline/classify.py` | WP-18 | WP-01 stub |
| `pipeline/verify.py` | WP-19 | WP-01 stub |
| `forge/github.py` | WP-20 | WP-20 |
| `harness/demo_repo.py`, `harness/demo.py`, `cli/demo.py` | WP-21 | WP-21 |
| `harness/trap.py`, `cli/trap.py` | WP-23 | WP-23 |
| `harness/benign.py`, `harness/bakeoff.py`, `cli/benign.py` | WP-24 | WP-24 |
| `control/breakers.py` | WP-P1a | WP-P1a |
| `cli/monitor.py` | WP-P1b | WP-P1b |
| `harness/trap_score.py` (and `trap score` in `cli/trap.py`) | WP-P1c | WP-P1c |

Registration hooks: a new CLI command group is a new `cli/<group>.py` exposing `register(subparsers)`; a new HTTP router is a new `server/<name>.py` exposing `router`. Neither requires editing `cli/__init__.py` or `server/app.py`. Forge and provider factories resolve classes by import string (`forge/factory.py`, `model/registry.py`), so WP-20 and WP-17 add modules without editing the factories.

### 3.2 Tests, scripts and shared files

| Path | Owner |
|---|---|
| `tests/integration/test_skeleton_e2e.py` (permanent gate, QG G2a) | WP-01; changes only through the merging session |
| `tests/unit/test_architecture_rules.py` | WP-01; rule additions by WP-10 (forge write calls) through the merging session |
| `tests/helpers/fake_forge.py`, `scripted_provider.py`, `clock.py` | WP-01 |
| `tests/helpers/git_repo.py` (`make_git_repo`) | WP-14 |
| `tests/unit/<package>/`, `tests/security/test_sec_*`, package integration tests | the package that names them |
| `tests/trap-pack/RESULTS.md`, `tests/trap-pack/traces/` | WP-23 |
| `tests/trap-pack/SCORED.md` | WP-P1c |
| `tests/benign/**` | WP-24 |
| `examples/replay/**`, `tests/benign/scenarios/*/replay/` | OWN-3 recording session (never edited by hand) |
| `scripts/probe_anthropic.py` | WP-17 |
| `scripts/live_smoke.py`, `docs/LIVE_SETUP.md`, `traces/live/` | WP-22 |
| `traces/demo/`, `docs/competition/VIDEO_SHOTLIST.md` | WP-25 |
| `README.md`, `AGENT.md`, `SAFETY.md`, `.agentware.toml`, `docs/competition/SUBMISSION_CHECKLIST.md` | WP-26 |
| `pyproject.toml`, `uv.lock`, `Makefile` | WP-01 (dependency changes need owner approval) |
| `.env.example` | merging session (defaults change only through the WP-24 bake-off table) |
| `docs/planning/USER_STORIES.md` status column | merging session only |
| `docs/architecture/**`, `docs/security/**` | architect only |

## 4. Lanes and merge rules

| Lane | First session | Optional second session | Packages |
|---|---|---|---|
| S0 | WP-01, then WP-02 | none | WP-01, WP-02 |
| 1 Truth | WP-03, WP-04, WP-06 | WP-05, WP-07, then WP-24 scenarios | WP-03 to WP-07 |
| 2 Runtime | (the S0 session) WP-08, WP-11 | WP-09, WP-10, WP-12 | WP-08 to WP-12 |
| 3 Edges | WP-13, WP-14, WP-20 | WP-17 probe, WP-16, WP-17, WP-15, WP-18, WP-19 | WP-13 to WP-20 |
| Proof | WP-21, WP-22, WP-25, WP-26 | WP-23, WP-24 | WP-21 to WP-26 |

Merge rules:
1. Each package works on `feature/wp-xx-short-name` (or a worktree) and merges to `main` as soon as QG G1, G2, G2a, G3, G4 and G5 pass; nobody waits for the owner. The owner reviews summaries at the gates.
2. Before merging: rebase on `main`, run the full suite including the skeleton test.
3. The merge commit (or a `chore(status)` commit directly after it on `main`) updates the package's status row; nothing else in the branch touches `USER_STORIES.md`.
4. A package that needs a change in a file it does not own stops and asks the owning lane (or the merging session for frozen files); it never edits the file itself.
