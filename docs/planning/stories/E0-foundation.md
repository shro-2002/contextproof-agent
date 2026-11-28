# E0 Foundation

Epic goal: a runnable, linted, tested Python package with validated configuration and the shared contract types every other story imports.

---

## CPA-001 Project scaffold, pinned dependencies, config loader

**ID:** CPA-001
**Epic:** E0 Foundation
**Title:** Project scaffold, pinned dependencies, tooling and settings loader
**Priority:** P0
**Complexity:** S
**Dependencies:** none
**Can run concurrently with:** nothing (first story); CPA-002 starts as soon as `pyproject.toml` and `config.py` are merged.

**User story:** As an implementer, I want a package skeleton with pinned dependencies, lint, tests and validated settings, so that every later story builds on the same toolchain and fails fast on bad configuration.

**Technical description:** Use `uv` to add exactly the dependencies listed in ADR-016 (runtime: `fastapi`, `uvicorn`, `httpx`, `pydantic`, `anthropic`, `pyyaml`; dev: `pytest`, `pytest-asyncio`, `ruff`) with exact `==` pins and a committed `uv.lock`. Implement `Settings` and `load_settings` per LOW_LEVEL_DESIGN §13, including a stdlib `.env` reader (no `python-dotenv`). Invalid configuration exits with code 78 naming the variable. Add a `Makefile` with `test`, `lint`, `demo` targets and a minimal argparse `cli.py` with `main()` that dispatches subcommands (initially only `--version`).

**Business justification:** Engineering 15% (clean, reproducible setup); judge path under 15 minutes (JUDGING_CRITERIA §2, rule 4).

**Implementation scope:**
- `pyproject.toml` dependencies pinned with `uv add <pkg>==<resolved>`; `uv.lock` committed.
- `[tool.pytest.ini_options]` adds `asyncio_mode = "auto"`.
- `src/contextproof_agent/config.py`: `Settings` (frozen Pydantic model, all fields in LLD §13 table), `load_settings(env=None)`, `.env` parser (`KEY=VALUE`, `#` comments, blank lines, optional surrounding quotes; process environment overrides `.env`).
- Mode-dependent validation exactly as LLD §13 (e.g. `github_token` required in `github` mode; `anthropic_api_key` required if any role uses `anthropic`; `webhook_secret` >= 20 chars in github mode; `admin_token` < 24 chars disables control API rather than failing).
- `secret_values()` method returning the set of loaded secret strings (for redaction, LLD §9).
- `cli.py` with `main(argv=None) -> int` and argparse subparsers skeleton; `contextproof --version` prints package version.
- Confirm `CPA_MAX_DIFF_CHARS`, `CPA_RECORD_REPLAY`, `CPA_EGRESS_EXTRA_HOSTS`, `CPA_ACTION_GRACE_MS` are present in `.env.example` (added by the architect) (settings documented in LLD §13 but missing there).
- `Makefile`: `test` -> `uv run pytest -q`; `lint` -> `uv run ruff check . && uv run ruff format --check .`; `demo` -> `uv run contextproof demo run` (fails until CPA-080; acceptable).

**Explicit non-goals:** No subcommand implementations beyond `--version`; no logging framework; no Dockerfile; no `python-dotenv` or `pydantic-settings`.

**Expected files and modules:** `pyproject.toml`, `uv.lock`, `Makefile`, `src/contextproof_agent/config.py`, `src/contextproof_agent/cli.py`, `tests/unit/test_config.py`.

**Input/output contracts:**
```python
class Settings(BaseModel): ...  # fields per LOW_LEVEL_DESIGN §13, frozen
    def secret_values(self) -> frozenset[str]: ...  # non-empty values of anthropic_api_key, github_token, webhook_secret, admin_token
def load_settings(env: Mapping[str, str] | None = None, dotenv_path: Path = Path(".env")) -> Settings
# raises ConfigError(code="CONFIG_INVALID", variable=<ENV NAME>) on invalid input
def main(argv: list[str] | None = None) -> int  # cli entry point
```
CLI wrapper converts `ConfigError` to stderr message `config error: <ENV NAME>: <reason>` and exit code 78.

**Security requirements:** T08: `Settings.__repr__`/`model_dump` must not print secret values (use `SecretStr` or a custom repr that masks them); `.env` stays git-ignored. T13: `admin_token` shorter than 24 chars disables kill/resume HTTP endpoints (flag `control_api_enabled: bool`). Warn (stderr) when `bind_host` is not loopback.

