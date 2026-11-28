# System architecture (canonical high-level design)

This document is the single high-level design. `HIGH_LEVEL_DESIGN.md` points here (consolidated to avoid two diverging descriptions).
Exact types, endpoints and schemas live in API_CONTRACTS.md and DATA_ARCHITECTURE.md; module internals in LOW_LEVEL_DESIGN.md.

## 1. Architectural principles

1. **The model proposes; code disposes.** The LLM is a pure function from untrusted text to a schema-validated proposal. It has no tools, no network, no credentials. Every privileged action passes a deterministic gateway.
2. **One process, one database.** A single Python 3.12 process (FastAPI + asyncio) hosts the webhook receiver, the worker, the dashboard and the control API. SQLite (WAL mode) holds all state. No broker, no cache, no microservices.
3. **Same pipeline in every mode.** Local mode and GitHub mode differ only in the forge adapter. Local triggers are signed synthetic webhooks posted to the same endpoint.
4. **Checkpoint every stage.** Each pipeline stage writes its output before the next starts, so a crash resumes instead of repeating privileged work.
5. **Fail closed.** Any doubt (schema failure, verifier disagreement, validator failure, budget exhausted, kill engaged) degrades to "comment only" or "stop", never to "act anyway".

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
    Q[Job store\nleases, idempotency]
    W[Worker\nstate machine]
    subgraph Pipeline
      S1[Snapshot]
      S2[Extract entries]
      S3[Evidence\ndeterministic]
      S4[Classify\nLLM]
      S5[Verify\nblind LLM + rechecks]
      S6[Plan\npolicy + repair validator]
      S7[Act\nvia gateway]
      S8[Report]
    end
    GW[Action gateway\nallowlist, scope, caps,\nkill check, idempotency]
    KS[Kill switch\npersistent control state]
    EG[Egress client\nhost allowlist, redaction]
    AU[Audit log\nhash chain + JSONL]
    DB[(SQLite)]
    DASH[Dashboard + SSE\ncontrol API]
    MP[Model provider registry\nanthropic / replay / future]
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
| Webhook ingress | Verify HMAC, filter events, enforce repo allowlist, record delivery, enqueue job idempotently, reply 202 | Untrusted network |
| Job store | Durable queue with job keys, leases and heartbeats | Trusted (own DB) |
| Worker / state machine | Drive one job at a time through stages, checkpoint, retry, recover, honour kill switch | Trusted |
| Forge port | Read snapshots, perform writes. GitHub adapter (REST) and Local adapter (git subprocess + DB tables) | Returns untrusted repository content |
| Entry extractor | Find instruction files, parse markdown into atomic entries with stable ids | Untrusted content in, structured out |
| Evidence engine | Deterministic checks of entry claims against base and head trees | Untrusted content; deterministic logic |
| Model provider registry | Route classify / verify calls to configured providers; account tokens and cost | Output treated as untrusted proposal |
| Classifier | Build prompt (untrusted data envelope), call provider, validate schema | |
| Verifier + decision fusion | Blind second opinion, deterministic re-checks, fuse to final verdict | |
| Policy registry + guard | Load `.contextproof/policy.yml` from base ref; mark protected and normative entries; detect PR edits to protected entries | Policy file trusted only from base ref |
| Repair planner + validator | Turn verified verdicts into an action plan; deterministically validate every repair | |
| Action gateway | The only code path that can call forge write methods. Enforces allowlist, ref and path scope, per-run caps, idempotency, kill switch, audit | Trusted; the security boundary |
| Kill switch | Persistent engaged/released state; cancels registered in-flight privileged tasks | Operator-controlled |
| Egress client | The only HTTP client. Host allowlist, timeouts, redaction of secrets from logs | |
| Audit log | Append-only hash-chained events; JSONL trace per run | |
| Dashboard / control API | Live view via SSE, kill/resume (admin token), run browser | Local operator |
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
  W->>F: snapshot(base_sha, head_sha)
  W->>W: extract entries, deterministic evidence
  W->>M: classify(entries + evidence + bounded diff)
  M-->>W: verdicts (schema-validated)
  W->>M: verify(non-VALID verdicts, blind)
  M-->>W: agreement
  W->>W: fuse, policy guard, plan, validate repairs
  W->>G: create_branch, put_file, open_pull_request
  G->>G: kill switch? scope? caps? idempotency?
  G->>F: execute
  W->>G: upsert_comment, set_status x2
  W->>W: DONE, audit sealed, trace exported
```

## 6. Technology choices (rationale in ARCHITECTURE_DECISIONS.md)

| Concern | Choice |
|---|---|
| Language / runtime | Python 3.12+, `uv` for environment and lockfile |
| HTTP server | FastAPI on uvicorn (webhook, dashboard, SSE, control API) |
| HTTP client | `httpx.AsyncClient`, wrapped by the egress client |
| Models / validation | Pydantic v2 |
| Persistence | SQLite via stdlib `sqlite3` in WAL mode, accessed through a thin repository module; writes serialised by one connection with a lock |
| LLM | Anthropic Python SDK, `client.messages.parse(..., output_format=PydanticModel)`; default classifier `claude-opus-5-5`, verifier `claude-sonnet-5-5` |
| Git (local mode, demo builder) | `git` CLI via `subprocess` with argument lists (never shell strings) |
| YAML | `pyyaml` with `safe_load` only |
| Dashboard | One static HTML file with vanilla JS and `EventSource`; no build step |
| Tests | pytest, pytest-asyncio; ruff for lint and format |

## 7. Modes

| Mode | Forge | Trigger | Model | Use |
|---|---|---|---|---|
| `local` + `replay` | LocalForge on a generated git repo | `contextproof local open-pr` posts a signed synthetic webhook | Recorded responses | Judges, CI, Trap Pack and benign suites |
| `local` + `anthropic` | LocalForge | same | Live Claude | Development, recording replay fixtures |
| `github` + `anthropic` | GitHubForge on an allowlisted sandbox repo | Real GitHub webhook via `gh webhook forward` or smee | Live Claude | Demo video, live evaluation |

Replay responses are keyed by a hash of the exact request, so a replay run fails loudly (`ReplayMiss`) if inputs differ; it cannot fake a decision for an input it has not seen.

## 8. Cross-cutting concerns

- **Security**: docs/security/*. Summary: four trust boundaries, deterministic enforcement, least-privilege token, kill switch.
- **Reliability**: AGENT_STATE_MACHINE.md (stages, retries, recovery), idempotency keys in LOW_LEVEL_DESIGN.md.
- **Observability**: audit events for every stage transition, model call, policy decision and privileged action; SSE stream; JSONL traces.
- **Cost**: per-run and per-day caps enforced before each model call; cost shown live.
- **Extensibility**: two ports with two adapters each (ModelProvider, ForgePort). No other abstraction layers.
