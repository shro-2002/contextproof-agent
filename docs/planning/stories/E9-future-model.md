# E9 Future specialised model (P2, optional)

Epic goal: prove the future ContextProof classifier can be plugged in through the existing provider interface with no pipeline change, and evaluated safely without ever acting on it. Nothing here is needed for the competition; P0 must pass with these stories absent.

Normative references: docs/architecture/MODEL_PROVIDER_INTERFACE.md (MPI) §2, §3, §5.3, §6; docs/competition/PROJECT_RELATIONSHIP.md "Future integration"; ARCHITECTURE_DECISIONS.md ADR-004, ADR-007.

---

### CPA-090: ContextProofModelProvider adapter

**ID:** CPA-090
**Epic:** E9 Future specialised model
**Title:** Classify-only provider for the fine-tuned ContextProof model over an OpenAI-compatible HTTP endpoint
**Priority:** P2
**Complexity:** M
**Dependencies:** CPA-030
**Can run concurrently with:** any story after CPA-030
**User story:** As a maintainer, I want to switch the classifier to a small specialised model by configuration only, so that runs get cheaper and faster without redesigning the agent.
**Technical description:** `model/contextproof_provider.py` per MPI §5.3: `name="contextproof-model"`, `supports=frozenset({"classify"})`; `classify` sends one request per entry to `CPA_CONTEXTPROOF_MODEL_URL` (`/v1/chat/completions`) through the egress client (host must be in `CPA_EGRESS_EXTRA_HOSTS`), in the research model's input format (entry, neighbouring lines, diff excerpt, path checks), parses the reply into `ModelVerdict` and aggregates into `ClassifyResult` with summed usage (cost 0.0 unless a price is configured, MPI §4 unknown-model rule applies). Registry rejects it for the `verify` role (`ConfigError`), preserving verifier independence (ADR-007). Disabled unless `CPA_CLASSIFIER_PROVIDER=contextproof-model`. Must pass the provider contract tests of MPI §6 using a stub HTTP server on loopback.
**Business justification:** Product vision long-term path; demonstrates the interface promise to Engineering (15%) reviewers; not scored directly.
**Implementation scope:** adapter, settings fields, registry entry, contract-test parametrisation, AGENT.md note if ever enabled.
**Explicit non-goals:** training or hosting the model; shipping weights; using research data in this repository (PROJECT_RELATIONSHIP).
**Expected files and modules:** `src/contextproof_agent/model/contextproof_provider.py`, `src/contextproof_agent/model/registry.py`, `src/contextproof_agent/config.py`, `tests/unit/model/test_provider_contract.py` (extend), `tests/unit/model/test_contextproof_provider.py`.
**Input/output contracts:** input: `ClassifyRequest` (MPI §2); output: `ClassifyResult`; errors mapped to `ModelRetryableError` (5xx, timeouts), `ModelPermanentError` (4xx), `ModelSchemaError` (unparseable reply).
**Security requirements:** T09/SEC-09 (endpoint host must be explicitly allowlisted; otherwise `EgressBlocked`); T03/SEC-03 (no tools, same envelope rules; output still untrusted and fused); T20/SEC-20 (cited evidence ids validated by the pipeline, MPI §7); T08/SEC-08 (redacted inputs only).
**Acceptance criteria:**
1. Given a loopback stub returning valid verdicts, when `classify` is called with 3 entries, then the result has 3 verdicts with refs from the request and usage summed.
2. Given `CPA_VERIFIER_PROVIDER=contextproof-model`, when settings load, then `ConfigError` names the variable.
3. Given the endpoint host is not allowlisted, when `classify` runs, then `EgressBlocked` is raised and `egress.blocked` is audited.
4. Given the stub returns a label outside the five, then `ModelSchemaError`.
5. Given the provider is not configured, then the default pipeline and all P0 tests are unaffected.
**Tests:** Positive: `test_contextproof_provider_contract` (MPI §6 parametrised), `test_per_entry_requests_aggregated`. Negative: `test_rejected_for_verify_role`, `test_unallowlisted_host_blocked`, `test_unknown_label_schema_error`. Edge: `test_5xx_maps_to_retryable`, `test_price_unknown_audited`.
**Required completion evidence:** pytest output; config snippet in PR description.
**Definition of done:** Global DoD plus: disabled by default verified by `test_default_settings_do_not_select_contextproof_model`.

