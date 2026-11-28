# Handoff: independent architecture review (Claude Fable 5.2)

## Your role

Independent reviewer. Challenge the architecture and plan before implementation starts. Do not implement production code. Do not edit architecture docs directly: write findings to `docs/review/FABLE_REVIEW.md`; the architect applies accepted changes with ADR entries.

Time box: about 2 hours (roadmap R0 ends 2026-11-28 12:00 UTC). Freeze is 2026-11-30 18:00 UTC, so prefer findings that change outcomes over polish.

## Read in this order

1. `docs/competition/JUDGING_CRITERIA.md` (verified rules and rubric) and `PROJECT_RELATIONSHIP.md`.
2. `docs/product/PRD.md`.
3. `docs/architecture/SYSTEM_ARCHITECTURE.md`, `ARCHITECTURE_DECISIONS.md`, `AGENT_STATE_MACHINE.md`, `API_CONTRACTS.md`, `MODEL_PROVIDER_INTERFACE.md`, `LOW_LEVEL_DESIGN.md` (especially §6, §7, §16).
4. `docs/security/THREAT_MODEL.md`, `PROMPT_INJECTION_DEFENCE.md`, `KILL_SWITCH_DESIGN.md`.
5. `docs/planning/DEPENDENCY_GRAPH.md`, `IMPLEMENTATION_ROADMAP.md`, then sample at least one story per epic in `docs/planning/stories/`.

Do not open the Trap Pack zip contents, `EXPECTED.md` or `manifest.json` (ADR-015).

## Decisions I most want challenged

1. **Scope vs time.** 32 P0 stories, about 76 Sonnet-hours, four lanes, 57 hours to freeze. Is the P0 set too big? Which P0 could drop to P1 without losing rubric points or safety bonus?
2. **ADR-002 / ADR-009 (no tools, templated outbound).** Does this cost Autonomy or Usefulness points ("plans, checks and finishes on its own") compared with a tool-using agent? Is the deterministic orchestration autonomous enough in the judges' eyes?
3. **ADR-006 replay provider.** Risk of being read as "hardcoded outputs". Better alternative for a zero-cost judge path?
4. **ADR-007 blind verifier.** Worth the cost and latency? Is "no verifier, no repair" too conservative for demo impact?
5. **Repair validator R4 (grounding).** Will it reject too many legitimate SUPERSEDED_DECISION repairs (for example "use pnpm" where pnpm appears only in a lockfile name)?
6. **Policy model.** Is `.contextproof/policy.yml` with substring/anchor matching sufficient? Is the POLICY_CONFLICT detection credible without reading code semantics beyond the diff?
7. **Kill switch.** Is the grace-period approach (`CPA_ACTION_GRACE_MS`) an honest demonstration of mid-run cancellation?
8. **Single worker, SQLite single connection.** Any concurrency hazard between ingress, worker, control watcher and SSE?
9. **Trap Pack mapping.** Is turning every trap file into a PR (variant A) a fair "normal task" for a Developer Workflow agent, or will judges see it as dodging?
10. **Eligibility.** Anything in the relationship disclosure that should change the plan.

## Also check

- Contradictions between documents (LLD §16 is the tie-breaker today; flag any place it conflicts with something else).
- Any story that requires an undocumented architectural decision.
- Missing failure modes in AGENT_STATE_MACHINE.md.
- Security invariants (THREAT_MODEL §5) that no test covers.
- Requirements traceability gaps (REQUIREMENTS_TRACEABILITY.md).

## Output format (`docs/review/FABLE_REVIEW.md`)

For each finding: id (FR-nn), severity (blocker / major / minor), document and section, the problem, the evidence, a concrete proposed change, and the rubric criterion or risk it affects. End with: overall verdict (approve / approve with changes / rework), top three changes ranked by expected score impact, and any P0 stories you recommend cutting or merging.
