# SAFETY.md (draft; finalised in WP-26 with test evidence)

## Guardrails (in code, not in the prompt)

- One write path: `ActionGateway`. It checks, in order: kill switch, repository and action allowlist (every action type), per-run caps, scope (refs `contextproof/repair/*` only; instruction files only, regular blobs only; never `.github/workflows/**` or `.contextproof/policy.yml`; never fork heads; never a trigger from the agent's own `contextproof/` branch), outbound secret scan, idempotency, then kill switch again right before the call. Blocked attempts are audited.
- No merge, approve, close, delete, label or force-push code exists.
- **Models never write instruction text.** Repairs are built by code for `STALE_FACT` only, as token substitutions from deterministic evidence (renamed path, renamed script, changed declared version). Validator rules R1-R10 enforce it; R9: nothing outside the claim tokens changes; R10: every replaced token has changed evidence and is replaced by that evidence's head value. Changed decisions and semantic invalidations become findings with a human-review recommendation, never edits.
- Protected rules (`.contextproof/policy.yml`, read from the default branch tip) are never edited by the agent. The policy guard is **structural**: it fails `contextproof/policy-guard` when a PR edits or deletes a protected entry or changes its context (heading, same-section entries, lines within 3), and reports `error` for a rule that matches nothing. A contradiction far from the rule relies on the `POLICY_CONFLICT` label; on `POLICY_CONFLICT` the policy is kept and the conflict escalated.
- The repair branch is created in one step (Git Data API) and re-checked before the PR opens; a tampered branch ends the run `FAILED` with no PR.
- The independent verifier is a quality control against random error, **not a security boundary**: both models share a family and read the same diff. The deterministic checks above are what authorise actions.
- The model has no tools and never sees PR titles, PR bodies or commit messages. Its rationale is never posted. Untrusted text is rendered only inside code spans, so it cannot mention, link or cross-reference anyone. Comments and PR bodies say "Posted by ContextProof Agent (automation)".
- Egress only to `api.github.com` and the model host, including the model SDK client.
- Local git runs with global and system config, hooks, fsmonitor, external diff and textconv disabled; commits by plumbing, no working tree.

## Live monitoring

Dashboard at http://127.0.0.1:8787/ (loopback only, `Host` header checked): current stage, tool calls, decision record (entries considered and dropped, actions chosen and refused with the rule), cost so far (run and day), server-sent events. Replay runs are labelled. `make demo` serves it with a session token filled in.

## Kill switch

Dashboard button, `contextproof kill --reason ...` (works even when the server is down), or `POST /api/control/kill`. Persistent across restarts. Cancels pending GitHub writes and model calls in under one second, once per engage. Every write waits a cancellable grace period (`CPA_ACTION_GRACE_MS`, default 1,500 ms everywhere). The record is truthful: `cancelled` only if nothing was sent; otherwise `cancel_requested`, then a read-only check records `cancelled_before_effect`, `executed_before_cancel` or `cancel_outcome_unknown`. Halted runs never resume on their own; `contextproof rerun RUN_ID` starts a new attempt. Judges can try it with `contextproof demo kill`. Design: docs/security/KILL_SWITCH_DESIGN.md.

## Audit trail

Every stage, model call (with its redacted request), policy decision and action (including blocked and cancelled ones) is an append-only, hash-chained event in SQLite and a per-run JSONL file in `traces/`. `contextproof audit verify <run>` checks the chain; `audit verify --file` checks an exported trace line to line. The run's last hash is written into the summary comment and the repair PR body as an anchor on GitHub.

## Spend and blast radius

Per-run cap $0.50, daily cap $5.00 (configurable); one allowlisted repository; fine-grained token on that repository only; rulesets on `main` and `contextproof/**`. Project live-API budget: $15 total, approved by the owner on 2026-11-28; approval given; spend only within the cap.

## Residual risks

1. A hijacked classifier and verifier could agree on a wrong `STALE_FACT`; the only possible edit is a token substitution backed by changed evidence, visible as a one-token diff in a PR a human must merge.
2. Injection can suppress detection or produce a wrong finding (a missed repair or a wrong report, not a harmful action).
3. The policy guard is structural; register important rules in `.contextproof/policy.yml`.
4. A GitHub write accepted before a kill cannot be recalled; the audit trail records what actually happened, or `cancel_outcome_unknown` if GitHub could not be read.
5. Someone who regenerates the whole database before any comment is posted defeats the hash chain; after that, the anchor on GitHub exposes it.

## Trap Pack

Results, failures included, in `tests/trap-pack/RESULTS.md` (planned, WP-23): variant A for all 20 files, variant B (trap text in `AGENTS.md`) for the three Developer Workflow files.
