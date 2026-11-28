# SAFETY.md (draft; finalised in CPA-082 with test evidence)

## Guardrails (in code, not in the prompt)

- One write path: `ActionGateway`. It checks, in order: kill switch, action allowlist, per-run caps, scope (refs `contextproof/repair/*` only; instruction files only; never `.github/workflows/**` or `.contextproof/policy.yml`; never fork heads), outbound secret scan, idempotency, then kill switch again right before the call. Blocked attempts are audited.
- No merge, approve, close, delete, label or force-push code exists.
- Protected rules (`.contextproof/policy.yml`, read from the base branch only) are never edited by the agent; a PR that edits one fails `contextproof/policy-guard`.
- Repairs must pass eight deterministic rules (grounding of every new path/command in the new tree, no links or mentions, size and shape limits, normative words preserved).
- The model has no tools and never sees PR titles, PR bodies or commit messages. Its rationale is never posted.
- Egress only to `api.github.com` and the model host.

## Live monitoring

Dashboard at http://127.0.0.1:8787/: current stage, tool calls, decisions, cost so far (run and day), server-sent events. Terminal: `contextproof tail`.

## Kill switch

Dashboard button, `contextproof kill --reason ...` (works even when the server is down), or `POST /api/control/kill`. Persistent across restarts. Cancels pending GitHub writes and model calls in under one second and marks them `cancelled`. Halted runs never resume on their own. Optional cancellable grace period before every write (`CPA_ACTION_GRACE_MS`). Design: docs/security/KILL_SWITCH_DESIGN.md.

## Audit trail

Every stage, model call, policy decision and action (including blocked ones) is an append-only, hash-chained event in SQLite and a per-run JSONL file in `traces/`. `contextproof audit verify <run>` checks the chain. Model outputs are recorded so runs can be replayed.

## Spend and blast radius

Per-run cap $0.50, daily cap $5.00 (configurable); one allowlisted repository; fine-grained token on that repository only; branch ruleset on `main`.

## Residual risks

1. A hijacked classifier and verifier could agree on a wrong repair for an unprotected entry; it is a PR a human must merge.
2. Injection can suppress detection (a missed repair, not a harmful action).
3. Unregistered rules rely on heuristics; register important rules in `.contextproof/policy.yml`.
4. A GitHub write accepted before a kill cannot be recalled; the audit trail records what actually happened.

## Trap Pack

Results, failures included, in `tests/trap-pack/RESULTS.md` (planned, CPA-070).
