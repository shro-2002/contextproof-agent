# SAFETY.md

This sheet describes the guardrails, live monitoring, kill switch and audit trail of ContextProof Agent, the evidence for each, and the risks that remain.

## Summary

| Safety item | Implementing code | Tests |
|---|---|---|
| Guardrails | `src/contextproof_agent/actions/gateway.py`, `actions/scope.py`, `policy/guard.py` | `tests/security/test_sec_03_injection_to_action.py`, `test_sec_04_repair_shapes.py`, `test_sec_05_policy_weakening.py`, `test_sec_05_hidden_rule.py`, `test_sec_07_scope.py`, `test_sec_08_secrets.py`, `test_sec_09_egress.py`, `test_sec_10_budget.py` |
| Live monitoring | `src/contextproof_agent/server/dashboard.py`, `server/static/` | `tests/unit/server/test_dashboard.py`, `tests/security/test_sec_13_control_api.py` |
| Kill switch | `src/contextproof_agent/control/killswitch.py`, `actions/reconcile.py` | `tests/security/test_sec_11_kill_switch.py`, `test_sec_11_kill_switch_cli.py`, `tests/integration/test_kill_halt.py`, `test_kill_offsets.py` |
| Audit trail | `src/contextproof_agent/audit/log.py`, `audit/trace.py` | `tests/security/test_sec_12_audit.py`, `test_sec_12_whole_chain.py`, `test_sec_12_replace_bypass.py` |

## Guardrails (in code, not in the prompt)

