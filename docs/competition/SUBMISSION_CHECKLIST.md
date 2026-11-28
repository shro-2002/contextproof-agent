# Submission checklist

Deadline: **2026-11-30 18:00 UTC (23:30 IST)**. Target submit time: **16:00 UTC**. Resubmission before freeze is allowed; the latest is judged.

## T-48h to T-24h (eligibility, do early)

- [ ] Every team member registered individually (https://tally.so/r/zEjvlg).
- [x] Eligibility of the related project: organisers confirmed 2026-11-28 (built in the 72-hour window is fine).
- [ ] Optional: ask the remaining JUDGING_CRITERIA.md §8 questions (Adaption partner challenge, replay provider) and record answers in PROJECT_RELATIONSHIP.md.
- [ ] Decide partner challenges (default: none).

## T-12h (functionality frozen except fixes)

- [ ] All P0 stories done (docs/planning/USER_STORIES.md status column).
- [ ] QUALITY_GATES.md G1-G8 green on `main`.
- [ ] Trap Pack first run committed (`tests/trap-pack/RESULTS.md`, traces); scorer run and both outcomes shown.
- [ ] Benign suite metrics pasted in README.
- [ ] Live GitHub smoke run trace committed.

## T-6h (packaging)

- [ ] README: what it does, 5-minute quick start (local + replay), live setup, cost per run, honest limits, links to demo video and Trap Pack results.
- [ ] AGENT.md: architecture summary, tools and actions, permissions, track, models used (ids and roles), relationship disclosure.
- [ ] SAFETY.md: guardrails, kill switch, monitoring, audit, residual risks.
- [ ] `.agentware.toml`: track and pitch.
- [ ] `.env.example` complete; no secrets anywhere: `git log -p | grep -nE "ghp_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{60,}|sk-ant-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}"` returns nothing.
- [ ] LICENSE present (MIT).
- [ ] Clean-machine test: fresh clone in a new directory, follow README only, time it (< 15 min). Record the time in README.

## T-3h (video)

- [ ] Record per DEMO_PLAN.md; <= 3:00; live mode; no keyboard after trigger except the kill demonstration.
- [ ] Upload unlisted; open in a private window to confirm no login needed.
- [ ] Commit demo traces; link video in README.

## T-2h (submit)

- [ ] Re-read https://agentwarehack.com/brief/ and the Trap Pack page for changes since 2026-11-28.
- [ ] Repository public; default branch has final commit; CI (if any) green.
- [ ] Submit the form (https://tally.so/r/WJzRbk): team members, track "Developer Workflow", public repo URL, video URL, partner challenges, relationship disclosure in free text.
- [ ] Save the confirmation.

## After submission (optional)

- [ ] Near Miss write-up before 2026-12-07 18:00 UTC (CPA-084), tag Hackathon Raptors.
- [ ] Rotate the sandbox PAT and webhook secret after judging.
