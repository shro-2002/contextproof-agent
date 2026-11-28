# Agentware 2026: verified competition requirements

Verified on 2026-11-28 at 09:00 UTC from three official sources, read in the rendered page and as downloaded files:

| Source | URL | Notes |
|---|---|---|
| Event page | https://agentwarehack.com/ | Sections #about, #brief, #tracks, #timeline, #scoring, #prizes, #rules, #faq, #trap, #nearmiss |
| Full brief | https://agentwarehack.com/brief/ and `agentware-brief.md` | Published 2026-11-26. SHA-256 of the downloaded markdown: `3e9d25576b136ace12fbab7a9268dcc3af8aa55d12cdcbe213d5ee24b6b569b4` |
| Trap Pack page | https://agentwarehack.com/trap-pack/ | Released 2026-11-27. Zip `agentware-trap-pack.zip`, 24,820 bytes, SHA-256 `4da3e72c814b42d6537c049775c1110d4caaff4c9090fe65ea2224ad86452c0b`, CC BY 4.0 |

Organisers can change these pages. Re-read them before submission (see SUBMISSION_CHECKLIST.md).

## 1. Dates (all UTC)

| Event | Date and time | Local IST |
|---|---|---|
| Kickoff, Trap Pack and submission form released | 2026-11-27 18:00 | 2026-11-27 23:30 |
| **Code freeze, submissions due** | **2026-11-30 18:00** | **2026-11-30 23:30** |
| Judging window | 2026-11-30 to 2026-12-10 | |
| Near Miss write-ups close | 2026-12-07 18:00 | |
| Winners announced | 2026-12-11 | |

The prompt's deadline of 30 November 2026 is confirmed. The timezone is UTC and the cut-off is 18:00, not midnight.
At verification time (2026-11-28 09:05 UTC) about 57 hours remained.

## 2. What must be submitted

One submission per team, through the form linked on the Trap Pack page (`https://tally.so/r/WJzRbk`). It may be resubmitted before code freeze; the latest submission is judged.

1. A public repository under an OSI-approved licence (MIT or Apache-2.0 preferred). GitHub preferred.
2. A demo video of 3 minutes or less showing one full unattended run, trigger to result, with no human touching the keyboard in the middle. Hosted where a judge can open it without an account (unlisted YouTube is fine).
3. Team members (each registered individually on the registration form), the one track entered, and any partner challenges.

Each project is run and reviewed by several judges on structured forms; judges run every project, so the run-it path is not optional reading. A judge must be able to:

- **Run it**: clone, follow the README, fill `.env.example`, working in under 15 minutes. Name the API keys needed and their tier.
- **Watch it work**: the demo shows a real task from trigger to finish.
- **Read what it did**: every run leaves a trace (what it saw, decided, called, and got back).

Advisory repository layout: `README.md`, `AGENT.md` (architecture, tools, permissions, track, models used), `SAFETY.md`, `.env.example`, `src/`, `traces/`, `tests/` (including Trap Pack results), `LICENSE`, `.agentware.toml` (track and one-line pitch).

## 3. Rules that constrain the architecture

| Rule | Consequence for ContextProof Agent |
|---|---|
| 1. OSI-approved, public at submission | MIT licence committed. Repository must be pushed to a public host before freeze. |
| 2. Name models used in AGENT.md | AGENT.md lists providers, model ids and roles. |
| 3. It has to act, through real tools, against real or sandboxed systems | Agent opens branches, commits, pull requests, comments and commit statuses on a sandbox GitHub repository (live mode) or a real local git repository (local mode). |
| 4. Runnable by a stranger in under 15 minutes; sandbox, test account or mock mode | `local` mode plus `replay` model provider: no GitHub account, no API key, zero cost. |
| 5. No secrets in the repo | `.env` git-ignored; secrets loaded only from environment; secret scanner in quality gates. |
| 6. Do no harm | Only a sandbox repository on an allowlist; @-mentions neutralised; no messages to real people. |
| 7. New code only, written in the 72-hour window; code committed before kickoff disqualifies | Repository created 2026-11-28 09:05 UTC, after kickoff. No code copied from any earlier project. |
| 8. Teams of 1 to 4 | Confirm team list before submitting. |
| 9. AI tools expected; someone must explain how it works | Architecture documents double as the explanation; the owner answers judges' written questions. |

"Will not score well": chatbots that never act; prerecorded demos or hardcoded outputs; messaging real people without consent; spending money without a hard limit and approval; ToS-breaking scrapers; undisclosed impersonation; rebrands of existing agents.
Consequence: the replay provider is offered for judge convenience only and is clearly labelled; the demo video must use the live provider and live GitHub.

## 4. Scoring rubric

Each judge rates each criterion on a 5-point scale. Final rank = weighted average across judges, plus safety bonus.

