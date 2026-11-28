# E3 Reasoning: stories CPA-030 to CPA-034

Epic goal: turn untrusted repository content plus deterministic evidence into schema-validated, independently verified verdicts through a provider-independent model layer, failing closed on any doubt.

Abbreviations: MPI = docs/architecture/MODEL_PROVIDER_INTERFACE.md; LLD = LOW_LEVEL_DESIGN.md; ASM = AGENT_STATE_MACHINE.md; API = API_CONTRACTS.md; CD = COMPONENT_DESIGN.md. Threat ids T01..T20 and requirement ids SEC-01..SEC-20 are defined in docs/security/THREAT_MODEL.md (SEC-nn mitigates Tnn).

---

## CPA-030: Model provider protocol, registry, pricing, budget guard, ReplayProvider

### ID
CPA-030

### Epic
E3 Reasoning

### Title
Model provider protocol, registry, pricing, budget guard and ReplayProvider with record mode

### Priority
P0

### Complexity
M (1-3 h)

### Dependencies
CPA-002 (domain types, errors), CPA-010 (SQLite store, `model_calls` table)

### Can run concurrently with
CPA-011, CPA-012, CPA-020, CPA-023, CPA-024, CPA-032, CPA-043, CPA-044, CPA-060

### User story
As a maintainer running ContextProof Agent without an API key, I want the pipeline to call models only through one provider interface with a free replay provider and hard spend limits, so that judges can run it at zero cost and live runs can never overspend.

### Technical description
Implement MPI §2 (all request/response models and the `ModelProvider` protocol) in `model/provider.py`, MPI §3 registry with the budget guard, MPI §4 price table in `model/pricing.py`, and MPI §5.2 `ReplayProvider` including fixture layout `CPA_REPLAY_DIR/<role>/<request_hash>.json`. Implement a record helper `write_replay_fixture(role, request_hash, result, dir)` used by `AnthropicProvider` when `CPA_RECORD_REPLAY=1` (the call site lives in CPA-031). `request_hash` = sha256 of canonical JSON (DATA_ARCHITECTURE §2 canonical form) of the request with `nonce` removed. Every call (any outcome) inserts a `model_calls` row (DATA_ARCHITECTURE §2) with the outcome enum value. Budget guard estimate exactly as MPI §3; daily spend = sum of `model_calls.cost_usd` where `started_at` is on the current UTC date. Unknown model id: cost 0.0, emit `model.price_unknown`, estimate with Opus price (MPI §4).

### Business justification
Engineering 15 (provider-independent design, future model is one adapter); Reliability 20 (budget stop instead of runaway spend); judge path requirement "runnable by a stranger at zero cost" (PRD F18).

### Implementation scope
- Pydantic models from MPI §2 (`ModelUsage`, `EntryForModel`, `ClassifyRequest`, `ModelVerdict`, `ClassifyOutput`, `ClassifyResult`, `VerifyItem`, `VerifyRequest`, `ModelVerification`, `VerifyOutput`, `VerifyResult`) with `extra="forbid"`.
- `ModelProvider` protocol; `get_provider(role, settings)`; `BudgetGuard.check(run_id, prompt_chars, max_output_tokens, model)` raising `BudgetExceeded`; `BudgetGuard.record(...)`.
- `PRICE_TABLE` and `cost_usd(model, usage)`.
- `ReplayProvider` (classify and verify), `ReplayMiss` on missing file, cost 0.0, `recorded_model` surfaced in `ModelUsage.model` as `replay:<recorded_model>`.
- `request_hash(req)` helper.
- Provider contract test module skeleton parametrised over registered providers (MPI §6 items 1, 2, 4, 5 for replay; Anthropic items added in CPA-031).

### Explicit non-goals
- No Anthropic SDK code (CPA-031).
- No prompt text (CPA-032).
- No fuzzy or nearest-match replay; no default responses.
- No `contextproof-model` adapter (P2, CPA-090).

