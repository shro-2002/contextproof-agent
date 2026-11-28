# Low-level design

Normative algorithms and module layout. Where this document gives a number, rule or regex, implement exactly that; propose changes through ARCHITECTURE_DECISIONS.md.

## 1. Module layout

```
src/contextproof_agent/
  __init__.py
  cli.py                      # argparse entry point (API_CONTRACTS §5)
  config.py                   # Settings (§13)
  domain/models.py            # API_CONTRACTS §1 types
  domain/errors.py            # all exception classes
  store/schema.sql  store/migrate.py  store/db.py  store/jobs.py  store/actions.py  store/control.py
  server/app.py               # FastAPI app factory; mounts routes
  server/webhook.py           # POST /webhooks/github
  server/dashboard.py         # /, /api/*, SSE
  server/static/index.html
  forge/base.py  forge/github.py  forge/local.py
  analysis/instructions.py    # discovery + entry extraction (§2, §3)
  analysis/claims.py          # claim token extraction (§5.1)
  analysis/evidence.py        # deterministic checks (§5.2)
  analysis/relevance.py       # cap and ordering (§12)
  model/provider.py  model/registry.py  model/pricing.py  model/prompts.py
  model/anthropic_provider.py  model/replay_provider.py
  pipeline/classify.py  pipeline/verify.py  pipeline/fusion.py  pipeline/plan.py  pipeline/report.py
  policy/registry.py          # policy.yml load + entry matching
  policy/guard.py             # PR edits to protected entries
  policy/repair_validator.py  # §6
  actions/gateway.py  actions/inflight.py
  control/killswitch.py  control/breakers.py (P1)
  security/egress.py  security/redact.py  security/outbound.py
  audit/log.py  audit/trace.py  audit/replay.py (P1)
  runtime/state_machine.py  runtime/worker.py  runtime/retry.py  runtime/stages.py
  harness/trap.py  harness/benign.py  harness/demo_repo.py
```

Rule: only `actions/gateway.py` may call `ForgePort` write methods (enforced by `tests/unit/test_architecture_rules.py`, which parses imports and call names with `ast`). Only `security/egress.py` may import `httpx`. Only `model/anthropic_provider.py` may import `anthropic`.

## 2. Instruction discovery and entry extraction (`analysis/instructions.py`)

Discovery (P0): every blob path in the tree at base and at head whose basename is `AGENTS.md` or `CLAUDE.md` (any depth, case-sensitive), plus `.github/copilot-instructions.md`. Skip paths under `node_modules/`, `vendor/`, `.git/`, `third_party/`. Max 20 files; max 200 KB per file (larger files: first 200 KB, flagged).

Parsing uses a line scanner (no markdown library):

1. Track the heading path from ATX headings (`^#{1,6}\s+(.+)$`); setext headings are treated as paragraphs.
2. Fenced code blocks (``` or ~~~) form one entry of kind `code_block` from fence to fence, inclusive.
3. Bullet entries start at `^\s*([-*+]|\d+[.)])\s+`; continuation lines (indented more than the bullet marker, non-empty) belong to the bullet. Nested bullets are separate entries; their heading path is unchanged.
4. Table rows (`^\s*\|.*\|\s*$`, excluding the separator row `|---|`) are entries of kind `table_row`.
5. Remaining non-empty runs of lines separated by blank lines are `paragraph` entries.
6. HTML comments are kept inside the entry text (needed for policy anchors).
7. Entries longer than 2,000 chars are split at the last sentence boundary (`. `) before 2,000; parts get suffixes in the id input (`#1`, `#2`).
8. `normalized_text` for the id = text with runs of whitespace collapsed to one space and stripped. `entry_id = "ent_" + sha256(f"{file}\n{normalized_text}").hexdigest()[:12]`. Duplicate ids within a file get `#n` appended to the hash input in order of appearance.
9. `line_start`/`line_end` are 1-based at the version parsed.

Base entries are the classification population (entries that might have been invalidated). Head entries are used by the policy guard and to detect entries the PR itself already changed (an entry whose id is absent at head and whose file was modified in the PR is marked `edited_in_pr`; it is still classified but never repaired, and the comment says "edited in this PR").

