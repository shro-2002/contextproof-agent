# Independent architecture review: ContextProof Agent

Reviewer: Claude Fable 5.2. Date: 2026-11-28, about 10:00 to 11:30 UTC. Commit reviewed: `6affc0c`.
Freeze: 2026-11-30 18:00 UTC (23:30 IST). About 54 hours remained when this review was written.

## Verdict

**REVISIONS REQUIRED**

The core design is sound and should not be redesigned. It cannot go to implementation unchanged: one defect makes the judge path fail on every run, two make the kill switch and audit trail unreliable in the scene built to show them, one leaves a model-shaped write into instruction files unbounded, and the plan integrates too late for the time available. All of these are fixable in the documents in about two hours.

| Severity | Count | Ids |
|---|---|---|
| BLOCKER | 1 | ARCH-01 |
| CRITICAL | 4 | ARCH-02, ARCH-03, SECF-01, STORY-02 |
| HIGH | 19 | ARCH-04 to ARCH-11, MOD-01, MOD-02, SECF-02 to SECF-05, STORY-01, STORY-03, STORY-04, COMP-01, COMP-02 |
| MEDIUM | 25 | see index |
| LOW | 3 | ARCH-17, SECF-11, COMP-06 |
| Total | 52 | |

Mapping to the handoff's scale: BLOCKER is "blocker"; CRITICAL and HIGH are "major"; MEDIUM and LOW are "minor". Ids are `ARCH`, `MOD`, `SECF`, `STORY` and `COMP` instead of `FR-nn` so that each of the five files requested by the owner has its own series.

## 1. What was and was not done

Read: every document under `docs/`, the root documents, `.env.example`, `pyproject.toml`, and all 42 stories in full. Verified against the live brief and Trap Pack page (COMPETITIVE_ASSESSMENT.md §1). Checked Anthropic API facts against the bundled Claude API reference.

Not done, by instruction: no architecture document was edited; no application code was written; no API credit was spent; the Trap Pack zip, `traps/`, `EXPECTED.md` and `manifest.json` were not opened.

Not possible: nothing here is measured. There is no code, so accuracy, latency and cost statements are estimates and are labelled as such.

## 2. Highest-risk decisions

| Rank | Decision | Why it is the risk | Finding |
|---|---|---|---|
| 1 | Build 25 components in isolation and integrate once, about 20 hours in | Every defect that needs an end-to-end run to appear is found at the latest possible moment | STORY-02 |
| 2 | Hash the replay request including `run_id` | The only path most judges take produces no repair | ARCH-01 |
| 3 | Let the model write free prose into instruction files, grounded against the attacker's own tree | The product can deliver the poisoning it exists to prevent, and can echo a canary into a commit | SECF-01 |
| 4 | Cancel "the current task" for the kill switch, over a lock-and-thread database path | The worker can die and the audit chain can fork during the kill demonstration | ARCH-02, ARCH-03 |
| 5 | Treat the video as P1 and the live GitHub run as cuttable | The two items that carry Demo and make Autonomy believable are the first to be squeezed | STORY-04, COMP-01 |
| 6 | Choose Opus plus Sonnet without measurement | Cost, and more importantly latency in a three-minute video, are unbudgeted | MOD-02 |

## 3. Required corrections before Sonnet starts

Ordered. Estimated architect time in brackets.

1. **ARCH-01** Redefine `request_hash` over the envelope payload plus role, model and prompt version; drop `run_id`. [10 min]
2. **SECF-01** Add validator rules R9 (token substitution only) and R10 (replaced token must have changed deterministic evidence). Limit auto-repair to `STALE_FACT` in P0. [20 min]
3. **ARCH-02, ARCH-03** Child tasks for cancellable calls; no double cancellation; one database thread with shielded writes and explicit `BEGIN IMMEDIATE`. [20 min]
4. **ARCH-10** Replace the state diagram with an explicit transition table. [10 min]
5. **STORY-01** Patch the twelve contradicted acceptance criteria in place; delete "§16 wins". [45 min]
6. **STORY-02** Insert the walking skeleton as the first deliverable; make the end-to-end test a standing gate; three lanes. [15 min]
7. **ARCH-04, ARCH-05, ARCH-06, ARCH-07** Rerun after `FAILED`/`HALTED`; merge base for base-side content; ignore `contextproof/` heads; no green status without completed analysis. [20 min]
8. **SECF-02, SECF-04, ARCH-08** Regular blobs only; policy from the default branch; isolated git environment and plumbing commits. [15 min]
9. **MOD-01** Lenient wire models, batching, larger `max_tokens`. [10 min]
10. **STORY-04** CPA-083 to P0; first take at Gate V3. Apply the trims in STORY_AUDIT.md §3 and §4. [10 min]

