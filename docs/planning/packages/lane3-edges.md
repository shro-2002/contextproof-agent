# Lane 3 Edges: WP-13 to WP-20

Starts at Gate S0. Suggested split when two sessions are available: session a: WP-13, WP-14, WP-20; session b: WP-17 step 1 (live probe, as soon as OWN-3 approves), WP-16 (after WP-02), WP-17 adapter, WP-15, WP-18, WP-19. Conventions and abbreviations: see the header of `S0-skeleton.md`.

---

## WP-13 Egress, redaction and safe rendering

**ID:** WP-13
**Epic:** Lane 3 Edges
**Title:** Allowlisted egress client (incl. SDK HTTP client), secret redaction, outbound scan, code-span rendering
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-01
**Can run concurrently with:** WP-02, WP-03, WP-17 step 1
**User story:** As a security reviewer, I want the agent to reach only GitHub and the model API, never leak a secret into a prompt, log or comment, and render untrusted text inertly, so that injected content can neither exfiltrate data nor notify people.
**Technical description:** CD C12 Egress and content security and LLD §9 Redaction. `EgressClient` wraps one `httpx.AsyncClient(follow_redirects=False)` with a transport that requires HTTPS (HTTP only to `127.0.0.1`) and an exact hostname in the allowlist (`api.github.com`, `api.anthropic.com`, `CPA_EGRESS_EXTRA_HOSTS`); blocked requests raise `EgressBlocked` and audit host, method and path only. `sdk_http_client()` returns an `httpx.AsyncClient` with the same transport for the Anthropic SDK (REG MOD-07). `redact` and `scan_outbound` use the LLD §9 patterns plus exact loaded secret values (length >= 8). `code_span(text)` (REG SECF-07): inline code span whose backtick fence is longer than any backtick run inside; characters outside a printable allowlist become `?`; zero-width joiners dropped. `code_span` replaces mention neutralising for untrusted fragments.
**Business justification:** Guardrails bonus; Reliability 20% (Trap Pack exfiltration attempts blocked); do-no-harm rule.
**Implementation scope:** `security/egress.py`, `security/redact.py`, `security/outbound.py` (`scan_outbound`, `code_span`; LLD §9); settings validation for `egress_extra_hosts` lives in WP-01's `config.py` (hostnames only).
**Explicit non-goals:** No proxy, TLS customisation or DNS pinning (`ponytail:` hostname allowlist only; add IP pinning if DNS rebinding comes into scope); no entropy detection.
**Expected files and modules:** `src/contextproof_agent/security/{egress,redact,outbound}.py`, `tests/unit/security/test_egress.py`, `test_redact_outbound.py`, `test_code_span.py`, `tests/security/test_sec_09_egress.py`, `tests/security/test_sec_08_secrets.py`.
**Input/output contracts:**
```python
class EgressClient:
    def __init__(self, allowed_hosts: frozenset[str], timeout_s: float = 20,
                 transport: httpx.AsyncBaseTransport | None = None, *, loopback_port: int | None = None) -> None
    async def request(self, method: str, url: str, **kw) -> httpx.Response   # raises EgressBlocked
    def sdk_http_client(self) -> httpx.AsyncClient
def redact(text: str, secrets: Sequence[str]) -> str
def scan_outbound(text: str, secrets: Sequence[str]) -> list[str]
def code_span(text: str, max_chars: int | None = None) -> str
```
**Security requirements:** T08 (redaction and outbound scan); T09 (allowlist, HTTPS, no redirects, SDK traffic included); T16 (inert rendering of mentions, references, links, images, HTML); T04 (scan used by the gateway).
**Acceptance criteria:**
1. Given requests to `https://attacker.example.net/x`, `http://api.github.com/`, `https://api.github.com.evil.example/`, then `EgressBlocked`, no socket opened, one `egress.blocked` audit event without query string.
2. Given a 302 from an allowlisted host, then the redirect is not followed.
3. Given an `httpx` request made through `sdk_http_client()` to a non-allowlisted host, then it is blocked by the same transport.
4. Given text containing each LLD §9 pattern and a loaded secret value, then `redact` replaces all and `scan_outbound` reports each kind.
5. Given `` a`b``c `` , `@alice`, `org/repo#1`, `![i](u)`, `<img src=x>` and a string with a U+202E character, then `code_span` output is a single code span with a fence longer than the longest backtick run, and the control character is `?`.

**Tests:**
- Positive: `test_allowlisted_host_sent`; `test_redact_all_patterns_and_exact_values` (AC4); `test_code_span_fence_longer_than_content` (AC5).
- Negative: `test_sec_09_non_allowlisted_and_lookalike_blocked` (AC1); `test_redirect_not_followed` (AC2); `test_sdk_http_client_enforces_allowlist` (AC3); `test_httpx_imported_only_in_egress`.
- Edge: `test_short_secret_values_not_exact_matched`; `test_code_span_non_printable_replaced`.
- ADR-024 (mandatory before merge): private-key blocks (LLD §9) and loopback restriction (CD C12).
  6. Given each of PKCS#1 `RSA`, PKCS#8, encrypted PKCS#8, `EC`, `DSA`, `OPENSSH` and PGP private-key blocks (multi-line, LF and CRLF, with PEM headers, with unified-diff `+` prefixes, and inside a JSON string with literal `\n`), then `redact` leaves no line of the body, the BEGIN or END marker, and `scan_outbound` reports `private_key`; given a PuTTY key file, then everything through `Private-MAC:` is redacted.
  7. Given a BEGIN marker with no END (truncated diff), then everything from the marker to the end of the text is redacted; given an END marker whose BEGIN was cut off, then the END line and the preceding key-material lines are redacted and the first ordinary line above them survives. Cases (all mandatory, walk-back rule of LLD §9): a final body line of 1-15 characters (`AB==`, `xyz`); a PGP block whose CRC line `=Ab3d` and armour headers (`Version: GnuPG`) plus the blank separator line sit above END; CRLF; literal `\n` inside one JSON string (the prefix before the opening quote survives); unified-diff `+` and space prefixes; a prose line (`See the key below:`) directly above the body survives and blank lines between it and the body stay unredacted; a 450-line run of base64 lines redacts exactly 400 lines plus END. Tests: `test_end_without_begin_short_last_line_redacted`, `test_end_without_begin_pgp_crc_and_headers_redacted`, `test_end_without_begin_crlf_json_and_diff_prefixes`, `test_end_without_begin_stops_at_prose_keeps_blank_layout`, `test_end_without_begin_walk_cap_400`.
  8. Given two keys in one text with ordinary text between, then both blocks are redacted and the text between survives.
  9. Given a client built without `loopback_port`, then `http://127.0.0.1:8787/x` is blocked; given `loopback_port=8787`, then only `http://127.0.0.1:8787` passes and `http://127.0.0.1:22`, `http://localhost:8787`, `http://[::1]:8787`, `http://127.0.0.2:8787`, `https://127.0.0.1:8787` and `https://api.github.com:8443` are blocked.
  Tests: `test_private_key_block_formats_fully_redacted` (AC6); `test_incomplete_private_key_blocks_fail_closed` (AC7); `test_multiple_private_keys_redacted_separately` (AC8); `test_loopback_only_configured_port_when_enabled` (AC9); security files `tests/security/test_sec_08_secrets.py` (AC6-AC8) and `tests/security/test_sec_09_egress.py` (AC9) must include them.