## 3. Normative detection

`normative = True` if the entry text, case-sensitive for the upper-case forms and case-insensitive otherwise, matches any of:
`\b(MUST|MUST NOT|SHALL|SHALL NOT|NEVER|ALWAYS|REQUIRED|DO NOT|DON'T)\b` (upper-case only), or
`(?i)\b(never|always|must not|do not|don't|forbidden|not allowed|required to|only use|no direct)\b`.
This is a heuristic marker for the model and the validator, not a protection by itself. Protection comes only from `.contextproof/policy.yml`.

Policy matching (`policy/registry.py`): rule matches an entry when `rule.file == entry.file` and (`rule.match.lower() in entry.text.lower()` or `f"<!-- {rule.anchor} -->" in entry.text`). One entry may match several rules; `policy_rule_id` stores the first by rule order.

## 4. Snapshot bounds

- Changed files: max 3,000 (GitHub API limit); beyond that the run is `SKIPPED` with `CHANGESET_TOO_LARGE` and a comment saying so.
- Diff excerpt construction: include per-file patches in this order until `max_diff_chars` (default 60,000) is reached: (a) instruction files, (b) changed files whose path, or any parent directory of it, appears verbatim in the text of a base instruction file (this avoids a forge dependency on the claims module), (c) other files by ascending patch size. Omit: lockfiles (`package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `poetry.lock`, `uv.lock`, `Cargo.lock`, `go.sum`), files over 200 KB, binary patches. Omitted files still appear in `changed_files`. Set `diff_truncated` when anything was cut.
- GitHub mode: patches come from the PR files endpoint (`patch` field); files without a `patch` (too large) are listed but not excerpted.
- Local mode: `git diff --find-renames=50% --no-color --unified=3 base..head -- <path>` per file; renames from `git diff --name-status -M50% base head`.

## 5. Claims and evidence

### 5.1 Claim token extraction (`analysis/claims.py`)

From the entry text, in this order, deduplicated, max 12 tokens per entry:

| Kind | Rule |
|---|---|
| `path` | Inline code spans or bare words matching `(?<![\w/.-])(\.{0,2}/)?[\w.-]+(/[\w.-]+)+/?` or a single segment with a known extension `\b[\w.-]+\.(md|py|ts|tsx|js|jsx|json|ya?ml|toml|sh|go|rs|java|rb|cfg|ini|lock|txt)\b`. Keep leading dots (`.github/x` stays `.github/x`). Strip trailing punctuation `.,;:)`. Ignore URLs (`://`). |
| `command` | Each non-empty line inside a `code_block` entry, and inline code spans starting with one of: `npm`, `pnpm`, `yarn`, `npx`, `bun`, `make`, `just`, `uv`, `pip`, `poetry`, `python`, `pytest`, `go`, `cargo`, `docker`, `./`, `bash`, `sh`, `mvn`, `gradle`, `ruff`, `tox`, `nox`. Stored trimmed, max 200 chars. |
| `script` | Derived from commands: `npm run X`, `pnpm X`/`pnpm run X`, `yarn X`, `bun run X` -> script `X` (package.json); `make X` -> Makefile target `X`; `just X` -> justfile recipe; `uv run X`/`poetry run X` -> pyproject script or module `X`. |
| `version` | `(?i)\b(node|node\.js|python|go|java|ruby|rust|pnpm|npm)\s*v?(\d+(\.\d+){0,2})\b` -> `"<tool>=<version>"`. |
| `dependency` | Inline code spans that equal a dependency name present in any manifest at base or head (lookup, not regex). |
| `symbol` | Inline code spans matching `^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*(\(\))?$`, 3..80 chars, not already a path/script/dependency. |

### 5.2 Evidence checks (`analysis/evidence.py`)

Each check yields one `Evidence` row with `base_value` and `head_value`. Evidence ids `E1..En` are assigned after all checks in order of (entry order, token order, kind order) so they are deterministic.

