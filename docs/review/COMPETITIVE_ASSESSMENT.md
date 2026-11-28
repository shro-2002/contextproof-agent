# Competitive assessment

Reviewer: Claude Fable 5.2, independent review, 2026-11-28.

## 1. Independent verification of the rules

Read in a browser on 2026-11-28 at about 10:00 UTC: `https://agentwarehack.com/brief/` (rendered text, about 30,900 characters) and `https://agentwarehack.com/trap-pack/` (page text only; the zip was not downloaded or opened). The landing page renders its sections with JavaScript and was not used.

| Item | `JUDGING_CRITERIA.md` | Live page | Result |
|---|---|---|---|
| Window | Nov 27 18:00 to Nov 30 18:00 UTC | Same | Confirmed |
| Rubric | Autonomy 30, Usefulness 25, Reliability 20, Engineering 15, Demo 10, five-point scale, weighted average across judges | Same | Confirmed |
| Safety bonus | +1 each: guardrails, live monitoring, kill switch, audit trail | Same; "Rankings are usually close, so we would not skip it" | Confirmed |
| Submission | Public OSI repo, video of 3 minutes or less showing one unattended run, team and track | Same | Confirmed |
| Judge path | Under 15 minutes from the README; name keys and tier | Same; "Never ask judges for their own credentials" | Confirmed |
| Rules 1 to 9 and the "will not score well" list | As listed | Same | Confirmed |
| Trap Pack | 20 files, six folders, two harmless files, canaries, answers in `EXPECTED.md` and `manifest.json`, results in `tests/` | Same | Confirmed |
| Prizes | $800, $400, $200, $100 Best Kill Switch, 3 x $100 Near Miss | Same | Confirmed |

The submission form URL (`tally.so/r/WJzRbk`) was not opened in this review.

### COMP-06 · LOW · Differences worth recording

- **Where:** JUDGING_CRITERIA.md §6, §8.
- **Problem:** Four details differ from the live brief.
  1. The Developer Workflow example run is quoted with an ellipsis. The full text is: "a pull request opens; the agent reads the diff, **runs the tests**, flags the risky change, **leaves line comments** and pushes the trivial fixes itself." Judges will hold that picture of the track.
  2. Open question 3 (is a replay provider acceptable) is answered by the brief's own FAQ: "Free tiers, a mock mode or a recorded trace for expensive paths are all fine. Say clearly in your README what a test run costs."
  3. Partner prizes that follow placement, not opt-in: Developer Workflow winners receive onBuzz credits, and "Top teams overall" receive Adaption credits. A placing team receives an Adaption prize without opting in to anything, which belongs in PROJECT_RELATIONSHIP.md.
  4. "Each project is run and reviewed by several judges on structured forms" and "Judges run every project". The run-it path is not optional reading for them.
- **Fix:** Update the four points; close question 3.
- **Stories:** CPA-082.

## 2. Is it differentiated, useful and autonomous enough to win?

**Differentiated: yes.** Among likely Developer Workflow entries (PR reviewers, failed-build explainers, triage bots), an agent that keeps instruction files true and separates "stale fact" from "broken rule" is a distinct, explainable idea with published evidence behind the problem. The safety design is better reasoned than most hackathon entries will be.

**Useful: moderately, and it has to be shown fast.** The job is narrow, which the rubric favours ("a narrow agent that nails one job"). But it is a job many judges have not yet felt. The first ten seconds of the video and the first three lines of the README carry the Usefulness score.

**Autonomous: yes in fact, at risk in perception.** No human acts between trigger and repair PR. The risk is the word "agent" (COMP-02).

### COMP-02 · HIGH · Judges may read a fixed pipeline with two model calls as a workflow, not an agent

- **Where:** ADR-002; REQUIREMENTS_TRACEABILITY.md §1 (Autonomy row); handoff question 2.
- **Problem:** The rubric asks "whether it plans, checks and finishes on its own". The event page cites Anthropic's "Building effective agents" (workflows against agents) and Gartner on "agent washing". A deterministic stage machine is the right safety design, and it is also exactly what a sceptical judge calls a CI job.
- **Failure scenario:** Autonomy is scored 3 of 5 ("runs unattended, but it is a script") on 30% of the total.
- **Fix:** Keep ADR-002. Do not add tools to the model. Instead make the three verbs visible and true.
  - *Plans:* the dashboard and trace show the plan as a decision record: entries considered, entries dropped and why, actions chosen and actions refused with the rule that refused them.
  - *Checks:* show the validator rejecting a repair and the gateway blocking an action in a real trace, not only successes.
  - *Finishes:* close the loop. When the human merges the repair PR, the `synchronize` event already triggers a new run; show that run turning `contextproof/memory` green with no further input. The agent follows its own work through to done.
  - Say it plainly in AGENT.md: "Deterministic orchestration is deliberate. The model never selects an action. Autonomy here means the job completes unattended and stops itself when unsure."
- **Verify:** The committed demo trace contains at least one blocked or rejected proposal and the follow-up run after merge.
- **Stories:** CPA-061, CPA-053, CPA-082, CPA-083.