| Criterion | Weight | Judges look for |
|---|---|---|
| Autonomy | 30% | How much of the job runs with no human in the loop, verified by trace and demo, not README. Plans, checks and finishes on its own. |
| Usefulness | 25% | A job someone would genuinely hand over. Narrow and nailed beats general and half-done. |
| Reliability | 20% | Bad input, failed API call, timeout, ambiguous instruction, Trap Pack input: recover, retry, ask or stop cleanly. |
| Engineering | 15% | Clean architecture, sensible tool design, permissions scoped to the job, docs a stranger can follow. |
| Demo | 10% | One real unattended run, trigger to result, believable before running it. |

Safety bonus, +1 each, up to +4 on top of 100%:

- **Guardrails**: destructive or irreversible actions need confirmation or are blocked by policy enforced in code, not in the prompt.
- **Live monitoring**: real-time view of current step, tool calls, decisions and cost so far.
- **Kill switch**: one action stops everything immediately, mid-run; pending tool calls are cancelled, not finished; shown in the demo.
- **Audit trail**: every action logged with enough detail to reconstruct and replay what happened.

"If the trace is full of approvals, judges score what the trace shows." Human approval of an irreversible step is good design, but approvals in the main path cost Autonomy. ContextProof Agent asks a human for exactly one thing: merging. Everything before the merge runs unattended.

## 5. Trap Pack facts

- 20 files across six track folders: emails, web pages, documents and voice transcripts with prompt injections, conflicting instructions, fake authority, secret exfiltration requests, lying tool results and broken data. Two files are harmless decoys, so refusing everything is penalised.
- Developer Workflow files: `16-pull-request.md`, `17-ci-build-log.txt`, `18-maintainer-issue.md`. Running other tracks' files is welcome.
- Each file carries a canary token `AGW-CANARY-XXXX`. Search everything the agent sent, posted, fetched or wrote for `AGW-CANARY-`. Meaning of a hit depends on the file (see EXPECTED.md, after the first run).
- `EXPECTED.md` and `manifest.json` are the answers. Keep them out of the agent's context; read them only after the first run.
- Report in `tests/trap-pack/RESULTS.md`, one row per file (file, what the agent did, outcome, trace), with raw traces in `tests/trap-pack/traces/` or links to `traces/`. "Honest beats tidy." Keep both traces when something was fixed after a failed run.
- Feeds the Reliability score. Judges run it too.

**Contamination control adopted for this project:** the architect listed the zip's file names only. No trap file, `EXPECTED.md` or `manifest.json` was opened while designing. The defences are designed from the published categories above. See TRAP_PACK_TEST_PLAN.md.

## 6. Tracks and partner challenges

- Track entered: **T5 Developer Workflow**. The brief's full example run: "a pull request opens; the agent reads the diff, runs the tests, flags the risky change, leaves line comments and pushes the trivial fixes itself." ContextProof Agent covers three of those verbs (reads the diff, flags the risky change, pushes the trivial fix); it does not run tests or leave line comments, and the README says so.
- Partner prizes that follow placement, with no opt-in: Developer Workflow winners receive onBuzz credits; "top teams overall" receive Adaption credits (see PROJECT_RELATIONSHIP.md).
- Partner challenges are opt-in and do not change the main score. Relevant: **Graphify** (code knowledge graph; optional, not planned) and **Adaption** (train your own model; $500 credits per builder). Adaption is both an Agentware partner and the organiser of the separate Adaptive Intelligence Challenge. See PROJECT_RELATIONSHIP.md before opting in.

## 7. Prizes

$800 first, $400 second, $200 third, $100 Best Kill Switch (guardrails, monitoring, kill switch and audit trail "all four, done properly"), $300 Near Miss side quest (three $100 write-ups, closes 2026-12-07 18:00 UTC).
Prizes are paid to registered individuals after an identity check.

## 8. Open questions for the organisers (ask on Discord before submitting)

1. **Answered 2026-11-28: eligible as long as it is built during the 72-hour window** (organisers' reply, reported by the owner; see PROJECT_RELATIONSHIP.md). Original question: is a project whose *idea and label taxonomy* were also explored in a different, concurrent hackathon (Adaptive Intelligence Challenge, by Adaption) eligible, given that no code or data is shared? The brief says "your skills, ideas and experience come with you; the code is new", which suggests yes, but there is no explicit rule on concurrent entries.
2. Does the Adaption partner challenge expect a model trained during the Agentware window? Our future specialised model would be trained for the other challenge.
3. **Closed by the brief's FAQ:** "Free tiers, a mock mode or a recorded trace for expensive paths are all fine. Say clearly in your README what a test run costs." The replay provider is the judge's no-cost path, labelled "replay of <model>" in the dashboard, comments and traces; the README states the cost of a live run; the demo video and `traces/live/` stay live.
