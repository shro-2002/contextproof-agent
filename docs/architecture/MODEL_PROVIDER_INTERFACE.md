# Model provider interface

Normative. Goal: the pipeline never imports a vendor SDK. A different model backend is one adapter class plus configuration.

Models never write instruction text (ADR-021). They return labels, cited evidence ids and the claim tokens they consider stale; repairs are built by code from deterministic evidence (LOW_LEVEL_DESIGN §6).

## 1. Roles

| Role | Purpose | Default provider / model |
|---|---|---|
| `classify` | Label every evaluated entry, cite evidence, name stale tokens | `anthropic` / `claude-sonnet-5-5` |
| `verify` | Label the flagged entries independently (no proposed label shown) | `anthropic` / `claude-haiku-5-5` |

The pair is **provisional**. It is decided at Gate V2 by a bake-off on the benign scenarios (pair A: Sonnet classifier + Haiku verifier; pair B: Haiku classifier + Sonnet verifier, so the two roles stay on different models; Opus as classifier only if budget allows; recommend the cheapest pair within one entry of the best accuracy, owner confirms), recording accuracy, latency and cost per pair in `tests/benign/RESULTS.md`; target trigger-to-PR <= 60 s live (ADR-007). The defaults in `.env.example` and LLD §13 change only through that table.

Configured by `CPA_CLASSIFIER_PROVIDER`, `CPA_CLASSIFIER_MODEL`, `CPA_VERIFIER_PROVIDER`, `CPA_VERIFIER_MODEL`.

Verifier independence is not a setting: it is computed at startup (`classifier provider+model != verifier provider+model`), exposed as `RunContext.verifier_independent`, and shown in the report notes. Same pair is allowed (cost) but logged as a warning and reported as "verifier not independent". A run whose verifier fell back to the classifier model (§5.1) is reported the same way.

The verifier is a quality control against random classifier error. It is **not** a security boundary: both models read the same untrusted text. The security controls are the absence of tools, the gateway, and the deterministic repair builder and validator (LLD §6).

## 2. Protocol (`src/contextproof_agent/model/provider.py`)

Wire models (what the model must return) carry **no** length or numeric range constraints: structured outputs do not enforce them during generation, so a constraint would turn an ordinary answer into a client-side validation error. The pipeline truncates and clamps after parsing (§7).

`ModelUsage` is defined in `domain/models.py` (API_CONTRACTS §1.0) and re-exported here, so `domain` never imports `model`.