### Expected files and modules
- `src/contextproof_agent/model/provider.py`
- `src/contextproof_agent/model/registry.py`
- `src/contextproof_agent/model/pricing.py`
- `src/contextproof_agent/model/replay_provider.py`
- `tests/unit/model/test_provider_contract.py`
- `tests/unit/model/test_registry_budget.py`
- `tests/unit/model/test_replay_provider.py`
- `tests/fixtures/replay/` (generic fixtures authored for tests)

### Input/output contracts
- `get_provider(role: Literal["classify","verify"], settings) -> tuple[ModelProvider, str]`; `ConfigError` if provider lacks role.
- `ReplayProvider.classify(req, *, model, timeout_s) -> ClassifyResult`; `.verify(...) -> VerifyResult`.
- Fixture JSON: `{"output": {...}, "usage": {...}, "recorded_at": str, "recorded_model": str}`.
- `BudgetGuard.check` raises `BudgetExceeded(scope: "run"|"day", spent, limit)`; on raise, the registry inserts `model_calls` outcome `budget_exceeded` and audit `budget.exceeded`.

### Security requirements
- SEC-10 (T10): run and day caps enforced before every call; no call bypasses the registry.
- SEC-19 (T19): replay matches only exact hash; fixture `output` is re-validated against `ClassifyOutput`/`VerifyOutput`; invalid fixture raises `ModelSchemaError`, never trusted as-is.
- SEC-08 (T08): `model_calls` and fixtures contain no secrets (fixtures store outputs and usage only, not prompts).

### Acceptance criteria
1. Given a fixture exists for a request's hash, when `ReplayProvider.classify` is called, then the returned `ClassifyResult.output` equals the fixture output and `usage.cost_usd == 0.0`.
2. Given two requests identical except `nonce`, when `request_hash` is computed, then both hashes are equal; given they differ in any other field, then hashes differ.
3. Given no fixture for a hash, when replay is called, then `ReplayMiss(request_hash)` is raised and a `model_calls` row with outcome `replay_miss` exists.
4. Given `max_run_cost_usd=0.01` and an estimated cost of 0.02, when `BudgetGuard.check` runs, then `BudgetExceeded(scope="run")` is raised and no provider method is invoked.
5. Given day spend already equals `max_daily_cost_usd`, when any live call is attempted, then `BudgetExceeded(scope="day")` is raised.
6. Given model id `claude-unknown-9`, when cost is computed, then cost is 0.0, a `model.price_unknown` audit event is emitted and the budget estimate uses Opus prices.
7. Given classifier and verifier resolve to the same provider and model, when settings load, then a warning is logged and `settings.verifier_independent is False`.
8. Given `CPA_CLASSIFIER_PROVIDER=nonexistent`, when `get_provider` runs, then `ConfigError` is raised.

### Tests
Positive
- `test_replay_returns_fixture_output`: asserts output equality and cost 0.0.
- `test_request_hash_ignores_nonce`: asserts equal hashes for nonce-only differences.
- `test_price_table_costs`: asserts `cost_usd("claude-opus-5-5", 1_000_000 in, 1_000_000 out) == 24.0` and Sonnet `12.0`, Haiku `0.6`.
- `test_registry_returns_provider_and_model_per_role`.
Negative
- `test_replay_miss_raises_and_records_row`.
- `test_budget_run_cap_blocks_call` (spy provider asserts zero invocations).
- `test_budget_day_cap_blocks_call`.
- `test_invalid_fixture_output_raises_schema_error` (fixture with label `MAYBE`).
- `test_unknown_provider_config_error`.
Edge
- `test_request_hash_changes_on_entry_text_change`.
- `test_unknown_model_price_conservative_estimate`.
- `test_day_boundary_uses_utc_date` (frozen clock at 23:59:59Z vs 00:00:01Z).
- `test_same_model_verifier_flagged_not_independent`.

### Required completion evidence
- `uv run pytest tests/unit/model -q` output pasted in the PR/commit message summary.
- One committed generic fixture pair under `tests/fixtures/replay/`.

### Definition of done
Global DoD (docs/planning/DEFINITION_OF_DONE.md) plus:
- No import of `anthropic` or `httpx` in the files of this story (architecture test passes).
- Every provider call path inserts exactly one `model_calls` row.

