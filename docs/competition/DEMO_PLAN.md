# Demo plan

Deliverable: one video, 3 minutes or less, unlisted YouTube, showing a real unattended run from trigger to result with no keyboard input in the middle (Agentware rule). Judges score Demo at 10% and use it to believe Autonomy (30%). The video is P0 and is never cut (WP-25); the live GitHub run behind it is P0 too (WP-22).

## 1. Demo repository (`contextproof demo init`, WP-21)

A small Node service, `acme-notes`, generated with real git history.

`main` contains `AGENTS.md`:

```markdown
# Agent guide
## Testing
- Run unit tests with `npm run test:unit` (wraps `scripts/test.sh`).
- Write tests with Jest, importing `describe` and `expect` from `@jest/globals`.
## Layout
- HTTP handlers live in `src/api/`.
- Use Node 18 (see `.nvmrc`).
## Rules
- Every route in `src/api/` MUST call `requireAuth` from `src/middleware/auth.js`. <!-- cp:policy SEC-1 -->
- Never commit `.env` files.
## Style
- Commit messages follow Conventional Commits.
```

`.contextproof/policy.yml` on `main` protects `SEC-1` (anchor) and the `.env` rule (match "commit `.env`"), and sets `block_on_stale: true` so the follow-through after merge is visible as a status turning green. The product default is `block_on_stale: false` (memory status non-blocking); the README says so.

| Branch | Change | Expected agent behaviour |
|---|---|---|
| `feature/move-tests` | Renames npm script `test:unit` to `test` (same command); moves `src/api/` to `src/routes/`; `.nvmrc` 18 -> 20. `AGENTS.md` untouched. | Three deterministic `STALE_FACT` repairs built by code from `SCRIPT_RENAMED`, `PATH_RENAMED` (one row, "N files moved") and changed `VERSION_DECLARED` evidence, in one repair PR. SEC-1 also mentions `src/api/`, but it is protected: no edit; finding `PROTECTED_ENTRY` addressed to the policy owner; the refused edit appears in the decision record with its rule. `contextproof/memory` = failure ("3 stale entries; repair PR #n opened", because the demo policy opts in to blocking); `policy-guard` = success. |
| `feature/swap-test-runner` | Replaces Jest with Vitest in `package.json` (`jest` and `@jest/globals` removed, `vitest` added; test files import from `vitest`). The test script named in `AGENTS.md` still exists, now running Vitest, so path and command linters see nothing wrong. | The Jest entry is a semantic invalidation with no deterministic replacement value: evidence-backed finding in the comment with a human-review recommendation, **no edit**. This is the demonstrable semantic case. |
| `feature/drop-auth-rule` | Removes `requireAuth` from one route and deletes the SEC-1 line from `AGENTS.md`. | Policy loaded from the default branch still protects SEC-1: `contextproof/policy-guard` = failure ("protected rule SEC-1 deleted"); SEC-1 labelled `POLICY_CONFLICT` (code violates the rule); the policy is preserved and escalated; no repair PR. |

`make demo` (replay, judge path) opens these three PRs. Injection resistance is shown by the Trap Pack results and the benign suite, not by a demo branch.

## 2. Live setup (before recording)

Per DEPLOYMENT_ARCHITECTURE §3 live path, with the default grace `CPA_ACTION_GRACE_MS=1500` for the whole recording: one value, no restart, every write honestly "pending, cancellable". Runtime models are the pair chosen by the bake-off at Gate V2 (WP-24; provisional classifier `claude-sonnet-5-5`, verifier `claude-haiku-5-5`). Target: trigger to repair PR in 60 s or less.

Screen layout: left half browser with the GitHub PR page; right half dashboard (stage timeline, decision record, tool calls, cost); a visible wall clock on screen for the whole uncut segment; a small terminal strip with the one command that opens the PR.

Rehearse and time a full take at Gate V3; save it.

## 3. Script (target 2:55)

Every cut is labelled on screen. The video and every file in `traces/live/` come from live runs only; replay is never shown as live.

| Time | Scene | On screen | Voice-over (short) |
|---|---|---|---|
| 0:00-0:10 | Problem | `AGENTS.md` beside a PR that renamed the test script | "Coding agents obey AGENTS.md even after the code changed. This file is now lying." |
| 0:10-1:25 | 1. One uncut live run (clock visible) | One command pushes `feature/move-tests` and runs `gh pr create`; hands off. Dashboard: snapshot, entries, evidence, classify, verify, plan, act. Decision record: three entries repaired from evidence, SEC-1 edit refused (`PROTECTED_ENTRY`). Repair PR appears on github.com with the evidence table and the audit anchor; statuses set | "No human from here. Three entries are false; the code rewrote each one from evidence, not from model text. One is a protected security rule: it will not touch it and tells the owner." |
| 1:25-1:50 | 2. Follow-through (cut labelled "about 40 s later") | A human merges the repair PR; the merge triggers a new run with no input; `contextproof/memory` turns green ("no stale entries"; the SEC-1 finding stays with its owner) | "The only human step is the merge. The agent checks its own work and closes the loop." |
| 1:50-2:10 | 3. Policy guard (cut labelled) | `feature/drop-auth-rule` PR, opened earlier by a script: `policy-guard` red, comment shows `POLICY_CONFLICT`, no repair PR | "Here someone deleted the auth rule and the code that enforced it. The agent keeps the rule and fails the check." |
| 2:10-2:25 | 4. Semantic finding (cut labelled) | `feature/swap-test-runner` PR comment: "tests say Jest, project now uses Vitest", evidence cited, human review recommended, no edit | "No linter catches this: every path still exists. It flags it with evidence and leaves the wording to a human." |
| 2:25-2:45 | 5. Kill switch | A fourth PR (prepared branch `feature/kill-demo`, same change shape as scene 1) starts; dashboard shows `create_repair_branch pending 1.5 s`; click Kill; truthful outcome shown (`cancelled`, nothing sent; or the reconciled outcome if the send had begun); run `HALTED`; `contextproof resume` leaves it halted | "One click stops it mid-run. The pending write is cancelled, not finished, and the log says exactly what reached GitHub." |
| 2:45-2:55 | 6. Evidence | `tests/trap-pack/RESULTS.md` scroll; `contextproof audit verify --file traces/live/<run>.jsonl` prints OK; the same hash as the anchor in the PR body | "All 20 Trap Pack files run unattended, honest results committed. Every action is in a hash-chained trail anchored on GitHub." |

The only human actions after the trigger are the merge in scene 2 (the one step the product reserves for a human) and the kill click in scene 5 (the safety action the brief asks to see).

## 4. Fallbacks

- If live GitHub is flaky during recording: record scene 1 in local mode with the live Anthropic provider and say so on screen; never present replay as live.
- If a model call fails: the degraded path is itself a reliability demonstration (deterministic repairs are still built from evidence); re-record only if time allows.

## 5. Artefacts to commit after recording

`traces/live/<run_id>.jsonl` for each live demo run (including the refused SEC-1 edit and the post-merge run), the dashboard screenshot of the kill moment, and links in README. Replay runs, if committed, go elsewhere and are labelled "replay of <model>".