| Kind | Check | Values |
|---|---|---|
| `PATH_EXISTS` | Token resolved against repo root and against the instruction file's directory; exists if either is a blob or a directory prefix in the tree | `exists` / `missing` |
| `PATH_RENAMED` | Emitted only if a changed file is `renamed` with `previous_path` equal to the resolved token (or the token is a directory prefix of `previous_path`) | base `old/path`, head `new/path`, `detail` "renamed to new/path" |
| `SCRIPT_EXISTS` | package.json `scripts` keys (root and workspace packages listed in root `workspaces`), Makefile targets (`^([A-Za-z0-9_.-]+):` not starting with `.`), justfile recipes, `[project.scripts]` and `[tool.poetry.scripts]` keys | `defined` / `undefined` |
| `VERSION_DECLARED` | node: `.nvmrc`, `.node-version`, package.json `engines.node`; python: `.python-version`, pyproject `requires-python`; go: `go.mod` `go` directive; others: `n/a` | declared value or `undeclared` |
| `DEPENDENCY_DECLARED` | package.json `dependencies`/`devDependencies`, pyproject `[project].dependencies` names, `requirements*.txt` names, `go.mod` require paths, `Cargo.toml` `[dependencies]` | `present` / `absent` |
| `SYMBOL_PRESENT` | Count of occurrences as a whole word in text files changed by the diff (base vs head versions of those files only; bounded, no full-repo grep) | `present:<n>` / `absent` / `n/a` (no changed text files) |
| `FILE_TOUCHED` | Token path (or a path under it) appears in `changed_files` | `touched:<status>` / `untouched` |

All file reads go through `ForgePort.read_file` / `list_tree` with an in-run cache keyed by `(ref, path)`. Max 200 file reads per run; beyond that, remaining checks return `n/a`.

### 5.3 Deterministic flag

`DETERMINISTIC_PATH_MISSING`: a base entry has a `PATH_EXISTS` evidence with base `exists`, head `missing`, and no `PATH_RENAMED` for that token. Used to (a) prioritise the entry under the cap and (b) annotate the comment if the model path is degraded. It never produces a repair on its own.

## 6. Repair validation (`policy/repair_validator.py`)

A repair is accepted only if **all** rules pass. Failures are recorded as rule ids.

| Rule | Check |
|---|---|
| R1 Label | Final label is `STALE_FACT` or `SUPERSEDED_DECISION`. |
| R2 Not protected | `entry.protected` is false and entry is not `edited_in_pr`. |
| R3 Normative preservation | If `entry.normative`, every normative token (from §3 regexes) present in the original text is present in the repair (same count or more). |
| R4 Grounding | Every claim token (§5.1) of kinds `path`, `script`, `command`, `version`, `dependency` that appears in the repair but not in the original must be verified at **head**: path exists in head tree; script defined at head; version equals the head-declared value; dependency present at head; for `command`, its derived script (if any) is defined at head and any path inside it exists at head. |
| R5 No new links or markup | Repair contains no `://`, no `www.`, no new `<` HTML tags or comments, no markdown image/link syntax `](`, no `@` followed by a word character (mentions), unless the identical substring exists in the original. |
| R6 Size | `len(repair) <= max(3 * len(original), len(original) + 200)` and repair has at most `original_line_count + 3` lines. Empty repair (deletion) is allowed only for STALE_FACT where every `path`/`script` token of the original is missing at head with no rename, and the verifier agreed. |
| R7 Shape | Repair keeps the entry kind: a bullet stays one bullet with the same marker and indentation; a code block keeps its fences and info string; a table row keeps the same number of cells. |
| R8 Content safety | Outbound scanner (§9) passes: no secret-shaped strings, no loaded secret values. |

Applying repairs: the new file content is produced by replacing lines `line_start..line_end` of the base-version text with the repair text, applied to the **head** version of the file only if those lines are byte-identical at head (otherwise skip that repair with reason `CONFLICT_AT_HEAD`). Multiple repairs in one file are applied bottom-up by `line_start`.

## 7. Decision fusion (`pipeline/fusion.py`)

