# E2 Repository analysis

Epic goal: turn a trigger into a bounded snapshot, atomic instruction entries and deterministic evidence, against both a local git sandbox and live GitHub.

Dependency note: both forge adapters need instruction-file discovery (LOW_LEVEL_DESIGN §2) to fill `Snapshot.instruction_files_*`, so CPA-020 and CPA-021 depend on the `discover_instruction_files` function from CPA-023. Merge CPA-023 early (it has no dependency beyond CPA-002).

---

## CPA-023 Instruction discovery and entry extraction

**ID:** CPA-023
**Epic:** E2 Repository analysis
**Title:** Discover instruction files and parse them into atomic entries with stable ids
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-002
**Can run concurrently with:** CPA-010, CPA-012, CPA-030, CPA-044, CPA-051

**User story:** As the classifier, I want every instruction file split into small, stably identified entries with line ranges and a normative flag, so that each claim can be judged and repaired independently.

**Technical description:** Pure functions implementing LOW_LEVEL_DESIGN §2 (discovery rules, line-scanner parser, splitting, id formula, line numbering) and §3 (normative detection). Policy marking (`protected`, `policy_rule_id`) is CPA-040; this story sets `protected=False`, `policy_rule_id=None`.

**Business justification:** Usefulness 25% (entry-level precision is what makes repairs reviewable); Reliability 20% (deterministic, crash-free parsing of hostile markdown).