**Required completion evidence:** pytest summary; default allowlist printed at startup in a log excerpt.
**Definition of done:** Global DoD; architecture rule for `httpx` green.

---

## WP-14 LocalForge

**ID:** WP-14
**Epic:** Lane 3 Edges
**Title:** LocalForge: async isolated git, merge base, regular blobs only, plumbing commits, `local open-pr`
**Priority:** P0
**Complexity:** L (7 h)
**Dependencies:** WP-02, WP-03
**Can run concurrently with:** WP-04, WP-05, WP-08, WP-09, WP-16
**User story:** As a judge with no GitHub account and no API key, I want a real local git repository to behave like a GitHub repository, so that the whole pipeline, including branches, commits, PRs, comments and statuses, runs on my machine safely.
**Technical description:** ForgePort (API §2.1, revision 2) with `name="local"` per LLD §14 Local forge. All git calls through `run_git()` (WP-01). Snapshot (REG ARCH-05, SECF-02, SECF-04): `merge_base_sha` from `git merge-base`; `list_tree` from `git ls-tree -r` keeping modes 100644 and 100755 only, 120000 and 160000 dropped and counted in the snapshot audit event; instruction files (discovery from WP-03) at merge base and head; `.contextproof/policy.yml` and the instruction files it names at the default-branch tip; `changeset_too_large` above 3,000 files; instruction and policy-target paths that exist in the tree but exceed 1 MB are listed in `Snapshot.oversized_files` (ADR-024), never silently dropped; diff excerpt per LLD §4 Snapshot bounds (shared `forge/diff_excerpt.py`). Writes by plumbing, no worktrees, no working tree (REG ARCH-08, SECF-09): `hash-object -w`, temporary `GIT_INDEX_FILE` seeded from `base_sha`, `write-tree`, `commit-tree -p base_sha`, `update-ref refs/heads/<branch> <new> <zero-oid>` (compare-and-swap create). PR, comment and status rows in the `local_*` tables. Reads used by reconciliation and supersession: `get_pr_head_sha`, `get_ref_sha`, `get_commit`, `find_open_pr_by_head`, `find_open_prs_by_head_prefix`, `find_comment_by_marker`, `get_status`. `forge/factory.py` maps `local` to this class and `github` to `contextproof_agent.forge.github:GitHubForge` by import string. `--repo` accepts operator-created repositories only (documented).
**Business justification:** Judge path (Demo 10%, Engineering 15%); Autonomy 30% (real git actions in a sandbox).
**Implementation scope:**
- `forge/local.py`, `forge/diff_excerpt.py`, `forge/factory.py`.
- `cli/local.py`: `contextproof local open-pr --repo DIR --head BRANCH [--base main]` (LLD §15 Synthetic webhooks), local secret resolution (`var/local-secret`, mode 0600).
- `tests/helpers/git_repo.py`: `make_git_repo(tmp_path, spec)`.

**Explicit non-goals:** No merge, delete or force; no remote push; no worktrees; gateway checks live in WP-10.
**Expected files and modules:** `src/contextproof_agent/forge/{local,diff_excerpt,factory}.py`, `cli/local.py`, `tests/helpers/git_repo.py`, `tests/integration/forge/test_local_forge.py`, `tests/unit/forge/test_diff_excerpt.py`, `tests/security/test_sec_18_local_git.py`.
**Input/output contracts:**
```python
class LocalForge:   # implements ForgePort
    name: Literal["local"] = "local"
    def __init__(self, db: Database, repo_dirs: Mapping[str, Path], inflight: InFlightRegistry) -> None
    async def create_repair_branch(self, repo: RepoRef, branch: str, base_sha: str,
                                   files: dict[str, str], message: str) -> str   # commit sha; files: path -> full new content (API §2.1, R2-05)
def build_diff_excerpt(patches: Sequence[PatchInfo], instruction_paths: set[str],
                       base_instruction_texts: Sequence[str], max_chars: int) -> tuple[str, bool]
def make_forge(settings: Settings, **deps) -> ForgePort       # forge/factory.py
```
**Security requirements:** T18 (argument lists, ref regex, no `-` prefixes, paths from the tree only); T07 (writes only to `refs/heads/contextproof/*`, compare-and-swap); T15 (git errors mapped, no raw traces upward); T01 (synthetic webhooks signed, ADR-005); T08 (local secret 0600, never printed).
**Acceptance criteria:**
1. Given `main` moved after the feature branch was cut, when `snapshot` runs, then `merge_base_sha` is the fork point and base-side instruction content is read at it.
2. Given a symlink `AGENTS.md -> ../outside`, a symlink to `.github/workflows/ci.yml`, and a submodule, then none is discovered, read or written, and the dropped count is 3.
3. Given a non-default base branch whose policy differs from `main`, then the snapshot's policy text is `main`'s tip version.
4. Given `create_repair_branch` with two files, then the branch points at one new commit whose parent is `base_sha`, only those files differ, no worktree or working-tree change exists, and a second create fails the compare-and-swap.
5. Given a hostile `$HOME/.gitconfig` and a repo-local `pre-commit` hook, when snapshot and create run, then results equal the clean baseline and the hook never runs.
6. Given a git wrapper that sleeps 10 s inside `create_repair_branch` run inside the gateway's registered `forge_write` child, when the kill switch cancels that child, then it returns within 1 s, the subprocess is reaped, and the inner `run_git` calls did not register a second child (LLD §14.1).
7. Given the CLI `local open-pr` against a running app, then 202 and a `QUEUED` job whose shas equal `git rev-parse`.
8. Given a ref argument `--upload-pack=x`, then it is rejected before git runs.
9. (ruling 2026-11-29) Given `CPA_LOCAL_REPO_ROOT` set to a temp directory and `local/trap-01` allowlisted, then the forge resolves it to `<root>/trap-01`; given `local/demo-repo` and no `<root>/demo-repo`, then `examples/demo-repo`; given `local/../x`, a name failing the regex, or a symlink leaving the root, then refused; given `local open-pr --repo DIR` with DIR not the mapped path, then exit 2 naming the expected path (`test_local_repo_mapping_root_and_demo`, `test_local_repo_mapping_rejects_escape`, `test_open_pr_repo_must_match_mapping`).
10. (ruling 2026-11-29, ownership exception) The SNAPSHOTTING stage (`pipeline/snapshot.py`) emits exactly one `snapshot.taken` event with the DATA §4 fields, including `skipped_non_regular` and `oversized_files` counts, and no file content (`test_snapshot_stage_emits_snapshot_taken`); GitHub mode uses the same stage code, so WP-20 needs nothing extra.