---

## CPA-031: AnthropicProvider

### ID
CPA-031

### Epic
E3 Reasoning

### Title
AnthropicProvider using structured outputs, refusal handling and error mapping, with no tools

### Priority
P0

### Complexity
M (1-3 h)

### Dependencies
CPA-030 (protocol, registry, replay record helper), CPA-044 (redaction; egress allowlist includes `api.anthropic.com`)

### Can run concurrently with
CPA-032, CPA-040, CPA-041, CPA-042, CPA-043, CPA-050

### User story
As an operator running live mode, I want classify and verify calls to go to Claude with schema-constrained output and precise error handling, so that every verdict is machine-checkable and transient failures are retried by our own audited retry policy.

### Technical description
Implement MPI §5.1 exactly. `anthropic.AsyncAnthropic(api_key=..., max_retries=0, timeout=timeout_s)`. Call `client.messages.parse(model=model, max_tokens=8000, system=<system prompt from CPA-032>, messages=[{"role":"user","content": envelope}], output_format=ClassifyOutput | VerifyOutput, output_config={"effort": "medium"})`. Check `response.stop_reason` before reading: `"refusal"` -> `ModelRefusal(category)` (read `response.stop_details.category` only if `stop_details` is not None); `"max_tokens"` -> `ModelSchemaError`. Read `response.parsed_output`; `None` -> `ModelSchemaError(raw)`. Map exceptions most-specific first (MPI §5.1). Compute `ModelUsage` from `response.usage.input_tokens/output_tokens` and `pricing`. When `settings.record_replay` is true, write the fixture via CPA-030 helper after a successful call. No `tools`, no `tool_choice`, no `thinking` with `disabled` or `budget_tokens`. Server-side fallbacks off. Perform one live verification call (cost under $0.05) to confirm `effort` together with `output_format` is accepted by the installed SDK; if rejected, drop `effort` (Opus 5.5 defaults to `medium`), record the finding in the completion evidence, and report it to the architect, who owns the ADR note (this story does not edit architecture docs).

### Business justification
Usefulness 25 (accurate semantic classification is the product); Reliability 20 (refusals, truncation and outages degrade cleanly instead of producing wrong actions); Engineering 15 (SDK isolated in one module).

### Implementation scope
- `AnthropicProvider` with `name="anthropic"`, `supports={"classify","verify"}`.
- Exception mapping table; refusal and max_tokens handling.
- Record-mode fixture writing.
- Contract tests from MPI §6 items 1-6 using a stubbed SDK client (monkeypatched `messages.parse`).
- A manual live smoke script invocation documented as a test marked `@pytest.mark.live` (skipped unless `ANTHROPIC_API_KEY` set and `CPA_RUN_LIVE=1`).

### Explicit non-goals
- No retry loop inside the provider (RetryPolicy, CPA-051, owns retries).
- No prompt construction (CPA-032).
- No prompt caching (P1, only if measured).
- No streaming.

### Expected files and modules
- `src/contextproof_agent/model/anthropic_provider.py`
- `tests/unit/model/test_anthropic_provider.py`
- `tests/unit/model/test_provider_contract.py` (extended)
- `tests/integration/test_anthropic_live.py` (`live` marker)

### Input/output contracts
- `async classify(req: ClassifyRequest, *, model: str, timeout_s: float) -> ClassifyResult`
- `async verify(req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult`
- Raises: `ModelRetryableError` (RateLimitError, InternalServerError, APIConnectionError, APITimeoutError), `ModelPermanentError` (BadRequestError, AuthenticationError, PermissionDeniedError, NotFoundError), `ModelRefusal`, `ModelSchemaError`.

### Security requirements
- SEC-03 (T03): request contains no `tools` key; untrusted data only inside the user-message envelope from CPA-032.
- SEC-08 (T08): API key read from settings only; never in logs, audit payloads or fixtures; exceptions re-raised with redacted messages.
- SEC-09 (T09): SDK client base URL default (`api.anthropic.com`), which must be in the egress allowlist; a custom `ANTHROPIC_BASE_URL` env var is ignored unless its host is in `CPA_EGRESS_EXTRA_HOSTS` (startup check raises `ConfigError`).
- SEC-20 (T20): refusal and truncated outputs never yield verdicts.