**Implementation scope:**
- `discover_instruction_files(tree)` per LLD §2: basenames `AGENTS.md`, `CLAUDE.md` at any depth, `.github/copilot-instructions.md`; skip `node_modules/`, `vendor/`, `.git/`, `third_party/`; max 20 files, sorted path order; returns paths.
- `extract_entries(path, text)` per LLD §2 steps 1-9: headings, fenced blocks (``` and ~~~), bullets with continuation, nested bullets, table rows (skip separator), paragraphs, HTML comments retained, 2,000-char splitting, id formula with duplicate suffixing, 1-based inclusive lines.
- Text over 200 KB truncated to the first 200 KB before parsing; `extract_entries` returns `(entries, truncated: bool)` via a small result model.
- `is_normative(text)` per LLD §3 (both regexes).
- CRLF normalised to LF before parsing; line numbers count LF lines.
- `diff_entries(base, head) -> set[str]`: ids present at base and absent at head (used for `edited_in_pr`, see Gaps).

**Explicit non-goals:** No markdown library; no policy matching; no claim tokens (CPA-024); setext headings treated as paragraphs (LLD §2.1); no other formats (CPA-026).

**Expected files and modules:** `src/contextproof_agent/analysis/__init__.py`, `analysis/instructions.py`, `tests/unit/analysis/test_instructions.py`, `tests/fixtures/instructions/*.md` (authored samples: simple, nested bullets, fences with bullets inside, tables, CRLF, unicode, duplicate entries, unterminated fence, 2,500-char paragraph).

**Input/output contracts:**
```python
def discover_instruction_files(tree: Sequence[str]) -> list[str]
class ExtractionResult(BaseModel):  # frozen, extra=forbid
    entries: tuple[Entry, ...]
    truncated: bool
def extract_entries(path: str, text: str) -> ExtractionResult
def is_normative(text: str) -> bool
def removed_entry_ids(base: Sequence[Entry], head: Sequence[Entry]) -> set[str]
```
`Entry` per API_CONTRACTS §1.

**Security requirements:** T14 (200 KB cap, 20-file cap, linear-time scanning; regexes must not backtrack catastrophically: test a 200 KB single-line input completes under 1 s); T15 (unterminated fences, binary-looking text and empty files never raise); T18 (paths returned verbatim from the tree, never joined with filesystem paths here).

**Acceptance criteria:**
1. Given a tree containing `AGENTS.md`, `docs/CLAUDE.md`, `node_modules/x/AGENTS.md`, `.github/copilot-instructions.md` and `agents.md`, when discovered, then exactly the first, second and fourth are returned.
2. Given a file with a heading `## Testing` and bullet `- Run \`npm test\``, when extracted, then one bullet entry has `heading_path == ("Testing",)`, correct lines, and id matching the LLD §2.8 formula.
3. Given the same text with extra internal whitespace and moved to different lines, when extracted, then the entry id is unchanged.
4. Given a fenced block containing lines starting with `- `, when extracted, then it is one `code_block` entry, not bullets.
5. Given a markdown table, when extracted, then each data row is a `table_row` entry and the `|---|` row is not.
6. Given a 2,500-char paragraph, when extracted, then it becomes two entries each <= 2,000 chars with distinct ids.
7. Given an unterminated fence, when extracted, then the fence runs to end of file as one entry and no exception is raised.
8. Given `"NEVER commit secrets"` and `"never use npm"` and `"Use pnpm"`, when `is_normative` runs, then results are True, True, False.
9. Given a 200 KB single line, when extracted, then it completes in under 1 second.

**Tests:**
- Positive: `test_discovery_rules` (AC1); `test_bullet_entry_heading_and_lines` (AC2); `test_table_rows` (AC5); `test_normative_detection` (AC8, parametrised).
- Negative: `test_unterminated_fence_no_crash` (AC7); `test_empty_file_no_entries`; `test_discovery_caps_at_20`.
- Edge: `test_id_stable_under_whitespace_and_moves` (AC3); `test_fence_contains_bullets` (AC4); `test_long_paragraph_split` (AC6); `test_duplicate_text_suffixing`; `test_crlf_line_numbers`; `test_html_comment_kept`; `test_nested_bullet_separate_entries`; `test_large_single_line_fast` (AC9); `test_truncation_over_200kb`.

**Required completion evidence:** pytest summary line for `tests/unit/analysis/test_instructions.py`; ruff clean; output of a one-off script printing the entries of `tests/fixtures/instructions/simple.md` (id, kind, lines) in the commit message.

**Definition of done:** Global DoD (docs/planning/DEFINITION_OF_DONE.md) plus: functions are pure (no I/O); every LLD §2 step has at least one test.

---

## CPA-020 LocalForge and the `local open-pr` synthetic webhook

**ID:** CPA-020
**Epic:** E2 Repository analysis
**Title:** Local git forge adapter (reads and writes) and signed synthetic `pull_request` trigger CLI
**Priority:** P0
**Complexity:** L
**Dependencies:** CPA-002, CPA-010, CPA-023 (discovery function); CPA-044 (egress client, for the CLI's POST to `127.0.0.1`)
**Can run concurrently with:** CPA-021, CPA-022, CPA-024, CPA-030..034, CPA-040..043, CPA-060

**User story:** As a judge with no GitHub account and no API key, I want a real local git repository to behave like a GitHub repository, so that the agent's full pipeline, including branches, commits, PRs, comments and statuses, runs on my machine.

**Technical description:** Implement `ForgePort` (API_CONTRACTS §2.1) with `name="local"` per LOW_LEVEL_DESIGN §14, snapshot bounds per LLD §4 (local branch), and the `contextproof local open-pr` CLI per LLD §15. Local repos are registered as `local/<dirname>`; the adapter maps `RepoRef` to a directory under a configured root (`examples/` and `var/local-repos/`) plus explicitly registered paths. PR/comment/status writes go to the `local_*` tables (DATA_ARCHITECTURE §2).

**Business justification:** Judge path under 15 minutes (rule 4, PRD F18); Demo 10%; Autonomy 30% (same pipeline, real git actions in a sandbox, rule 3).

**Implementation scope:**
- `LocalForge(db, repo_dirs: Mapping[str, Path])` resolving `RepoRef.full_name` to a directory; unknown repo -> `ForgeNotFound`.
- All git calls: `subprocess.run(["git", "-C", str(dir), ...], check=True, capture_output=True, timeout=20, text=True)` with argument lists; any path or ref argument placed after `--` where git supports it; refs validated against `^[A-Za-z0-9._/-]{1,200}$` and must not start with `-`.
- `snapshot`: changed files from `git diff --name-status -M50% base head`; per-file patches from `git diff --find-renames=50% --no-color --unified=3 base..head -- <path>`; diff excerpt via `build_diff_excerpt` (below); instruction files from `discover_instruction_files(git ls-tree -r --name-only <sha>)` at base and head, content via `git show <sha>:<path>`.
- `build_diff_excerpt(patches, instruction_paths, base_instruction_texts, max_chars) -> (str, bool)` in `forge/base.py` (shared with CPA-021): ordering (a) instruction files, (b) changed files whose path or any parent directory appears verbatim in any base instruction file text (see Gaps), (c) others by ascending patch size; omissions per LLD §4 (lockfile list, > 200 KB, binary).
- `read_file`, `list_tree`, `find_open_pr_by_head` (row in `local_pull_requests` with `state='open'` and matching head), `find_comment_by_marker`.
- Writes: `create_branch` (`git branch <name> <sha>`, fails if exists -> `ForgePermanentError(code="BRANCH_EXISTS")`), `put_file` via temporary `git worktree add` + commit with author `ContextProof Agent <agent@contextproof.invalid>` + `git worktree remove --force`, `open_pull_request` (row, `opened_by='agent'`, URL `local://<repo>/pull/<n>`), `upsert_comment` (UNIQUE `(repo, pr_number, marker)` upsert), `set_status` (upsert).
- CLI `contextproof local open-pr --repo DIR --head BRANCH [--base main] [--title T] [--server URL]`: resolve shas with `git rev-parse`, insert `local_pull_requests` row (`opened_by='human'`), build the minimal payload of LLD §15, sign with the local webhook secret, POST via `EgressClient` to `http://127.0.0.1:<port>/webhooks/github` with delivery id `local-<uuid4>`; print the job id from the 202 response.
- Local webhook secret: `GITHUB_WEBHOOK_SECRET` if set; else read `var/local-secret`; else create it (32 bytes, `secrets.token_urlsafe`, file mode 0600). The server (Settings) uses the same resolution in local mode (see Gaps).

**Explicit non-goals:** No merge, no branch deletion, no worktree left behind; no remote push; no multi-commit squashing; writes are not gated here (the gateway, CPA-042, is the only caller).

**Expected files and modules:** `src/contextproof_agent/forge/local.py`, `forge/base.py` (add `build_diff_excerpt`), `cli.py` (add `local open-pr`), `tests/integration/forge/test_local_forge.py`, `tests/unit/forge/test_diff_excerpt.py`, `tests/fixtures/` helper `make_git_repo(tmp_path)` building a small history in a test.

**Input/output contracts:** ForgePort per API_CONTRACTS §2.1;
```python
class LocalForge(ForgePort):
    name: Literal["local"] = "local"
    def __init__(self, db: Database, repo_dirs: Mapping[str, Path]) -> None
def build_diff_excerpt(patches: Sequence[tuple[ChangedFile, str | None, int]],  # file, patch text or None, size bytes
                       instruction_paths: set[str], base_instruction_texts: Sequence[str],
                       max_chars: int) -> tuple[str, bool]
def resolve_local_webhook_secret(settings: Settings, var_dir: Path) -> str
```
Payload shape: LLD §15. Errors: `ForgeNotFound`, `ForgePermanentError`, (`subprocess.TimeoutExpired` mapped to `ForgeRetryableError`).

**Security requirements:** T18 (argument lists only, ref regex, `--` separators, path from tree only; test with ref `--upload-pack=x` and path `../../etc/passwd` rejected); T01 (synthetic webhooks are HMAC-signed, no unsigned side door, ADR-005); T08 (local secret file mode 0600, never printed); T07 (no code path writes to the base branch: `put_file` refuses branch names not starting `contextproof/` as a second line of defence, raising `ForgePermanentError("REF_NOT_ALLOWED")`); T15 (git errors mapped, never raw stack traces upward).

**Acceptance criteria:**
1. Given a test repo where `main` has `AGENTS.md` and `scripts/test.sh` and branch `feature` renames it to `tools/test.sh`, when `snapshot` runs, then `changed_files` contains one `renamed` entry with `previous_path="scripts/test.sh"` and `instruction_files_base` contains `AGENTS.md`.
2. Given patches exceeding `max_diff_chars`, when the excerpt is built, then instruction-file patches come first, `diff_truncated` is True, and `package-lock.json` is never included.
3. Given `create_branch("contextproof/repair/pr-1-abc1234", sha)` then `put_file` on it, when inspected with git, then the branch has one new commit by `ContextProof Agent` changing only that file, and no worktree remains (`git worktree list` shows one entry).
4. Given `put_file` with branch `main`, when called, then `ForgePermanentError` with code `REF_NOT_ALLOWED` and the repo is unchanged.
5. Given `upsert_comment` called twice with the same marker, when `local_comments` is read, then one row exists with the second body.
6. Given a running app (TestClient or uvicorn on a random port) and the CLI `local open-pr`, when executed, then the server returns 202 and a `QUEUED` job exists whose trigger shas equal `git rev-parse` output.
7. Given a ref argument `--upload-pack=touch /tmp/x`, when any read method is called, then it is rejected before invoking git.
8. Given no `GITHUB_WEBHOOK_SECRET`, when the secret is resolved twice, then the same value is returned and `var/local-secret` has mode 0600.

**Tests:**
- Positive: `test_snapshot_rename_detected` (AC1); `test_branch_and_put_file_commit` (AC3); `test_open_pr_and_find_by_head`; `test_set_status_upsert`; `test_cli_open_pr_enqueues_job` (AC6).
- Negative: `test_put_file_refuses_non_contextproof_branch` (AC4); `test_unknown_repo_not_found`; `test_create_branch_exists_error`; `test_option_like_ref_rejected` (AC7); `test_path_traversal_read_returns_none_or_rejected`.
- Edge: `test_diff_excerpt_ordering_and_truncation` (AC2); `test_lockfile_and_binary_omitted`; `test_comment_upsert_single_row` (AC5); `test_worktree_cleaned_on_commit_failure`; `test_local_secret_persisted_0600` (AC8); `test_git_timeout_maps_retryable`.

**Required completion evidence:** pytest summary lines for both test files; ruff clean; terminal transcript of `contextproof local open-pr` against a running server showing the 202 job id, pasted in the commit message.

**Definition of done:** Global DoD plus: no `shell=True` anywhere (grep check in commit message); temporary worktrees always removed (`finally`).

---

## CPA-021 GitHubForge read operations

**ID:** CPA-021
**Epic:** E2 Repository analysis
**Title:** GitHub REST adapter: snapshot, file and tree reads, PR and comment lookup
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-002, CPA-044 (egress client), CPA-023 (discovery), CPA-020 (`build_diff_excerpt` in `forge/base.py`; if not merged, implement it here per CPA-020 spec and let CPA-020 reuse it)
**Can run concurrently with:** CPA-020, CPA-024, CPA-030..034, CPA-040..043, CPA-060

**User story:** As the agent in live mode, I want to read a pull request's changes and the instruction files at both commits from GitHub, so that the same pipeline runs on a real sandbox repository.

**Technical description:** Implement the read half of `ForgePort` (`name="github"`) using only the REST calls listed in API_CONTRACTS §7 (read), headers from §7, error mapping from COMPONENT_DESIGN C5, pagination limit 30 pages (truncate and flag), and snapshot bounds from LLD §4 (GitHub branch: patches from the PR files endpoint; files without `patch` listed but not excerpted). Push triggers use the compare endpoint.

**Business justification:** Autonomy 30% and Demo 10% (live unattended run on GitHub); Engineering 15% (tight API surface).

**Implementation scope:**
- `GitHubForge(egress: EgressClient, token: str, api_base="https://api.github.com")`; `Authorization: Bearer <token>` added per request, never logged.
- `snapshot(trigger, max_diff_chars)`: PR -> `GET /pulls/{n}/files` (100 per page, max 30 pages; > 3,000 files raises `ForgePermanentError("CHANGESET_TOO_LARGE")` for the state machine to SKIP); push -> `GET /compare/{base}...{head}`. Map `status` values (`added`, `modified`, `removed`, `renamed`; `copied`/`changed` -> `modified`) and `previous_filename`.
- Instruction files: `GET /git/trees/{sha}?recursive=1` at base and head (if response `truncated: true`, flag and continue with returned paths), discovery via CPA-023, contents via `read_file`.
- `read_file(repo, path, ref)`: `GET /contents/{path}?ref=` with URL-quoted path; base64 decode; 404 -> `None`; files > 1 MB (contents API returns no content) -> `None` plus audit-worthy flag in return of snapshot.
- `list_tree` with in-adapter cache per `(repo, ref)`.
- `find_open_pr_by_head(repo, branch)`: `GET /pulls?head={owner}:{branch}&state=open` -> `html_url` or None.
- `find_comment_by_marker(repo, pr, marker)`: paginate issue comments (max 30 pages), return id of first whose body contains `marker`.
- Error mapping (C5): 404 -> `ForgeNotFound`; 401/422 -> `ForgePermanentError`; 403 with `x-ratelimit-remaining: 0` or secondary-rate-limit message -> `ForgeRetryableError(retry_after_s=reset-now or Retry-After)`; other 403 -> permanent; 429/5xx/timeouts/connection errors -> retryable.

**Explicit non-goals:** No write methods (CPA-022); no GraphQL; no GitHub App auth; no fetching of PR title/body for analysis (ADR-013); no retry loop (RetryPolicy CPA-051 owns retries).

**Expected files and modules:** `src/contextproof_agent/forge/github.py`, `tests/unit/forge/test_github_reads.py` (httpx `MockTransport` injected through the egress client), `tests/fixtures/github/*.json` (authored minimal responses: pr_files page 1/2, compare, tree, contents, comments, rate_limited 403).

**Input/output contracts:** ForgePort read methods per API_CONTRACTS §2.1;
```python
class GitHubForge(ForgePort):
    name: Literal["github"] = "github"
    def __init__(self, egress: EgressClient, token: str, api_base: str = "https://api.github.com") -> None
```
Requires `EgressClient` to accept an injectable `transport` for tests (see Gaps).

**Security requirements:** T08 (token only in the Authorization header; egress redaction covers logs; test that no log line or exception message contains the token); T09 (all calls via egress allowlist; `api_base` host must be allowlisted); T14 (30-page cap, 3,000-file cap, diff bound); T15 (malformed JSON, missing fields, unexpected status values -> mapped errors or skipped files, never an uncaught KeyError); T18 (paths URL-quoted; never used as local filesystem paths); T17 (fork PRs read via base repo with head sha; no special write handling here).

**Acceptance criteria:**
1. Given mocked PR files across two pages including a rename and a file without `patch`, when `snapshot` runs, then all files appear in `changed_files`, the rename has `previous_path`, and the patchless file is absent from `diff_excerpt` with `diff_truncated` True.
2. Given mocked trees and contents, when `snapshot` runs, then `instruction_files_base` and `_head` contain decoded text keyed by path.
3. Given a push trigger, when `snapshot` runs, then the compare endpoint is called and the pulls endpoint is not.
4. Given a 403 with `x-ratelimit-remaining: 0` and `x-ratelimit-reset` 30 s ahead, when any read runs, then `ForgeRetryableError` with `retry_after_s` about 30.
5. Given a 404 on contents, when `read_file` runs, then it returns `None`.
6. Given 31 pages of comments, when `find_comment_by_marker` runs, then it stops after 30 requests.
7. Given any request, when captured by the mock transport, then headers include `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `User-Agent: contextproof-agent`.
8. Given 3,001 changed files, when `snapshot` runs, then `ForgePermanentError` code `CHANGESET_TOO_LARGE`.

**Tests:**
- Positive: `test_pr_snapshot_pagination_and_rename` (AC1); `test_snapshot_instruction_files_decoded` (AC2); `test_push_uses_compare` (AC3); `test_find_open_pr_by_head`; `test_required_headers` (AC7).
- Negative: `test_rate_limit_403_retryable` (AC4); `test_contents_404_none` (AC5); `test_401_permanent`; `test_5xx_retryable`; `test_malformed_json_maps_error`; `test_token_never_in_errors`.
- Edge: `test_comment_pagination_cap` (AC6); `test_changeset_too_large` (AC8); `test_tree_truncated_flag`; `test_path_url_quoting` (path with spaces and `#`); `test_copied_status_maps_modified`.

**Required completion evidence:** pytest summary line for `tests/unit/forge/test_github_reads.py`; ruff clean. Optional live evidence (if a sandbox token is available): output of one `snapshot` against the sandbox repo, with the token redacted.

**Definition of done:** Global DoD plus: zero real network calls in unit tests (mock transport only); architecture test still passes (no `httpx` import in `forge/github.py`).

---

## CPA-022 GitHubForge write operations

**ID:** CPA-022
**Epic:** E2 Repository analysis
**Title:** GitHub REST adapter: branch, file commit, pull request, comment upsert, commit status
**Priority:** P0
**Complexity:** M
**Dependencies:** CPA-021
**Can run concurrently with:** CPA-024, CPA-033, CPA-034, CPA-040..043, CPA-050, CPA-053

**User story:** As the action gateway in live mode, I want reliable, minimal GitHub write primitives, so that verified repairs become a branch, a commit and a pull request, and results become a comment and two statuses.

**Technical description:** Implement the write half of `ForgePort` using only the write calls in API_CONTRACTS §7. Error responses must carry enough detail for state-machine reconciliation (AGENT_STATE_MACHINE §6). These methods are called only by `ActionGateway` (ADR-003, enforced by the architecture test from CPA-002).

**Business justification:** Autonomy 30% (it has to act, rule 3); Reliability 20% (reconcilable errors); Engineering 15% (least-privilege API surface, ADR-011).

**Implementation scope:**
- `create_branch`: `POST /git/refs` `{"ref": "refs/heads/<branch>", "sha": from_sha}` -> returns sha. 422 "Reference already exists" -> `ForgePermanentError(code="BRANCH_EXISTS")`.
- `put_file`: `GET /contents/{path}?ref=<branch>` to obtain the existing blob `sha` (404 -> new file), then `PUT /contents/{path}` with `message`, base64 `content`, `branch`, `sha?`; returns `commit.sha`.
- `open_pull_request`: `POST /pulls` `{head, base, title, body}` -> `html_url`. 422 "A pull request already exists" -> look up via `find_open_pr_by_head` and return it.
- `upsert_comment`: `find_comment_by_marker`; found -> `PATCH /issues/comments/{id}`; else `POST /issues/{n}/comments`; returns comment id as string. Body must contain the marker (assert, raise `ValueError` if not).
- `set_status`: `POST /statuses/{sha}` `{state, context, description}`; description truncated to 140 chars.
- Error mapping identical to CPA-021.

**Explicit non-goals:** No merge, close, delete, label, review, or force-update endpoints (they must not exist in the adapter); no Git Data multi-file commits; no scope checks (gateway responsibility, CPA-042).

**Expected files and modules:** `src/contextproof_agent/forge/github.py` (extend), `tests/unit/forge/test_github_writes.py`.

**Input/output contracts:** ForgePort write methods per API_CONTRACTS §2.1 (return types: sha, commit sha, PR URL, comment id, None).

**Security requirements:** T07 (no endpoint for merge/delete/force push exists; test asserts the adapter class has no such methods and no request path matches `/merge`, `DELETE`, or `force`); T17 (adapter does not special-case forks; gateway forbids; test documents that); T08 (token not in errors); T16 (body passed through unchanged; mention neutralising happens in the composer, but the adapter test asserts it does not add mentions); T15 (422 variants mapped as specified).

**Acceptance criteria:**
1. Given mocked responses, when `create_branch` runs, then the request body ref is `refs/heads/<branch>` and the returned sha matches.
2. Given an existing file on the branch, when `put_file` runs, then the PUT includes the existing blob `sha`; given a missing file, the PUT omits it.
3. Given a 422 "already exists" on `POST /pulls`, when `open_pull_request` runs, then it returns the URL from `find_open_pr_by_head` without raising.
4. Given an existing marked comment, when `upsert_comment` runs, then a PATCH (not POST) is sent; given none, a POST.
5. Given a description of 200 chars, when `set_status` runs, then the sent description has 140 chars.
6. Given a 422 "Reference already exists", when `create_branch` runs, then `ForgePermanentError` code `BRANCH_EXISTS`.
7. Given the adapter class, when inspected, then no method or request path for merge, delete or close exists.

**Tests:**
- Positive: `test_create_branch_request` (AC1); `test_put_file_with_and_without_sha` (AC2); `test_upsert_comment_patch_vs_post` (AC4); `test_set_status_request`.
- Negative: `test_create_branch_exists_error` (AC6); `test_upsert_requires_marker_in_body`; `test_put_file_403_permanent`; `test_open_pr_5xx_retryable`.
- Edge: `test_open_pr_already_exists_returns_existing` (AC3); `test_status_description_truncated` (AC5); `test_no_destructive_endpoints` (AC7); `test_unicode_content_base64_roundtrip`.

**Required completion evidence:** pytest summary line for `tests/unit/forge/test_github_writes.py`; ruff clean. Live evidence is collected later in CPA-081.

**Definition of done:** Global DoD plus: architecture test passes (writes only referenced from `actions/gateway.py` once CPA-042 lands).

---

## CPA-024 Claim tokens, deterministic evidence and P0 entry cap

**ID:** CPA-024
**Epic:** E2 Repository analysis
**Title:** Extract claim tokens from entries and run deterministic base/head evidence checks, with the P0 entry cap
**Priority:** P0
**Complexity:** L
**Dependencies:** CPA-023 (and the `ForgePort` protocol from CPA-002; tests use an in-memory fake forge)
**Can run concurrently with:** CPA-020..022, CPA-030..034, CPA-040, CPA-042..044, CPA-050..053, CPA-060

**User story:** As the classifier and repair validator, I want every checkable claim in an entry tested against the base and head trees, so that verdicts and repairs are grounded in facts the code itself provides.

**Technical description:** Implement LOW_LEVEL_DESIGN §5.1 (claim token extraction table, ordering, dedupe, 12-token cap), §5.2 (evidence kinds and value encodings, deterministic `E1..En` id assignment, 200-read cap with per-run cache), §5.3 (deterministic flag) and §12 P0 (cap and priority order). Returns the `EvidenceBundle` of COMPONENT_DESIGN C6.

**Business justification:** Usefulness 25% (repairs grounded in evidence); Reliability 20% (deterministic checks resist injection and hallucination); Engineering 15% (evidence ids make every decision traceable).

**Implementation scope:**
- `extract_claims(entry, manifest_names)` per LLD §5.1 (path regexes keep leading dots, strip trailing punctuation, ignore URLs; command prefixes list; script derivation for npm/pnpm/yarn/bun/make/just/uv/poetry; version regex; dependency lookup; symbol regex 3..80 chars).
- Manifest parsing helpers for base and head: `package.json` (scripts, dependencies, devDependencies, engines.node, workspaces), `Makefile` targets, `justfile` recipes, `pyproject.toml` (stdlib `tomllib`: `[project.scripts]`, `[tool.poetry.scripts]`, `[project].dependencies`, `requires-python`), `requirements*.txt`, `.nvmrc`, `.node-version`, `.python-version`, `go.mod`, `Cargo.toml`. Malformed manifests are treated as absent (and noted in `detail`).
- Evidence checks per LLD §5.2 table, including path resolution against repo root and the instruction file's directory, directory-prefix existence, rename matching (token equals `previous_path` or is a directory prefix of it), `SYMBOL_PRESENT` bounded to changed text files only, `FILE_TOUCHED`.
- Deterministic id assignment after all checks: order by (entry order, token order, kind order as listed in `EvidenceKind`).
- `deterministic_flags[entry_id]` contains `"DETERMINISTIC_PATH_MISSING"` per LLD §5.3.
- P0 cap per LLD §12: priority (1) protected, (2) any `changed=true`, (3) any `FILE_TOUCHED` touched, (4) normative, (5) file order; `capped_count` = dropped entries. Evidence is still computed for capped entries? No: compute evidence for all (needed for priority), return only evidence of evaluated entries.
- Read budget: max 200 `read_file` calls per run (cache hits do not count); beyond that checks return `n/a`.

**Explicit non-goals:** No model calls; no relevance scoring beyond LLD §12 P0 (CPA-025); no full-repo grep; no execution of any command found in entries.

**Expected files and modules:** `src/contextproof_agent/analysis/claims.py`, `analysis/evidence.py`, `analysis/relevance.py` (P0 cap only), `tests/unit/analysis/test_claims.py`, `tests/unit/analysis/test_evidence.py`, `tests/unit/analysis/fake_forge.py` (in-memory `ForgePort` read implementation keyed by `(ref, path)`).

**Input/output contracts:**
```python
def extract_claims(entry: Entry, manifest_names: set[str]) -> list[ClaimToken]
class EvidenceBundle(BaseModel):   # frozen, extra=forbid (COMPONENT_DESIGN C6)
    evidence: tuple[Evidence, ...]
    evaluated_entry_ids: tuple[str, ...]
    capped_count: int
    deterministic_flags: dict[str, list[str]]
async def collect_evidence(snapshot: Snapshot, entries: Sequence[Entry], forge: ForgePort,
                           *, max_entries: int, max_reads: int = 200) -> EvidenceBundle
def apply_entry_cap(entries: Sequence[Entry], evidence: Sequence[Evidence], max_entries: int) -> tuple[list[str], int]
```
`Evidence` and `ClaimToken` per API_CONTRACTS §1.

**Security requirements:** T03/T15 (evidence comes only from tree and manifest facts, never from model output; malformed manifests and hostile entry text cannot crash the stage); T14 (12 tokens per entry, 200 reads, symbol check bounded to changed files, regexes linear: test 2,000-char adversarial entry under 100 ms); T18 (tokens are compared as strings against tree paths; never resolved on the local filesystem; `..` segments simply fail to match); T20 (ids assigned deterministically so the fusion stage can detect hallucinated ids).

**Acceptance criteria:**
1. Given entry text ``Run `npm run test:unit` before `.github/workflows/ci.yml` changes``, when claims are extracted, then tokens include command `npm run test:unit`, script `test:unit`, and path `.github/workflows/ci.yml` (leading dot kept).
2. Given `scripts/test.sh` existing at base and renamed to `tools/test.sh` at head, when evidence runs, then `PATH_EXISTS` is `exists`/`missing` with `changed=True`, a `PATH_RENAMED` row has head `tools/test.sh`, and no `DETERMINISTIC_PATH_MISSING` flag is set.
3. Given a path missing at head with no rename, when evidence runs, then the entry's flags contain `DETERMINISTIC_PATH_MISSING`.
4. Given package.json scripts lose `lint` at head, when an entry mentions `npm run lint`, then `SCRIPT_EXISTS` is `defined`/`undefined`.
5. Given `.nvmrc` changes `18` -> `20` and an entry says "Node 18", when evidence runs, then `VERSION_DECLARED` subject `node=18` has base `18`, head `20`.
6. Given the same inputs run twice, when compared, then evidence ids and order are identical.
7. Given 50 entries and `max_entries=40`, when capped, then protected and changed-evidence entries are kept first and `capped_count == 10`.
8. Given a fake forge that counts reads and 300 distinct files to read, when evidence runs, then at most 200 reads occur and later checks have value `n/a`.
9. Given a malformed `package.json`, when evidence runs, then no exception occurs and script checks report `undefined` with a `detail` noting the parse failure.
10. Given entry text `see https://example.com/a/b.md`, when claims run, then no path token is produced from the URL.

**Tests:**
- Positive: `test_claims_command_script_path` (AC1); `test_rename_evidence` (AC2); `test_script_removed` (AC4); `test_version_changed` (AC5); `test_dependency_declared_present_absent`; `test_symbol_present_counts_changed_files`.
- Negative: `test_path_missing_flag` (AC3); `test_malformed_manifest_no_crash` (AC9); `test_url_not_path` (AC10); `test_dotdot_token_does_not_match`.
- Edge: `test_evidence_ids_deterministic` (AC6); `test_entry_cap_priority` (AC7); `test_read_budget_cap` (AC8); `test_token_cap_12`; `test_path_relative_to_instruction_dir` (`docs/AGENTS.md` mentioning `guide.md`); `test_directory_prefix_exists`; `test_adversarial_entry_fast`.

**Required completion evidence:** pytest summary lines for both test files; ruff clean; printed `EvidenceBundle` for the rename fixture (AC2) in the commit message.

**Definition of done:** Global DoD plus: every row of LLD §5.1 and §5.2 tables has a test; no network or filesystem I/O outside the `ForgePort` passed in.

---

## CPA-025 Relevance scoring for the entry cap (P1)

**ID:** CPA-025
**Epic:** E2 Repository analysis
**Title:** Lexical relevance ranking inside the lowest cap priority group
**Priority:** P1
**Complexity:** S
**Dependencies:** CPA-024
**Can run concurrently with:** any P1 story; must not start before all P0 acceptance tests pass (PRD §5.2)

**User story:** As a maintainer of a repository with long instruction files, I want the entries most related to the diff evaluated first, so that the cap drops the least relevant entries rather than the last ones in the file.

**Technical description:** Implement the P1 addition of LOW_LEVEL_DESIGN §12: within priority group (5), rank entries by a lexical overlap score between entry words and changed file paths plus diff identifiers. Scoring definition used by this story (see Gaps): words = lowercase `[a-z0-9_]{3,}` tokens; diff vocabulary = path segments of changed files plus identifiers from `+`/`-` lines of `diff_excerpt`; score = |entry words ∩ diff vocabulary| / |entry words| (0 if no words); ties broken by file order.

**Business justification:** Usefulness 25% (better recall on large files); Reliability 20% (cap behaviour is explainable).

**Implementation scope:** `relevance_score(entry, vocabulary) -> float`; `diff_vocabulary(snapshot) -> set[str]`; integrate into `apply_entry_cap` for group (5) only; groups (1)-(4) unchanged.

**Explicit non-goals:** No embeddings, no model calls, no new dependencies, no change to groups (1)-(4).

**Expected files and modules:** `src/contextproof_agent/analysis/relevance.py`, `tests/unit/analysis/test_relevance.py`.

**Input/output contracts:**
```python
def diff_vocabulary(snapshot: Snapshot) -> set[str]
def relevance_score(entry: Entry, vocabulary: set[str]) -> float   # 0.0..1.0
```
`apply_entry_cap` signature unchanged (gains an optional `vocabulary: set[str] | None = None`).

**Security requirements:** T14 (vocabulary capped at 20,000 tokens; scoring linear); T15 (empty diff -> all scores 0, order falls back to file order).

**Acceptance criteria:**
1. Given two group-(5) entries where only one mentions a changed path segment, when capped to one, then that entry is kept.
2. Given an empty diff, when capped, then order equals file order.
3. Given entries in groups (1)-(4), when scored, then their relative order is unchanged from CPA-024.

**Tests:**
- Positive: `test_relevant_entry_kept` (AC1); `test_score_bounds`.
- Negative: `test_empty_diff_file_order` (AC2).
- Edge: `test_higher_groups_unaffected` (AC3); `test_vocabulary_cap`.

**Required completion evidence:** pytest summary line; ruff clean.

**Definition of done:** Global DoD plus: CPA-024 tests still pass unchanged.

---

## CPA-026 Additional instruction formats (P1)

**ID:** CPA-026
**Epic:** E2 Repository analysis
**Title:** Discover and parse `.cursor/rules/*.mdc`, `GEMINI.md` and `SKILL.md`
**Priority:** P1
**Complexity:** S
**Dependencies:** CPA-023
**Can run concurrently with:** any P1 story; after all P0 acceptance tests pass

**User story:** As a maintainer whose team uses Cursor, Gemini CLI or Claude skills, I want those instruction files checked too, so that every agent in the repository gets correct guidance.

**Technical description:** Extend discovery (PRD G2) with basenames `GEMINI.md`, `SKILL.md` (any depth) and files matching `.cursor/rules/*.mdc`, keeping all LLD §2 skip rules and the 20-file cap. `.mdc` files begin with a YAML front-matter block; the parser skips a leading `---` ... `---` block before line scanning while keeping original line numbers (see Gaps). Entries from these files use the same `Entry` model.

**Business justification:** Usefulness 25% (broader coverage of real agent setups).

**Implementation scope:** discovery additions; front-matter skipping for any instruction file whose first line is exactly `---` (closing `---` within the first 50 lines; otherwise treat as normal text); line numbers remain file-relative.

**Explicit non-goals:** No interpretation of front-matter fields (e.g. Cursor `globs`); no `.cursorrules` legacy file; no policy semantics changes.

**Expected files and modules:** `src/contextproof_agent/analysis/instructions.py` (extend), `tests/unit/analysis/test_instruction_formats.py`, `tests/fixtures/instructions/rule.mdc`, `GEMINI.md`, `SKILL.md`.

**Input/output contracts:** unchanged signatures from CPA-023.

**Security requirements:** T14 (caps unchanged); T15 (unterminated front matter does not swallow the file beyond 50 lines and never raises); front matter is never parsed with YAML here (no `yaml.load` on untrusted content).

**Acceptance criteria:**
1. Given a tree with `.cursor/rules/a.mdc`, `pkg/GEMINI.md`, `skills/x/SKILL.md`, `.cursor/a.mdc`, when discovered, then the first three are returned and `.cursor/a.mdc` is not.
2. Given an `.mdc` file with 4 lines of front matter followed by a bullet on line 6, when extracted, then the only entry is the bullet with `line_start == 6`.
3. Given a file starting with `---` and no closing marker within 50 lines, when extracted, then entries are produced from line 1 as normal text.

**Tests:**
- Positive: `test_new_formats_discovered` (AC1); `test_mdc_front_matter_skipped` (AC2).
- Negative: `test_cursor_non_rules_dir_ignored`.
- Edge: `test_unterminated_front_matter` (AC3); `test_twenty_file_cap_includes_new_formats`.

**Required completion evidence:** pytest summary line; ruff clean.

**Definition of done:** Global DoD plus: CPA-023 tests still pass unchanged.

---

## Gaps found

> Architect resolution (2026-11-28): the gaps below are resolved in docs/architecture/LOW_LEVEL_DESIGN.md §16 and the updated contracts (API_CONTRACTS §1.0, reason code `MODEL_UNAVAILABLE`, `put_file` `scope` param, ADR-017). Where §16 differs from a story\'s stop-gap choice, §16 wins.

1. **Snapshot depends on analysis.** LLD §4(b) orders the diff excerpt by "files referenced by any claim token of a base entry", but `ForgePort.snapshot` runs before entry extraction and claim tokens (CPA-024). To avoid a forge -> claims dependency, CPA-020/021 implement (b) as "changed file whose path or any parent directory appears verbatim in a base instruction file's text". Recommend amending LLD §4(b) to this definition.
2. **Local webhook secret.** LLD §13 says the default local-mode secret is "random per process", but LLD §15 says the CLI reads it from `.env` or `var/local-secret`. A per-process random value cannot be read by a separate CLI process. CPA-020 persists the generated secret to `var/local-secret` (0600) and both server and CLI use `resolve_local_webhook_secret`. Recommend amending LLD §13.
3. **`edited_in_pr` missing from the `Entry` contract** (API_CONTRACTS §1) though LLD §2 and §6 R2 use it. CPA-023 provides `removed_entry_ids(base, head)`; the field itself needs an ADR (also listed in E0 gaps).
4. **Egress client test hook.** COMPONENT_DESIGN C12 defines `EgressClient(allowed_hosts, timeout_s=20)` with no way to inject a mock transport; CPA-021/022 unit tests need `transport: httpx.AsyncBaseTransport | None = None`. CPA-044 should add it.
5. **Push snapshot instruction-file guard.** For push triggers there is no PR number; the state machine's "edited in PR" logic still applies to the pushed range. No doc change needed, but CPA-054 should confirm the comment/status path for pushes (statuses only, no comment target).
6. **`ForgeNotFound` vs missing file.** API_CONTRACTS §2.1 says `read_file` returns `None` if absent, while COMPONENT_DESIGN C5 maps 404 to `ForgeNotFound`. CPA-021 returns `None` from `read_file` on 404 and raises `ForgeNotFound` elsewhere (repo or PR missing).
7. **Contents API size limit.** Files over 1 MB return no inline content from the contents endpoint; docs do not say how to handle them. CPA-021 returns `None` (treated as absent for evidence, which may yield false `missing`); LLD caps instruction files at 200 KB so only evidence reads are affected. Consider `list_tree`-based existence checks (which CPA-024 already uses for `PATH_EXISTS`) to avoid this.
8. **Relevance score formula** (CPA-025) is a story-level definition; LLD §12 only says "lexical overlap score". Confirm or amend.
9. **Front-matter handling** for `.mdc` (CPA-026) is not in LLD §2; story defines it. Confirm or amend.
10. **Diff excerpt for push triggers in GitHub mode** uses the compare endpoint's `files[].patch`, which GitHub caps at 300 files; LLD §4 states only the 3,000-file PR limit. CPA-021 lists all returned files and flags truncation when `files` length is 300.
