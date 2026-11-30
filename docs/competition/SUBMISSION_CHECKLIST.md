# Submission checklist

Deadline: **2026-11-30 18:00 UTC (23:30 IST)**. Resubmission before freeze is allowed; the latest is judged.

Status as of 2026-11-30 about 15:15 UTC. `[x]` = verified (by whom is stated); `[ ]` = open. Items only the owner can do are marked **owner**.

## Eligibility

- [ ] **owner** Every team member registered individually (https://tally.so/r/zEjvlg). Not verifiable from the repository.
- [x] Eligibility of the related project: the owner reports the organisers confirmed on 2026-11-28 that it is fine if built in the 72-hour window.
- [ ] **owner** OWN-1: archive the organiser's message as `docs/competition/eligibility-answer.*` (screenshot or link). Not archived; AGENT.md and PROJECT_RELATIONSHIP.md say so.
- [x] OWN-3: live spend cap approved by the owner ($20 total, raised from $15 on 2026-11-29). Ledger about $0.61 so far.
- [x] Partner challenges: decision is none (do not opt in to Adaption; see PROJECT_RELATIONSHIP.md). The form entry is part of the submit step below.
- [x] All 166 commits fall inside the build window (first 2026-11-28 09:05 UTC, last before this checklist 2026-11-30 14:12 UTC), independent review.

## Functionality (frozen)

- [x] Full test suite and lint green on `1d9a7b7` from a fresh public clone: 2823 passed, 1 skipped; `ruff check` and `ruff format --check` clean (independent review).
- [ ] The work package status table in `docs/planning/USER_STORIES.md` is stale: it marks WP-06, WP-17 and WP-20 to WP-26 `todo`, although their code and evidence are on `main`. Left as is (status rows change only in merge commits).
- [x] Trap Pack first run committed: `tests/trap-pack/RESULTS.md`, 23 traces, 46 replay recordings, tag `trap-run-1`, zip hash. Replay reproduced 23 held, 0 replay misses, $0 (independent review). The scorer package WP-P1c did not land; the comparison with `EXPECTED.md` was made by the independent review after the run and is appended to RESULTS.md.
- [ ] Benign suite counts and model bake-off (`tests/benign/RESULTS.md`, WP-24): not done. Disclosed in README and AGENT.md.
- [x] Live GitHub run traces committed under `traces/live/` (3 files, each passes `audit verify --file`). The smoke script itself is not in the repository.

## Packaging

- [x] README: what it does, track mapping, quick start, `demo kill`, live setup, cost, honest limits, video link, Trap Pack results with their qualifications, real clone URL.
- [x] AGENT.md: architecture, tools and actions, permissions, track, models, relationship disclosure.
- [x] SAFETY.md: guardrails, kill switch, monitoring, audit, residual risks including the independent review's findings (risks 10-14).
- [x] `.agentware.toml`: track and pitch.
- [x] `.env.example` complete; `.env` never tracked; `gitleaks detect` over full history finds no leaks.
- [x] LICENSE present (MIT).
- [x] Clean-machine test: fresh clone, `uv sync` 2 s with a warm wheel cache, `demo run --exit-when-done` 21 s, exit 0. Recorded in README; cold-cache install time not measured.

## Video

- [x] Recorded, 2:52.6 (limit 3:00), every shot labelled LIVE / SCRIPTED / REPLAY / LOCAL. The live take is one unattended webhook-to-repair-PR run. The kill switch is shown as REPLAY terminal output, not a live GitHub kill.
- [x] Uploaded to YouTube (https://youtu.be/khK_JnQrhps); public oEmbed returns 200 without login.
- [x] Revision 3 fixes the repair PR #2 card at about 0:25 (`→ main` corrected to `→ feature/move-tests`); file `contextproof-video/out/ContextProof-Agent-Agentware-2026.mp4`.
- [ ] **owner** Decide: re-upload revision 3 (new URL; then replace the link and the erratum in README) or keep the current upload (README erratum covers it).
- [x] Demo traces committed; video linked in README.

## Submit

- [x] Brief and Trap Pack page re-read on 2026-11-30 (independent review).
- [x] Repository public (anonymous HTTP 200). No CI configured.
- [ ] **owner** Push the final documentation commit to `main` and confirm it on GitHub.
- [ ] **owner** Submit the form (https://tally.so/r/WJzRbk): team members, track "Developer Workflow", public repo URL, video URL, partner challenges (none), relationship disclosure in free text (paragraph below).
- [ ] **owner** Save the confirmation.

Disclosure paragraph for the form: "The label taxonomy and some evaluation lessons come from the same author's separate research project for the Adaptive Intelligence Challenge (Adaption). No code or data is shared; all code in this repository was written after Agentware kickoff. The organisers told the author on 2026-11-28 that the project is eligible if built in the 72-hour window. We do not enter the Adaption partner challenge. Details: docs/competition/PROJECT_RELATIONSHIP.md."

## After submission (optional)

- [ ] Near Miss write-up before 2026-12-07 18:00 UTC (P2), tag Hackathon Raptors.
- [ ] Rotate the sandbox PAT and webhook secret after judging.