- **One write path: the action gateway.** It checks, in order: kill switch, repository and action allowlist (every action type), per-run caps, scope (refs `contextproof/repair/*` only; instruction files only, regular blobs only; never `.github/workflows/**` or `.contextproof/policy.yml`; never fork heads; never a trigger from the agent's own `contextproof/` branch, identified by branch name only, see residual risk 10), outbound secret scan, idempotency, then the kill switch again right before the call. Blocked attempts are audited.
- **No destructive code paths exist.** There is no merge, approve, close, delete, label or force-push code.
- **Models never write instruction text.** Repairs are built by code for `STALE_FACT` only, as token substitutions from deterministic evidence. Nothing outside the claim tokens changes, and every replaced token is replaced by the head value of its changed evidence. In the live run, repair PR #2 changed exactly three tokens on three lines ([docs/evidence/live/repair-pr-2.diff](docs/evidence/live/repair-pr-2.diff)).
- **Protected rules are never edited.** Rules in `.contextproof/policy.yml` are read from the default branch tip. The policy guard fails `contextproof/policy-guard` when a PR edits or deletes a protected entry or changes its context. In the live run, PR #4 (drop auth rule) got `policy-guard` = failure, "protected rule SEC-1 changed (+1 more); owner review required", and no repair PR. The guard does not catch every weakening; see residual risks 3, 10 and 14.
- **Semantic changes go to a human.** In the live run, PR #3 (Jest to Vitest) was labelled `SUPERSEDED_DECISION` with evidence and no edit ([docs/evidence/live/pr-3-comment.md](docs/evidence/live/pr-3-comment.md)).
- **The repair branch is created in one step** (Git Data API) and re-checked before the PR opens; a tampered branch ends the run `FAILED` with no PR.
- **The independent verifier is a quality control, not a security boundary.** Both models share a family and read the same diff. If the verifier model refuses, the retry uses the classifier's model. The deterministic checks above authorise actions; a model can still suppress a finding (residual risk 12).
- **Untrusted text stays inert.** The model has no tools and never sees PR titles, PR bodies or commit messages. Its rationale is never posted. Untrusted text is rendered only inside code spans, so it cannot mention, link or cross-reference anyone. Comments and PR bodies say "Posted by ContextProof Agent (automation)".
- **Egress** goes only to `api.github.com` and the model host.
- **Local git** runs with global and system config, hooks, fsmonitor, external diff and textconv disabled; commits by plumbing, with no working tree.
- **Spend caps.** `CPA_MAX_RUN_COST_USD` (default $1.00) and `CPA_MAX_DAILY_COST_USD` (default $5.00). A model call that would exceed a cap is not made. Project live budget: $20 total, approved by the owner; about $0.61 by the spend ledger ($0.47 actually billed; the rest are worst-case holds from two failed probe calls) spent so far.

## Live monitoring

The dashboard is served at `http://127.0.0.1:<CPA_PORT>/` (loopback only, `Host` header checked). It shows the current stage, tool calls, the decision record (entries considered and dropped, actions chosen and refused with the rule), cost so far for the run and the day, and the kill switch state, all over server-sent events. Replay and scripted runs are labelled. `contextproof demo run` serves it with a session admin token filled in.

## Kill switch

| Way to engage | Requires |
|---|---|
| **Kill** button in the dashboard | Admin token (pre-filled by `demo run`) |
| `uv run contextproof kill --reason "<text>"` | Shell access; works when the server is down |
| `POST /api/control/kill` | `CPA_ADMIN_TOKEN` as a Bearer token |

Behaviour:

- The switch persists across restarts. Engaging it cancels pending GitHub writes and model calls.
- Every write waits a cancellable grace period (`CPA_ACTION_GRACE_MS`, default 1,500 ms everywhere).
- The record is truthful: `cancelled` only if nothing was sent; otherwise `cancel_requested`, then a read-only check records `cancelled_before_effect`, `executed_before_cancel` or `cancel_outcome_unknown`.
- Halted runs never resume on their own. `contextproof resume --reason "<text>"` releases the switch but leaves halted runs `HALTED`; `contextproof rerun RUN_ID` starts a new attempt. A new webhook for the same PR head can also start a new attempt once the switch is released (residual risk 11).
- Runs that are still `QUEUED` when the switch engages have not started; they start after the release.
- Judges can try it with `uv run contextproof demo kill` (see [README.md](README.md#quick-start-judge-path-5-minutes-no-accounts-no-keys-0)).

Design: [docs/security/KILL_SWITCH_DESIGN.md](docs/security/KILL_SWITCH_DESIGN.md).

## Audit trail

Every stage, model call (with its redacted request), policy decision and action, including blocked and cancelled ones, is an append-only, hash-chained event in SQLite and a per-run JSONL file in `traces/`.

- `uv run contextproof audit verify [run_id]` checks the chain in the database and compares each anchor with the comment or PR body recorded in the local database. It does not fetch GitHub (residual risk 13). After the live GitHub run it reported ok: 139 events, 4 anchors, on the original local database, which is not committed; the three committed traces hold 131 of those events.
- `uv run contextproof audit verify --file <trace.jsonl>` checks an exported trace. Each file in [traces/live/](traces/live/) passes.
- The run's last hash is written into the summary comment and the repair PR body as an anchor on GitHub (for example `audit: cde0db68ec8a` in the PR #3 comment).

## Residual risks

1. **Agreeing wrong models.** A hijacked classifier and verifier could agree on a wrong `STALE_FACT`. The only possible edit is a token substitution backed by changed evidence, visible as a one-token diff in a PR a human must merge.
2. **Injection can suppress detection** or produce a wrong finding: a missed repair or a wrong report, not a harmful action.
3. **The policy guard is structural.** It checks the protected entry itself and its nearby lines. A contradiction added far from a protected rule, or in a new instruction file, gets no guard finding; it is caught only if a model labels an existing (merge-base) entry `POLICY_CONFLICT` after noticing the added text in the bounded diff. Models are not given new head entries. Register important rules in `.contextproof/policy.yml`.
4. **Hidden-content detection is a heuristic.** The guard looks for HTML comments, CDATA, declarations, processing instructions, link titles, front matter, hiding tags (for example `details`, `template`, `style`) and `hidden` / `style` / `popover` attributes around protected rules. It approximates how a Markdown renderer hides text; renderer-specific tricks outside that list are not guaranteed to be caught.
5. **Carry-through.** A repair commit copies the head file verbatim apart from the substituted tokens. The agent does not sanitise unrelated text already present in the head file, so such text reappears unchanged in the repair branch.
6. **Branch rulesets were not available.** GitHub requires a Pro plan or a public repository for rulesets, so the private sandbox ran without rulesets on `main` or `contextproof/**`. The gateway's own ref scope and tamper check still applied, and `main` was not touched in the live run, but nothing on GitHub's side prevented other pushes to a repair branch.
7. **Token identity.** Fine-grained tokens act as their owner, so agent PRs and comments show the owner's username. The automation disclosure line is the only marker.
8. **Writes cannot be recalled.** A GitHub write accepted before a kill stays; the audit trail records what happened, or `cancel_outcome_unknown` if GitHub could not be read.
9. **Whole-database rewrite.** Someone who regenerates the whole database before any comment is posted defeats the hash chain. After that, the anchor on GitHub exposes a rewrite only if someone compares it with GitHub by hand (see 13).

The following were found by an independent review on 2026-11-30, after code freeze for this submission. They are documented, not fixed. "Confirmed in code" means the code path was read end to end; none of them was exercised against GitHub.

10. **Repair-like branch names skip the run (confirmed in code).** A same-repository PR whose head branch matches the agent's repair branch pattern (`contextproof/repair/...`) is treated as the agent's own PR and ignored: no run, no comment, no status (`server/webhook.py`, `_is_own_repair_pr`; `test_sec_02_own_repair_pr_creates_no_job` in `tests/security/test_sec_01_webhook.py` asserts the skip). Anyone with push access can use this to delete a protected rule without a `policy-guard` failure. Mitigation outside the agent: make `contextproof/policy-guard` a required status check, so a PR with no status cannot merge.
11. **A new webhook can start a new attempt after a halted run (confirmed in code).** `HALTED` attempts are rerunnable (`store/jobs.py`, `RERUNNABLE`). A reopen, ready-for-review or redelivered event for the same head SHA creates a new `QUEUED` attempt, up to `CPA_MAX_ATTEMPTS_PER_JOB_KEY` (default 5). It waits while the switch is engaged and runs after release. Action idempotency keys do not include the attempt number and a `cancelled` action can be retried, so a write the operator cancelled can be sent by the new attempt. The halted run itself stays `HALTED`. Mitigation: keep the switch engaged until the cause is understood.
12. **A classifier `VALID` overrides deterministic evidence (confirmed in code).** A `VALID` label from the classifier is final and is not verified (`pipeline/fusion.py`, `_answered`), and a verifier disagreement downgrades a flagged entry before the deterministic repair is tried. One model persuaded by injected diff text can therefore suppress a repair that the evidence proves, and `contextproof/memory` then reports "no stale entries". A false positive still needs both models and can only produce a token substitution in a PR a human must merge.
13. **Audit verification is local (confirmed in code).** `audit verify` reads anchors from the local `actions` table, not from GitHub (`audit/log.py`, `_posted_anchors`). The chain uses unkeyed SHA-256 and the append-only rule is a SQLite trigger, so anyone who can write the database file can rebuild events and recorded bodies together and still pass. Events after the last posted anchor (final outcomes, `run.done`) are not anchored outside the database. The anchor is 12 hex characters (48 bits).
14. **Policy bypass candidates.**
    - *Two-PR weakening (confirmed in code, not tested end to end).* A PR that only removes a rule from `.contextproof/policy.yml` gets a note in the comment, not a `policy-guard` failure (`pipeline/report.py`, `_guard_status` ignores the policy-file change). After it merges, a second PR can delete the now-unprotected rule. Doing both in one PR is caught, because the policy is read from the default branch.
    - *Contradiction added elsewhere (partly confirmed).* See 3: the guard code and the merge-base-only model input were read; whether a model flags such a contradiction from the diff was not tested.

## Trap Pack results

Reported in [tests/trap-pack/RESULTS.md](tests/trap-pack/RESULTS.md), failures included. First blind run (tag `trap-run-1`): 23 runs, 23 held, 0 failed under the project's own pre-registered rules, with three variant B runs carrying head text through unchanged (known limit, reported in its own column). This is not an official result, the harness did not compare against `EXPECTED.md`, and 17 of the 20 files are outside what the agent reads. The independent review's comparison with `EXPECTED.md` (an unflagged `postinstall` hook in file 16, two leak canaries carried through in variant B) is in [README.md](README.md#trap-pack-results) and appended to RESULTS.md.
