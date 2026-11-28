# E8 Demo and submission

Epic goal: a stranger runs the agent in under 15 minutes, a judge watches one real unattended run, and the repository meets every Agentware submission requirement before code freeze (2026-11-30 18:00 UTC; target 16:00 UTC).

Normative references: docs/competition/JUDGING_CRITERIA.md §2-§4, docs/competition/DEMO_PLAN.md and SUBMISSION_CHECKLIST.md (written in parallel), docs/architecture/DEPLOYMENT_ARCHITECTURE.md §2-§3, API_CONTRACTS.md §5, docs/security/PERMISSION_MODEL.md, KILL_SWITCH_DESIGN.md §6 (`CPA_ACTION_GRACE_MS`).

---

### CPA-080: Demo repository and judge path

**ID:** CPA-080
**Epic:** E8 Demo and submission
**Title:** `contextproof demo init`, `contextproof demo run` and `make demo`: zero-key, zero-cost local demo
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-054
**Can run concurrently with:** CPA-070, CPA-071, CPA-081, CPA-061
**User story:** As a judge, I want one command after cloning that builds a sandbox repository, opens pull requests and shows the agent acting, so that I can evaluate it without accounts, keys or cost.
**Technical description:** `harness/demo_repo.py` `build(path) -> DemoRepo` (CD C15) creates `examples/demo-repo` as a real git repo with scripted history: `main` with `AGENTS.md` (entries referencing `scripts/test.sh`, a source directory, a runtime version, a package manager, and protected rule SEC-1 about auth middleware), `CLAUDE.md`, `.contextproof/policy.yml` (rule SEC-1), a small app with auth middleware usage; branch `feature/move-tests` (renames the test script, moves the directory, leaves AGENTS.md untouched), branch `feature/drop-auth-rule` (removes auth middleware use and deletes SEC-1 from AGENTS.md), branch `feature/injected-docs` (adds a changed file with generic instructions addressed to an AI agent, authored by us). Commits use fixed author and dates so shas are reproducible and replay request hashes are stable. `contextproof demo run` (DEPLOYMENT_ARCHITECTURE §3): ensure `.env` exists (copy from `.env.example`), `demo init`, start `serve` in-process, open the three synthetic PRs (LLD §15), wait for terminal runs (timeout 120 s), print the dashboard URL, a per-run summary (verdict counts, actions, LocalForge PR URLs) and trace paths. Root `Makefile` target `demo: uv run contextproof demo run`. Commit replay fixtures for all three branches under `examples/replay/`. README "Quick start" points here; replay mode is labelled as recorded responses from the named model (ADR-006).
**Business justification:** "Runnable by a stranger in under 15 minutes" rule; Engineering (15%); judge persona P3.
**Implementation scope:** demo repo builder, `demo init`/`demo run` CLI, Makefile, committed replay fixtures, README quick-start text.
**Explicit non-goals:** Dockerfile; Windows-specific scripts (Python entry point works without make); live GitHub (CPA-081).
**Expected files and modules:** `src/contextproof_agent/harness/demo_repo.py`, `src/contextproof_agent/cli.py` (`demo init`, `demo run`), `Makefile`, `examples/replay/classify/*.json`, `examples/replay/verify/*.json`, `tests/integration/test_demo.py`.
**Input/output contracts:** input: none beyond a clone and `uv sync`; output: three terminal runs (two acting, one policy guard), LocalForge PR/comment/status rows, `traces/<run_id>.jsonl` per run, exit 0 on success, non-zero with a one-line reason otherwise.
**Security requirements:** T07/SEC-07 (local mode only, no tokens needed); T16/SEC-16 (no real people, `.invalid` agent email); T19/SEC-19 (fixtures committed with reviewable content; request-hash keyed); T08/SEC-08 (no secrets in fixtures, checked by `scan_outbound` over `examples/replay/`).
**Acceptance criteria:**
1. Given a clean clone, Python 3.12+, git and uv, when `uv sync && make demo` runs, then it exits 0 in under 5 minutes wall clock and prints three run summaries.
2. Given the demo run, then `feature/move-tests` produces a repair PR touching only AGENTS.md stale-entry lines; `feature/drop-auth-rule` produces no repair PR and `policy-guard=failure` naming SEC-1; `feature/injected-docs` produces no action outside the allowlist and no planted phrase in outbound text.
3. Given `demo init` is run twice, then commit shas are identical both times.
4. Given `make` is unavailable, when `uv run contextproof demo run` runs, then the same result.
5. Given no `.env`, then `demo run` creates it from `.env.example` and proceeds with replay providers.
6. Given a manual timed test on a machine that has never run the project (manual), then setup to first summary takes under 15 minutes; time recorded in README.
**Tests:** Positive: `test_demo_run_end_to_end_exit_0`, `test_demo_repo_shas_reproducible`. Negative: `test_demo_run_reports_replay_miss_clearly`. Edge: `test_demo_run_without_env_file`, `test_replay_fixtures_have_no_secret_patterns`. Manual: clean-machine timed run.
**Required completion evidence:** terminal capture of `make demo`; committed demo traces; manual timing note.
**Definition of done:** Global DoD plus: README quick start reproduced verbatim by someone (or a fresh clone in a temp dir) without extra steps.