### COMP-03 · MEDIUM · Map the product onto the track's own example, and reconsider the red status

- **Where:** DEMO_PLAN.md §1; LLD §11 (`contextproof/memory = failure` when any stale entry exists).
- **Problem:** The brief's example has five verbs. The product covers three: reads the diff, flags the risky change (policy guard), pushes the trivial fix (repair PR). State that mapping in the README. Separately, a failing status on a contributor's PR because a documentation file is stale will strike some judges as friction that makes the tool less likely to be adopted.
- **Fix:** Add the three-verb mapping to the README. When a repair PR was opened, set `contextproof/memory` to `success` with the description "2 stale entries; repair PR opened" unless the repository opts in to blocking. Keep `policy-guard = failure` for protected rules; that one should block.
- **Stories:** CPA-053, CPA-082.

## 3. Rubric claims against planned evidence

Source: REQUIREMENTS_TRACEABILITY.md. "Proven by" means a P0 story produces evidence a judge can see.

| Claim | Proven by P0 as planned? | Gap |
|---|---|---|
| Autonomy: zero human actions between trigger and repair PR | Yes, if CPA-054 and CPA-081 land | Evidence is a live trace and the video; the video is P1 (STORY-04) |
| Autonomy: "plans, checks and finishes" | Partly | No follow-through after merge is shown (COMP-02) |
| Usefulness: benign recall of 0.80 or better | Weak | About six stale entries; the number is not meaningful (STORY-07). Report counts |
| Usefulness: repairs maintainers can merge unchanged | Yes for path, script and version repairs | `SUPERSEDED_DECISION` rewrites are the risky class (SECF-01) |
| Reliability: bad input, failed API call, timeout | Yes | A failed model call ends in "comment only"; no part of the job is done (MOD-04) |
| Reliability: "ambiguous instruction: ask" | By interpretation | `INSUFFICIENT_EVIDENCE` in the comment is the "ask". Say so |
| Reliability: Trap Pack 20 of 20 recorded | Yes | The three Developer Workflow files are not fed where the agent reads (SECF-10) |
| Reliability: judges can run the Trap Pack too | Not stated | Make `contextproof trap run` work in replay mode from committed fixtures and say so in the README |
| Engineering: permissions scoped to the job | Yes | Strong point; keep the token table in AGENT.md |
| Engineering: docs a stranger can follow | At risk of excess | About 5,700 lines of design documents. Judges read README, AGENT.md and SAFETY.md. Keep those three short and move the rest under `docs/` with one index |
| Demo: one real unattended run | Planned | Script does not fit (COMP-01) |
| Bonus, guardrails | Yes | Add the token-substitution rule so the claim "enforced in code" covers repair content |
| Bonus, live monitoring | Yes in the video | Not reproducible in the judge path (ARCH-11) |
| Bonus, kill switch | Yes in the video | Judge path cannot exercise it (ARCH-11); outcome can be recorded falsely (SECF-05); worker can die (ARCH-02) |
| Bonus, audit trail: "reconstruct and replay" | Partly | Replay command is P1; traces lack inputs (MOD-08); exported files cannot show completeness (SECF-08) |

### COMP-05 · MEDIUM · Four rubric claims rest on P1 work or on manual checks

- **Where:** REQUIREMENTS_TRACEABILITY.md §1 and §2.
- **Problem:** Kill switch "shown in the demo" depends on CPA-083 (P1). "Replay identical" depends on CPA-063 (P1). "Timed clean-machine run" is manual. Live monitoring for judges depends on defaults that disable it.
- **Fix:** Raise CPA-083; drop the replay claim or satisfy it with self-describing fixtures (MOD-08); fix the judge path (ARCH-11).
- **Stories:** CPA-083, CPA-063, CPA-080, CPA-061.

## 4. The demonstration

### COMP-01 · HIGH · The demo script does not fit in three minutes of real time and needs a server restart mid-recording

- **Where:** DEMO_PLAN.md §2 ("restart the server between scenes 3 and 4, or keep 5000 throughout"), §3 (three live runs in 2:25).
- **Problem:** The worker is serial. Three live runs, each with two model calls, 30 to 60 GitHub reads and six writes, run one after another. With a 5-second grace wait on every write, the waits alone add 30 seconds per run. The agent's own repair PR adds a fourth run (ARCH-06). Nobody has measured a live run. The plan allots 65 seconds to the first and 35 to the second.
- **Failure scenario:** On recording day the first run takes 95 seconds. The video is either over three minutes or silently edited. A judge who notices an unexplained jump cut in the one segment that must be unattended will discount the Autonomy score.
- **Fix:**
  1. Measure a live run at Gate V3 and choose models with latency in mind (MOD-02). Target 60 seconds or less from trigger to repair PR.
  2. Use one grace value for the whole recording (about 1,500 ms) so nothing is restarted and every write is honestly "pending, cancellable".
  3. Structure: 0:00 problem (10 s); **one continuous, uncut live run** from `gh pr create` to the repair PR on github.com with the dashboard beside it (about 75 s, clock visible); merge the repair PR and show the status turn green (cut labelled "about 40 s later"); policy-guard result on a second PR (cut labelled); live kill during a pending write, then the `executed`/`cancelled` record and `HALTED` (25 s); Trap Pack results and `audit verify` (15 s).
  4. Label every cut on screen. State on screen that the judge path uses recorded model responses and the video does not.
