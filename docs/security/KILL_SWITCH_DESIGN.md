# Kill switch design

Target: the Agentware "Kill Switch" bonus ("one action stops everything, immediately, mid-run; pending tool calls are cancelled, not finished; show it working in your demo") and the Best Kill Switch prize.

## 1. Requirements

| ID | Requirement | Test |
|---|---|---|
| K1 | One action engages it: dashboard button, `contextproof kill`, or `POST /api/control/kill` | SEC-11a/b/c |
| K2 | Persistent: survives process restart; engaged state at startup prevents job claims | SEC-11d |
| K3 | Blocks new privileged actions even inside a running stage | SEC-11e |
| K4 | Cancels pending privileged calls and model calls in < 1 s; the recorded outcome is truthful (§4) | SEC-11f, SEC-11k |
| K5 | Halted runs never resume automatically after release (ADR-012); `contextproof rerun RUN_ID` or a new delivery starts a new attempt | SEC-11g |
| K6 | Works when the server is down (CLI writes DB) | SEC-11h |
| K7 | Audited with actor and reason | SEC-11i |
| K8 | Exactly one cancellation per engage, whichever path (API or watcher) sees it first | SEC-11l |
| K9 | Auto-engaged by breakers (P1, WP-P1a) | SEC-11j |

## 2. State

Single row `control_state(id=1, kill_switch, generation, reason, changed_at, changed_by)` in SQLite. `generation` increments on every engage. No in-memory cache of the engaged flag: every check is a primary-key read (microseconds in WAL mode).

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
  KS->>DB: UPDATE control_state SET engaged, generation = g+1
  KS->>IF: cancel_all(g+1)
  IF-->>GW: cancel child task (pending open_pull_request)
  GW->>DB: outcome = cancelled (not sent) or cancel_requested (sent)
  GW->>F: read-only reconciliation (only if sent)
  GW->>DB: outcome = cancelled_before_effect / executed_before_cancel / cancel_outcome_unknown
  W->>DB: ActionCancelled at next boundary: run state = HALTED
  KS->>DB: audit control.kill_engaged
```

1. **Worker loop**: before claiming a job, and at every stage boundary.
2. **Gateway**: first check of API_CONTRACTS §3.1 (fast fail), and again immediately before the forge call after the grace wait, so the window between check and call is minimal (API_CONTRACTS §3.1).
3. **In-flight child tasks** (ADR-019): every forge write and every model call runs as a child task through `InFlightRegistry.run(kind, coro)`. Only these children are registered and cancelled; the worker task itself is never cancelled by the kill switch. A child is deregistered in `finally` before its clean-up runs. The worker awaiting a cancelled child receives the domain exception `ActionCancelled` (from the gateway: `KillSwitchEngaged`), not `CancelledError`, records the outcome and ends the run `HALTED`. A git subprocess started inside a gateway child is not registered a second time (LLD §14.1). Graceful shutdown is not a kill: it cancels children with `ShutdownCancelled`, records truthful outcomes, and leaves jobs in their stage for restart (AGENT_STATE_MACHINE §6).
3a. **Admission gate** (ADR-024, COMPONENT_DESIGN C10): no child is admitted while the switch is engaged. `InFlightRegistry.run` reads the persistent kill state, then checks its in-memory gate and registers the child in one synchronous step (the linearisation point). `cancel_all` closes the gate before cancelling, so a model call either is refused unstarted or is registered and therefore cancelled. A CLI kill from another process is caught by the DB read for calls that start after it commits, and by the watcher's `cancel_all` for calls already registered. Releasing reopens the gate; startup closes it if the DB says engaged. The worker task is never registered and never cancelled.
4. **Engage generation**: `cancel_all(generation)` is idempotent per generation. The API path and the control watcher both call it; whichever runs second finds the generation already handled and does nothing, so no child is cancelled twice.
5. **Startup**: `serve` reads the state; if engaged, logs a banner and does not claim jobs. Webhooks are still accepted and queued (so nothing is lost) but not processed.
6. **Control watcher**: the server polls `control_state` every 250 ms so a kill written by the CLI from another process also cancels in-flight children (ADR-017).
7. **Database writes** are not cancellable mid-transaction: each runs as one closure on the single DB executor thread (ADR-018), so a cancelled caller waits for its closure to finish and the audit row of the outcome is never lost.

Order inside `engage`: write DB first (so any concurrent gateway check sees it), then cancel children for the new generation, then audit. Engaging an engaged switch updates the reason, increments the generation and audits again.

## 4. Truthful outcomes

An HTTP request already accepted by GitHub cannot be recalled, so the gateway records whether the request left the process. It sets `sent=true` immediately before the forge call.

| When the cancel lands | Recorded outcome | What follows |
|---|---|---|
| Before the send (during the grace wait or before it) | `cancelled` | Nothing was sent. This is the only case recorded as `cancelled`. |
| After the send | `cancel_requested` | A read-only reconciliation for that one action runs at once, even while the run is halting (reads are not privileged): does the repair branch ref, comment or PR exist with the expected content? |
| Reconciliation finds no effect | `cancelled_before_effect` | |
| Reconciliation finds the object | `executed_before_cancel` | The comment of the next run and the dashboard show the created object. |
| Reconciliation read fails | `cancel_outcome_unknown` | Shown as unknown; the same per-action reconciliation runs again on restart. |

The audit log never claims a cancellation that did not happen.

## 5. Breakers (P1, WP-P1a)

Auto-engage with `changed_by='breaker'` when any of:

- `budget.exceeded` events: 2 within 10 minutes;
- `action.outcome` with status `failed`: 3 within 10 minutes;
- any `egress.blocked` event;
- any audit write failure (detected by the store; engages via direct DB write).

## 6. Grace period and demo

Real GitHub calls finish in about 300 ms, too fast to catch on camera or by an operator. The gateway therefore applies an **action grace period**, `CPA_ACTION_GRACE_MS`, **default 1,500 ms in every mode** (range 0 to 30,000): inside the cancellable child task and after the final kill check, the gateway waits this long before the forge call, emitting `action.pending` so the dashboard shows "open_pull_request pending, 1.5 s". It is a genuine operator safety feature (a cancellable send delay), and the same value is used in normal use, in `demo run`, in `demo kill` and in the video. There is no camera-only value and no restart between scenes.

Judge path: `contextproof demo kill` (WP-21) starts one run and engages the switch while a write is pending, then prints the action outcome and the `HALTED` run. Judges can therefore exercise the kill switch on their own machine without timing a click.

DEMO_PLAN.md: the video shows a live kill on a pending write with the default 1,500 ms grace, the truthful outcome (`cancelled` if nothing was sent, otherwise the reconciled outcome), the run `HALTED`, and `contextproof resume` leaving the halted run halted.