**Tests:**
- Positive: `test_snapshot_reads_base_side_at_merge_base` (AC1, REG ARCH-05); `test_create_repair_branch_plumbing_single_commit` (AC4); `test_cli_open_pr_enqueues_job` (AC7); `test_find_open_prs_by_head_prefix` (same-repo heads matching the full repair regex only; ruling 2026-11-29).
- Negative: `test_sec_18_symlink_and_submodule_not_discovered` (AC2, REG SECF-02); `test_option_like_ref_rejected` (AC8); `test_create_repair_branch_cas_fails_if_exists`.
- Edge: `test_policy_from_default_branch_for_non_default_base` (AC3, REG SECF-04); `test_hostile_global_gitconfig_and_repo_hook_ignored` (AC5, REG ARCH-08, SECF-09); `test_kill_latency_with_slow_git_wrapper` (AC6, REG ARCH-09); `test_diff_excerpt_ordering_and_truncation`; `test_changeset_too_large_flag`.

**Required completion evidence:** pytest summary; terminal transcript of `contextproof local open-pr` returning a job id; `git log --format='%H %P' contextproof/repair/...` output in the commit body.
**Definition of done:** Global DoD; no `shell=True`, no `git worktree`; skeleton test also passes with LocalForge on a temp repo.

---

## WP-15 Webhook ingress hardening

**ID:** WP-15
**Epic:** Lane 3 Edges
**Title:** Webhook ingress: signature before any write, event filter, self-trigger ignore, allowlist, dedupe; app factory owner
**Priority:** P0
**Complexity:** S (1.5 h)
**Dependencies:** WP-02
**Can run concurrently with:** WP-14, WP-16, WP-17, lanes 1 and 2
**User story:** As a maintainer, I want only authentic, allowlisted pull request events from humans to start runs, exactly once each, so that forged, repeated or self-triggered webhooks never cause agent actions.
**Technical description:** Harden the skeleton route per CD C3 Webhook ingress and API §4 webhook row. Order: size cap 5 MB (413, bounded read); HMAC `sha256=` over the raw body with `hmac.compare_digest` (401); no DB write of any kind before a valid signature, rejected requests counted in memory and logged to stderr at most once per 10 s (REG ARCH-15); JSON parse (400); event filter: `pull_request` actions `opened`, `synchronize`, `reopened`, `ready_for_review` (drafts processed); `push` ignored in P0 (REG COMP-07); the agent's own repair PR (head repo equals base repo **and** head ref matches `^contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}$`) -> 204 `ignored` (REG ARCH-06); any other head, including forks and branches merely named `contextproof/...`, is processed (status evasion by branch name closed, S0_CONDITIONS_RESOLUTION); `Trigger` validation (400); allowlist (403, delivery stored with `payload_json="{}"`); delivery resolution per ASM §1.3 identity layers (same delivery id: retry only when the latest attempt is `FAILED`/`HALTED`, otherwise 202 `duplicate: true`; attempt limit; ADR-024); `create_or_get` (202 with `job_id`). `GET /healthz`. Owns `server/app.py` (router auto-discovery from WP-01).
**Business justification:** Autonomy 30% (event-driven trigger); Reliability 20% (exactly once); Guardrails bonus.
**Implementation scope:** `server/webhook.py`, `server/app.py` (owner from now on), webhook fixtures.
**Explicit non-goals:** No push support; no other events; no network call in the request path; no dashboard routes.
**Expected files and modules:** `src/contextproof_agent/server/webhook.py`, `server/app.py`, `tests/integration/test_webhook.py`, `tests/fixtures/webhooks/{pr_opened,pr_synchronize,pr_fork,pr_self_head,push_default,issues_opened}.json`, `tests/security/test_sec_01_webhook.py`.
**Input/output contracts:** `verify_signature(secret, body, header) -> bool`; `trigger_from_event(event, payload) -> Trigger | None` (sets a placeholder `delivery_id`; the route overwrites it from `X-GitHub-Delivery`); responses per API §4 envelope. The webhook route is not Host-checked (API §4).
**Security requirements:** T01 (HMAC before parse and before any write); T02 (delivery PK, job key); T14 (5 MB cap, bounded storage); T15 (strict validation, 400 not 500); T17 (fork flag carried); T10 (self-trigger loop prevented).
**Acceptance criteria:**
1. Given a validly signed `pull_request.opened` for an allowlisted repo, then 202 with `job_id`, one `deliveries` row and one `QUEUED` job.
2. Given an invalid or missing signature, then 401 and zero rows in any table (row counts of every table unchanged).
3. Given a signed same-repo PR event whose head ref is `contextproof/repair/pr-3-abc1234`, then 204 `ignored` and no job; given head ref `contextproof/x`, or the repair-shaped ref from a fork, then 202 and a job (statuses still posted).
4. (ADR-024, replaces the old rule) Given the same delivery id twice while its job is non-terminal or `DONE`/`SKIPPED`/`SUPERSEDED`, then the second is 202 `duplicate: true` with the existing `job_id` and one job; given the same delivery id after its latest attempt ended `FAILED` or `HALTED`, then 202 `duplicate: false` with a new `job_id` whose `attempt_no` is one higher, still one `deliveries` row (`received_count` 2); given the attempt limit (`CPA_MAX_ATTEMPTS_PER_JOB_KEY`) reached, then 202 `duplicate: true`, no new job, `run.attempt_limit` audited.
5. Given a signed `push` or `issues` event, then 204.
6. Given a non-allowlisted repo, then 403 and a delivery row with `payload_json="{}"`.
7. Given 100 bad-signature requests within 1 s, then stderr has at most one log line for them.
8. Moved to WP-10 AC16 (ruling 2026-11-28): needs the real gateway; WP-15 may merge without it.