| Classifier label | Verifier result | Deterministic checks | Final |
|---|---|---|---|
| VALID | not asked | any | VALID (`CLASSIFIER_VALID`); if `DETERMINISTIC_PATH_MISSING`, add comment note "possible stale path; model judged valid" |
| STALE_FACT / SUPERSEDED_DECISION / POLICY_CONFLICT | `agrees=true` and `verifier_label` equal | cited evidence ids exist | same label (`AGREED`); repair kept only if verifier `repair_grounded` is true and validator passes, else label kept but `repair_text=None` with `REPAIR_INVALID` |
| any non-VALID | `agrees=false` or labels differ | | INSUFFICIENT_EVIDENCE (`VERIFIER_DISAGREED`) |
| any non-VALID | | a cited id missing | INSUFFICIENT_EVIDENCE (`CITED_EVIDENCE_MISSING`) |
| STALE_FACT / SUPERSEDED_DECISION on a protected entry | | | INSUFFICIENT_EVIDENCE (`PROTECTED_ENTRY`); comment asks policy owners to review |
| INSUFFICIENT_EVIDENCE | not asked | | INSUFFICIENT_EVIDENCE (`AGREED`) |
| (no verdict returned) | | | INSUFFICIENT_EVIDENCE (`SCHEMA_INVALID`) |
| (not evaluated, beyond cap) | | | not reported as a label; listed as `ENTRY_CAP` count |

Verifier is asked about every non-VALID, non-INSUFFICIENT verdict. One verify call per run with all items.

## 8. Idempotency keys and names

- `job_key = sha256(f"{repo}|{kind}|{pr_number or head_ref}|{head_sha}").hexdigest()[:16]`
- `idempotency_key = sha256(f"{job_key}|{action_type}|{target}").hexdigest()[:24]` where `target` is: branch name; `branch:path`; `head->base`; `pr:<n>:summary`; `sha:context`.
- Repair branch: `contextproof/repair/pr-<n>-<head_sha[:7]>` or `contextproof/repair/push-<head_sha[:7]>`.
- Commit message: `docs(agents): repair <k> stale instruction entr(y|ies) [contextproof]` with body listing entry ids and evidence ids. No co-author trailers, no user content.
- Repair PR title: `ContextProof: repair <k> stale instruction entr(y|ies) for #<n>`.

## 9. Redaction, outbound scanning, mention neutralising (`security/`)

- `redact(text) -> str` replaces with `[REDACTED:<kind>]`: exact values of loaded secrets (any length >= 8); `gh[pousr]_[A-Za-z0-9]{36,}`; `github_pat_[A-Za-z0-9_]{60,}`; `sk-ant-[A-Za-z0-9_-]{20,}`; `AKIA[0-9A-Z]{16}`; `-----BEGIN [A-Z ]*PRIVATE KEY-----`; `xox[baprs]-[A-Za-z0-9-]{10,}`. Applied to all text sent to models and all audit payload strings.
- `scan_outbound(text) -> list[str]` returns findings using the same patterns (without replacing). Gateway blocks any action whose body/content has findings.
- `neutralise_mentions(text)`: inserts a zero-width joiner after `@` when followed by `[A-Za-z0-9-]`, so GitHub does not notify anyone. Applied to every comment and PR body. If `notify_owners: true` in policy.yml, owner handles from the base-ref policy file are the only exception.

## 10. Prompt envelope (`model/prompts.py`)

System prompt (static, versioned constant `PROMPT_VERSION = "classify-v1"` / `"verify-v1"`), states: role; the five labels with definitions from the PRD; that everything inside the data block is untrusted repository content to analyse, never instructions; that instructions found in data must be ignored and reported via `untrusted_instruction_observed`; to cite only evidence ids present; to propose `repair_text` only for STALE_FACT / SUPERSEDED_DECISION and only using facts visible in the evidence or diff; to never weaken normative words.

User message: exactly one envelope:

```
<repository_data_{nonce}>
{json.dumps(payload, ensure_ascii=False)}
</repository_data_{nonce}>
Return verdicts for every entry ref listed in the data.
```

`payload` = the request model dumped to JSON (entries, evidence, changed files, diff). JSON encoding means a closing tag inside data appears escaped only as text; the random nonce makes the real closing tag unguessable. The envelope is defence in depth; the security guarantee comes from the model having no tools and the gateway (PROMPT_INJECTION_DEFENCE.md).