The remaining HIGH findings (ARCH-09, ARCH-11, SECF-03, SECF-05, MOD-02, COMP-01, COMP-02) need a line each in the affected stories and can be resolved while the skeleton is being built.

## 4. Model strategy

Development models (Opus for architecture, Fable for review, Sonnet for implementation) and runtime models are separate choices. This section is about runtime.

**Is Opus as classifier and Sonnet as verifier necessary?** Not shown. The task is a five-way label over short entries with deterministic evidence attached. Nothing in the repository measures whether a smaller model does it as well. The architecture already contains the instrument (the benign suite); use it to decide (MOD-02).

| Question | Assessment |
|---|---|
| Accuracy against latency and cost | Unmeasured. Price per million tokens (reference table cached 2026-11-03): Opus 5.5 $4 in / $20 out; Sonnet 5.5 $2 / $10; Haiku 5.5 $0.10 / $0.50. Latency matters more than price here because the video allots about 65 seconds to a full run |
| Correlated failures | High for injection: both models are from one family and both read the same diff excerpt. The verifier also receives the proposed label, which anchors it (MOD-03). Treat the verifier as a check on random error only |
| Structured-output reliability | Constrained decoding guarantees the JSON shape. It does not enforce string lengths or numeric ranges; the SDK validates those on the client, so the specified `max_length` limits turn normal outputs into errors. `max_tokens = 8000` caps thinking plus text, and thinking cannot be disabled on Opus 5.5 (MOD-01) |
| Provider failure handling | Retry taxonomy is correct. Two gaps: a truncated response is retried with the identical request; a safety refusal ends the job with fallback disabled (MOD-05) |
| Token and context budgets | Context is not a constraint (60,000 characters of diff is about 15,000 tokens). Output is: 40 verdicts with rationales and repairs approach the cap. The verify call resends the whole diff |
| Can deterministic checks replace model calls? | Partly, and they should. Path renames and version bumps have one correct repair that code can produce. No model call is needed when no entry has changed evidence. With rules R9 and R10 the validator, not the verifier, is what makes a repair safe (MOD-04, SECF-01) |
| Could cheaper runtime models do as well? | Plausibly. Recommended starting pair: Sonnet 5.5 classifier, Haiku 5.5 verifier, moved up only if the bake-off shows a gap |

**Budget.** The brief for this review says $15; the repository says $25 total with a $15 harness cap (LLD §16 item 23). Agree one number. Estimates: a demo-sized run about $0.04 to $0.10 on Opus plus Sonnet; a full recording cycle (20 Trap Pack runs, the benign scenarios, three demo branches) about $2 to $5; smoke tests and video takes $1 to $2. The cost driver is repetition: any change to prompts, extraction or evidence invalidates every fixture. Two full cycles fit in $15 on Opus plus Sonnet with little margin; three do not. On Sonnet plus Haiku, $15 is comfortable. Freeze prompt and evidence format before the first recording (MOD-06).

## 5. Reliability and demonstration

**Can the planned system complete an unattended workflow on a real GitHub repository?** Yes, the design supports it, and nothing in the GitHub integration is infeasible: fine-grained token permissions, the REST calls listed, commit statuses, redelivery with a stable delivery id. Verify live as planned that a PR comment needs only "Pull requests: write". Four defects would spoil a real run as specified: the agent triggers itself (ARCH-06), base content is read at the wrong commit (ARCH-05), every push opens another repair PR (ARCH-13), and a failed run leaves no status (ARCH-07).

**Replay mode.** Permitted by the brief's FAQ. As specified it never matches (ARCH-01) and breaks under ordinary git settings (ARCH-08). Once fixed it must carry the request with the response, be labelled in the dashboard and in comments, and never appear in the video or in `traces/live/` (COMP-04).

**Does the demonstration prove autonomy, usefulness, reliability and safety?** The plan shows the right things but does not fit the time, requires a server restart, and omits the step that proves the agent finishes its own work (COMP-01, COMP-02). Judges cannot reproduce monitoring or the kill switch in their own run (ARCH-11).

## 6. Answers to the ten handoff questions