**Acceptance criteria:**
1. Given a clean clone, when `uv sync && make test` runs, then pytest exits 0.
2. Given the repo, when `make lint` runs, then ruff reports no errors.
3. Given `pyproject.toml`, when inspected, then every dependency uses `==` and only ADR-016 packages are present.
4. Given `CPA_MODE=github` and no `GITHUB_TOKEN`, when `load_settings` runs, then `ConfigError` names `GITHUB_TOKEN`; via CLI the exit code is 78.
5. Given `.env` with `CPA_PORT=9000` and process env `CPA_PORT=9100`, when loading, then `port == 9100`.
6. Given a settings object with secrets, when `repr(settings)` is called, then no secret value appears in the string.
7. Given defaults only (empty env, no `.env`), when loading, then `mode == "local"`, both providers are `replay`, and loading succeeds.

**Tests:**
- Positive: `test_defaults_load_local_replay` (AC7); `test_env_overrides_dotenv` (AC5); `test_secret_values_returns_loaded_secrets`.
- Negative: `test_github_mode_requires_token` (AC4); `test_anthropic_provider_requires_key`; `test_short_webhook_secret_rejected_in_github_mode`; `test_invalid_mode_rejected`; `test_max_entries_out_of_range_rejected` (0 and 201).
- Edge: `test_dotenv_quotes_comments_blank_lines`; `test_short_admin_token_disables_control_api`; `test_repr_masks_secrets` (AC6); `test_cli_config_error_exit_78` (subprocess or `main()` with patched env).

**Required completion evidence:** pytest summary line (e.g. `N passed`), `ruff check` clean output, output of `uv run contextproof --version`, and `grep -c '==' pyproject.toml` in the commit message.

**Definition of done:** Global DoD (docs/planning/DEFINITION_OF_DONE.md) plus: `uv.lock` committed; no unpinned dependency; README not yet required.

---

## CPA-002 Domain models, errors, port protocols and architecture rule test

**ID:** CPA-002
**Epic:** E0 Foundation
**Title:** Shared domain types, error hierarchy, ForgePort and ModelProvider protocols, architecture rules test
**Priority:** P0
**Complexity:** S
**Dependencies:** CPA-001
**Can run concurrently with:** CPA-010 and CPA-044 may start once this story's models file is merged; nothing else in parallel before then.

**User story:** As an implementer of any later story, I want every shared type defined once exactly as specified, so that parallel lanes integrate without renaming or schema drift.

**Technical description:** Transcribe API_CONTRACTS §1 (all enums and models, reason codes as a `StrEnum` or constant tuple), §2.1 (ForgePort protocol and forge errors) and MODEL_PROVIDER_INTERFACE §2 (provider models, protocol, errors) into code. Implement the error hierarchy of COMPONENT_DESIGN C1. Add `tests/unit/test_architecture_rules.py` enforcing the LLD §1 import/call rules using `ast`.

**Business justification:** Engineering 15% (one source of truth for contracts); Reliability 20% (`extra="forbid"` rejects malformed data).

**Implementation scope:**
- `domain/models.py`: `Label`, `TriggerKind`, `RepoRef` (with regex validation and `full_name`), `Trigger` (sha regex `^[0-9a-f]{40}$`, `is_fork`), `ChangedFile`, `Snapshot`, `Entry`, `ClaimToken`, `EvidenceKind`, `Evidence`, `Verdict`, `VerificationResult`, `FinalVerdict`, `RepairValidation`, `ActionType`, `ActionProposal`, `ActionOutcome`, `ReasonCode` (values of API_CONTRACTS §1.1). All with `ConfigDict(frozen=True, extra="forbid")`.
- Field constraints stated in API_CONTRACTS (e.g. `rationale` <= 400, `confidence` 0..1, `detail` <= 200, `text` <= 2000).
- `domain/errors.py`: full hierarchy from COMPONENT_DESIGN C1; every error has `code: str` and keyword context fields; `ForgeRetryableError(status, retry_after_s)`, `ForgePermanentError(status, message)`, `ModelRefusal(category)`, `ModelSchemaError(raw)`, `ReplayMiss(request_hash)`.
- `forge/base.py`: `ForgePort` `Protocol` exactly as API_CONTRACTS §2.1.
- `model/provider.py`: models and `ModelProvider` protocol exactly as MODEL_PROVIDER_INTERFACE §2.
- `tests/unit/test_architecture_rules.py` per LLD §1.

**Explicit non-goals:** No adapter implementations; no registry, pricing or prompts (CPA-030/032); no DB code.

