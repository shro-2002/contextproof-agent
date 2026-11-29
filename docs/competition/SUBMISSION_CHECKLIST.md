# Submission checklist

Deadline: **2026-11-30 18:00 UTC (23:30 IST)**. Target submit time: **16:00 UTC**. Resubmission before freeze is allowed; the latest is judged.

## T-48h to T-24h (eligibility, do early)

- [ ] Every team member registered individually (https://tally.so/r/zEjvlg).
- [x] Eligibility of the related project: organisers confirmed 2026-11-28 (built in the 72-hour window is fine).
- [ ] OWN-1: archive the organiser's message as `docs/competition/eligibility-answer.*` (screenshot or link).
- [ ] OWN-3: owner approves the live spend cap ($20 total proposed); approval given; spend only within the cap. (cap raised from $15 to $20 by the owner on 2026-11-29)
- [ ] Optional: ask the remaining JUDGING_CRITERIA.md §8 question (Adaption partner challenge) and record the answer in PROJECT_RELATIONSHIP.md. The replay question is closed by the brief's FAQ.
- [ ] Partner challenges: none (do not opt in to Adaption; see PROJECT_RELATIONSHIP.md).

## T-12h (functionality frozen except fixes)

- [ ] All 26 P0 work packages (WP-01..WP-26) done; status table in `docs/planning/` updated.
- [ ] QUALITY_GATES.md G1-G8 green on `main`, including G2a (`tests/integration/test_skeleton_e2e.py`).
- [ ] Trap Pack first run committed (`tests/trap-pack/RESULTS.md`, traces, tag and zip hash) (WP-23); scorer run if WP-P1c landed, provisional and final outcomes shown.
- [ ] Benign suite counts and the runtime model bake-off (`tests/benign/RESULTS.md`) linked from README (WP-24).
- [ ] Live GitHub smoke run (`scripts/live_smoke.py`) trace committed under `traces/live/` (WP-22).

## T-6h (packaging)

- [ ] README: what it does, three-verb track mapping, 5-minute quick start (local + replay), `demo kill`, live setup, cost of a test run, honest limits, links to demo video and Trap Pack results.
- [ ] AGENT.md: architecture summary, tools and actions, permissions, track, models used (ids and roles), relationship disclosure.
- [ ] SAFETY.md: guardrails, kill switch, monitoring, audit, residual risks.
- [ ] `.agentware.toml`: track and pitch.
- [ ] `.env.example` complete; no secrets anywhere: `git log -p | grep -nE "ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,}|sk-ant-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}"` returns nothing.
- [ ] LICENSE present (MIT).
- [ ] Clean-machine test: fresh clone in a new directory, follow README only, time it (< 15 min). Record the time in README.

## T-3h (video)

- [ ] Record per DEMO_PLAN.md (WP-25); <= 3:00; live mode; grace 1,500 ms throughout, no restart; every cut labelled; no keyboard after trigger except the merge and the kill demonstration.
- [ ] Upload unlisted; open in a private window to confirm no login needed.
- [ ] Commit demo traces; link video in README.

## T-2h (submit)

- [ ] Re-read https://agentwarehack.com/brief/ and the Trap Pack page for changes since 2026-11-28.
- [ ] Repository public; default branch has final commit; CI (if any) green.
- [ ] Submit the form (https://tally.so/r/WJzRbk): team members, track "Developer Workflow", public repo URL, video URL, partner challenges (none), relationship disclosure in free text (paragraph below).
- [ ] Save the confirmation.

Disclosure paragraph for the form: "The label taxonomy and some evaluation lessons come from the same author's separate research project for the Adaptive Intelligence Challenge (Adaption). No code or data is shared; all code in this repository was written after Agentware kickoff. The organisers confirmed eligibility on 2026-11-28. We do not enter the Adaption partner challenge. Details: docs/competition/PROJECT_RELATIONSHIP.md."

## After submission (optional)

- [ ] Near Miss write-up before 2026-12-07 18:00 UTC (P2), tag Hackathon Raptors.
- [ ] Rotate the sandbox PAT and webhook secret after judging.
