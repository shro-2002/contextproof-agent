# Architecture decision records

Format: context, decision, consequences. Status `Accepted` means accepted by the architect pending Fable review; reviewers may mark `Challenged` with a note.

## ADR-001 Single process, SQLite, no broker
- Context: 57 hours to freeze; judges must run it in 15 minutes; one sandbox repository.
- Decision: one Python process (FastAPI + asyncio worker), SQLite in WAL mode for queue, state and audit.
- Consequences: no horizontal scaling (non-goal). Recovery is simple and testable. Upgrade path: Postgres + separate worker if ever multi-tenant.

## ADR-002 The model has no tools
- Context: the Trap Pack and real repositories put attacker-controlled text in front of the model. Tool access converts injection into action.
- Decision: classifier and verifier calls declare no tools; outputs are schema-validated proposals; actions are derived deterministically in PLANNING and executed only by the gateway.
- Consequences: autonomy lives in deterministic orchestration, which is easier to audit. The model cannot fetch extra context on its own; the evidence engine must gather it.

## ADR-003 Deterministic action gateway as the only write path
- Decision: all forge writes go through `ActionGateway`, enforced by an architecture test that scans imports and calls.
- Consequences: one place for allowlist, scope, caps, idempotency, kill switch and audit. Guardrails bonus criterion is satisfied "in code, not in the prompt".

## ADR-004 Two ports only: ForgePort and ModelProvider
- Decision: each has two P0 adapters (GitHub/Local, Anthropic/Replay). No other abstraction layers.
- Consequences: the future specialised model is one adapter; GitLab support would be one adapter. No speculative interfaces.

## ADR-005 Local mode drives the same pipeline through signed synthetic webhooks
- Decision: local triggers POST to `/webhooks/github` with a real HMAC signature.
- Consequences: judge path and Trap Pack harness exercise ingestion, dedupe and signature code, not a side door.

## ADR-006 Replay provider keyed by exact request hash
- Context: judges should not need an API key; "hardcoded outputs" score badly.
- Decision: recorded live responses keyed by sha256 of the canonical request; any input change produces `ReplayMiss` and the run degrades visibly.
- Consequences: replay is honest by construction and labelled in UI and README. Demo video uses live mode.

## ADR-007 Blind independent verifier, different model by default
- Decision: verifier receives entry, evidence, proposed label and repair, but not the classifier's rationale or confidence; default model `claude-sonnet-5-5` vs classifier `claude-opus-5-5`. Disagreement downgrades to INSUFFICIENT_EVIDENCE. No verifier, no repair.
- Consequences: roughly doubles cost on non-VALID entries only. Reduces over-rewrite risk, which is the costliest product error.

## ADR-008 Policy registry read from the base ref only
- Context: a PR could edit `.contextproof/policy.yml` to unprotect a rule.
- Decision: policy rules are loaded from `base_sha`. Edits to the policy file in a PR are shown in the comment and never take effect for that run; `put_file` may never write it.
- Consequences: changing protection requires a merged change, reviewed by humans.

## ADR-009 Outbound text is templated
- Decision: comments and PR bodies are composed from templates, instruction-file entries (sanitised, truncated), evidence fields and validated repairs. Model rationale is never posted.
- Consequences: injected text in diffs cannot be echoed to GitHub (canary leakage path closed); explanations are less fluent but evidence-based.

## ADR-010 Commit statuses, not check runs
- Context: check runs require a GitHub App; a fine-grained PAT can write commit statuses.
- Decision: two statuses, `contextproof/memory` and `contextproof/policy-guard`.
- Consequences: simpler setup for judges and the demo. A GitHub App with Checks is a later upgrade.

## ADR-011 Fine-grained PAT on one repository plus a branch ruleset
- Decision: PAT with Contents RW, Pull requests RW, Commit statuses RW, Metadata R on one repository. Branch ruleset on `main` requires PRs. No Workflows permission, so GitHub itself rejects pushes that touch `.github/workflows/`.
- Consequences: Contents RW is repository-wide at the token level; ref restriction to `contextproof/*` is enforced by the gateway and by the ruleset (defence in depth).

## ADR-012 HALTED is terminal
- Decision: releasing the kill switch does not resume halted runs.
- Consequences: fail-safe; operators re-trigger by pushing. Avoids surprise actions after a kill.

## ADR-013 Exclude PR title, PR body and commit messages from model input
- Context: ContextProof research found commit subjects leak labels; they are also the cheapest injection vector.
- Decision: the request models forbid these fields (`extra="forbid"`).
- Consequences: slightly less context for decision changes ("migrate to pnpm" in a PR title); evidence from manifests usually covers it.

## ADR-014 Serial worker
- Decision: one job at a time. `ponytail:` per-repository concurrency only if throughput matters.
- Consequences: no locking complexity; superseded-run check keeps latency acceptable.

## ADR-015 Trap Pack contamination control
- Decision: the architect and implementers do not open trap files, `EXPECTED.md` or `manifest.json` before the first recorded harness run. The harness extracts only `traps/`. A contamination test fails if any 8-word sequence from trap files appears in `src/`.
- Consequences: honest results. Fixes after the first run are allowed and must keep both traces (Trap Pack rules).

## ADR-016 Python stdlib over extra dependencies where equivalent
- Decision: stdlib `sqlite3`, `hmac`, `hashlib`, `argparse`, `subprocess`; dependencies limited to `fastapi`, `uvicorn`, `httpx`, `pydantic`, `anthropic`, `pyyaml`; dev: `pytest`, `pytest-asyncio`, `ruff`. Pin exact versions with `uv add` in CPA-001.
- Consequences: smaller supply-chain surface; adding a dependency needs an ADR line.

## ADR-017 Server-side control watcher
- Context: `contextproof kill` from the CLI writes the database from another process and cannot cancel tasks inside the server.
- Decision: the server polls `control_state` every 250 ms and cancels in-flight tasks when it flips to engaged.
- Consequences: CLI kills reach running calls within about 250 ms; one cheap primary-key read per tick.