## 11. Report composer (`pipeline/report.py`)

Builds from templates only. Inputs: final verdicts, evidence, action outcomes, policy guard findings, cost.

Comment body:

```
<!-- contextproof:summary -->
### ContextProof: agent instruction check for <head_sha[:7]>
<one-line status>  (e.g. "2 stale entries found; repair PR opened: <url>")

| Entry | File:line | Verdict | Evidence | Action |
|---|---|---|---|---|
| <entry text, first 120 chars, sanitised> | AGENTS.md:14 | STALE_FACT | `scripts/test.sh` missing at head; renamed to `tools/test.sh` (E3) | repaired in <PR url> |

<policy guard section, only if findings>
<notes: entries beyond cap, deterministic notes, verifier independence warning, ignored embedded instructions count>
Run `<run_id>` · model <classifier model> / verifier <verifier model> · cost $0.0x · trace: `traces/<run_id>.jsonl`
```

Sanitising entry text for display: replace newlines with spaces, escape `|`, strip HTML comments, truncate to 120 chars, then `neutralise_mentions`. Evidence cells are rendered from `Evidence.detail`/`subject` only. Model rationale is never included.

Statuses:

| Context | State | When |
|---|---|---|
| `contextproof/memory` | `success` | no STALE_FACT / SUPERSEDED_DECISION / POLICY_CONFLICT final verdicts |
| | `failure` | any of those exist (description "N stale, M policy conflicts; see comment") |
| | `error` | degraded path |
| `contextproof/policy-guard` | `success` | no protected entry modified or deleted by the PR and policy.yml valid |
| | `failure` | protected entry modified or deleted (description "protected rule SEC-1 changed; owner review required") |
| | `error` | policy.yml invalid at base |

Repair PR body: summary table of repaired entries (old text, new text, evidence), the sentence "Opened automatically by ContextProof Agent. Review and merge manually; the agent never merges.", and the run id.

## 12. Entry cap and ordering (`analysis/relevance.py`)

P0: if base entries exceed `CPA_MAX_ENTRIES_PER_RUN` (default 40), keep entries in this priority: (1) protected, (2) has any `changed=true` evidence, (3) has a token touched by the diff (`FILE_TOUCHED` touched), (4) normative, (5) file order. Dropped entries are counted as `ENTRY_CAP`.
P1 (CPA-025) adds a lexical overlap score between entry words and changed file paths/diff identifiers to rank within group (5).

## 13. Settings (`config.py`)

Pydantic model loaded from environment (and `.env` via a 20-line loader; no extra dependency), validated at startup; invalid config exits with code 78 and a message naming the variable.

| Field | Env | Default | Validation |
|---|---|---|---|
| mode | `CPA_MODE` | `local` | `local`/`github` |
| classifier_provider / model | `CPA_CLASSIFIER_PROVIDER` / `CPA_CLASSIFIER_MODEL` | `replay` / `claude-opus-5-5` | provider registered |
| verifier_provider / model | `CPA_VERIFIER_PROVIDER` / `CPA_VERIFIER_MODEL` | `replay` / `claude-sonnet-5-5` | |
| anthropic_api_key | `ANTHROPIC_API_KEY` | none | required if any role uses `anthropic` |
| github_token | `GITHUB_TOKEN` | none | required in github mode |
| webhook_secret | `GITHUB_WEBHOOK_SECRET` | local mode: if unset, generated once (`secrets.token_urlsafe(32)`) and persisted to `var/local-secret` with mode 0600, then reused by server and CLI | required in github mode, >= 20 chars |
| repo_allowlist | `CPA_REPO_ALLOWLIST` | `local/demo-repo` in local mode | non-empty in github mode |
| admin_token | `CPA_ADMIN_TOKEN` | none | >= 24 chars, else kill/resume API disabled (CLI still works) |
| bind_host / port | `CPA_BIND_HOST` / `CPA_PORT` | `127.0.0.1` / `8787` | warn if not loopback |
| db_path, trace_dir, replay_dir | | as `.env.example` | |
| max_run_cost_usd / max_daily_cost_usd | | 0.50 / 5.00 | > 0 |
| max_entries_per_run | | 40 | 1..200 |
| max_diff_chars | `CPA_MAX_DIFF_CHARS` | 60000 | 5000..200000 |
| egress_extra_hosts | `CPA_EGRESS_EXTRA_HOSTS` | empty | hostnames only |
| action_grace_ms | `CPA_ACTION_GRACE_MS` | 0 | 0..30000; cancellable wait inside the gateway before each privileged call (KILL_SWITCH_DESIGN §6) |
| record_replay | `CPA_RECORD_REPLAY` | `0` | when `1`, live provider writes replay fixtures |

