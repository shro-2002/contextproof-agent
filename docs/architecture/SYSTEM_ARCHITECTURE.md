# System architecture (canonical high-level design)

This document is the single high-level design. `HIGH_LEVEL_DESIGN.md` points here (consolidated to avoid two diverging descriptions).
Exact types, endpoints and schemas live in API_CONTRACTS.md and DATA_ARCHITECTURE.md; module internals in LOW_LEVEL_DESIGN.md.

## 1. Architectural principles

1. **The model proposes; code disposes.** The LLM is a pure function from untrusted text to a schema-validated label proposal. It has no tools, no network, no credentials, and it never writes instruction text: repairs are token substitutions built by code from deterministic evidence (ADR-021). Every privileged action passes a deterministic gateway.
2. **One process, one database.** A single Python 3.12 process (FastAPI + asyncio) hosts the webhook receiver, the worker, the dashboard and the control API. SQLite (WAL mode) holds all state, written through one single-thread executor (ADR-018). No broker, no cache, no microservices, no leases.
3. **Same pipeline in every mode.** Local mode and GitHub mode differ only in the forge adapter. Local triggers are signed synthetic webhooks posted to the same endpoint.
4. **Checkpoint every stage.** Each pipeline stage writes its output before the next starts, so a crash resumes instead of repeating privileged work.
5. **Fail closed.** Any doubt (schema failure, verifier disagreement, validator failure, budget exhausted, kill engaged) degrades to "comment only" or "stop", never to "act anyway". `success` statuses are set only when analysis completed.
6. **Truthful records.** The audit log records what happened, including whether a cancelled write reached the forge (API_CONTRACTS §3.1).

## 2. Context diagram

```mermaid
flowchart LR
  Dev[Developer or coding agent] -->|opens PR / pushes| GH[(GitHub repository\nsandbox, allowlisted)]
  GH -->|webhook, HMAC signed| CPA[ContextProof Agent\nsingle process]
  CPA -->|REST: read diff, files| GH
  CPA -->|REST: branch, commit, PR,\ncomment, status| GH
  CPA -->|HTTPS, no tools,\nschema output| LLM[Model provider\nAnthropic Claude]
  Op[Operator] -->|dashboard / CLI:\nwatch, kill, resume| CPA
  Maint[Maintainer] -->|reviews and merges\nrepair PR| GH
```

## 3. Container and component view

```mermaid
flowchart TB
  subgraph P[contextproof serve: one process]
    WH[Webhook ingress\nHMAC, allowlist, dedupe]
    Q[Job store\nattempts, idempotency]
    W[Worker\nstate machine]
    subgraph Pipeline
      S1[Snapshot]
      S2[Extract entries]
      S3[Evidence\ndeterministic]
      S4[Classify\nLLM]
      S5[Verify\nindependent LLM label]
      S6[Plan\nrepair builder + validator]
      S7[Act\nvia gateway]
      S8[Report]
    end
    GW[Action gateway\nallowlist, scope, caps,\nkill check, idempotency]
    KS[Kill switch\npersistent control state]
    EG[Egress client\nhost allowlist, redaction]
    AU[Audit log\nhash chain + JSONL]
    DB[(SQLite)]
    DASH[Dashboard + SSE\ncontrol API]
    MP[Model provider registry\nanthropic / replay]
    FP[Forge port\nGitHub / Local]
  end
  WH --> Q --> W --> S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7 --> S8
  S4 & S5 --> MP --> EG
  S1 & S3 --> FP
  S7 & S8 --> GW --> FP --> EG
  GW --> KS
  W --> KS
  W & GW & MP --> AU --> DB
  Q & KS --> DB
  DASH --> DB
  DASH --> KS
```

## 4. Components (responsibility summary; details in COMPONENT_DESIGN.md)