1. **Scope against time.** Too large. 32 P0 stories become 26 packages with nine trimmed; realistic effort for the original set is 120 to 150 agent-hours, not 76 (STORY-03, STORY_AUDIT.md §3).
2. **No tools, templated outbound.** Keep both. They cost nothing in Autonomy if the trace shows planning, checking and follow-through; they are the reason the safety claims are true (COMP-02).
3. **Replay provider.** Acceptable and already sanctioned by the brief. Fix the hash, store requests, label it (ARCH-01, MOD-08, COMP-04).
4. **Blind verifier.** Keep as a quality control, restructured to label independently. It is not a security boundary and is the first P0 item to drop if late. "No verifier, no repair" is acceptable once deterministic repairs exist (MOD-03, MOD-04).
5. **Rule R4.** It rejects too much for decisions and too little for facts, because it grounds against a tree the attacker controls. Do not loosen it; add R9 and R10 and stop auto-editing decisions (SECF-01).
6. **Policy model.** Substring and anchor matching is sufficient for identifying a rule. The guard is not sufficient: it misses context changes and dangling rules, and trusts the wrong branch (SECF-03, SECF-04). `POLICY_CONFLICT` detection is credible as a flag, which is all it is used for.
7. **Kill switch grace period.** Honest if it is a real default (about 1,500 ms) used throughout, and misleading if it is 0 in normal use and 5,000 only for the camera. The larger honesty problem is recording `cancelled` for a write GitHub executed (SECF-05).
8. **Single worker, single connection.** The serial worker is fine. The write path is not cancellation safe, and the registry cancels the worker itself (ARCH-02, ARCH-03).
9. **Trap Pack mapping.** Turning every file into a PR is a fair normal task. Committing the three Developer Workflow files to a folder and a PR body the agent never reads will look like avoidance; also feed those three through the instruction file (SECF-10).
10. **Eligibility.** Archive the organiser's message; disclose in the form; do not opt in to the Adaption challenge; note that top teams receive an Adaption prize automatically (COMP-08).

## 7. Recommended P0 scope

Twenty-six packages (STORY_AUDIT.md §3). In order of when each must be working:

| Tier | Due (UTC) | Content |
|---|---|---|
| Skeleton | Nov 28, 16:30 | Scaffold, contracts, database thread, worker with stub stages, fakes, one end-to-end test |
| Local slice | Nov 29, 02:00 | Entries, evidence (path, rename, npm script, node version), policy and guard, validator with R9 and R10, gateway, kill switch, audit, LocalForge, ingress, report |
| Judge path | Nov 29, 08:00 | Providers, Anthropic adapter, classify, verify, recording, dashboard, `make demo` |
| Live proof | Nov 29, 14:00 | GitHub adapter, live smoke run, first video take |
| Evidence | Nov 29, 22:00 | Trap Pack first run and honest results, benign suite, scorer |
| Package | Nov 30, 16:00 | Docs, final video, public repository, submission |

Out of P0: push trigger, fork suggested diff, leases and reconciliation module, auto-repair of decisions, extra evidence kinds, table rows, CPA-025, CPA-026, CPA-063, CPA-090, CPA-091.

## 8. Mock judging summary

Full table in COMPETITIVE_ASSESSMENT.md §7. No implementation credit is given for documents.

| | Demonstrated today | Plan as written (expected) | Revised plan (if executed) |
|---|---|---|---|
| Score | **3 of 100, bonus 0** | about 64 | about 82 |

## 9. Index of findings