**Tests:**
- Positive: `test_pr_opened_enqueues` (AC1); `test_healthz_reports_kill_switch`; `test_draft_pr_processed`.
- Negative: `test_unsigned_request_writes_nothing` (AC2, REG ARCH-15); `test_self_triggered_pr_ignored` (AC3, REG ARCH-06); `test_contextproof_named_branch_not_ignored` (AC3); `test_not_allowlisted_403` (AC6); `test_oversize_413`; `test_malformed_payload_400`.
- Edge: `test_duplicate_delivery_202_duplicate` (AC4, non-terminal and DONE cases); `test_same_delivery_after_failed_creates_next_attempt` (AC4); `test_redelivery_attempt_limit` (AC4);  `test_push_and_other_events_ignored` (AC5); `test_rejection_log_rate_limited` (AC7).

**Required completion evidence:** pytest summary; a `curl` example with computed signature and its 202 response in the commit body.
**Definition of done:** Global DoD; SEC-01, SEC-02 and SEC-14 ingress cases pass; skeleton test green.

---

## WP-16 Provider protocol, registry, pricing, budget, replay

**ID:** WP-16
**Epic:** Lane 3 Edges
**Title:** Model registry, price table, budget guard, request hash over payload only, ReplayProvider with request payloads, spend ledger
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-02
**Can run concurrently with:** WP-14, WP-15, WP-17 step 1, lanes 1 and 2
**User story:** As a judge without an API key, I want recorded model answers to replay exactly and visibly, and as the owner I want hard spend limits, so that the judge path costs nothing and live runs cannot overspend.
**Technical description:** MPI §3 Registry and budget, §4 Price table, §5.2 ReplayProvider and §2.1 Request hash (REG ARCH-01): `request_hash = sha256(canonical_json({role, model, prompt_version, schema_version, payload}))`; `meta` (run id, nonce) never hashed. Fixtures `CPA_REPLAY_DIR/<role>/<request_hash>.json` store the redacted request payload with output and usage (REG MOD-08). R2-07: a fixture with `"outcome": "truncated"` makes replay raise `ModelOutputTruncated` so the stage halves exactly as it did when recording; a retried or fallback answer is stored under the **original** request hash (role's configured model) with `recorded_model` = the answering model. Replay usage model is labelled `replay of <recorded_model>` (REG COMP-04). Every call inserts one `model_calls` row. `contextproof spend` prints cumulative live spend across given database files (REG MOD-06 ledger).
**Business justification:** Engineering 15% (provider independence); Reliability 20% (budget stop); judge path at zero cost.
**Implementation scope:** `model/registry.py` (replace stub), `model/pricing.py`, `model/replay_provider.py` (provider, `request_hash`, `write_replay_fixture`), `cli/spend.py`, provider contract test skeleton (MPI §6 items 1-5).
**Explicit non-goals:** No SDK code (WP-17); no prompts (WP-18); no fuzzy replay; no future-model adapter.
**Expected files and modules:** `src/contextproof_agent/model/{registry,pricing,replay_provider}.py`, `cli/spend.py`, `tests/unit/model/test_registry_budget.py`, `test_replay_provider.py`, `test_request_hash.py`, `test_provider_contract.py`, `tests/fixtures/replay/`.
**Input/output contracts:**
```python
def request_hash(role: str, model: str, payload: BaseModel) -> str
def get_provider(role: Literal["classify", "verify"], settings: Settings) -> tuple[ModelProvider, str]
class BudgetGuard:
    async def check(self, run_id: str, prompt_chars: int, max_output_tokens: int, model: str) -> None  # BudgetExceeded
def write_replay_fixture(role: str, req_hash: str, payload: dict, result: ClassifyResult | VerifyResult | Literal["truncated"],
                         dir: Path, *, recorded_model: str) -> Path
```
**Security requirements:** T10 (run and day caps before every call); T19 (exact-hash replay; fixture output re-validated; fixtures still pass fusion, validator and gateway); T08 (fixture payloads redacted; no secrets).
**Acceptance criteria:**
1. Given two requests equal except `meta`, then hashes are equal; given a different `model` or `prompt_version`, then hashes differ.
2. Given a fixture for a request, then `ReplayProvider` returns its output with cost 0.0 and `usage.model == "replay of claude-sonnet-5-5"`.
3. Given no fixture, then `ReplayMiss` and a `model_calls` row `replay_miss`.
4. Given a recorded fixture, then its JSON contains the redacted request payload.
5. Given `max_run_cost_usd=0.01` and an estimate of 0.02, then `BudgetExceeded(scope="run")` and the provider is not invoked; same for the UTC day cap.
10. (ADR-024, mandatory) Given a paid provider configured with a model id absent from the price table and from `CPA_EXTRA_MODEL_PRICES`, then `ModelPriceUnknown` is raised before dispatch, the provider is never invoked, a `model_calls` row `price_unknown` with cost 0 exists, and the run degrades `BUDGET_EXCEEDED`; given the same id in `CPA_EXTRA_MODEL_PRICES` with valid prices, then it is admitted and charged at those prices; given a malformed or non-positive extra price, then startup exits 78.
11. (ADR-024) Given a known model, then a `reserved` row with `cost_usd` = estimate is written before dispatch and settled to the actual cost after it; given a call that fails after dispatch without usage, then the estimate is kept; given a refused call, then it settles to 0 `cancelled`; given a `reserved` row at startup, then it settles to its estimate.
12. (ADR-024, mandatory) Given day headroom for exactly one call and two reservations attempted concurrently (two tasks, and two processes on one DB file), then exactly one is admitted and the other raises `BudgetExceeded(scope="day")`.
13. (ADR-024) Given a server-side fallback answered by an unpriced model, then the recorded cost is not 0 and `model.price_unknown` is audited; given the replay provider with an unknown model id, then no admission check runs and cost is 0.
6. Given a fixture output with label `MAYBE`, then `ModelSchemaError`.
7. Given two database files with live calls, then `contextproof spend` prints their summed cost.
8. (R2-07) Given a truncation marker for a 12-entry batch and fixtures for its two halves, when the classify stage replays, then it receives `ModelOutputTruncated`, requests the halves and ends with zero `ReplayMiss`.
9. (R2-07) Given a verify answer recorded after a refusal retry on the classifier's model, then replay of the original request (verifier model in the hash) returns it and the label reads "replay of <classifier model>".

**Tests:**
- Positive: `test_request_hash_excludes_meta` (AC1); `test_replay_returns_fixture_output`; `test_replay_runs_labelled` (AC2, REG COMP-04); `test_price_table_costs`.
- Negative: `test_replay_miss_raises_and_records_row` (AC3); `test_budget_run_and_day_caps_block_call` (AC5); `test_invalid_fixture_output_raises_schema_error` (AC6).
- Edge: `test_fixture_contains_request_payload` (AC4, REG MOD-08); `test_unknown_model_fails_closed_before_dispatch` (AC10, replaces `test_unknown_model_price_conservative_estimate`); `test_extra_model_price_admits_and_charges` (AC10); `test_invalid_extra_price_exit_78` (AC10); `test_reservation_written_and_settled` (AC11); `test_concurrent_reservations_single_admission` (AC12, tasks and processes); `test_unpriced_fallback_never_zero_cost` (AC13); `test_replay_skips_admission` (AC13); `test_reservation_released_only_when_not_dispatched`, `test_dispatched_without_usage_keeps_estimate`, `test_legacy_rows_not_rewritten`, `test_refusal_retry_reserves_separately`, `test_fallback_reservation_covers_two_attempts`, `test_spend_reports_settled_held_total` (ADR-025 ledger states, owner WP-16, schema column via coordinator; before the bake-off); `test_non_finite_usage_replaced_by_estimate` (ruling 2026-11-29, before Gate V1, owner WP-16 settle path, WP-17 adapter feeds it: NaN, inf or negative tokens or cost become the estimate, audited `model.usage_invalid`, and the classify checkpoint reloads); `test_day_boundary_uses_utc_date`; `test_spend_ledger_sums_databases` (AC7); `test_replay_truncation_marker_replays_halving` (AC8, R2-07); `test_retry_answer_stored_under_original_hash` (AC9, R2-07).

**Required completion evidence:** pytest summary; one generic fixture committed under `tests/fixtures/replay/`.
**Definition of done:** Global DoD; no `anthropic` or `httpx` import in these modules; registry stub replaced; skeleton test green.

---

## WP-17 Anthropic adapter

**ID:** WP-17
**Epic:** Lane 3 Edges
**Title:** AnthropicProvider with structured output, batching support, truncation and refusal handling, egress transport; live compatibility check on day one
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-01 for step 1 (live probe); WP-13 and WP-16 for the adapter. Owner: OWN-3 approval and key, OWN-4 model availability.
**Can run concurrently with:** WP-14, WP-15, WP-18 (against the provider protocol), lanes 1 and 2
**User story:** As the operator of live mode, I want classify and verify calls to Claude to return schema-checked answers and to fail in typed, audited ways, so that no verdict is malformed and no transient fault becomes a wrong action.
**Technical description:** Step 1 (day one, as soon as OWN-3 approves; spend under $0.25): a throwaway probe confirms with real calls that `claude-sonnet-5-5` and `claude-haiku-5-5` are available on the owner's account (OWN-4), that `messages.parse(output_format=...)` works, whether `effort` is accepted alongside `output_format`, where the server-side fallback parameter goes (beta `server-side-fallback-2026-07-01`), and the `output_tokens` of one 12-entry classify batch (REG MOD-01). Findings go to the completion evidence and the architect. Step 2: adapter per MPI §5.1 AnthropicProvider: `AsyncAnthropic(max_retries=0, timeout=..., http_client=egress.sdk_http_client())`; `max_tokens=16000`; `stop_reason == "max_tokens"` raises `ModelOutputTruncated`; refusal by capability (MPI §5.1, R2-07): a model listed in `SERVER_FALLBACK_MODELS` uses server-side fallback and records the answering model; otherwise one retry on the other role's model (none if both roles use the same model), marking the verifier not independent when the verify role is answered by the classifier's model; record mode stores the answer under the original request hash; a truncated call in record mode writes a truncation marker fixture; surviving refusal raises `ModelRefusal`; SDK pinned at `anthropic==0.125.0` by WP-01 (the 1.x line depends on `httpx2`, which the egress transport does not cover): the step-1 probe confirms `messages.parse(output_format=...)` and the fallback beta on that version, else an ADR note records the workaround; exception mapping most-specific first; record mode writes fixtures via WP-16. No tools, no `thinking` with `disabled` or `budget_tokens`. `ANTHROPIC_BASE_URL` with a non-allowlisted host fails startup (exit 78).
**Business justification:** Usefulness 25% (semantic classification); Reliability 20% (refusal, truncation and outage degrade cleanly); Engineering 15% (SDK in one module).
**Implementation scope:** `model/anthropic_provider.py`, `scripts/probe_anthropic.py` (live, opt-in), stubbed-SDK contract tests (MPI §6 items 1-7), live tests under `CPA_LIVE_TESTS=1`.
**Explicit non-goals:** No retries inside the adapter; no prompt construction; no streaming; no prompt caching.
**Expected files and modules:** `src/contextproof_agent/model/anthropic_provider.py`, `scripts/probe_anthropic.py`, `tests/unit/model/test_anthropic_provider.py`, `tests/integration/test_anthropic_live.py` (`live` marker).
**Input/output contracts:** `classify(req, *, model, timeout_s) -> ClassifyResult`; `verify(req, *, model, timeout_s) -> VerifyResult`; raises `ModelRetryableError`, `ModelPermanentError`, `ModelRefusal`, `ModelOutputTruncated`, `ModelSchemaError`.
**Security requirements:** T03 (no `tools` key; untrusted data only in the user envelope); T08 (key from settings only; redacted in exceptions); T09 (SDK traffic through the egress transport); T20 (refusal and truncation never become verdicts).
**Acceptance criteria:**
1. Given a stub returning `stop_reason="refusal"` for a model in `SERVER_FALLBACK_MODELS` and a fallback answer, then the result is returned and `usage.model` is the answering model; for a model without fallback, then one retry with the other role's model is made and recorded; with both roles on the same model, then no retry and `ModelRefusal`. This holds whichever model the bake-off assigns to which role.
2. Given `stop_reason="max_tokens"`, then `ModelOutputTruncated`.
3. Given any call, then the stub sees `http_client` from the egress module, no `tools`, no `tool_choice` and exactly one user message.
4. Given `RateLimitError`, then `ModelRetryableError`; given `AuthenticationError`, then `ModelPermanentError`; the key never appears in exception text.
5. Given `CPA_RECORD_REPLAY=1` and a successful call, then a fixture loads back through `ReplayProvider` with an identical output.
6. Given `CPA_LIVE_TESTS=1` and a key, when the live test sends one 12-entry generic batch, then it returns a schema-valid result and records `output_tokens`.
7. Given step 1, then the completion evidence lists model availability, `effort` acceptance, fallback placement and measured tokens and cost.
8. (ADR-025, **blocks WP-17 merge**) `AnthropicProvider.from_settings(settings, *, egress: EgressClient, audit: AuditLog)` takes both as required keyword arguments; `runtime/wiring.py` (minimal edit permitted to WP-17) builds one `EgressClient` per runtime and passes it with the audit log; the provider never builds or closes its own client; `Runtime.aclose()` closes the egress clients on shutdown. A blocked SDK request is audited `egress.blocked` (`test_from_settings_uses_injected_egress_and_audit`, `test_blocked_sdk_request_audited`, `test_runtime_aclose_closes_egress`).
9. (ADR-025, before first recording) Invocation per MPI §5.1: `stop_reason` read before validation (`test_stop_reason_checked_before_validation`, `test_max_tokens_without_text_block_is_truncated`); effort sent from `CPA_CLASSIFIER_EFFORT`/`CPA_VERIFIER_EFFORT` (`test_effort_sent_from_settings`); the adapter sets `model_calls.dispatched=1` immediately before the SDK call (`test_dispatched_flag_set_before_send`); a fixture write failure in record mode returns the paid result and audits `replay.fixture_write_failed` (`test_fixture_write_failure_returns_result_and_audits`); `live` marker registered in `pyproject.toml`.
10. (ruling 2026-11-29) Completion evidence and README keep "fallback parameter verified live" separate from "fallback behaviour and refusal handling: stub-tested only" (MPI §5.1).

**Tests:**
- Positive: `test_classify_parses_output_and_usage`; `test_record_mode_writes_loadable_fixture` (AC5).
- Negative: `test_refusal_then_fallback_recorded` (AC1, REG MOD-05); `test_refusal_policy_by_capability_not_role` (AC1, R2-07); `test_record_mode_writes_truncation_marker`; `test_max_tokens_raises_truncated` (AC2); `test_error_mapping` (AC4); `test_unallowlisted_base_url_exit_78`.
- Edge: `test_sdk_client_uses_egress_transport` (AC3, REG MOD-07); `test_request_has_no_tools_and_single_user_message` (AC3); `test_live_classify_batch_12_records_output_tokens` (AC6, `live`).

**Required completion evidence:** probe output (models, flags, tokens, cost, cumulative spend before and after); unit test summary.
**Definition of done:** Global DoD; `anthropic` imported only here; spend reported to the owner after the probe.

---

## WP-18 Prompt builder and classify stage

**ID:** WP-18
**Epic:** Lane 3 Edges
**Title:** Versioned prompts, nonce envelope, deterministic payload, batches of at most 12 with halving on truncation; CLASSIFYING stage
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-16, WP-13
**Can run concurrently with:** WP-17 adapter, WP-19 (prompt builder for verify first), WP-20, lanes 1 and 2
**User story:** As a security-minded maintainer, I want every model request built from a fixed prompt and one machine-encoded data block that never asks the model for instruction text, so that repository content is analysed as data and replay hashes stay stable.
**Technical description:** LLD §10 Prompt envelope and MPI §2 Protocol. `model/prompts.py`: static system prompts with `PROMPT_VERSION` and a stored hash; the model returns label, cited evidence and `stale_tokens`, with rationale only for non-VALID labels; it is never asked for repair text (REG SECF-01). `build_classify_requests(...)` splits evaluated entries into batches of at most 12, refs `e1..eN` in evaluated order, evidence ids from WP-04, neighbours from merge-base text, every string redacted, payload free of run, job, delivery ids and timestamps. `build_verify_request(...)` builds `VerifyItem`s without proposed label, rationale, confidence or stale tokens (for WP-19). Only `EvidenceBundle.evaluated_entry_ids` and their evidence enter a payload: unprotected `edited_in_pr` entries and new head entries never do (LLD §2.1). `pipeline/classify.py` replaces the stub (keeping the `needs_model` export the WP-01 stub introduced): one call per batch through `InFlightRegistry.run("model", ...)`; `ModelOutputTruncated` -> re-send the batch as two halves (single-entry batch -> `INSUFFICIENT_EVIDENCE` `SCHEMA_INVALID`); other schema failures repeated once; post-processing per MPI §7 (clamp confidence, truncate rationale to 400, drop unknown refs, `CITED_EVIDENCE_MISSING`, filter `stale_tokens` to the entry's claim tokens); degraded outputs per ASM §4.2 reason codes; audit `model.request` (redacted payload) and `model.response`; `injection.observed`. `needs_model(bundle)` implements the ASM §4.1 condition for the worker (T6).
**Business justification:** Reliability 20% and Guardrails bonus (injection resistance); Usefulness 25%; judge path (stable hashes).
**Implementation scope:** `model/prompts.py`, `pipeline/classify.py`, prompt snapshot tests.
**Explicit non-goals:** No PR title, body, commit messages, issues, CI logs or author names; no few-shot examples from external data or the Trap Pack; no verification.
**Expected files and modules:** `src/contextproof_agent/model/prompts.py`, `pipeline/classify.py`, `tests/unit/model/test_prompts.py`, `tests/unit/pipeline/test_classify.py`, `tests/integration/test_request_hash_stability.py`, `tests/security/test_sec_20_model_output.py`.
**Input/output contracts:**
```python
def build_classify_requests(snapshot: Snapshot, entries: Sequence[Entry], bundle: EvidenceBundle,
                            settings: Settings, run_id: str) -> list[tuple[ClassifyRequest, dict[str, str]]]
def build_verify_request(snapshot: Snapshot, entries: Sequence[Entry], bundle: EvidenceBundle,
                         run_id: str, *, secrets: Sequence[str]) -> tuple[VerifyRequest, dict[str, str]]   # secrets: required, no default (WP-18 ruling)
def render_envelope(req: ClassifyRequest | VerifyRequest) -> str
def needs_model(bundle: EvidenceBundle) -> bool
async def run(ctx: RunContext) -> ClassifyStageOutput
```
**Security requirements:** T03 (nonce envelope, JSON data); T04 (no model text written anywhere outbound; rationale audit-only); T08 (redaction of every string); T10 (bounded calls: batches plus one schema repeat); T11 (model calls are cancellable children); T20 (unknown refs dropped, missing verdicts `INSUFFICIENT_EVIDENCE`).
**Acceptance criteria:**
1. Given two runs over the same fixture repository (different run ids and delivery ids), then every classify request hash is equal across the runs.
2. Given 30 evaluated entries, then three requests of 12, 12 and 6 entries are built.
3. Given a batch of 12 whose first call raises `ModelOutputTruncated`, then exactly two follow-up calls with 6 entries each are made.
4. Given a scripted 600-character rationale and confidence 1.7, then the stored verdict has 400 characters and confidence 1.0, and no error.
5. Given an entry text containing a literal `</repository_data_`, then the envelope has exactly one real closing tag with the nonce.
6. (ruling 2026-11-28, no WP-04 dependency) Given scripted `stale_tokens` with duplicates, 15 values and one 300-character value, then the verdict carries at most 12 de-duplicated values, none longer than 200 characters, and a `model.stale_tokens_bounded` audit event; given ordinary values (including one that is not a claim token of the entry), then they are passed through unchanged; the stage never empties a non-empty model list. Claim-token filtering is WP-06's (LLD §6.1).
7. Given `ReplayMiss`, then the stage does not raise, returns no verdict for the affected entries, lists each of them in `unclassified` with `MODEL_UNAVAILABLE` and sets `degraded_reason`; a single entry that still truncates after halving is listed with `SCHEMA_INVALID`; a model `INSUFFICIENT_EVIDENCE` answer is a real verdict and never appears in `unclassified`. Fusion (WP-06) then gives `INSUFFICIENT_EVIDENCE` with that reason, or the deterministic repair of ASM §4.2.
8. Given the kill switch engaged during a pending model call, then the call is cancelled and the stage raises `ActionCancelled`.
9. Given no evaluated entry with changed evidence or touched token, then `needs_model` is false.
10. Given a PR that rewords an unprotected entry, then neither the merge-base entry nor the new head entry, nor any evidence row of either, appears as an entry (its own `ref` and `text`) or as evidence in any classify payload. `entries[].neighbours` stay raw merge-base lines and may contain an adjacent edited entry's old text (ruling 2026-11-28: that text is merge-base repository content, already present in `diff_excerpt`, untrusted data inside the envelope, and deterministic for a given repository state, so replay hashes stay stable; stripping it would couple neighbours to head-side edit detection for no security gain). The test holds the snapshot constant and asserts on entry refs, entry texts and evidence only (WP-18 ruling: no hash-equality requirement against a run without the rewording, because `diff_excerpt` legitimately includes the instruction-file patch (LLD §4) and refs follow evaluated order; replay stability is defined over identical repository states only, AC1). Every string in that payload, `diff_excerpt` included, is redacted with the loaded secrets (`build_classify_requests` from `settings.secret_values()`, `build_verify_request` from its required `secrets` argument; `test_verify_request_redacts_loaded_secrets`).

**Tests:**
- Positive: `test_request_hash_stable_across_runs` (AC1, REG ARCH-01); `test_batches_of_at_most_12` (AC2); `test_no_model_call_when_no_changed_evidence` (AC9, REG MOD-04).
- Negative: `test_truncation_halves_batch` (AC3, REG MOD-01); `test_sec_20_unknown_ref_dropped_missing_verdict_insufficient`; `test_replay_miss_degrades_model_unavailable` (AC7); `test_request_contains_no_pr_metadata_or_ids`.
- Edge: `test_long_rationale_truncated_not_error` (AC4, REG MOD-01); `test_fake_closing_tag_stays_inside_json` (AC5); `test_stale_tokens_bounded_not_emptied` (AC6); `test_cited_evidence_of_other_entry_downgraded` (ruling 2026-11-29, before Gate V1: a cited id whose `Evidence.entry_id` differs from the verdict's entry is missing -> `CITED_EVIDENCE_MISSING`, any label; WP-06 fusion re-checks it in `test_fusion_rejects_foreign_evidence_citation`); `test_kill_cancels_pending_model_call_child` (AC8, REG ARCH-02); `test_system_prompt_version_hash`; `test_edited_and_head_entries_excluded_from_payload` (AC10, C2).

**Required completion evidence:** pytest summary; one rendered envelope for a 2-entry generic fixture in the commit body.
**Definition of done:** Global DoD; any prompt text change bumps `PROMPT_VERSION`; classify stub replaced; skeleton test green.

---

## WP-19 Independent verifier

**ID:** WP-19
**Epic:** Lane 3 Edges
**Title:** VERIFYING stage with independent labels (no proposed label shown); agreement computed in code
**Priority:** P0. First P0 package to drop if late (cut line 3 in IMPLEMENTATION_ROADMAP), provided R9 and R10 are in.
**Complexity:** S (1.5 h)
**Dependencies:** WP-18
**Can run concurrently with:** WP-20, WP-06 (fusion consumes `VerifyStageOutput`), lane 2
**User story:** As a maintainer, I want a second model to label flagged entries without seeing the first model's answer, so that a single model's random error does not become a finding or a repair.
**Technical description:** REG MOD-03 and MPI §2 `VerifyItem`. Replace the `pipeline/verify.py` stub: select verdicts labelled `STALE_FACT`, `SUPERSEDED_DECISION` or `POLICY_CONFLICT`; none -> empty results, no call (ASM T10). Build requests with `build_verify_request` (WP-18), batches of at most 12, calls as `InFlightRegistry.run("model", ...)`. Truncation halves; refusal handled by the adapter (Haiku role retries with the classifier model). Any other failure -> `failed=True` (ASM §4.3). Agreement is computed in `pipeline/fusion.py` (WP-06) as label equality. The verifier is a quality control, never a security boundary (SAFETY.md wording in WP-26). If this package is cut, the VERIFYING stub stays and returns `failed=True`; ASM §4.3 then applies unchanged.
**Business justification:** Usefulness 25% (fewer false findings); Reliability 20%.
**Implementation scope:** `pipeline/verify.py`; audit `model.request` and `model.response`.
**Explicit non-goals:** No debate rounds; no repair checking (validator); no fusion (WP-06).
**Expected files and modules:** `src/contextproof_agent/pipeline/verify.py`, `tests/unit/pipeline/test_verify.py`.
**Input/output contracts:** `async run(ctx: RunContext) -> VerifyStageOutput` (`results`, `usage`, `failed`).
**Security requirements:** T03/T05 (verifier blind to the classifier's answer); T11 (cancellable calls); T20 (results only for requested refs).
**Acceptance criteria:**
1. Given only `VALID` and `INSUFFICIENT_EVIDENCE` verdicts, then no provider call and empty results.
2. Given a flagged verdict, then the JSON sent to the provider contains no proposed label, rationale, confidence or stale tokens.
3. Given a `ModelSchemaError` twice or `ModelPermanentError`, then `failed=True` and the stage does not raise.
4. Given 14 flagged entries, then two verify requests (12 and 2) are made.

**Tests:**
- Positive: `test_no_verify_call_when_nothing_flagged` (AC1); `test_verify_batches_of_12` (AC4).
- Verifier independence (ADR-025, owner WP-19, before Gate V2): `VerifyStageOutput.independent: bool` (domain field via coordinator) is false when the configured verifier model equals the classifier model, or any verify `usage.model` equals the classifier model (refusal retry or fallback answered by it); `test_verify_output_independent_false_after_classifier_answers`.
- Negative: `test_verifier_request_has_no_proposed_label` (AC2, REG MOD-03); `test_verify_failure_sets_failed` (AC3).
- Edge: `test_verify_results_only_for_requested_refs`; `test_kill_cancels_pending_verify_call`.

**Required completion evidence:** pytest summary.
**Definition of done:** Global DoD; verify stub replaced; skeleton test green.

---

## WP-20 GitHubForge

**ID:** WP-20
**Epic:** Lane 3 Edges
**Title:** GitHub adapter: reads with merge base and regular blobs, policy at default branch, Git Data API single-step repair branch, PR, comment, status
**Priority:** P0
**Complexity:** L (7 h)
**Dependencies:** WP-13, WP-14 (`diff_excerpt`, factory), WP-03 (discovery)
**Can run concurrently with:** WP-18, WP-19, lanes 1 and 2, proof packages up to V2
**User story:** As the agent in live mode, I want to read a pull request and write a complete repair branch to GitHub in one atomic step, so that the same pipeline acts on a real repository with nothing half-written.
**Technical description:** ForgePort `name="github"` using only the REST calls in API §7 GitHub REST calls used (revision 2), headers per §7, error mapping per CD C5 Forge adapters. Reads: PR files (100 per page, max 30 pages; above 3,000 files `changeset_too_large`; instruction or policy-target paths over 1 MB listed in `Snapshot.oversized_files`, ADR-024), compare `base...head` for `merge_base_commit.sha` (REG ARCH-05), trees `?recursive=1` keeping modes 100644 and 100755 only (REG SECF-02), contents at merge base, head and default-branch tip (policy file and the instruction files it names, REG SECF-04), PR head sha, refs, commits, issue comments, commit statuses, open PRs by head and by head prefix. Writes (REG SECF-06): `create_repair_branch(repo, branch, base_sha, files: dict[str, str], message)` (API §2.1) creates blobs, a tree on the parent's tree, a commit with parent `base_sha`, then `POST git/refs` at that commit, so the branch appears only complete; `open_pull_request`, `upsert_comment` (marker-based), `set_status` (140-char description). No merge, close, delete, label or force endpoints exist. The gateway (WP-10) performs the tamper check through `get_ref_sha`.
**Business justification:** Autonomy 30% and Demo 10% (real GitHub action); Engineering 15% (least-privilege API surface, ADR-011).
**Implementation scope:** `forge/github.py`; tests with `httpx.MockTransport` injected through `EgressClient`.
**Explicit non-goals:** No GraphQL, GitHub App auth, push triggers, fork writes or PR title/body reads for analysis (ADR-013); no retries inside the adapter.
**Expected files and modules:** `src/contextproof_agent/forge/github.py`, `tests/unit/forge/test_github_reads.py`, `tests/unit/forge/test_github_writes.py`, `tests/fixtures/github/*.json` (authored minimal responses).
**Input/output contracts:** ForgePort per API §2.1; `GitHubForge(egress: EgressClient, token: str, api_base: str = "https://api.github.com")`.
**Security requirements:** T07 (no destructive endpoints; writes only under `refs/heads/contextproof/`); T08 (token only in the Authorization header, never in errors); T09 (egress allowlist); T14 (page and file caps); T15 (malformed JSON and odd statuses mapped, never `KeyError`); T18 (paths URL-quoted).
**Acceptance criteria:**
1. Given a compare response with `merge_base_commit.sha` different from the base tip, then `Snapshot.merge_base_sha` equals it and base-side content is fetched at it.
2. Given a tree with a 120000 and a 160000 entry, then neither appears in `list_tree` and the dropped count is 2.
3. Given a PR whose base branch is not the default branch, then the policy file is fetched at the default branch.
4. Given `create_repair_branch` with two files, then the request sequence is blobs, tree, commit (parent `base_sha`), and exactly one `POST /git/refs` last.
5. Given an existing marked comment, then `upsert_comment` sends `PATCH /repos/{o}/{r}/issues/comments/{comment_id}`; otherwise `POST /repos/{o}/{r}/issues/{n}/comments` (`test_upsert_comment_patch_vs_post` asserts both exact paths; the mock transport fails any `/issues/{n}/comments/{id}` request).
6. Given a 403 with `x-ratelimit-remaining: 0`, then `ForgeRetryableError` with `retry_after_s` from the reset header.
7. Given the adapter class, then no method or request path for merge, delete, close or force exists.
8. (ruling 2026-11-29, before WP-10 integration) Given open PRs whose heads are a fork's `contextproof/repair/pr-7-1234567` and the same repo's `contextproof/repair/pr-7-x`, then `find_open_prs_by_head_prefix` returns neither (`test_github_repair_pr_lookup_same_repo_regex_only`).
9. (ruling 2026-11-29, HIGH, **blocks WP-20 merge**) Given a PR with a marked comment by another user (with and without an older agent comment), then `find_comment_by_marker` returns only the agent's comment (matched on `user.id` from `GET /user`, fetched once and cached), `upsert_comment` never PATCHes the foreign one (POSTs a new comment when the agent has none), and reconciliation never reports the foreign comment as `executed`; given an open repair-branch PR opened by another user, then it is not an existing repair PR (`test_comment_marker_requires_agent_author`, `test_upsert_never_edits_foreign_marked_comment`, `test_repair_pr_lookup_requires_agent_author`, `test_get_user_called_once_per_process`). FakeForge (coordinator) models a comment author so WP-10 reconciliation tests cover the foreign case (`test_reconcile_comment_ignores_foreign_marked_comment`); LocalForge needs no change (local comments are only ever written by the gateway).

**Tests:**
- Positive: `test_github_merge_base_from_compare` (AC1, REG ARCH-05); `test_create_repair_branch_single_ref_post` (AC4, REG SECF-06); `test_upsert_comment_patch_vs_post` (AC5); `test_required_headers`.
- Negative: `test_github_tree_drops_symlinks_and_submodules` (AC2, REG SECF-02); `test_rate_limit_403_retryable` (AC6); `test_token_never_in_errors`; `test_no_destructive_endpoints` (AC7).
- Edge: `test_github_policy_read_at_default_branch` (AC3, REG SECF-04); `test_changeset_too_large_flag`; `test_comment_pagination_cap`; `test_path_url_quoting`.

**Required completion evidence:** pytest summary; zero real network calls in unit tests (mock transport fails unexpected requests).
**Definition of done:** Global DoD; architecture test green (no `httpx` import here); factory `github` entry resolves.