### Acceptance criteria
1. Given a stub returning `stop_reason="end_turn"` and a valid parsed output, when `classify` runs, then a `ClassifyResult` with correct usage and cost is returned.
2. Given a stub returning `stop_reason="refusal"` with category `"cyber"`, when `classify` runs, then `ModelRefusal(category="cyber")` is raised.
3. Given `stop_reason="refusal"` and `stop_details=None`, then `ModelRefusal(category=None)` is raised without AttributeError.
4. Given `stop_reason="max_tokens"`, then `ModelSchemaError` is raised.
5. Given the SDK raises `RateLimitError`, then `ModelRetryableError` is raised; given `AuthenticationError`, then `ModelPermanentError` is raised.
6. Given any classify or verify call, when the stub inspects kwargs, then `"tools" not in kwargs`, `"tool_choice" not in kwargs`, and `kwargs["messages"]` has exactly one user message.
7. Given `CPA_RECORD_REPLAY=1` and a successful call, then a fixture file exists at `<replay_dir>/classify/<request_hash>.json` that `ReplayProvider` can load and return identically.
8. Given a live key and `CPA_RUN_LIVE=1`, when the live test runs on a 2-entry generic request, then it returns a schema-valid result and the effort compatibility finding is recorded.

### Tests
Positive
- `test_classify_parses_output_and_usage`
- `test_verify_parses_output`
- `test_record_mode_writes_loadable_fixture`
Negative
- `test_refusal_raises_model_refusal_with_category`
- `test_refusal_without_stop_details`
- `test_max_tokens_raises_schema_error`
- `test_parsed_output_none_raises_schema_error`
- `test_rate_limit_maps_retryable`, `test_auth_error_maps_permanent`, `test_timeout_maps_retryable`
- `test_unallowlisted_base_url_rejected_at_startup`
Edge
- `test_request_has_no_tools_and_single_user_message`
- `test_api_key_not_in_exception_text` (stub raises error containing the key; asserts redacted)
- `test_live_classify_smoke` (`@pytest.mark.live`)

### Required completion evidence
- Unit test output.
- Live smoke result (model id, input/output tokens, cost, effort accepted yes/no), or a note that no key was available and the live check is deferred to CPA-081.

### Definition of done
Global DoD plus:
- `anthropic` imported only in `model/anthropic_provider.py` (architecture test).
- Effort compatibility finding reported to the architect if `effort` was rejected.

---

## CPA-032: Prompt builder and untrusted-data envelope

### ID
CPA-032

### Epic
E3 Reasoning

### Title
Static versioned system prompts, nonce envelope, opaque refs, redaction and request building

### Priority
P0

### Complexity
M (1-3 h)

### Dependencies
CPA-002 (types), CPA-044 (`redact`)

### Can run concurrently with
CPA-030, CPA-031, CPA-023, CPA-024, CPA-040, CPA-043

### User story
As a security-minded maintainer, I want every model request built from a fixed system prompt and a single machine-encoded data block with unguessable delimiters, opaque ids and redacted secrets, so that repository text is analysed as data and cannot steer the agent or leak labels.

### Technical description
Implement LLD §10 and the request builders named in CD C7. System prompts are module constants `CLASSIFY_SYSTEM_PROMPT` (`PROMPT_VERSION="classify-v1"`) and `VERIFY_SYSTEM_PROMPT` (`"verify-v1"`), with the content listed in LLD §10 and label definitions from PRD §5 / PROBLEM_STATEMENT table. `build_classify_request(snapshot, entries, evidence, settings) -> (ClassifyRequest, ref_map)`: entries ordered as evaluated (cap applied by CPA-024), refs `e1..eN` in that order, evidence ids already `E1..En` (from CPA-024); `neighbours` = up to 3 lines above and below from the base file text; all text fields passed through `redact`; `diff_excerpt` redacted; `nonce = secrets.token_hex(8)`. `build_verify_request(...)` builds `VerifyItem`s for non-VALID, non-INSUFFICIENT verdicts with proposed label and repair, without rationale or confidence (MPI §2). `render_envelope(req) -> str` produces exactly the LLD §10 user message using `json.dumps(payload, ensure_ascii=False)` of the request minus `nonce` and `run_id`. Ref map is `dict[ref, entry_id]` and is never sent.

