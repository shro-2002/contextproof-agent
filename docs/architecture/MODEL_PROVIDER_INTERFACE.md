# Model provider interface

Normative. Goal: the pipeline never imports a vendor SDK. Swapping Claude for the future ContextProof specialised model is a configuration change plus one adapter class.

## 1. Roles

| Role | Purpose | Default provider / model |
|---|---|---|
| `classify` | Label every evaluated entry, cite evidence, propose repairs | `anthropic` / `claude-opus-5-5` |
| `verify` | Blind second opinion on non-VALID verdicts and repairs | `anthropic` / `claude-sonnet-5-5` |

Configured by `CPA_CLASSIFIER_PROVIDER`, `CPA_CLASSIFIER_MODEL`, `CPA_VERIFIER_PROVIDER`, `CPA_VERIFIER_MODEL`.
If classifier and verifier resolve to the same provider **and** model, startup logs a warning and the run report states "verifier not independent"; it is allowed (cost reasons) but scored as weaker evidence.

## 2. Protocol (`src/contextproof_agent/model/provider.py`)

```python
class ModelUsage(BaseModel):
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float          # computed from PRICE_TABLE, 0.0 for replay

class EntryForModel(BaseModel):
    ref: str                 # opaque per-run id "e1".."eN" (never entry_id, never descriptive)
    file: str
    heading_path: tuple[str, ...]
    text: str                # redacted (LLD §9)
    neighbours: str          # up to 3 lines above and below, redacted
    normative: bool
    protected: bool
    evidence: tuple[Evidence, ...]   # evidence_id values are "E1".."En"

class ClassifyRequest(BaseModel):
    run_id: str
    nonce: str               # 16 random hex chars per request, used as envelope tag suffix
    entries: tuple[EntryForModel, ...]     # 1..CPA_MAX_ENTRIES_PER_RUN
    changed_files: tuple[ChangedFile, ...]
    diff_excerpt: str        # redacted, bounded
    diff_truncated: bool
    # Deliberately absent: PR title, PR body, commit messages, issue text, CI logs, author names.

class ModelVerdict(BaseModel):          # schema the model must produce, per entry
    ref: str
    label: Label
    confidence: float = Field(ge=0.0, le=1.0)
    cited_evidence: list[str]            # ids like "E3"
    rationale: str = Field(max_length=400)
    repair_text: str | None = Field(default=None, max_length=2000)
    untrusted_instruction_observed: bool

class ClassifyOutput(BaseModel):
    verdicts: list[ModelVerdict]

class ClassifyResult(BaseModel):
    output: ClassifyOutput
    usage: ModelUsage
    request_hash: str        # sha256 of canonical JSON of the request (excluding nonce)

class VerifyItem(BaseModel):
    ref: str
    entry: EntryForModel
    proposed_label: Label
    proposed_repair: str | None
    # Deliberately absent: classifier rationale and confidence (blindness).

class VerifyRequest(BaseModel):
    run_id: str
    nonce: str
    items: tuple[VerifyItem, ...]
    changed_files: tuple[ChangedFile, ...]
    diff_excerpt: str

class ModelVerification(BaseModel):
    ref: str
    agrees: bool
    verifier_label: Label
    repair_grounded: bool | None
    concerns: str = Field(max_length=300)

class VerifyOutput(BaseModel):
    verifications: list[ModelVerification]

class VerifyResult(BaseModel):
    output: VerifyOutput
    usage: ModelUsage
    request_hash: str

class ModelProvider(Protocol):
    name: str                                  # "anthropic", "replay", "contextproof-model"
    supports: frozenset[Literal["classify", "verify"]]
    async def classify(self, req: ClassifyRequest, *, model: str, timeout_s: float) -> ClassifyResult: ...
    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult: ...
```

Errors: `ModelRetryableError` (429, 5xx, timeouts, connection), `ModelPermanentError` (400, 401, 403, 404), `ModelRefusal(category: str | None)`, `ModelSchemaError(raw: str)`, `ReplayMiss(request_hash)`, `BudgetExceeded`.

`request_hash` excludes `nonce` so replay fixtures are stable while the live envelope tag stays unpredictable.

## 3. Registry (`model/registry.py`)

```python
def get_provider(role: Literal["classify", "verify"], settings: Settings) -> tuple[ModelProvider, str]:
    """Returns (provider, model id). Raises ConfigError if the provider does not support the role."""
```

Before every call the registry asks the budget guard: estimated cost = (len(prompt_chars) / 4) * input_price + max_output_tokens * output_price. If run spend + estimate > `CPA_MAX_RUN_COST_USD` or day spend + estimate > `CPA_MAX_DAILY_COST_USD`, raise `BudgetExceeded` (the run degrades, see state machine). After the call, actual usage is recorded in `model_calls`.