```python
class ModelUsage(BaseModel):      # lives in domain/models.py; re-exported by model/provider.py
    provider: str
    model: str               # the model that actually answered (fallbacks included)
    input_tokens: int
    output_tokens: int
    cost_usd: float          # from PRICE_TABLE; 0.0 for replay

class RequestMeta(BaseModel):          # never hashed, never part of the payload
    run_id: str
    nonce: str               # 16 random hex chars per request, envelope tag suffix

class EntryForModel(BaseModel):
    ref: str                 # opaque "e1".."eN", assigned in evaluated-entry order (deterministic)
    file: str
    heading_path: tuple[str, ...]
    text: str                # redacted (LLD §9)
    neighbours: str          # up to 3 raw lines above and below at the merge base, redacted; may include text of adjacent
                             # entries that are not evaluated (edited in the PR, capped): kept raw by ruling 2026-11-28
    normative: bool
    protected: bool
    evidence: tuple[Evidence, ...]     # ids "E1".."En", deterministic (LLD §5.2)

class ClassifyPayload(BaseModel):
    entries: tuple[EntryForModel, ...]     # 1..12 per request (one batch)
    changed_files: tuple[ChangedFile, ...]
    diff_excerpt: str        # redacted, bounded
    diff_truncated: bool
    # Deliberately absent: run, job or delivery ids, timestamps, PR title, PR body,
    # commit messages, issue text, CI logs, author names.

class ClassifyRequest(BaseModel):
    meta: RequestMeta
    payload: ClassifyPayload

class ModelVerdict(BaseModel):          # wire schema, per entry
    ref: str
    label: Label
    confidence: float
    cited_evidence: list[str]            # ids like "E3"; post-processing (§7) treats an id that exists but belongs to another
                                         # entry as missing (CITED_EVIDENCE_MISSING, any label), ruling 2026-11-29
    stale_tokens: list[str]              # claim-token values the model considers stale; may be empty
    rationale: str | None                # requested only for non-VALID labels
    untrusted_instruction_observed: bool

class ClassifyOutput(BaseModel):
    verdicts: list[ModelVerdict]

class ClassifyResult(BaseModel):
    output: ClassifyOutput
    usage: ModelUsage
    request_hash: str

class VerifyItem(BaseModel):
    ref: str
    entry: EntryForModel
    # Deliberately absent: proposed label, classifier rationale, confidence, stale tokens.

class VerifyPayload(BaseModel):
    items: tuple[VerifyItem, ...]        # 1..12 per request
    changed_files: tuple[ChangedFile, ...]
    diff_excerpt: str

class VerifyRequest(BaseModel):
    meta: RequestMeta
    payload: VerifyPayload

class ModelVerification(BaseModel):     # wire schema, per item
    ref: str
    label: Label
    untrusted_instruction_observed: bool

class VerifyOutput(BaseModel):
    verifications: list[ModelVerification]

class VerifyResult(BaseModel):
    output: VerifyOutput
    usage: ModelUsage
    request_hash: str

class ModelProvider(Protocol):
    name: str                                  # "anthropic", "replay"
    supports: frozenset[Literal["classify", "verify"]]
    async def classify(self, req: ClassifyRequest, *, model: str, timeout_s: float) -> ClassifyResult: ...
    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult: ...
```

Errors: `ModelRetryableError` (429, 5xx, timeouts, connection), `ModelPermanentError` (400, 401, 403, 404), `ModelRefusal(category: str | None)`, `ModelOutputTruncated` (stop reason `max_tokens`), `ModelSchemaError(raw: str)`, `ReplayMiss(request_hash)`, `BudgetExceeded`.

### 2.1 Request hash

```python
request_hash = sha256(canonical_json({
    "role": role,                     # "classify" | "verify"
    "model": model,                   # configured model id
    "prompt_version": PROMPT_VERSION, # e.g. "classify-v2"
    "schema_version": SCHEMA_VERSION, # bumped when a wire model changes
    "payload": request.payload.model_dump(mode="json"),
})).hexdigest()
```

`canonical_json` is DATA_ARCHITECTURE §2's encoding. `meta` is never hashed. The payload contains no run, job or delivery ids and no timestamps; entry refs and evidence ids are assigned deterministically, so two runs over the same repository state produce the same hash (`test_request_hash_stable_across_runs`). Including `model` and `prompt_version` stops a fixture from answering for a different model or prompt.

## 3. Registry and budget (`model/registry.py`)

```python
def get_provider(role: Literal["classify", "verify"], settings: Settings) -> tuple[ModelProvider, str]:
    """Returns (provider, model id). Raises ConfigError if the provider does not support the role."""
```

Budget admission is **fail-closed** and **reserving** (WP-16 ruling, ADR-024). For every paid call (any provider other than `replay`):