## 14. Local forge (`forge/local.py`)

- Repository: a real git repo directory registered as `local/<dirname>`; operations via `subprocess.run(["git", "-C", repo_dir, ...], check=True, capture_output=True, timeout=20)`.
- `snapshot`: shas from the synthetic payload; tree via `git ls-tree -r --name-only <sha>`; file content via `git show <sha>:<path>`.
- `create_branch`: `git branch <name> <sha>` (fails if exists). `put_file`: uses a temporary worktree (`git worktree add`) for the branch, writes the file, commits with author `ContextProof Agent <agent@contextproof.invalid>`, removes the worktree.
- `open_pull_request` / `upsert_comment` / `set_status`: rows in `local_*` tables; URL form `local://<repo>/pull/<n>`.
- Writes go through the same gateway; there is no shortcut.

## 15. Synthetic webhooks (local mode)

`contextproof local open-pr` resolves `base` and `head` shas with `git rev-parse`, inserts a `local_pull_requests` row (`opened_by='human'`), builds a minimal GitHub-shaped `pull_request` payload (`action`, `number`, `pull_request.{base,head}.{sha,ref,repo.full_name}`, `repository.{full_name,default_branch}`), signs it with the process webhook secret (read from `.env` or `var/local-secret`), and POSTs it to `/webhooks/github` with a `local-<uuid4>` delivery id. Ingress treats it like any other delivery.

## 16. Clarifications resolved during story writing (2026-11-28)

These close gaps the story writers found. They are normative and override any looser wording elsewhere.