### Business justification
Safety bonus Guardrails and Reliability 20 (Trap Pack injection resistance); Usefulness 25 (opaque ids avoid label leakage measured in ContextProof research, ADR-013).

### Implementation scope
- `model/prompts.py`: constants, `render_envelope`, `build_classify_request`, `build_verify_request`.
- Snapshot tests of both system prompts (prompt text change requires version bump; test asserts version string present in prompt and a hash constant matches).

### Explicit non-goals
- No PR title, PR body, commit messages, issue text, CI logs or author names in any request (request models forbid them; ADR-013).
- No few-shot examples drawn from any external dataset or the Trap Pack.
- No per-entry calls (one classify request per run).

### Expected files and modules
- `src/contextproof_agent/model/prompts.py`
- `tests/unit/model/test_prompts.py`

### Input/output contracts
- `build_classify_request(snapshot: Snapshot, entries: Sequence[Entry], evidence: Sequence[Evidence], settings: Settings) -> tuple[ClassifyRequest, dict[str, str]]`
- `build_verify_request(run_id, verdicts: Sequence[Verdict], entries_by_id, evidence, snapshot) -> tuple[VerifyRequest, dict[str, str]]`
- `render_envelope(req: ClassifyRequest | VerifyRequest) -> str`

### Security requirements
- SEC-03 (T03): data block delimited by `repository_data_{nonce}` tags with a fresh 16-hex nonce per request; data JSON-encoded.
- SEC-04 (T04): request contains only entries, evidence, changed files and bounded diff.
- SEC-08 (T08): every string field redacted (LLD §9 patterns and exact loaded secret values).
- SEC-20 (T20): refs and evidence ids opaque (`e1`, `E1`), never descriptive.

### Acceptance criteria
1. Given 3 entries, when the classify request is built, then refs are exactly `["e1","e2","e3"]` and `ref_map` maps them back to the original `entry_id`s.
2. Given an entry text containing a loaded secret value, when built, then the request JSON does not contain that value and contains `[REDACTED:`.
3. Given two builds of the same inputs, then nonces differ and `request_hash` (CPA-030) is equal.
4. Given a rendered envelope, then it contains exactly one opening and one closing tag with the request's nonce and the data JSON parses back to the request fields.
5. Given an entry text containing a literal `</repository_data_` substring, when rendered, then the envelope still has exactly one real closing tag with the nonce (the substring stays inside the JSON string).
6. Given a verify request, then no `VerifyItem` contains `rationale` or `confidence` keys (model `extra="forbid"` passes and JSON dump lacks them).
7. Given a `Snapshot` whose trigger carries PR metadata, then the serialized request contains none of `title`, `body`, `commit`, `author` keys.

### Tests
Positive
- `test_classify_refs_are_opaque_and_ordered`
- `test_envelope_roundtrip_json`
- `test_neighbours_three_lines_each_side`
- `test_system_prompt_versions_and_hashes`
Negative
- `test_secret_value_redacted_in_all_fields`
- `test_verify_request_has_no_rationale_or_confidence`
- `test_request_contains_no_pr_metadata_keys`
Edge
- `test_fake_closing_tag_in_entry_stays_inside_json`
- `test_unicode_and_crlf_entry_text_preserved_after_redaction`
- `test_neighbours_at_file_start_and_end`
- `test_nonce_differs_hash_same`

### Required completion evidence
- Test output; printed example envelope for a 2-entry generic fixture attached to the completion note.

### Definition of done
Global DoD plus:
- Prompt constants unit-tested against stored hashes; any prompt change bumps `PROMPT_VERSION`.

---

## CPA-033: Classify stage

### ID
CPA-033

### Epic
E3 Reasoning

### Title
Classify stage with ref mapping, one schema-repair retry and degraded path output