**Expected files and modules:** `src/contextproof_agent/domain/__init__.py`, `domain/models.py`, `domain/errors.py`, `forge/__init__.py`, `forge/base.py`, `model/__init__.py`, `model/provider.py`, `tests/unit/test_domain_models.py`, `tests/unit/test_architecture_rules.py`.

**Input/output contracts:** As API_CONTRACTS §1, §2.1 and MODEL_PROVIDER_INTERFACE §2, verbatim names and types. Architecture test contract:
```python
def test_only_gateway_calls_forge_writes() -> None   # no call to .create_branch/.put_file/.open_pull_request/.upsert_comment/.set_status outside actions/gateway.py and forge/*.py
def test_only_egress_imports_httpx() -> None         # 'httpx' imported only in security/egress.py
def test_only_anthropic_provider_imports_anthropic() -> None
```
The test walks `src/contextproof_agent/**/*.py` with `ast`; it passes vacuously while modules do not exist yet.

**Security requirements:** T03/T07 (architecture test is the code-level enforcement of ADR-003); T09 (single HTTP import point); T15 (`extra="forbid"` and validators reject malformed forge/model data); T18 (`RepoRef` regex blocks `../`, spaces and option-like values such as `-x`).

**Acceptance criteria:**
1. Given the models, when a `Trigger` is built with a 39-char sha, then `ValidationError` is raised.
2. Given `RepoRef(owner="../x", name="r")`, when validated, then `ValidationError` is raised.
3. Given any model, when constructed with an unknown field, then `ValidationError` is raised (extra forbid).
4. Given a `Verdict` with `confidence=1.5` or a 401-char rationale, when validated, then `ValidationError`.
5. Given a fixture file under `tests/unit/fixtures/arch_violation/` containing `import httpx` outside egress, when the architecture checker function runs on that directory, then it reports the violation (checker is a reusable function, tested on fixtures and run on `src/`).
6. Given `Trigger` with `head_repo_full_name != repo.full_name`, when `is_fork` is read, then it is `True`.
7. Given all `Label` members, when listed, then they are exactly the five PRD labels.

**Tests:**
- Positive: `test_trigger_round_trip_json`; `test_repo_full_name`; `test_label_members_exact` (AC7); `test_is_fork_true_for_different_head_repo` (AC6).
- Negative: `test_trigger_rejects_short_sha` (AC1); `test_repo_ref_rejects_traversal_and_option_like` (AC2); `test_models_forbid_extra_fields` (parametrised over all models, AC3); `test_verdict_constraints` (AC4).
- Edge: `test_is_fork_false_when_head_repo_none`; `test_classify_request_has_no_pr_title_field` (constructing with `pr_title=` raises); `test_arch_checker_detects_fixture_violations` (AC5); `test_architecture_rules_pass_on_src`.

**Required completion evidence:** pytest summary line; ruff clean; list of exported model names pasted in the commit message.

**Definition of done:** Global DoD plus: every type name in API_CONTRACTS §1/§2.1 and MODEL_PROVIDER_INTERFACE §2 importable from the stated module; architecture test runs in `make test`.

---

## Gaps found

> Architect resolution (2026-11-28): the gaps below are resolved in docs/architecture/LOW_LEVEL_DESIGN.md §16 and the updated contracts (API_CONTRACTS §1.0, reason code `MODEL_UNAVAILABLE`, `put_file` `scope` param, ADR-017). Where §16 differs from a story\'s stop-gap choice, §16 wins.

1. API_CONTRACTS §1 `Entry` has no `edited_in_pr` field, but LOW_LEVEL_DESIGN §2 and §6 (R2) use it. CPA-002 transcribes `Entry` as written; an ADR is needed to add `edited_in_pr: bool = False` (CPA-023 depends on it).
2. COMPONENT_DESIGN C6 defines `EvidenceBundle` and C8 defines stage output models (`ClassifyStageOutput`, `VerifyStageOutput`, `PlanOutput`, `GuardFinding`, `PolicyLoadResult`), but API_CONTRACTS does not list them. Recommend adding them to API_CONTRACTS so they live in `domain/models.py`; until then each owning story defines them in its own module.
3. LLD §13 lists `CPA_RECORD_REPLAY`, `CPA_MAX_DIFF_CHARS`, `CPA_EGRESS_EXTRA_HOSTS`, and MODEL_PROVIDER_INTERFACE §5.3 lists `CPA_CONTEXTPROOF_MODEL_URL`; these are absent from `.env.example`. CPA-001 adds the first three to `.env.example` (documented settings); the P2 variable is left out.
