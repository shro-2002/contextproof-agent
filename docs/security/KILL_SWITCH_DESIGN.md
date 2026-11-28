# Kill switch design

Target: the Agentware "Kill Switch" bonus ("one action stops everything, immediately, mid-run; pending tool calls are cancelled, not finished; show it working in your demo") and the Best Kill Switch prize.

## 1. Requirements

| ID | Requirement | Test |
|---|---|---|
| K1 | One action engages it: dashboard button, `contextproof kill`, or `POST /api/control/kill` | SEC-11a/b/c |
| K2 | Persistent: survives process restart; engaged state at startup prevents job claims | SEC-11d |
| K3 | Blocks new privileged actions even inside a running stage | SEC-11e |
| K4 | Cancels pending privileged calls and model calls in < 1 s; recorded `cancelled` | SEC-11f |
| K5 | Halted runs never resume automatically after release (ADR-012) | SEC-11g |
| K6 | Works when the server is down (CLI writes DB) | SEC-11h |
| K7 | Audited with actor and reason | SEC-11i |
| K8 | Auto-engaged by breakers (P1) | SEC-11j |

## 2. State

Single row `control_state(id=1, kill_switch, reason, changed_at, changed_by)` in SQLite. No in-memory cache: every check is a primary-key read (microseconds in WAL mode).

## 3. Enforcement points

```mermaid
sequenceDiagram
  participant Op as Operator
  participant KS as KillSwitch
  participant DB as SQLite
  participant IF as InFlightRegistry
  participant W as Worker
  participant GW as Gateway
  participant F as Forge
  Op->>KS: engage("demo stop")
  KS->>DB: UPDATE control_state SET engaged
  KS->>IF: cancel_all()
  IF-->>F: task.cancel() on pending put_file
  F-->>GW: CancelledError
  GW->>DB: action outcome = cancelled
  W->>DB: next boundary check: engaged
  W->>DB: run state = HALTED
  KS->>DB: audit control.kill_engaged
```

1. **Worker loop**: before claiming a job, and at every stage boundary.
2. **Gateway**: first check of API_CONTRACTS §3.1 (fast fail), and again immediately before the forge call after the grace wait, so the window between check and call is minimal (LLD §16 item 13).
3. **In-flight cancellation**: every forge write and every model call runs inside `async with inflight.track(kind)` which registers the current task; `engage` calls `cancel_all`, which cancels each registered task. The gateway catches `asyncio.CancelledError`, records `cancelled`, and re-raises so the stage stops; the worker records `HALTED`.
4. **Startup**: `serve` reads the state; if engaged, logs a banner and does not claim jobs. Webhooks are still accepted and queued (so nothing is lost) but not processed.
5. **Control watcher**: the server polls `control_state` every 250 ms so a kill written by the CLI from another process also cancels in-flight tasks (ADR-017).

Order inside `engage`: write DB first (so any concurrent gateway check sees it), then cancel tasks, then audit. Idempotent: engaging an engaged switch updates the reason and audits again.

## 4. Truthfulness about irreversibility

An HTTP request already accepted by GitHub cannot be recalled. If cancellation races a completed request, the outcome is whatever the forge returned before cancellation took effect; on restart, reconciliation (AGENT_STATE_MACHINE §6) discovers and records it. The audit log never claims a cancellation that did not happen.

## 5. Breakers (P1, CPA-045)

Auto-engage with `changed_by='breaker'` when any of:

- `budget.exceeded` events: 2 within 10 minutes;
- `action.outcome` with status `failed`: 3 within 10 minutes;
- any `egress.blocked` event;
- any audit write failure (detected by the store; engages via direct DB write).

## 6. Demo

Real GitHub calls finish in about 300 ms, too fast to catch on camera. The gateway therefore supports an **action grace period**, `CPA_ACTION_GRACE_MS` (default 0, max 30000, all modes): inside the tracked, cancellable task and after the final kill check, the gateway waits this long before the forge call, emitting `action.pending` so the dashboard shows "put_file pending, 5 s". This is a genuine operator safety feature (a cancellable send delay), not a demo-only path.

DEMO_PLAN.md scene 4: with `CPA_ACTION_GRACE_MS=5000`, open a PR, press Kill while `put_file` is pending, show the action `cancelled`, run `HALTED`, branch without the commit, then `contextproof resume` and the halted run staying halted.