| Component | Responsibility | Trust level of its inputs |
|---|---|---|
| Webhook ingress | Verify HMAC before any DB write, filter events (PRs only; agent's own `contextproof/` PRs ignored), enforce repo allowlist, record delivery, enqueue job idempotently, reply 202 | Untrusted network |
| Job store | Durable queue with job keys and attempts (`rerun` after `FAILED`/`HALTED`) | Trusted (own DB) |
| Worker / state machine | Drive one job at a time through the transition table, checkpoint, retry, resume after restart, honour kill switch | Trusted |
| Forge port | Read snapshots (merge base, regular blobs only), perform writes. GitHub adapter (REST, Git Data API) and Local adapter (isolated async git plumbing + DB tables) | Returns untrusted repository content |
| Entry extractor | Find instruction files, parse markdown into atomic entries with stable ids | Untrusted content in, structured out |
| Evidence engine | Deterministic checks of entry claims against merge-base and head trees; supplies the only replacement values a repair may use | Untrusted content; deterministic logic |
| Model provider registry | Route classify / verify calls to configured providers; account tokens and cost | Output treated as untrusted proposal |
| Classifier | Build batched prompts (untrusted data envelope), call provider, parse labels, cited evidence and stale tokens | |
| Verifier + decision fusion | Independent label for flagged entries (a quality control, not a security boundary), agreement computed in code, fuse to final verdict | |
| Policy registry + guard | Load `.contextproof/policy.yml` from the default branch tip; mark protected and normative entries; detect edits to and around protected entries; report rules that match nothing | Policy file trusted only from the default branch |
| Repair builder + validator | Build `STALE_FACT` repairs as token substitutions from deterministic evidence; validate R1..R10; emit repair proposals | |
| Action gateway | The only code path that can call forge write methods. Enforces allowlist, ref and path scope, per-run caps, idempotency, kill switch, audit | Trusted; the security boundary |
| Kill switch | Persistent engaged/released state with a generation counter; cancels registered child tasks once per engagement | Operator-controlled |
| Egress client | The only HTTP client, also handed to the Anthropic SDK. Host allowlist, timeouts, redaction of secrets from logs | |
| Audit log | Append-only hash-chained events; contiguous JSONL trace per run; anchor hash posted on GitHub | |
| Dashboard / control API | Live view via SSE, decision record, kill/resume (admin token), run browser; Host-checked | Local operator |
| Harnesses | Trap Pack and benign suites driving the real pipeline in local mode | Test-only |

## 5. Main flow (pull request in GitHub mode)

```mermaid
sequenceDiagram
  participant GH as GitHub
  participant WH as Ingress
  participant W as Worker
  participant F as Forge
  participant M as Model
  participant G as Gateway
  GH->>WH: POST /webhooks/github (pull_request.synchronize)
  WH->>WH: verify HMAC, allowlist, dedupe delivery id
  WH-->>GH: 202 Accepted
  WH->>W: job (repo, pr, head_sha) enqueued
  W->>F: snapshot(merge_base, head, default branch tip)
  W->>W: extract entries, policy guard, deterministic evidence
  W->>M: classify(batches of <=12 entries + evidence + bounded diff)
  M-->>W: labels, cited evidence, stale tokens
  W->>M: verify(flagged entries, no proposed label)
  M-->>W: independent labels
  W->>W: fuse, build substitution repairs, validate R1..R10
  W->>F: read PR head (supersede check)
  W->>G: create_repair_branch, open_pull_request
  G->>G: kill switch? allowlist? caps? scope? idempotency? branch intact?
  G->>F: execute (child task, grace wait, sent flag)
  W->>W: compose comment and statuses from outcomes
  W->>G: upsert_comment, set_status x2
  W->>W: DONE, audit anchored, trace exported
```

## 6. Technology choices (rationale in ARCHITECTURE_DECISIONS.md)

| Concern | Choice |
|---|---|
| Language / runtime | Python 3.12+, `uv` for environment and lockfile |
| HTTP server | FastAPI on uvicorn (webhook, dashboard, SSE, control API) |
| HTTP client | `httpx.AsyncClient`, wrapped by the egress client |
| Models / validation | Pydantic v2 |
| Persistence | SQLite via stdlib `sqlite3` in WAL mode; one write connection owned by a single-thread executor, a read-only connection on its own thread (DATA_ARCHITECTURE §3) |
| LLM | Anthropic Python SDK, `client.messages.parse(..., output_format=PydanticModel)`, `http_client` from the egress module; provisional classifier `claude-sonnet-5-5`, verifier `claude-haiku-5-5` (decided at Gate V2) |
| Git (local mode, demo builder) | `git` CLI via `asyncio.create_subprocess_exec` through `run_git()` (isolated config, no hooks, plumbing commits, killed on cancel; ADR-020) |
| YAML | `pyyaml` with `safe_load` only |
| Dashboard | `index.html` + `app.js` + `app.css`, vanilla JS and `EventSource`, CSP `default-src 'self'`; no build step |
| Tests | pytest, pytest-asyncio; ruff for lint and format |

## 7. Modes

| Mode | Forge | Trigger | Model | Use |
|---|---|---|---|---|
| `local` + `replay` | LocalForge on a generated git repo | `contextproof demo run` / `local open-pr` post signed synthetic webhooks | Recorded responses, labelled "replay of <model>" | Judges, CI, Trap Pack and benign suites |
| `local` + `anthropic` | LocalForge | same | Live Claude | Development, recording replay fixtures |
| `github` + `anthropic` | GitHubForge on an allowlisted sandbox repo | Real GitHub webhook via `gh webhook forward` or smee | Live Claude | Demo video, live evaluation |

Replay responses are keyed by a hash of role, model, prompt version, schema version and the request payload (never run ids or nonces), so the same repository state replays on any machine, and a changed input fails loudly (`ReplayMiss`); replay cannot fake a decision for an input it has not seen. P0 triggers are pull requests; push triggers are deferred.

## 8. Cross-cutting concerns

- **Security**: docs/security/*. Summary: four trust boundaries, deterministic enforcement, least-privilege token, kill switch.
- **Reliability**: AGENT_STATE_MACHINE.md (stages, retries, recovery), idempotency keys in LOW_LEVEL_DESIGN.md.
- **Observability**: audit events for every stage transition, model call, policy decision and privileged action; SSE stream; JSONL traces.
- **Cost**: per-run and per-day caps enforced before each model call; no model call when nothing changed; cost shown live.
- **Extensibility**: two ports with two adapters each (ModelProvider, ForgePort). A future specialised-model adapter is deferred and not implemented. No other abstraction layers.