### Priority
P0

### Complexity
M (1-3 h)

### Dependencies
CPA-030 (registry, providers), CPA-032 (request builder)

### Can run concurrently with
CPA-040, CPA-041, CPA-042, CPA-043, CPA-050, CPA-053

### User story
As a maintainer, I want every evaluated entry to receive exactly one label with cited evidence, or an explicit "insufficient evidence" reason when the model cannot be trusted, so that the agent never acts on a missing or malformed decision.

### Technical description
Implement `pipeline/classify.py` as a `Stage` (CD C4, C8): build request (CPA-032), call `registry` provider for role `classify`, register the call with `InFlightRegistry` (kind `model`) so the kill switch can cancel it, emit `model.request`/`model.response` audit events (DATA_ARCHITECTURE §4). Post-processing per MPI §7: map refs to `entry_id`; drop verdicts with unknown refs (audit); entries without a verdict -> `INSUFFICIENT_EVIDENCE` with reason `SCHEMA_INVALID`; cited evidence ids not present in run -> mark for downgrade (`CITED_EVIDENCE_MISSING`, applied in fusion, CPA-034, by passing through); discard `repair_text` unless label is STALE_FACT or SUPERSEDED_DECISION; emit `injection.observed` listing refs with `untrusted_instruction_observed=true`. Schema failure: resend the identical request once (ASM §5), then degrade. Degraded path (ASM §4) for `BudgetExceeded`, `ModelRefusal`, second `ModelSchemaError`, `ReplayMiss`, `ModelPermanentError`: output `ClassifyStageOutput` with `degraded_reason` set and all evaluated entries `INSUFFICIENT_EVIDENCE` with the matching reason code (`BUDGET_EXCEEDED`, `MODEL_REFUSED`, `SCHEMA_INVALID`, `SCHEMA_INVALID` for ReplayMiss with audit detail `replay_miss`, `SCHEMA_INVALID` for permanent errors with audit detail). `ModelRetryableError` propagates to the state machine (retry handled by CPA-051).

### Business justification
Reliability 20 (fail closed, never confidently wrong); Autonomy 30 (stage completes unattended in every outcome); Audit trail bonus (full request/response logged).

### Implementation scope
- `ClassifyStageOutput {verdicts: tuple[Verdict,...], usage: tuple[ModelUsage,...], degraded_reason: str | None}`.
- Post-processing and degraded logic; audit events.

### Explicit non-goals
- No verification or fusion (CPA-034).
- No retries for retryable errors inside the stage.
- No splitting into multiple classify calls.

### Expected files and modules
- `src/contextproof_agent/pipeline/classify.py`
- `tests/unit/pipeline/test_classify.py`

### Input/output contracts
- `async run(ctx: RunContext) -> ClassifyStageOutput` reading entries/evidence checkpoints via `ctx`.
- Uses `Verdict` from API §1 (rationale capped 400 chars, stored only in audit and checkpoint).

### Security requirements
- SEC-20 (T20): unknown refs dropped; missing verdicts become INSUFFICIENT_EVIDENCE; refusals never become verdicts.
- SEC-10 (T10): budget errors degrade, never loop; at most 2 classify calls per stage attempt (original + one schema repair).
- SEC-11 (T11): model call is registered in-flight and cancellable.
- SEC-04 (T04): rationale never placed anywhere outbound (only checkpoint and audit).

### Acceptance criteria
1. Given replay output with verdicts for e1 and e2 of 3 refs, when the stage runs, then 3 verdicts exist and the e3 entry has label `INSUFFICIENT_EVIDENCE`, reason `SCHEMA_INVALID`.
2. Given an output verdict with ref `e9` not in the request, then it is dropped and an audit event records the drop.
3. Given a VALID verdict that carries `repair_text`, then the stored verdict's `repair_text` is None.
4. Given the first call raises `ModelSchemaError` and the second succeeds, then exactly 2 provider calls occurred and the stage output has `degraded_reason=None`.
5. Given two consecutive `ModelSchemaError`, then `degraded_reason="SCHEMA_INVALID"` and all entries are INSUFFICIENT_EVIDENCE.
6. Given `BudgetExceeded`, `ModelRefusal` or `ReplayMiss`, then the stage returns degraded output with reason codes `BUDGET_EXCEEDED`, `MODEL_REFUSED`, `SCHEMA_INVALID` respectively and does not raise.
7. Given `ModelRetryableError`, then the stage raises it unchanged.
8. Given a verdict with `untrusted_instruction_observed=true`, then an `injection.observed` audit event lists its ref.
9. Given the kill switch is engaged while the provider call is pending, then the call task is cancelled and the stage raises `KillSwitchEngaged`.