## 4. Price table (`model/pricing.py`), USD per million tokens

Source: Anthropic model table cached 2026-11-03 in the claude-api reference. Re-check the live pricing page before submission.

| Model id | Input | Output |
|---|---|---|
| `claude-opus-5-5` | 4.00 | 20.00 |
| `claude-sonnet-5-5` | 2.00 | 10.00 |
| `claude-haiku-5-5` | 0.10 | 0.50 (prompts up to 100K tokens) |

Unknown model id: cost computed as 0.0 **and** a `model.price_unknown` audit event; budget guard then uses the Opus price as a conservative estimate.

## 5. Adapters

### 5.1 `AnthropicProvider` (P0, `model/anthropic_provider.py`)

- `anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=0, timeout=timeout_s)`; retries are owned by our RetryPolicy so that every attempt is audited.
- Call: `await client.messages.parse(model=model, max_tokens=8000, system=SYSTEM_PROMPT, messages=[{"role": "user", "content": envelope}], output_format=ClassifyOutput, output_config={"effort": "medium"})`. Read `response.parsed_output`. The `parse` helper builds `output_config.format` from `output_format`; CPA-031 must confirm with one live call that passing `effort` alongside it is accepted by the installed SDK version. If it is not, omit `effort` (Opus 5.5 defaults to `medium`) and record the finding as an ADR note. Do not send `thinking` with `disabled` or `budget_tokens` (both return 400 on these models).
- Before reading output, check `response.stop_reason`: `"refusal"` -> `ModelRefusal(response.stop_details.category if present)`; `"max_tokens"` -> `ModelSchemaError`.
- Map SDK exceptions most-specific first: `RateLimitError`/`InternalServerError`/`APIConnectionError`/`APITimeoutError` -> retryable; `BadRequestError`/`AuthenticationError`/`PermissionDeniedError`/`NotFoundError` -> permanent.
- Server-side refusal fallback (`fallbacks: "default"` with beta `server-side-fallback-2026-07-01`) is **off** by default because it changes which model produced a verdict; if enabled by config, the actual model from the response is recorded.
- Prompt caching: system prompt is static and placed first; add `cache_control` only if measured useful (P1, not required).
- No tools are declared. `tools` must not appear in the request (unit test asserts this).

### 5.2 `ReplayProvider` (P0, `model/replay_provider.py`)

- Loads fixtures from `CPA_REPLAY_DIR/<role>/<request_hash>.json` containing `{"output": {...}, "usage": {...}, "recorded_at": "...", "recorded_model": "..."}`.
- Missing fixture -> `ReplayMiss`. No fuzzy matching, no defaults.
- Usage cost reported as 0.0; `recorded_model` shown in the dashboard as "replayed from <model>".
- Fixtures are produced by `AnthropicProvider` in record mode (`CPA_RECORD_REPLAY=1`), which writes the same file layout after a successful live call.

### 5.3 `ContextProofModelProvider` (P2, `model/contextproof_provider.py`)

- Classify role only (`supports = {"classify"}`); verify stays on a different provider, which also preserves verifier independence.
- Transport: HTTP POST to `CPA_CONTEXTPROOF_MODEL_URL` (an OpenAI-compatible `/v1/chat/completions` server such as vLLM or mlx-lm serving the Qwen3.5-4B LoRA). Host must be added to the egress allowlist explicitly.
- Prompt: one request per entry in the research model's own input format (entry, neighbouring lines, diff, path checks); response parsed into `ModelVerdict`. Mapping is owned by the adapter; the pipeline sees only `ClassifyResult`.
- Must pass the same provider contract tests (§6). Disabled unless `CPA_CLASSIFIER_PROVIDER=contextproof-model`.

## 6. Provider contract tests (`tests/unit/model/test_provider_contract.py`)

Parametrised over every registered provider (Anthropic via a stubbed SDK client):

1. Returns a `ClassifyResult` whose verdict refs are a subset of request refs.
2. Rejects (raises `ModelSchemaError`) when the raw output has an unknown label.
3. Never sends PR title/body fields (request model forbids them; `extra="forbid"`).
4. `request_hash` is identical for two requests differing only in nonce.
5. Usage is populated; replay cost is 0.0.
6. Anthropic request contains no `tools` key and places untrusted data only inside the user-message envelope.

## 7. Post-processing owned by the pipeline, not providers

- Refs mapped back to `entry_id`; verdicts for unknown refs dropped and audited; entries without a verdict get `INSUFFICIENT_EVIDENCE` / `SCHEMA_INVALID`.
- Cited evidence ids not present in the run -> verdict downgraded (`CITED_EVIDENCE_MISSING`).
- `repair_text` on labels other than STALE_FACT / SUPERSEDED_DECISION is discarded.