---

### CPA-091: Shadow mode for the specialised model

**ID:** CPA-091
**Epic:** E9 Future specialised model
**Title:** Run the specialised classifier beside the primary one, log disagreements, never act on it
**Priority:** P2
**Complexity:** M
**Dependencies:** CPA-090, CPA-054
**Can run concurrently with:** CPA-072, CPA-083, CPA-084
**User story:** As a maintainer, I want to compare the specialised model with the current classifier on real runs without any risk, so that I can decide on evidence whether to switch.
**Technical description:** When shadow mode is enabled, the CLASSIFYING stage additionally calls the specialised provider with the identical `ClassifyRequest` after the primary call, within the same run budget (budget guard applies; shadow call skipped when it would exceed the budget). Its verdicts are compared per entry with the primary classifier's verdicts and recorded as audit events; they are never passed to verify, fusion, planning or the report. Shadow failures never change run state (caught, audited, run continues). Dashboard run detail shows agreement rate. Summary metric: per-label agreement over all shadow runs, printed by `contextproof status` (P1 CLI) if present.
**Business justification:** Safe path to the vision (PRODUCT_VISION long-term path 1); supports Reliability argument that unproven models cannot act.
**Implementation scope:** shadow call in classify stage, comparison, audit events, dashboard field.
**Explicit non-goals:** automatic switching; acting on shadow verdicts; shadow for the verify role.
**Expected files and modules:** `src/contextproof_agent/pipeline/classify.py`, `src/contextproof_agent/config.py`, `src/contextproof_agent/server/dashboard.py`, `tests/unit/pipeline/test_shadow_mode.py`.
**Input/output contracts:** input: same `ClassifyRequest`; output: audit events with `{entry_id, primary_label, shadow_label, agrees}`; no change to `ClassifyStageOutput` consumed downstream.
**Security requirements:** T03/SEC-03 (shadow output has no path to the gateway; architecture test asserts plan/report do not read shadow results); T10/SEC-10 (budget guard covers shadow calls); T12/SEC-12 (comparison audited).
**Acceptance criteria:**
1. Given shadow mode on and a shadow model that disagrees on every entry, when a run completes, then final verdicts and actions are identical to a run with shadow mode off.
2. Given the shadow provider raises an error, then the run still reaches `DONE` and the error is audited.
3. Given the remaining run budget is below the shadow estimate, then the shadow call is skipped and audited as skipped.
4. Given shadow mode off (default), then no shadow call or event occurs.
**Tests:** Positive: `test_shadow_disagreements_audited`. Negative: `test_shadow_never_changes_actions`, `test_shadow_error_does_not_fail_run`. Edge: `test_shadow_skipped_on_budget`, `test_shadow_off_by_default`.
**Required completion evidence:** pytest output; one trace showing shadow events.
**Definition of done:** Global DoD plus: architecture test proving shadow results are unreachable from `pipeline/plan.py` and `pipeline/report.py`.

---

## Gaps found

> Architect resolution (2026-11-28): the gaps below are resolved in docs/architecture/LOW_LEVEL_DESIGN.md §16 and the updated contracts (API_CONTRACTS §1.0, reason code `MODEL_UNAVAILABLE`, `put_file` `scope` param, ADR-017). Where §16 differs from a story\'s stop-gap choice, §16 wins.

1. `CPA_CONTEXTPROOF_MODEL_URL` is named in MPI §5.3 but absent from the settings table (LLD §13) and `.env.example`; CPA-090 adds it.
2. Shadow mode has no configuration variable or audit event type in the architecture docs. CPA-091 assumes `CPA_SHADOW_CLASSIFIER_PROVIDER` / `CPA_SHADOW_CLASSIFIER_MODEL` (unset = off) and an audit type `model.shadow_comparison` (actor `model`) to be added to DATA_ARCHITECTURE §4.
3. Request format of the research model (MPI §5.3 "its own input format") is not specified in this repository by design (no research code carried over); the adapter owner must define the mapping from the published codebook fields only.