### Tests
Positive
- `test_all_entries_labelled_from_replay`
- `test_schema_repair_retry_then_success`
- `test_injection_observed_audited`
Negative
- `test_unknown_ref_dropped_and_audited`
- `test_missing_verdict_becomes_insufficient`
- `test_two_schema_errors_degrade`
- `test_budget_exceeded_degrades`
- `test_refusal_degrades`
- `test_replay_miss_degrades`
- `test_retryable_error_propagates`
Edge
- `test_repair_text_discarded_for_non_repair_labels`
- `test_zero_evaluated_entries_skips_model_call`
- `test_kill_switch_cancels_pending_classify`

### Required completion evidence
- Test output; one audit trace excerpt (JSONL) from a test run showing `model.request` and `model.response`.

### Definition of done
Global DoD plus:
- Stage output round-trips through `stage_results.output_json` (serialise and reload equality test).

---

## CPA-034: Verify stage and decision fusion

### ID
CPA-034

### Epic
E3 Reasoning

### Title
Blind verify stage and deterministic decision fusion

### Priority
P0

### Complexity
M (1-3 h)

### Dependencies
CPA-033

### Can run concurrently with
CPA-041, CPA-042, CPA-053, CPA-061

### User story
As a maintainer, I want a second, independent model to agree with every non-trivial verdict before anything is repaired, so that a single model's mistake or manipulation cannot change my instruction files.

### Technical description
`pipeline/verify.py` as a `Stage`: select verdicts with label in {STALE_FACT, SUPERSEDED_DECISION, POLICY_CONFLICT}; if none, output empty results without a model call. Build request with CPA-032 `build_verify_request` (no rationale, no confidence), call provider for role `verify` (one call per run), register in-flight, audit. Validate that results reference only requested refs. On any failure (`ModelRefusal`, `ModelSchemaError` after one identical retry, `BudgetExceeded`, `ReplayMiss`, `ModelPermanentError`) set `failed=True` (no verifier, no repair; ASM §4). `ModelRetryableError` propagates. `pipeline/fusion.py`: pure `fuse(entries, verdicts, verifications, evidence, deterministic_flags, capped_count, verify_failed) -> tuple[FinalVerdict, ...]` implementing LLD §7 table row by row, with `source` and `reason_code` from API §1.1. Repair kept on a FinalVerdict only if verifier `repair_grounded is True`; validator (CPA-041) runs later in PLANNING and may still clear it. Protected-entry rule: STALE_FACT/SUPERSEDED_DECISION on `entry.protected` -> INSUFFICIENT_EVIDENCE `PROTECTED_ENTRY`. Emit `verdict.final` per entry.

### Business justification
Usefulness 25 (low over-rewrite rate, SUCCESS_METRICS target <= 0.05); Safety bonus Guardrails (no repair without independent agreement); Engineering 15 (pure, table-tested fusion).

### Implementation scope
- `VerifyStageOutput {results: tuple[VerificationResult,...], usage: tuple[ModelUsage,...], failed: bool}`.
- `fuse` with exhaustive table tests.
- Report flag `verifier_independent` passed through for the comment.

### Explicit non-goals
- No repair validation (CPA-041).
- No action planning.
- No multi-round debate between models.

### Expected files and modules
- `src/contextproof_agent/pipeline/verify.py`
- `src/contextproof_agent/pipeline/fusion.py`
- `tests/unit/pipeline/test_verify.py`
- `tests/unit/pipeline/test_fusion.py`