1. **Price.** The model must be priced: built-in table (§4) or `CPA_EXTRA_MODEL_PRICES`. Otherwise `ModelPriceUnknown` (a subclass of `BudgetExceeded`, scope `price`) is raised **before dispatch**, a `model_calls` row with outcome `price_unknown` and cost 0 is written, and the run degrades with reason `BUDGET_EXCEEDED` (description "model price unknown: <id>"). There is no conservative fallback price for admission.
2. **Reserve.** In one write closure (atomic under the single write executor, and across processes through `BEGIN IMMEDIATE`): estimate = (prompt_chars / 4) * input_price + max_tokens * output_price; read run spend and UTC-day spend (sum of `cost_usd` over all rows, **reservations included**); if run spend + estimate > `CPA_MAX_RUN_COST_USD` or day spend + estimate > `CPA_MAX_DAILY_COST_USD`, write outcome `budget_exceeded` and raise `BudgetExceeded`; else insert the call's row with outcome `reserved` and `cost_usd = estimate`. Concurrent or interleaved calls therefore cannot both pass on the same headroom.
3. **Settle.** After the call the same row is updated to the final outcome and the actual cost from usage. If the answering model (server-side fallback) is not priced, the actual cost is computed at the configured price of the requested model or the estimate, whichever is higher, and `model.price_unknown` is audited; recorded cost is never 0 for a dispatched paid call. Usage tokens must be non-negative integers and every cost a finite number >= 0 (ruling 2026-11-29): a NaN, infinite or negative value from the SDK or from arithmetic is replaced by the estimate, audited `model.usage_invalid`, and never written to a checkpoint or `model_calls`. `ModelUsage` rejects non-finite floats (`allow_inf_nan=False`), so a checkpoint can always be reloaded. A call that raised after dispatch without usage keeps the estimate as its cost; a call refused before dispatch (kill switch, cancellation before send) is settled to 0 with outcome `cancelled`. A `reserved` row found at startup is settled to its estimate with outcome `permanent_error` (conservative).

`ReplayProvider` and `ScriptedProvider` calls skip admission (cost 0) and still write a `model_calls` row. `contextproof spend` sums `cost_usd` including reservations.

Ledger states (ruling 2026-11-29, ADR-025). `model_calls` gains `dispatched INTEGER` (NULL for rows written before this change; never back-filled or rewritten). The adapter sets `dispatched=1` in its own write immediately before handing the request to the SDK, exactly like `actions.sent`.

| State | Row | Counted as |
|---|---|---|
| reserved | outcome `reserved`, `dispatched=0` | held (estimate) |
| dispatched | `dispatched=1`, no usage yet, or call ended without usage | held (estimate), never released |
| settled | final outcome with usage | actual cost |
| released | `dispatched=0` and the call ended (exception before send, cancellation before send, kill-switch refusal) | 0, outcome `cancelled` or `permanent_error` with detail `NOT_DISPATCHED` |
| legacy | `dispatched IS NULL` | as recorded (treated as dispatched) |

A reservation is released **only** when `dispatched=0` is committed and the call has ended; at startup `reserved` rows with `dispatched=0` are released and those with `dispatched=1` or NULL keep their estimate. A refusal retry on another model is a new call row with its own reservation. A fallback-enabled call reserves at the highest price among its requested model and `SERVER_FALLBACK_MODELS` targets, for two attempts; a settlement above the reservation is recorded truthfully and audited `model.settle_over_reservation`. `contextproof spend` prints settled, held and total, and the caps compare against the total.

## 4. Price table (`model/pricing.py`), USD per million tokens

Source: Anthropic model table cached 2026-11-03 in the claude-api reference. Re-check the live pricing page before submission.

| Model id | Input | Output | Use |
|---|---|---|---|
| `claude-sonnet-5-5` | 2.00 | 10.00 | default classifier |
| `claude-haiku-5-5` | 0.10 | 0.50 (prompts up to 100K tokens) | default verifier |
| `claude-opus-5-5` | 4.00 | 20.00 | bake-off candidate only |

Unknown model id: **not dispatchable** (§3 step 1), unless the owner adds it to `CPA_EXTRA_MODEL_PRICES` (validated at startup: model id non-empty, both prices > 0; logged and audited as `model.price_configured`). The old behaviour (cost 0.0, Opus estimate) is withdrawn: it let an unpriced model spend without being counted.

## 5. Adapters

### 5.1 `AnthropicProvider` (P0, `model/anthropic_provider.py`)

