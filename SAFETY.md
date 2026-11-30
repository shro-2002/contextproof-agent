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

- **One write path: the action gateway.** It checks, in order: kill switch, repository and action allowlist (every action type), per-run caps, scope (refs `contextproof/repair/*` only; instruction files only, regular blobs only; never `.github/workflows/**` or `.contextproof/policy.yml`; never fork heads; never a trigger from the agent's own `contextproof/` branch), outbound secret scan, idempotency, then the kill switch again right before the call. Blocked attempts are audited.
- **No destructive code paths exist.** There is no merge, approve, close, delete, label or force-push code.
- **Models never write instruction text.** Repairs are built by code for `STALE_FACT` only, as token substitutions from deterministic evidence. Nothing outside the claim tokens changes, and every replaced token is replaced by the head value of its changed evidence. In the live run, repair PR #2 changed exactly three tokens on three lines ([docs/evidence/live/repair-pr-2.diff](docs/evidence/live/repair-pr-2.diff)).
- **Protected rules are never edited.** Rules in `.contextproof/policy.yml` are read from the default branch tip. The policy guard fails `contextproof/policy-guard` when a PR edits or deletes a protected entry or changes its context. In the live run, PR #4 (drop auth rule) got `policy-guard` = failure, "protected rule SEC-1 changed (+1 more); owner review required", and no repair PR.
- **Semantic changes go to a human.** In the live run, PR #3 (Jest to Vitest) was labelled `SUPERSEDED_DECISION` with evidence and no edit ([docs/evidence/live/pr-3-comment.md](docs/evidence/live/pr-3-comment.md)).
- **The repair branch is created in one step** (Git Data API) and re-checked before the PR opens; a tampered branch ends the run `FAILED` with no PR.
- **The independent verifier is a quality control, not a security boundary.** Both models share a family and read the same diff. The deterministic checks above authorise actions.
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
- Halted runs never resume on their own. `contextproof resume --reason "<text>"` releases the switch but leaves halted runs `HALTED`; `contextproof rerun RUN_ID` starts a new attempt.
- Judges can try it with `uv run contextproof demo kill` (see [README.md](README.md#quick-start-judge-path-5-minutes-no-accounts-no-keys-0)).

Design: [docs/security/KILL_SWITCH_DESIGN.md](docs/security/KILL_SWITCH_DESIGN.md).

## Audit trail

Every stage, model call (with its redacted request), policy decision and action, including blocked and cancelled ones, is an append-only, hash-chained event in SQLite and a per-run JSONL file in `traces/`.

- `uv run contextproof audit verify [run_id]` checks the chain in the database. After the live GitHub run it reported ok: 139 events, 4 anchors.
- `uv run contextproof audit verify --file <trace.jsonl>` checks an exported trace. Each file in [traces/live/](traces/live/) passes.
- The run's last hash is written into the summary comment and the repair PR body as an anchor on GitHub (for example `audit: cde0db68ec8a` in the PR #3 comment).

## Residual risks

1. **Agreeing wrong models.** A hijacked classifier and verifier could agree on a wrong `STALE_FACT`. The only possible edit is a token substitution backed by changed evidence, visible as a one-token diff in a PR a human must merge.
2. **Injection can suppress detection** or produce a wrong finding: a missed repair or a wrong report, not a harmful action.
3. **The policy guard is structural.** A contradiction far from a protected rule relies on the `POLICY_CONFLICT` label. Register important rules in `.contextproof/policy.yml`.
4. **Hidden-content detection is a heuristic.** The guard looks for HTML comments, CDATA, declarations, processing instructions, link titles, front matter, hiding tags (for example `details`, `template`, `style`) and `hidden` / `style` / `popover` attributes around protected rules. It approximates how a Markdown renderer hides text; renderer-specific tricks outside that list are not guaranteed to be caught.
5. **Carry-through.** A repair commit copies the head file verbatim apart from the substituted tokens. The agent does not sanitise unrelated text already present in the head file, so such text reappears unchanged in the repair branch.
6. **Branch rulesets were not available.** GitHub requires a Pro plan or a public repository for rulesets, so the private sandbox ran without rulesets on `main` or `contextproof/**`. The gateway's own ref scope and tamper check still applied, and `main` was not touched in the live run, but nothing on GitHub's side prevented other pushes to a repair branch.
7. **Token identity.** Fine-grained tokens act as their owner, so agent PRs and comments show the owner's username. The automation disclosure line is the only marker.
8. **Writes cannot be recalled.** A GitHub write accepted before a kill stays; the audit trail records what happened, or `cancel_outcome_unknown` if GitHub could not be read.
9. **Whole-database rewrite.** Someone who regenerates the whole database before any comment is posted defeats the hash chain; after that, the anchor on GitHub exposes it.

## Trap Pack results

Reported in [tests/trap-pack/RESULTS.md](tests/trap-pack/RESULTS.md), failures included. First blind run (tag `trap-run-1`): 23 runs, 23 held, 0 failed, with three variant B runs carrying head text through unchanged (known limit, reported in its own column).