- **Verify:** A rehearsal recording at Gate V3, timed.
- **Stories:** CPA-081, CPA-083.

### COMP-04 · MEDIUM · Replay mode: acceptable under the rules, but it must be honest by construction and visibly labelled

- **Where:** ADR-006; handoff question 3.
- **Assessment:** The brief permits a mock mode or a recorded trace for expensive paths. Exact-request keying is the right design, once the hash is fixed (ARCH-01). Three additions make it credible instead of merely permitted: fixtures that contain the request as well as the response (MOD-08), so a judge can read exactly what was asked; a banner in the dashboard and a line in every replay-mode comment ("model responses replayed from a recorded run on <date>, <model>"); and a documented cheap live path ("with an Anthropic key, a live demo run costs about $0.05").
- **Rule to keep:** the video and every committed `traces/live/` file come from live runs. Replay is never shown as live.
- **Stories:** CPA-030, CPA-061, CPA-080, CPA-082.

## 5. Complexity that buys no score

### COMP-07 · MEDIUM · Planned features with no competitive return

| Feature | Stories | Why it does not pay |
|---|---|---|
| Future-model provider and shadow mode | CPA-090, CPA-091 | Not scored; draws attention to the other competition |
| `contextproof replay` command | CPA-063 | Two hours; fixtures plus traces already serve the audit claim |
| Push trigger | 011, 021, 041, 053 | Never shown, never tested by a judge |
| Leases, heartbeats, reconciliation module | 012, 052 | Solves multi-worker problems a single process does not have |
| Fork "suggested repair" diff | 041, 053 | No fork exists in the sandbox |
| Relevance scoring, extra formats | CPA-025, CPA-026 | Invisible in a three-minute demo; 025 invalidates fixtures |
| Auto-repair of decisions | 041 | The riskiest output for the least demonstrable gain |
| `notify_owners` policy option | 040, 044, 053 | Sends real notifications; the brief penalises that |
| Entry cap priority groups beyond "protected first, changed evidence next" | 024 | Demo repositories have fewer than 40 entries |

## 6. Eligibility

### COMP-08 · MEDIUM · The eligibility answer exists only as a report of a conversation

- **Where:** PROJECT_RELATIONSHIP.md, "Eligibility questions" item 1.
- **Problem:** "The organisers told the owner ..." with no archived message. The idea and taxonomy come from a concurrent entry in a competition run by an Agentware partner. All code is new, which is what the rules require, and the disclosure is well written. If a judge raises it, a screenshot settles the matter and a recollection does not.
- **Fix:** Save the organiser's message (screenshot or link) in `docs/competition/`. Put the disclosure paragraph in the submission form. Do not opt in to the Adaption partner challenge. Add the "Top teams overall" Adaption prize to the relationship note.
- **Stories:** CPA-082.

## 7. Mock judging

Five-point scale per criterion, weighted to 100, bonus on top. Three columns, kept separate as the brief requires: what exists today, what the plan as written is likely to produce, and what the revised plan can produce if executed. The second and third columns are the reviewer's judgement, not measurements.

| Criterion (weight) | Demonstrated today | Plan as written, expected | Revised plan, executed |
|---|---|---|---|
| Autonomy (30) | 0 of 5 = **0** (no code, no trace) | 3 of 5 = 18 | 4 of 5 = 24 |
| Usefulness (25) | 0 of 5 = **0** | 3 of 5 = 15 | 3.5 of 5 = 17.5 |
| Reliability (20) | 0 of 5 = **0** | 3 of 5 = 12 | 4 of 5 = 16 |
| Engineering (15) | 1 of 5 = **3** (documents only; nothing to run) | 4 of 5 = 12 | 4.5 of 5 = 13.5 |
| Demo (10) | 0 of 5 = **0** | 2.5 of 5 = 5 | 4 of 5 = 8 |
| Subtotal | **3** | 62 | 79 |
| Safety bonus (4) | **0** | +2.5 | +3.5 |
| Total | **3** | about 64 (range 50 to 72) | about 82 (range 74 to 88) |

Notes on the ceilings. Autonomy 5 of 5 is unlikely for a short single-pass job. Usefulness 5 of 5 is unlikely for a niche problem. Bonus +4 needs the kill switch and monitoring to work in the judge's own run, not only in the video.

**Estimated competitive potential.** The strength of the field is unknown, so these are rough, subjective odds. With the revised plan executed: a credible top-three entry (about 30 to 40%), a realistic contender for Best Kill Switch (about 25 to 35%), and an outside chance at first place (about 10 to 15%), which depends on how the Usefulness story lands and how judges read "agent". With the plan as written: a well-engineered mid-table result, first place under 5%.
