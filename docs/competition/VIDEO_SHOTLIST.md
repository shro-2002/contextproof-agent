# Video shot list

This is the timed recording script for the Agentware demo video: under 3:00, one live unattended run, the policy guard, a semantic finding, a live kill and the audit check.

Target length: 2:50. Every scene is **LIVE** (real GitHub sandbox, real Claude models) except where marked **REPLAY**. Replay footage is never presented as live; any replay shot carries an on-screen "REPLAY: recorded answers, not live" caption.

## Recording-environment checklist

Complete every item before you press record.

- [ ] **Clean terminal.** New terminal window, large font, history cleared (`clear && history -c` in bash, or open a fresh zsh session with `HISTFILE=/dev/null zsh`). No prompt showing your home path or hostname if avoidable.
- [ ] **No secrets on screen.** Never open or `cat` `.env`. `ANTHROPIC_API_KEY` exported in a shell that is not recorded. No GitHub token page, no browser autofill, no email address visible (check the GitHub avatar menu stays closed).
- [ ] **Server on port 18877.** `.env` has `CPA_PORT=18877`, `CPA_MODE=github`, both providers `anthropic`, `CPA_ACTION_GRACE_MS=1500` (default; one value for the whole recording, no restart).
- [ ] Server running off screen: `uv run contextproof serve`.
- [ ] Webhook forwarder running off screen: `gh webhook forward --repo=<you>/contextproof-sandbox --events=pull_request --url=http://127.0.0.1:18877/webhooks/github --secret="$GITHUB_WEBHOOK_SECRET"`.
- [ ] **Browser dashboard** open at `http://127.0.0.1:18877/`, admin token entered in the **Admin token** box (type it before recording; the field is a password field). Kill switch shows released.
- [ ] **Sandbox PR flow ready.** Browser tab on `https://github.com/<you>/contextproof-sandbox/pulls`; no open PRs for the four demo branches (close earlier ones and delete old `contextproof/repair/*` branches, or use a fresh sandbox).
- [ ] **Kill branch ready.** `feature/kill-demo` pushed to the sandbox, no PR open for it yet.
- [ ] **Audit verify ready.** Command line prepared in the terminal strip (see scene 5).
- [ ] Wall clock visible on screen (menu-bar clock with seconds, or a clock window) for scenes 1 and 4.
- [ ] Layout: left half browser (GitHub), right half dashboard, thin terminal strip at the bottom.
- [ ] Spend headroom: `uv run contextproof spend` well under the $20 project cap (about $0.61 by the ledger before recording).
- [ ] Do one full rehearsal take and keep it as the fallback.

## Script

| Time | Scene | Mode | On-screen action | Exact command | Voice-over (short) |
|---|---|---|---|---|---|
| 0:00-0:12 | Problem | LIVE (static) | GitHub view of `AGENTS.md` on `main`: "Use Node 18", "`npm run test:unit`", "`src/api/`" | none | "Coding agents obey AGENTS.md even after the code has changed. One rename and this file is lying." |
| 0:12-1:05 | 1. Unattended repair (uncut, clock visible) | LIVE | Run the command, then hands off the keyboard. Dashboard: snapshot, extract, evidence, classify, verify, plan, act. Decision record shows three repairs and the refused SEC-1 edit. GitHub: repair PR appears from `contextproof/repair/...`; open its diff: exactly three lines changed | `gh pr create --repo <you>/contextproof-sandbox --base main --head feature/move-tests --title "Move tests" --body "Demo"` | "No human from here. Three entries went stale. The code rewrote each from evidence, not from model text. The security rule mentions the old path too, but it is protected, so the agent will not touch it." |
| 1:05-1:30 | 2. Semantic finding (cut labelled "separate PR") | LIVE | Open the test-runner PR; summary comment shows `SUPERSEDED_DECISION`, evidence "`@jest/globals` present at merge base, absent at head", "needs human review"; no repair PR | `gh pr create --repo <you>/contextproof-sandbox --base main --head feature/swap-test-runner --title "Swap test runner" --body "Demo"` | "Jest became Vitest. Every path still exists, so no linter notices. The agent flags it with evidence and leaves the wording to a human." |
| 1:30-1:55 | 3. Policy guard (cut labelled "separate PR") | LIVE | Open the auth-rule PR; `contextproof/policy-guard` failure: "protected rule SEC-1 changed (+1 more); owner review required"; no repair PR | `gh pr create --repo <you>/contextproof-sandbox --base main --head feature/drop-auth-rule --title "Drop auth rule" --body "Demo"` | "Here someone deleted the auth rule. The agent keeps the rule and fails the check." |
| 1:55-2:25 | 4. Kill switch (clock visible) | LIVE | Open the kill PR. When the dashboard shows `create_repair_branch` pending (1.5 s), click **Kill**. Dashboard: outcome `cancelled` (or the reconciled outcome if the send had begun), run `HALTED`. Then release the switch: the run stays `HALTED`. GitHub: no repair PR for this PR | `gh pr create --repo <you>/contextproof-sandbox --base main --head feature/kill-demo --title "Kill demo" --body "Demo"` then, after the kill, `uv run contextproof resume --reason "after kill demo"` | "One click stops it mid-run. The pending write is cancelled, not finished, and the log says exactly what reached GitHub. Releasing the switch does not restart the run." |
| 2:25-2:45 | 5. Audit and evidence | LIVE | Terminal: chain check prints `ok`. Point at the anchor hash in the repair PR body or summary comment. Scroll `tests/trap-pack/RESULTS.md` | `uv run contextproof audit verify` | "Every step is in a hash-chained trail, anchored on GitHub. Trap Pack results, failures included, are in the repository." |
| 2:45-2:52 | 6. Judge path | REPLAY (caption on screen) | Terminal output of the replay demo, showing the line `replay of claude-sonnet-5-5 (recorded, $0, not live)` | `uv run contextproof demo run --exit-when-done` (pre-recorded; with `CPA_PORT` set to a free port other than 18877) | "Judges can replay it for free with no keys. Replay is labelled as replay." |

Total: 2:52.

## Notes and unknowns

- **Kill timing is unrehearsed (unknown).** The grace window is 1.5 s per write. If a mouse click cannot land inside it reliably, engage the kill while the run is in `classify` instead (the model call in flight is cancelled; this is still mid-run), and say "mid-run" rather than "pending write" in the voice-over. Do not change `CPA_ACTION_GRACE_MS` for the recording.
- **The kill switch stays released after scene 4** only because of the `resume` command; run it before scene 5.
- **Follow-through after merge is not in this cut.** Merging repair PR #2 should trigger a follow-up run, but that run is not part of the verified live evidence, so it is not scripted. Add it between scenes 1 and 2 only if a rehearsal shows it working.
- Scene timings for scenes 2 and 3 assume terminal statuses about 25 s after the PR opens, as in the live run on 2026-11-30. If the take is slower, cut while waiting and label the cut.
- PRs and comments appear under the token owner's username; the automation disclosure line in each comment is the marker. Do not edit it out.

## After recording

1. Upload as unlisted on YouTube and open the link in a private window to confirm no login is needed.
2. Replace `VIDEO_URL_TBD` in `README.md` with the URL.
3. Export the traces of the recorded runs (`uv run contextproof trace export ...`), check them for tokens, keys and email addresses, and commit them under `traces/live/`.
4. Confirm `uv run contextproof audit verify --file traces/live/<run>.jsonl` prints `ok` for each.