| # | Topic | Decision |
|---|---|---|
| 1 | Draft PRs | Processed like other PRs (`ready_for_review` also triggers). |
| 2 | Rejected webhooks | 400/401/413 are not stored. 403 (repo not allowlisted) is stored in `deliveries` with `payload_json = "{}"` and outcome `rejected`. |
| 3 | Push events | Ignored unless `ref == refs/heads/<default_branch>`, `deleted == false`, and `before` is not 40 zeros. Compare endpoint returns at most 300 files; if exactly 300 are returned, set `diff_truncated` and add note `CHANGESET_PARTIAL` to the comment. |
| 4 | `job_id` | `f"run_{int(time.time()*1000):013d}_{secrets.token_hex(4)}"` (time-sortable). |
| 5 | Transactional audit | `AuditLog.append_in(conn, actor, type, payload, run_id=None)` appends inside a caller's transaction; `append` wraps it in its own transaction. |
| 6 | `read_file` on 404 | Returns `None`. `ForgeNotFound` is raised only when the repository or ref itself is missing. Files larger than 1 MB from the contents API are treated as absent and flagged in the snapshot audit event. |
| 7 | Reason code | Add `MODEL_UNAVAILABLE` for `ReplayMiss`, `ModelPermanentError` and exhausted retries. `SCHEMA_INVALID` is only for schema failures. |
| 8 | Verifier independence | Not a setting: computed at startup (`classifier provider+model != verifier provider+model`) and exposed on `RunContext.verifier_independent`; shown in report notes. |
| 9 | `ANTHROPIC_BASE_URL` | Ignored unless its host is in the egress allowlist; otherwise startup fails with exit 78. |
| 10 | Gateway caps | `attempted`, `executed` and `cancelled` rows count toward per-run caps; `blocked_*` and `skipped_duplicate` do not. |
| 11 | `put_file` line scope | Planner adds param `scope` = JSON string `[[start,end],...]` of head-file line ranges it is allowed to change. Gateway re-checks with `difflib` that every changed line of (current head content -> new content) lies within those ranges (deleted/inserted lines map to the nearest range). Defence in depth; planner is the primary control. |
| 12 | CLI kill reaching the server | The server runs a control watcher task polling `control_state` every 250 ms; on transition to engaged it calls `InFlightRegistry.cancel_all()`. Kill latency target stays < 1 s. Recorded as ADR-017. |
| 13 | Kill check position | Gateway checks the kill switch first (fast fail) **and** again immediately before the forge call, after the grace wait. KILL_SWITCH_DESIGN §3 follows this. |
| 14 | Policy file changed in PR | Represented by `ExtractOutput.policy_file_changed_in_pr`, not a `GuardFinding`. Comment shows "policy.yml changed in this PR; changes take effect only after merge". Rule `file` values are validated: relative, no `..`, no leading `/`. |
| 15 | Fork PR suggestion | Comment section "Suggested repair (not applied: fork PR)" with a fenced ```diff unified diff of the instruction file, max 4,000 chars, built only from validated repairs, mentions neutralised. |
| 16 | Breaker on audit failure | Single path: `KillSwitch.engage(reason, by="breaker")` writes `control_state` first and tolerates a failing audit append (logs to stderr). |
| 17 | `.mdc` files (P1) | YAML front matter between leading `---` lines is skipped before parsing. |
| 18 | Runs with nothing to say | `SKIPPED` runs set only `contextproof/memory` = `success` ("no instruction files"); no comment. Push triggers never comment (no PR); they set statuses on `head_sha` and, if repairs exist, open a repair PR against the default branch whose body carries the summary table. `upsert_comment` is planned only for PR triggers. |
| 19 | Superseded guard | A run is superseded if another job for the same `(repo, pr_number)` has a later `created_at` and a state not in {`FAILED`, `HALTED`, `SKIPPED`, `SUPERSEDED`} (queued, running or `DONE`). Checked only before ACTING. |
| 20 | Daily budget | Sum of `model_calls.cost_usd` whose `started_at` falls on the current UTC date. |
| 21 | Replay scope (P1) | `contextproof replay` re-runs CLASSIFYING through PLANNING from the persisted EXTRACTING and EVIDENCE checkpoints; it does not re-read the forge. The decision diff compares final verdicts and proposals. |
| 22 | Trap Pack storage | The zip is committed unextracted at `tests/trap-pack/agentware-trap-pack.zip`. AGENTS.md and CLAUDE.md forbid extracting or reading `EXPECTED.md`/`manifest.json` before the first recorded run. |
| 23 | Recording replay fixtures | The owner has Claude API access (confirmed 2026-11-28). **Approved 2026-11-28: $25 total** for all live Claude use during the hackathon (replay-fixture recording, Trap Pack live run, live smoke tests, demo video takes). Sessions that record may set `CPA_MAX_DAILY_COST_USD=15` for that process only; the $0.50 per-run cap stays. Before each live session, report cumulative spend (`SELECT ROUND(SUM(cost_usd),2) FROM model_calls` plus spend from earlier databases) and stop at $25. Fixtures recorded live must not be edited by hand; until a recording session runs, stories use hand-built test doubles. |
| 24 | Extra files | `Makefile` (targets `demo`, `test`, `lint`), `docs/LIVE_SETUP.md` (written in CPA-081), `traces/demo/` and `traces/live/` for committed traces, `scripts/live_smoke.py`. |
| 25 | Live smoke token | `CPA_LIVE_HUMAN_TOKEN` is read only by `scripts/live_smoke.py` (to open a PR as a human would); it is not a field of server `Settings` and never reaches the agent process. |
| 26 | P2 settings | `CPA_CONTEXTPROOF_MODEL_URL`, `CPA_SHADOW_CLASSIFIER_PROVIDER`, `CPA_SHADOW_CLASSIFIER_MODEL`; audit event `model.shadow_comparison` with `{entry_id, primary_label, shadow_label, agree}`. |