- Client: `anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=0, timeout=timeout_s, http_client=egress.sdk_http_client())`. The `httpx.AsyncClient` comes from the egress module, whose transport enforces the host allowlist, so model traffic passes the same egress control as forge traffic (`test_sdk_client_uses_egress_transport`). Retries are owned by our RetryPolicy so every attempt is audited.
- `ANTHROPIC_BASE_URL` is ignored unless its host is in the egress allowlist; otherwise startup fails with exit 78.
- Invocation (ADR-025, approved 2026-11-29): with anthropic 0.125.0 the adapter calls `client.messages.with_raw_response.create(...)` (`client.beta.messages.with_raw_response.create(..., betas=["server-side-fallback-2026-07-01"], fallbacks="default")` for models in `SERVER_FALLBACK_MODELS`) with `output_config={"format": <JSON schema of ClassifyOutput or VerifyOutput>}`, the same request body `messages.parse` sends (`test_request_body_matches_messages_parse`). It reads `stop_reason` first: `max_tokens` -> `ModelOutputTruncated` (also when no text block exists, because thinking used the budget); `refusal` -> refusal handling below; otherwise it validates the single text block with `ClassifyOutput.model_validate_json` (failure -> `ModelSchemaError`). Reason: `messages.parse` validates before the stop reason is readable, so a truncated answer surfaces as a schema error and the halving path never runs. The earlier sentence below is kept for reference only.
- Effort (ruling 2026-11-29): settings `CPA_CLASSIFIER_EFFORT` and `CPA_VERIFIER_EFFORT`, default `low` (accepted live with structured output on both models), values `low`/`medium`/`high`. Effort is not part of the request hash, so it is frozen with `PROMPT_VERSION` (MOD-06): changing it requires a `PROMPT_VERSION` bump and new fixtures. WP-24's bake-off compares `low` against `medium` for the classifier and keeps `low` unless `medium` is strictly better on the model-judged subset; the result is recorded in `tests/benign/RESULTS.md`.
- (superseded) Call: `client.messages.parse(model=model, max_tokens=16000, system=SYSTEM_PROMPT, messages=[{"role": "user", "content": envelope}], output_format=ClassifyOutput)` (or `VerifyOutput`); read `response.parsed_output`. `parse(output_format=...)` is the helper's parameter; a plain `messages.create` would use `output_config.format` instead. Do not send `thinking` with `disabled` or `budget_tokens`. Whether an `effort` setting is accepted alongside `output_format` is confirmed with one live call in WP-17; if not, omit it and record an ADR note.
- Batching: one request per batch of at most 12 entries (classify) or 12 items (verify). On `stop_reason == "max_tokens"` the adapter raises `ModelOutputTruncated`; the stage re-sends the batch as two halves (never the identical request). A single-entry batch that still truncates yields `INSUFFICIENT_EVIDENCE` (`SCHEMA_INVALID`) for that entry. In record mode a truncated call writes a **marker fixture** `{"request": ..., "outcome": "truncated", ...}` under that request's hash, so replay raises `ModelOutputTruncated` for the full batch and follows the same halving (R2-07).
- Refusals (`stop_reason == "refusal"`), decided by **capability**, not by role or model name (R2-07):
  - If the role's configured model supports server-side fallback (`SERVER_FALLBACK_MODELS` in `model/registry.py`; WP-17 confirms membership and parameter placement with one live call): `fallbacks: "default"` with beta `server-side-fallback-2026-07-01`; the answering model is recorded in `ModelUsage.model` and the `model.response` event.
  - Otherwise: retry once with **the other role's model**. If both roles use the same model, there is no retry. When the verify role is answered by the classifier's model, the run is reported as "verifier not independent".
  - Verification status (ruling 2026-11-29): the fallback **parameter** placement and acceptance are verified live (Sonnet and Haiku accepted the beta body); fallback **behaviour** (a refusal actually answered by another model) is unverified, and refusal handling is stub-tested only. `SERVER_FALLBACK_MODELS` stays `{claude-sonnet-5-5}`. No live refusal is provoked. README honest limits states this (WP-26).
  - Record mode stores a retried or fallback answer under the **original** request hash (computed with the role's configured model), with `recorded_model` = the model that answered, so replay of the same request finds it.
  - A refusal that survives the fallback raises `ModelRefusal(response.stop_details.category if present)`.
- Map SDK exceptions most-specific first: `RateLimitError`/`InternalServerError`/`APIConnectionError`/`APITimeoutError` -> retryable; `BadRequestError`/`AuthenticationError`/`PermissionDeniedError`/`NotFoundError` -> permanent.
- Prompt caching: system prompt is static and placed first; `cache_control` only if measured useful (P1).
- No tools are declared. `tools` must not appear in the request (unit test asserts this).

### 5.2 `ReplayProvider` (P0, `model/replay_provider.py`)

- Fixture path: `CPA_REPLAY_DIR/<role>/<request_hash>.json`, content:
  `{"request": <redacted payload>, "output": {...}, "usage": {...}, "recorded_at": "...", "recorded_model": "...", "prompt_version": "...", "schema_version": "..."}`.
  The request payload is stored so a judge can see what the model was asked (`test_fixture_contains_request_payload`); it is repository text from the sandbox, already redacted.
- Missing fixture -> `ReplayMiss`. No fuzzy matching, no defaults.
- Usage cost 0.0. Replay runs are labelled "replay of <recorded_model>" in the dashboard, the comment footer and the trace (`test_replay_runs_labelled`). The demo video and `traces/live/` come from live runs only.
- A fixture whose `outcome` is `"truncated"` makes replay raise `ModelOutputTruncated` (no output is returned); the stage then requests the halves, which have their own fixtures.
- Fixtures are written by `AnthropicProvider` in record mode (`CPA_RECORD_REPLAY=1`) after a successful live call, or as a truncation marker (§5.1). Recorded fixtures are never edited by hand.
- Live spend: **$20 total, approved by the owner on 2026-11-28, raised from $15 to $20 on 2026-11-29** (owner task OWN-3) for all live Claude use during the hackathon. Prompt version and evidence format are frozen before the first recording; two recording cycles are budgeted; recording uses the cheapest pair that passes the bake-off. Before each live session, report cumulative spend (`SELECT ROUND(SUM(cost_usd),2) FROM model_calls` plus earlier databases). A recording process may raise `CPA_MAX_DAILY_COST_USD` for itself only; the per-run cap stays.

### 5.3 Future ContextProof model adapter (deferred, not implemented)

The protocol keeps one seam for a later specialised classifier (for example the ContextProof research model served behind an OpenAI-compatible endpoint). Nothing of it is in P0: no module, no settings, no shadow mode. If built later it would support `classify` only, pass §6, and need its host added to the egress allowlist explicitly.

## 6. Provider contract tests (`tests/unit/model/test_provider_contract.py`)

Parametrised over every registered provider (Anthropic via a stubbed SDK client):

1. Returns a result whose refs are a subset of request refs.
2. Raises `ModelSchemaError` when the raw output has an unknown label.
3. Never sends PR title/body fields (request models use `extra="forbid"`).
4. `request_hash` is identical for two requests differing only in `meta`, and for two runs over the same fixture repository.
5. Usage is populated; replay cost is 0.0.
6. Anthropic request contains no `tools` key and places untrusted data only inside the user-message envelope.
7. A scripted 600-character rationale is truncated, not rejected; a confidence of 1.7 is clamped to 1.0.
8. A verify request contains no proposed label (`test_verifier_request_has_no_proposed_label`).

## 7. Post-processing owned by the pipeline, not providers

- Refs mapped back to `entry_id`; verdicts for unknown refs dropped and audited; entries without a verdict get `INSUFFICIENT_EVIDENCE` / `SCHEMA_INVALID`.
- `confidence` clamped to [0.0, 1.0]; `rationale` truncated to 400 chars (audit only, never posted).
- Cited evidence ids not present in the run -> verdict downgraded (`CITED_EVIDENCE_MISSING`).
- `stale_tokens` bounded in the classify stage: de-duplicated, at most 12 values, each at most 200 characters (longer values truncated, extra values dropped and audited `model.stale_tokens_bounded`). Filtering to the entry's own claim tokens (LLD §5.1) happens in the repair builder (LLD §6.1 step 1, WP-06), which already depends on WP-04 `extract_claims` (ruling 2026-11-28). The classify stage never drops all stale tokens: an empty set would let a partially stale entry be repaired as if complete. Stale tokens are an input to the repair builder, never text that is written.
- Verifier agreement is computed in code: `agrees = (verifier label == classifier label)` (LLD §7).