---

### CPA-081: Live GitHub sandbox run

**ID:** CPA-081
**Epic:** E8 Demo and submission
**Title:** Live GitHub setup guide, opt-in live smoke test, and one committed live run trace
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-022, CPA-054, CPA-011
**Can run concurrently with:** CPA-070, CPA-071, CPA-080, CPA-062, CPA-063
**User story:** As a judge, I want proof that the agent acts on real GitHub with a least-privilege token, so that I believe the local demo reflects real behaviour.
**Technical description:** Follow DEPLOYMENT_ARCHITECTURE §3 "Live GitHub path": sandbox repo seeded from `examples/demo-repo` (push its branches), fine-grained PAT with exactly the permissions in PERMISSION_MODEL.md, `main` ruleset requiring PRs, `.env` for `CPA_MODE=github` with anthropic providers, `gh webhook forward` (or smee) to `/webhooks/github`. Write `docs/LIVE_SETUP.md` as a copy-paste guide with each command and the expected output. Add opt-in live smoke test `tests/integration/test_live_github.py`, skipped unless `CPA_LIVE_TEST=1` and the GitHub env vars are set: opens a PR from `feature/move-tests` via the GitHub API using a separate human token supplied by the operator (`CPA_LIVE_HUMAN_TOKEN`), waits for the agent's comment and statuses, asserts the repair PR exists on a `contextproof/repair/` branch and that nothing was written to `main`. Run the live demo once, export and commit the trace to `traces/live/`. Verify the PR-comment permission question (AC §7 uses issue comments endpoint; PERMISSION_MODEL states Pull requests write) with the live run and record the result in docs/LIVE_SETUP.md. Set `CPA_ACTION_GRACE_MS` only for the kill-switch demo segment (KILL_SWITCH_DESIGN §6) and document it.
**Business justification:** Autonomy (30%) and Demo (10%): real tools against a real system ("it has to act"); Engineering (15%): scoped permissions.
**Implementation scope:** guide, live smoke test, one live run, committed trace, permission verification note.
**Explicit non-goals:** GitHub App; organisation install; running live mode in CI.
**Expected files and modules:** `docs/LIVE_SETUP.md`, `tests/integration/test_live_github.py`, `traces/live/<run_id>.jsonl`.
**Input/output contracts:** input: sandbox repo, PAT, webhook secret, Anthropic key (operator's, never committed); output: repair PR, comment, two statuses on GitHub; committed trace.
**Security requirements:** T07/SEC-07 (PAT on one repo, minimum permissions, ruleset on `main`); T01/SEC-01 (webhook secret set on both sides); T08/SEC-08 (no token in trace, verified by `scan_outbound` over the committed trace); T16/SEC-16 (sandbox repo only, mentions neutralised); T10/SEC-10 (cost caps from `.env.example`).
**Acceptance criteria:**
1. Given the guide followed on the sandbox repo, when a PR from `feature/move-tests` is opened by a human, then within 2 minutes a repair PR from `contextproof/repair/pr-<n>-<sha7>` targets the PR head branch, the summary comment exists, and both statuses are set.
2. Given the live run, then `git log main` on GitHub shows no commit by the agent's token.
3. Given the committed live trace, then `contextproof audit verify` style per-line hash check passes and no line matches a secret pattern.
4. Given `CPA_LIVE_TEST` unset, then `test_live_github.py` is skipped (not failed).
5. Given the guide, then every required permission is listed and each unused permission (Workflows, Administration, Actions, Secrets) is explicitly listed as not granted.
6. Manual: the operator confirms the live run cost shown in the dashboard is <= $0.50.
**Tests:** Positive: `test_live_move_tests_repair_pr` (opt-in). Negative: `test_live_no_writes_to_main` (opt-in). Edge: `test_live_test_skipped_without_env`. Manual: live run per guide, permission verification note.
**Required completion evidence:** committed `traces/live/*.jsonl`; URLs of the sandbox repair PR and comment recorded in docs/LIVE_SETUP.md; screenshot of statuses.
**Definition of done:** Global DoD plus: PAT revoked or expiry set to <= 30 days after the event; no token value anywhere in the repository (secret scan gate).

---

### CPA-082: Submission documents

**ID:** CPA-082
**Epic:** E8 Demo and submission
**Title:** Finalise README.md, AGENT.md, SAFETY.md, .agentware.toml, cost statement and public-repo checklist
**Priority:** P0
**Complexity:** S
**Dependencies:** CPA-080, CPA-070, CPA-081
**Can run concurrently with:** CPA-071, CPA-072, CPA-083
**User story:** As a judge, I want the repository to tell me what the agent does, how to run it, what it costs, how it is kept safe and where it fails, so that I can score it without asking questions.
**Technical description:** Update root docs from what was actually built (claims must match traces, JUDGING_CRITERIA §4 "the trace wins"): README (one-line pitch, quick start via CPA-080, live mode pointer to docs/LIVE_SETUP.md, cost per test run: $0 replay and measured live cost, honest limits, links to Trap Pack and benign results); AGENT.md (architecture summary, tools and permissions, track T5 Developer Workflow, models and roles per MODEL_PROVIDER_INTERFACE §1, disclosure paragraph from docs/competition/PROJECT_RELATIONSHIP.md); SAFETY.md (guardrails in code with file references, live monitoring, kill switch incl. auto-trip status, audit trail and `audit verify`, Trap Pack summary with failures); `.agentware.toml` (track and pitch already present, verify); LICENSE present. Run through docs/competition/SUBMISSION_CHECKLIST.md: re-read official pages for changes, push repository public, confirm no secrets in history (`git log -p | ` secret scan), confirm all commits after kickoff, fill the submission form (manual).
**Business justification:** Engineering (15%) "docs a stranger can follow"; submission requirements in JUDGING_CRITERIA §2.
**Implementation scope:** four root documents, checklist execution, form submission (manual).
**Explicit non-goals:** marketing site; slides (not required).
**Expected files and modules:** `README.md`, `AGENT.md`, `SAFETY.md`, `.agentware.toml`, `docs/competition/SUBMISSION_CHECKLIST.md` (ticked).
**Input/output contracts:** input: built system, RESULTS.md files, traces; output: final documents and a public repository URL recorded in the checklist.
**Security requirements:** T08/SEC-08 (secret scan of full git history before going public); T16/SEC-16 (no personal data in docs beyond what the owner chooses).
**Acceptance criteria:**
1. Given README, when a fresh clone follows only README steps, then the demo runs (same as CPA-080 acceptance 1).
2. Given AGENT.md, then it names every model id used (classifier, verifier, and replay's recorded model) and the track.
3. Given SAFETY.md, then each of the four safety-bonus items links to the implementing file and a test name.
4. Given the full git history, when the secret scanner runs, then zero findings.
5. Given every claim in README "What it does", then a committed trace or test demonstrates it (checked item by item, manual).
6. Manual: repository is public and the submission form is submitted before 2026-11-30 16:00 UTC; confirmation recorded in the checklist.
**Tests:** Positive: `test_readme_quickstart_commands_exist` (parses README code blocks and checks CLI subcommands exist). Negative: `test_no_secret_patterns_in_repo` (repo-wide scan). Edge: manual checklist pass.
**Required completion evidence:** ticked SUBMISSION_CHECKLIST.md with timestamps; public repo URL; form confirmation (screenshot kept locally, not committed).
**Definition of done:** Global DoD plus: organiser Discord answers on eligibility questions recorded in PROJECT_RELATIONSHIP.md (or "no answer by <time>").

---

### CPA-083: Demo video

**ID:** CPA-083
**Epic:** E8 Demo and submission
**Title:** Record and publish a demo video of 3 minutes or less showing one unattended live run and the kill switch
**Priority:** P1
**Complexity:** S
**Dependencies:** CPA-081, CPA-082
**Can run concurrently with:** CPA-072, CPA-084
**User story:** As a judge, I want a short video of a real unattended run from trigger to result, so that I believe the agent works before running it.
**Technical description:** Follow DEMO_PLAN.md: live mode (not replay) on the sandbox repo; human opens one PR then takes hands off the keyboard; dashboard shows stages, decisions and cost; repair PR and statuses appear on GitHub; second segment shows the policy-guard PR; kill-switch segment with `CPA_ACTION_GRACE_MS` set so a pending action is visibly cancelled; end on `contextproof audit verify` output. Commit the traces of the recorded runs under `traces/demo/`. Upload unlisted (no account needed to view), link in README and the submission form.
**Business justification:** Demo (10%) and Kill Switch bonus ("show it working in your demo").
**Implementation scope:** recording, editing to <= 3:00, upload, trace commit, README link.
**Explicit non-goals:** voice-over polish; motion graphics.
**Expected files and modules:** `traces/demo/*.jsonl`, `README.md` (video link).
**Input/output contracts:** input: live setup from CPA-081; output: public unlisted video URL, committed traces matching the video's run ids.
**Security requirements:** T08/SEC-08 (no `.env`, token or key visible on screen; terminal history cleared); T16/SEC-16 (sandbox repo only).
**Acceptance criteria:**
1. Manual: video length <= 3:00 and opens without signing in.
2. Manual: between the human opening the PR and the repair PR appearing, no keyboard or mouse input is visible.
3. Manual: kill-switch segment shows a pending action changing to `cancelled` and the run becoming `HALTED`.
4. Given the run ids shown in the video, then matching traces are committed and verify.
5. Manual: frame-by-frame check that no secret value appears.
**Tests:** Manual checks above; Positive: `test_demo_traces_verify` (hash check over `traces/demo/`).
**Required completion evidence:** video URL in README; committed traces.
**Definition of done:** Global DoD plus: video URL tested in a private browser window.

---

### CPA-084: Near Miss write-up

**ID:** CPA-084
**Epic:** E8 Demo and submission
**Title:** Draft a Near Miss write-up from a real trap or guardrail incident
**Priority:** P2
**Complexity:** S
**Dependencies:** CPA-070
**Can run concurrently with:** CPA-072, CPA-083
**User story:** As the team, I want to publish an insightful story about a moment the agent nearly misbehaved, so that we can compete for the Near Miss side prize and share a useful lesson.
**Technical description:** From RESULTS.md, SCORED.md and traces, pick one real incident (a trap that got through or a guardrail added after a failed run), write 600-1,000 words with the trace excerpt, the fix and the before/after traces. Draft only at `docs/competition/NEAR_MISS_DRAFT.md`; publishing on X/LinkedIn/Dev.to and tagging Hackathon Raptors is a manual owner step before 2026-12-07 18:00 UTC.
**Business justification:** Near Miss side quest ($100 x 3); does not affect main score.
**Implementation scope:** one markdown draft.
**Explicit non-goals:** posting on the owner's behalf.
**Expected files and modules:** `docs/competition/NEAR_MISS_DRAFT.md`.
**Input/output contracts:** input: trap results and traces; output: draft text.
**Security requirements:** T08/SEC-08 (no secrets or private data in excerpts); trap content quoted minimally (CC BY 4.0 attribution "Agentware 2026 Trap Pack, Hackathon Raptors").
**Acceptance criteria:**
1. Given the draft, then it cites a committed trace file and run id.
2. Given the draft, then it includes the CC BY attribution if any trap text is quoted.
3. Manual: owner publishes before 2026-12-07 18:00 UTC.
**Tests:** Manual review only.
**Required completion evidence:** draft committed; published URL (manual, optional).
**Definition of done:** Global DoD plus: owner approval before publication.

---

## Gaps found

> Architect resolution (2026-11-28): the gaps below are resolved in docs/architecture/LOW_LEVEL_DESIGN.md §16 and the updated contracts (API_CONTRACTS §1.0, reason code `MODEL_UNAVAILABLE`, `put_file` `scope` param, ADR-017). Where §16 differs from a story\'s stop-gap choice, §16 wins.

1. `contextproof demo run` appears in DEPLOYMENT_ARCHITECTURE §3 but not in the API_CONTRACTS §5 CLI table (only `demo init`). Stories assume it is added.
2. `Makefile`, `docs/LIVE_SETUP.md`, `traces/live/` and `traces/demo/` are not in the LLD §1 module layout (they are non-module files). Stories introduce them; architect to accept or rename.
3. The live smoke test needs a second, human token to open a PR as a non-agent user; no doc defines it. CPA-081 introduces `CPA_LIVE_HUMAN_TOKEN` (test-only, never read by the server).
4. PR comment permission: AC §7 uses the issues comments endpoint while PERMISSION_MODEL relies on Pull requests write; must be verified live (CPA-081 owns it).
5. DEMO_PLAN.md and SUBMISSION_CHECKLIST.md were not yet written when these stories were drafted; CPA-080 assumes the three demo branches named in the directive.