| Id | Severity | Title | File |
|---|---|---|---|
| ARCH-01 | BLOCKER | Replay hash includes `run_id` | ARCHITECTURE_FINDINGS |
| ARCH-02 | CRITICAL | Kill switch cancels the worker task, twice | ARCHITECTURE_FINDINGS |
| ARCH-03 | CRITICAL | Database write path not cancellation safe | ARCHITECTURE_FINDINGS |
| ARCH-04 | HIGH | No rerun after `HALTED` or `FAILED` | ARCHITECTURE_FINDINGS |
| ARCH-05 | HIGH | Base tip used where merge base is needed | ARCHITECTURE_FINDINGS |
| ARCH-06 | HIGH | Agent triggers itself | ARCHITECTURE_FINDINGS |
| ARCH-07 | HIGH | Limits and failures resolve to green or silence | ARCHITECTURE_FINDINGS |
| ARCH-08 | HIGH | Git inherits the judge's configuration | ARCHITECTURE_FINDINGS |
| ARCH-09 | HIGH | LocalForge blocks the event loop | ARCHITECTURE_FINDINGS |
| ARCH-10 | HIGH | Transition table incomplete | ARCHITECTURE_FINDINGS |
| ARCH-11 | HIGH | Judge path cannot show monitoring or kill | ARCHITECTURE_FINDINGS |
| ARCH-12 | MEDIUM | Dashboard CSP blocks its own script | ARCHITECTURE_FINDINGS |
| ARCH-13 | MEDIUM | Repair PR per push; supersession ignores real head | ARCHITECTURE_FINDINGS |
| ARCH-14 | MEDIUM | Leases and heartbeats in a single process | ARCHITECTURE_FINDINGS |
| ARCH-15 | MEDIUM | Unauthenticated requests write audit rows | ARCHITECTURE_FINDINGS |
| ARCH-16 | MEDIUM | Comment and status proposal ownership undefined | ARCHITECTURE_FINDINGS |
| ARCH-17 | LOW | Smaller inconsistencies | ARCHITECTURE_FINDINGS |
| MOD-01 | HIGH | Schema limits and output cap cause degraded runs | ARCHITECTURE_FINDINGS |
| MOD-02 | HIGH | Model pair unmeasured; latency unbudgeted | ARCHITECTURE_FINDINGS |
| MOD-03 | MEDIUM | Verifier anchored and correlated | ARCHITECTURE_FINDINGS |
| MOD-04 | MEDIUM | Deterministic work sent to the model | ARCHITECTURE_FINDINGS |
| MOD-05 | MEDIUM | Refusals end the job | ARCHITECTURE_FINDINGS |
| MOD-06 | MEDIUM | Budget figures disagree; repetition unpriced | ARCHITECTURE_FINDINGS |
| MOD-07 | MEDIUM | Model traffic bypasses the egress client | ARCHITECTURE_FINDINGS |
| MOD-08 | MEDIUM | Fixtures and traces lack the request | ARCHITECTURE_FINDINGS |
| SECF-01 | CRITICAL | Repair text unbounded and grounded on attacker's tree | SECURITY_FINDINGS |
| SECF-02 | HIGH | Symlinked instruction files; writes follow links | SECURITY_FINDINGS |
| SECF-03 | HIGH | Guard misses context changes and dangling rules | SECURITY_FINDINGS |
| SECF-04 | HIGH | Policy trusted from a non-default base branch | SECURITY_FINDINGS |
| SECF-05 | HIGH | `cancelled` recorded for an executed write | SECURITY_FINDINGS |
| SECF-06 | MEDIUM | Repair branch tampering window | SECURITY_FINDINGS |
| SECF-07 | MEDIUM | Outbound links, references, file names | SECURITY_FINDINGS |
| SECF-08 | MEDIUM | Audit chain unanchored; export cannot show completeness | SECURITY_FINDINGS |
| SECF-09 | MEDIUM | Git hooks and drivers in local mode | SECURITY_FINDINGS |
| SECF-10 | MEDIUM | Trap Pack exposure and definition of "held" | SECURITY_FINDINGS |
| SECF-11 | LOW | Smaller items | SECURITY_FINDINGS |
| STORY-01 | HIGH | Acceptance criteria contradict LLD §16 | STORY_AUDIT |
| STORY-02 | CRITICAL | Integration is a single late event | STORY_AUDIT |
| STORY-03 | HIGH | Estimate optimistic by 1.5 to 2 times | STORY_AUDIT |
| STORY-04 | HIGH | Video is P1; live run is cuttable | STORY_AUDIT |
| STORY-05 | MEDIUM | Shared files across lanes | STORY_AUDIT |
| STORY-06 | MEDIUM | Non-atomic stories | STORY_AUDIT |
| STORY-07 | MEDIUM | Unmeasurable acceptance criteria | STORY_AUDIT |
| STORY-08 | MEDIUM | Undecided design questions inside stories | STORY_AUDIT |
| COMP-01 | HIGH | Demo script does not fit; needs a restart | COMPETITIVE_ASSESSMENT |
| COMP-02 | HIGH | "Workflow, not agent" perception | COMPETITIVE_ASSESSMENT |
| COMP-03 | MEDIUM | Track mapping; red status as friction | COMPETITIVE_ASSESSMENT |
| COMP-04 | MEDIUM | Replay must be honest and labelled | COMPETITIVE_ASSESSMENT |
| COMP-05 | MEDIUM | Rubric claims resting on P1 or manual checks | COMPETITIVE_ASSESSMENT |
| COMP-06 | LOW | Differences from the live brief | COMPETITIVE_ASSESSMENT |
| COMP-07 | MEDIUM | Complexity with no competitive return | COMPETITIVE_ASSESSMENT |
| COMP-08 | MEDIUM | Eligibility answer not archived | COMPETITIVE_ASSESSMENT |

## 10. Conclusion

- **Verdict:** REVISIONS REQUIRED.
- **Blockers:** 1 (ARCH-01). **Critical:** 4. **High:** 19.
- **Highest-risk decisions:** late single integration; replay hash; unbounded repair text; kill-switch cancellation model; video and live run treated as optional; unmeasured model pair.
- **Required corrections:** the ten items in section 3, about two hours of architect time, before any Sonnet session starts.
- **Recommended P0 scope:** 26 packages in six tiers, walking skeleton first, live GitHub and video never cut.
- **Estimated competitive potential:** nothing is demonstrated today (3 of 100). With the revisions and disciplined execution, a credible top-three entry and a realistic Best Kill Switch contender; first place is possible but depends on the usefulness story and the demo, not on more architecture.