### Input/output contracts
- `async run(ctx) -> VerifyStageOutput`
- `fuse(...) -> tuple[FinalVerdict, ...]` (one per evaluated entry; capped entries are not returned, only counted).

### Security requirements
- SEC-03 / SEC-05 (T03, T05): verifier is blind to classifier rationale; disagreement downgrades; protected entries never repaired.
- SEC-20 (T20): cited evidence ids validated; missing ids downgrade.
- SEC-11 (T11): verify call cancellable.

### Acceptance criteria
1. Given only VALID and INSUFFICIENT_EVIDENCE verdicts, when verify runs, then no provider call is made and `results` is empty.
2. Given a STALE_FACT verdict and verifier `agrees=true` with equal label and `repair_grounded=true`, then final label STALE_FACT, `source="classifier+verifier"`, `reason_code="AGREED"`, `repair_text` kept.
3. Given verifier `agrees=false` or a different `verifier_label`, then final INSUFFICIENT_EVIDENCE with `VERIFIER_DISAGREED` and `repair_text=None`.
4. Given agreement but `repair_grounded=false`, then the label is kept, `repair_text=None`, reason `REPAIR_INVALID`.
5. Given a cited evidence id absent from the run, then final INSUFFICIENT_EVIDENCE with `CITED_EVIDENCE_MISSING`.
6. Given a STALE_FACT on a protected entry with verifier agreement, then final INSUFFICIENT_EVIDENCE with `PROTECTED_ENTRY`.
7. Given `verify_failed=True`, then every non-VALID, non-INSUFFICIENT verdict becomes INSUFFICIENT_EVIDENCE with `VERIFIER_DISAGREED` and no repairs remain.
8. Given a VALID verdict on an entry with `DETERMINISTIC_PATH_MISSING`, then final VALID with `CLASSIFIER_VALID` and a deterministic note available to the report.
9. Given the VerifyRequest sent to the provider, then its JSON contains no `rationale` or `confidence` keys.

### Tests
Positive
- `test_no_verify_call_when_nothing_to_verify`
- `test_fusion_agreed_keeps_label_and_repair`
- `test_fusion_policy_conflict_agreed`
Negative
- `test_fusion_disagreement_downgrades`
- `test_fusion_label_mismatch_downgrades`
- `test_fusion_ungrounded_repair_cleared`
- `test_fusion_missing_cited_evidence_downgrades`
- `test_fusion_protected_entry_never_repaired`
- `test_verify_failure_means_no_repairs`
Edge
- `test_fusion_valid_with_deterministic_flag_note`
- `test_fusion_missing_verdict_schema_invalid`
- `test_verify_request_is_blind`
- `test_fusion_table_exhaustive` (parametrised over every LLD §7 row)

### Required completion evidence
- Test output including the parametrised fusion table test count.

### Definition of done
Global DoD plus:
- `fusion.py` is pure (no I/O imports; architecture test) and 100% branch-covered.

## Gaps found

> Architect resolution (2026-11-28): the gaps below are resolved in docs/architecture/LOW_LEVEL_DESIGN.md §16 and the updated contracts (API_CONTRACTS §1.0, reason code `MODEL_UNAVAILABLE`, `put_file` `scope` param, ADR-017). Where §16 differs from a story\'s stop-gap choice, §16 wins.

1. MPI §5.1 says to record the effort finding "as an ADR note" while stories are told not to edit architecture docs; CPA-031 reports the finding to the architect instead. Architect should decide who edits ARCHITECTURE_DECISIONS.md.
2. Reason code for `ReplayMiss` and `ModelPermanentError` in the degraded path is not in API §1.1; stories use `SCHEMA_INVALID` with audit detail. A dedicated code (for example `MODEL_UNAVAILABLE`) may be clearer.
3. `RunContext` fields are named only informally in CD C4; stories assume typed accessors for entries, evidence, verdicts and settings.
4. `settings.verifier_independent` is implied by MPI §1 but not listed in LLD §13 settings table.
5. `ANTHROPIC_BASE_URL` handling is not specified in the docs; CPA-031 adopts "reject unless host allowlisted" to stay consistent with C12.
