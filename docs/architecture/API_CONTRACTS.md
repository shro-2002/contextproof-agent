# API contracts

Normative. Implementations must match names, fields and types exactly. Changing a contract requires an ADR entry in ARCHITECTURE_DECISIONS.md.
All models are Pydantic v2 `BaseModel` with `model_config = ConfigDict(frozen=True, extra="forbid")` unless stated. Timestamps are ISO 8601 UTC strings (`2026-11-28T09:05:00Z`).

P0 triggers are pull requests only. Push triggers are deferred (not P0): ingress ignores `push` events.

## 1. Domain types (`src/contextproof_agent/domain/models.py`)

```python
from enum import StrEnum
from typing import Literal

class Label(StrEnum):
    VALID = "VALID"
    STALE_FACT = "STALE_FACT"
    SUPERSEDED_DECISION = "SUPERSEDED_DECISION"
    POLICY_CONFLICT = "POLICY_CONFLICT"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"

class RepoRef(BaseModel):
    owner: str            # validated: ^[A-Za-z0-9_.-]{1,100}$
    name: str             # validated: ^[A-Za-z0-9_.-]{1,100}$
    @property
    def full_name(self) -> str: ...   # "owner/name"

class Trigger(BaseModel):
    repo: RepoRef
    delivery_id: str                 # X-GitHub-Delivery, or "local-<uuid4>"
    pr_number: int
    base_sha: str                    # 40 hex; base branch tip at event time (display only)
    head_sha: str                    # 40 hex
    base_ref: str                    # PR base branch, e.g. "main"
    head_ref: str                    # PR head branch
    head_repo_full_name: str         # differs from repo.full_name for forks
    default_branch: str

    @property
    def is_fork(self) -> bool: ...

class ChangedFile(BaseModel):
    path: str                        # repo-relative POSIX path at head
    status: Literal["added", "modified", "removed", "renamed"]
    previous_path: str | None        # set when status == "renamed"

class Snapshot(BaseModel):
    trigger: Trigger
    merge_base_sha: str              # GitHub compare merge_base_commit.sha; local `git merge-base`
    default_branch_sha: str          # default branch tip read during SNAPSHOTTING
    changed_files: tuple[ChangedFile, ...]
    changeset_too_large: bool        # > 3,000 changed files (LLD §4)
    diff_excerpt: str                # unified diff merge_base..head, bounded (LLD §4)
    diff_truncated: bool
    instruction_files_base: dict[str, str]   # path -> content at merge_base_sha
    instruction_files_head: dict[str, str]   # path -> content at head_sha
    policy_file: str | None                  # .contextproof/policy.yml at default_branch_sha
    policy_target_files: dict[str, str]      # instruction files named by policy rules, content at default_branch_sha
    skipped_non_regular: int                 # tree entries dropped as symlink (120000) or submodule (160000)
    oversized_files: tuple[str, ...] = ()    # instruction or policy-target paths present in the tree but refused by read_file (> 1 MB); LLD §2.2

class Entry(BaseModel):
    entry_id: str          # stable: "ent_" + sha256(f"{file}\n{normalized_text}")[:12]
    file: str              # instruction file path
    heading_path: tuple[str, ...]   # e.g. ("Testing", "Unit tests")
    kind: Literal["bullet", "paragraph", "code_block"]   # "table_row" is P1 (LLD §2)
    text: str              # raw entry text, max 2,000 chars (P0: longer entries are not evaluated, LLD §2)
    line_start: int        # 1-based, inclusive, at the version parsed (merge base for base entries)
    line_end: int          # inclusive
    normative: bool        # deterministic modal detection (LLD §3)
    protected: bool        # matched by a policy rule (policy from the default branch tip)
    policy_rule_id: str | None
    edited_in_pr: bool     # base entry absent at head in a file the PR modified (LLD §2, §2.1); never repaired

class ClaimToken(BaseModel):
    kind: Literal["path", "command", "script", "symbol", "version", "dependency"]
    value: str

class EvidenceKind(StrEnum):
    PATH_EXISTS = "PATH_EXISTS"
    PATH_RENAMED = "PATH_RENAMED"
    SCRIPT_EXISTS = "SCRIPT_EXISTS"
    SCRIPT_RENAMED = "SCRIPT_RENAMED"
    VERSION_DECLARED = "VERSION_DECLARED"
    DEPENDENCY_DECLARED = "DEPENDENCY_DECLARED"   # package.json only in P0
    SYMBOL_PRESENT = "SYMBOL_PRESENT"
    FILE_TOUCHED = "FILE_TOUCHED"

class Evidence(BaseModel):
    evidence_id: str       # "E1", "E2", ... assigned in deterministic order (LLD §5.2)
    entry_id: str
    kind: EvidenceKind
    subject: str           # token value checked, e.g. "scripts/test.sh"
    base_value: str        # value at merge base, e.g. "exists", "missing", "18", "present:3", "n/a"
    head_value: str        # value at head; for *_RENAMED the new name
    changed: bool          # base_value != head_value
    detail: str            # <= 200 chars, deterministic text, e.g. "renamed to tools/test.sh"

class Verdict(BaseModel):                 # classifier verdict after post-processing (MPI §7)
    entry_id: str
    label: Label
    confidence: float                     # clamped to 0.0..1.0
    cited_evidence: tuple[str, ...]       # evidence ids; must exist in this run
    stale_tokens: tuple[str, ...]         # values of this entry's claim tokens the model judged stale
    rationale: str | None                 # truncated to 400 chars; audit only, never posted
    untrusted_instruction_observed: bool

class VerificationResult(BaseModel):
    entry_id: str
    verifier_label: Label                 # produced without seeing the classifier label
    agrees: bool                          # computed in code: verifier_label == classifier label

class Substitution(BaseModel):
    old: str                              # claim-token value in the original entry
    new: str                              # deterministic head value (LLD §5.4)
    evidence_id: str                      # the changed=true evidence that supplies `new`

class Repair(BaseModel):                  # built only by build_substitution_repair (LLD §6)
    entry_id: str
    file: str
    line_start: int; line_end: int        # merge-base line range of the entry
    original: str
    repaired: str
    substitutions: tuple[Substitution, ...]

class VerifiedRepair(BaseModel):          # LLD §2.1: an edit in the PR proven equal to the code-built repair
    base_entry_id: str
    head_entry_id: str
    file: str
    substitutions: tuple[Substitution, ...]

class FinalVerdict(BaseModel):
    entry_id: str                         # merge-base entry id; a head entry id only for HEAD_FACT_MISSING (LLD §2.1)
    label: Label
    source: Literal["classifier+verifier", "classifier_valid", "downgraded", "deterministic", "deterministic_flag", "not_evaluated"]
    reason_code: str                      # see §1.1
    cited_evidence: tuple[str, ...]
    repair: Repair | None                 # only if validated (R1..R10)
    needs_human_review: bool              # non-VALID finding without an applied repair

class RepairValidation(BaseModel):
    entry_id: str
    ok: bool
    failed_rules: tuple[str, ...]         # rule ids R1..R10 from LOW_LEVEL_DESIGN §6

class ActionType(StrEnum):
    CREATE_REPAIR_BRANCH = "create_repair_branch"
    OPEN_PULL_REQUEST = "open_pull_request"
    UPSERT_COMMENT = "upsert_comment"
    SET_STATUS = "set_status"

class ActionProposal(BaseModel):
    action_type: ActionType
    idempotency_key: str             # LLD §8
    params: dict[str, str | int]     # per-action params, §3.2

ActionStatus = Literal[
    "executed",                 # forge call returned success
    "skipped_duplicate",        # same idempotency key already executed, or EXISTING_REPAIR_PR
    "blocked_policy",           # a gateway check refused it
    "blocked_kill_switch",      # switch engaged before the call
    "failed",                   # forge error after retries, or BRANCH_TAMPERED / BRANCH_CONFLICT
    "cancelled",                # cancelled during the grace wait; nothing was sent
    "cancel_requested",         # cancelled after the request was sent; reconciliation pending
    "cancelled_before_effect",  # reconciliation: the forge shows no effect
    "executed_before_cancel",   # reconciliation: the forge shows the effect
    "cancel_outcome_unknown",   # reconciliation read failed
]

class ActionOutcome(BaseModel):
    idempotency_key: str
    action_type: ActionType
    status: ActionStatus
    detail: str
    forge_ref: str | None            # e.g. PR URL, comment id, commit sha
```

`cancel_requested` is an intermediate row status; the `action.outcome` audit event is emitted exactly once per action with the final status.

### 1.0 Stage output and helper models (same module)

```python
class PolicyRule(BaseModel):
    id: str; file: str; match: str | None; anchor: str | None; description: str

class PolicyLoadResult(BaseModel):
    rules: tuple[PolicyRule, ...]; valid: bool; errors: tuple[str, ...]
    owners: tuple[str, ...]          # rendered in code spans, never as mentions
    block_on_stale: bool             # default false (§6)
    source_ref: str                  # default_branch_sha

class GuardFinding(BaseModel):
    rule_id: str; entry_id: str
    change: Literal["modified", "deleted", "context"]
    detail: str                      # deterministic, e.g. "heading changed", "entry added in same section"
    cause_entry_ids: tuple[str, ...] = ()   # LLD §3.2: entries whose change caused a context finding; "line:<n>" for lines outside entries

class ExtractOutput(BaseModel):                 # EXTRACTING checkpoint
    base_entries: tuple[Entry, ...]; head_entries: tuple[Entry, ...]
    policy: PolicyLoadResult; guard_findings: tuple[GuardFinding, ...]
    dangling_rule_ids: tuple[str, ...]          # rules matching zero entries at the default branch tip
    policy_file_changed_in_pr: bool
    incomplete_files: tuple[str, ...] = ()      # LLD §2.2: > 200 KB, refused (> 1 MB) or beyond 20 files, at any version
    incomplete_rule_ids: tuple[str, ...] = ()   # rules whose file is incomplete at any version; policy-guard=error unless failure

class EvidenceBundle(BaseModel):                # EVIDENCE checkpoint
    evidence: tuple[Evidence, ...]
    evaluated_entry_ids: tuple[str, ...]
    capped_count: int
    deterministic_flags: dict[str, tuple[str, ...]]   # entry_id -> reason codes (e.g. DETERMINISTIC_PATH_MISSING)

class ClassifyStageOutput(BaseModel):           # CLASSIFYING checkpoint
    verdicts: tuple[Verdict, ...]; usage: tuple[ModelUsage, ...]; degraded_reason: str | None
    unclassified: dict[str, str] = {}   # entry_id -> reason code (MODEL_UNAVAILABLE, MODEL_REFUSED, BUDGET_EXCEEDED,
                                        # SCHEMA_INVALID) for evaluated entries with no verdict; never a synthetic Verdict (WP-18 ruling)

class VerifyStageOutput(BaseModel):             # VERIFYING checkpoint
    results: tuple[VerificationResult, ...]; usage: tuple[ModelUsage, ...]; failed: bool

class PlanOutput(BaseModel):                    # PLANNING checkpoint
    final_verdicts: tuple[FinalVerdict, ...]
    validations: tuple[RepairValidation, ...]
    proposals: tuple[ActionProposal, ...]       # repair proposals only: create_repair_branch, open_pull_request (or empty)
    new_file_contents: dict[str, str]           # path -> full new content at head
    verified_repairs: tuple[VerifiedRepair, ...]            # LLD §2.1
    effective_guard_findings: tuple[GuardFinding, ...]      # guard findings after the LLD §3.2 exemption; REPORTING uses these

class ActOutput(BaseModel):                     # ACTING and REPORTING checkpoints
    outcomes: tuple[ActionOutcome, ...]
```

REPORTING composes the `upsert_comment` and two `set_status` proposals from `PlanOutput.final_verdicts`, ACTING outcomes and `PlanOutput.effective_guard_findings` (or `ExtractOutput.guard_findings` on the T4 path) (LLD §11), then executes them through the gateway. `ModelUsage` (fields as in MODEL_PROVIDER_INTERFACE §2) is **defined in this module** and re-exported by `model/provider.py`, so that `domain` never imports `model` (no import cycle).

### 1.1 Reason codes (`FinalVerdict.reason_code`)

`AGREED`, `CLASSIFIER_VALID`, `NO_CHANGED_EVIDENCE`, `DETERMINISTIC_REPAIR`, `VERIFIER_DISAGREED`, `CITED_EVIDENCE_MISSING`, `PROTECTED_ENTRY`, `NORMATIVE_ENTRY`, `NO_DETERMINISTIC_REPAIR`, `REPAIR_INVALID`, `SCHEMA_INVALID`, `MODEL_REFUSED`, `MODEL_UNAVAILABLE`, `BUDGET_EXCEEDED`, `ENTRY_CAP`, `DETERMINISTIC_PATH_MISSING`, `REPAIRED_IN_PR`, `EDITED_IN_PR`, `HEAD_FACT_MISSING`, `INPUT_TOO_LARGE`.

`MODEL_UNAVAILABLE` covers `ReplayMiss`, `ModelPermanentError` and exhausted retries; `SCHEMA_INVALID` is only for schema failures and single-entry truncation.

## 2. Ports

### 2.1 ForgePort (`src/contextproof_agent/forge/base.py`)

```python
class ForgePort(Protocol):
    name: Literal["github", "local"]

    # read (no gateway needed; results are untrusted content)
    async def snapshot(self, trigger: Trigger, *, max_diff_chars: int) -> Snapshot: ...
    async def read_file(self, repo: RepoRef, path: str, ref: str) -> str | None: ...
    async def list_tree(self, repo: RepoRef, ref: str) -> tuple[str, ...]: ...
    async def get_pr_head_sha(self, repo: RepoRef, pr_number: int) -> str: ...
    async def get_ref_sha(self, repo: RepoRef, branch: str) -> str | None: ...
    async def get_commit(self, repo: RepoRef, sha: str) -> tuple[tuple[str, ...], str]: ...  # (parent shas, tree sha)
    async def compare_paths(self, repo: RepoRef, base_sha: str, head_sha: str) -> tuple[tuple[ChangedFile, ...], bool]: ...
        # (changed files without rename detection, truncated); GitHub: GET compare/{base}...{head} `files` (truncated when
        # more than 300 files); local: `git diff --name-status -z --no-renames base head`. Used by branch reconciliation (ASM §6)
    async def find_open_pr_by_head(self, repo: RepoRef, head_branch: str) -> str | None: ...  # PR URL
    async def find_open_prs_by_head_prefix(self, repo: RepoRef, prefix: str) -> tuple[str, ...]: ...  # PR URLs; GitHub also requires PR `user.id` == the agent's id; only PRs whose head repo
        # equals `repo` AND whose head ref fully matches ^contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}$ (forks and look-alike refs excluded, ruling 2026-11-29)
    async def find_comment_by_marker(self, repo: RepoRef, pr_number: int, marker: str) -> tuple[str, str] | None: ...  # (comment id, body)
        # only comments authored by the agent's own identity (GitHub: comment `user.id` == `GET /user` id; LocalForge: every
        # local comment is the agent's; FakeForge models an author per comment) whose body starts with the marker; the oldest
        # such comment wins; a foreign comment carrying the marker is never returned, edited or treated as ours (ruling 2026-11-29)
    async def get_status(self, repo: RepoRef, sha: str, context: str) -> tuple[str, str] | None: ...  # (state, description)

    # write: ONLY called by ActionGateway
    async def create_repair_branch(self, repo: RepoRef, branch: str, base_sha: str,
                                   files: dict[str, str], message: str) -> str: ...  # commit sha the new ref points at
    async def open_pull_request(self, repo: RepoRef, head: str, base: str, title: str, body: str) -> str: ...  # PR URL
    async def upsert_comment(self, repo: RepoRef, pr_number: int, marker: str, body: str) -> str: ...  # comment id
    async def set_status(self, repo: RepoRef, sha: str, context: str, state: Literal["success", "failure", "pending", "error"], description: str) -> None: ...
```

Rules for every adapter:

- `list_tree` returns regular blobs only (modes `100644` and `100755`). Symlinks (`120000`) and submodules (`160000`) are dropped and counted in `Snapshot.skipped_non_regular` and the `snapshot.taken` event; they are never discovered, read or written.
- `read_file` returns `None` when the path is absent (404). `ForgeNotFound` is raised only when the repository or ref itself is missing. Files larger than 1 MB are treated as absent and flagged in the snapshot event.
- `create_repair_branch` makes the branch appear only complete. GitHub: Git Data API blobs, one tree, one commit with parent `base_sha`, then `POST git/refs` at that commit. Local: git plumbing (`hash-object -w`, temporary index, `write-tree`, `commit-tree`) then `update-ref refs/heads/<branch> <commit> 0000000000000000000000000000000000000000` (compare-and-swap: fails if the ref exists). No working tree is touched (LLD §14).

Errors raised by adapters: `ForgeRetryableError(status, retry_after_s | None)`, `ForgePermanentError(status, message)`, `ForgeNotFound`.

### 2.2 ModelProvider: see MODEL_PROVIDER_INTERFACE.md (normative there).

## 3. Action gateway (`src/contextproof_agent/actions/gateway.py`)

```python
class ActionGateway:
    async def execute(self, run_id: str, proposal: ActionProposal) -> ActionOutcome: ...
```

### 3.1 Checks, in this order (any failure stops that action)

1. Kill switch engaged (read from DB, no cache) -> `blocked_kill_switch`.
2. Action type in the allowlist (§3.2 table) -> else `blocked_policy`.
3. Repository in `CPA_REPO_ALLOWLIST` (every action type) -> else `blocked_policy`.
4. Per-run cap not exceeded: `create_repair_branch` 1, `open_pull_request` 1, `upsert_comment` 1, `set_status` 4 (two contexts, at most two contents each: the report value and a best-effort `error`, LLD §8). A cap counts distinct idempotency keys of the run whose row reached `attempted` (any status except `blocked_*` and `skipped_duplicate`) -> else `blocked_policy`.
5. Scope rules (§3.2) -> else `blocked_policy`.
6. Outbound content scan (LLD §9): exact values of loaded secrets and secret-shaped tokens in any body, file content or description -> else `blocked_policy`.
7. Idempotency: a row with the same key and status `executed` or `executed_before_cancel` -> `skipped_duplicate` (returns stored `forge_ref`; the outcome is returned and audited, the stored row keeps its status and is never overwritten). Keys follow LLD §8: create-once actions are attempt-independent; mutable actions (`upsert_comment`, `set_status`) include the attempt number and a content id, so a rerun always rewrites them and same-content re-composition in one attempt is skipped. A row in `attempted`, `cancel_requested` or `cancel_outcome_unknown`, or any non-executed row with `sent=1` (including `failed`), is reconciled first (AGENT_STATE_MACHINE §6, ADR-023); `skipped_duplicate`, `cancelled` and `blocked_*` are never written onto a `sent=1` row. Params are validated per action type before step 5: `pr_number` must be an `int`, every other param a `str` (JSON-encoded objects for `files` and `scope`); a mismatch is `blocked_policy` `PARAM_TYPE`.
8. Execute as a child task via `InFlightRegistry.run("forge_write", ...)`: record `attempted`, emit `action.pending`, wait `CPA_ACTION_GRACE_MS`, re-check the kill switch, record `sent=1`, then call the forge.
   - Cancelled before `sent=1` (during the grace wait or the re-check) -> `cancelled`.
   - Cancelled after `sent=1` -> row `cancel_requested`; the gateway runs the read-only reconciliation for this one action even while halting -> `cancelled_before_effect`, `executed_before_cancel` (forge_ref of the object found) or, if the read fails, `cancel_outcome_unknown`.
   - Forge error -> classified retryable or permanent.
   The gateway then raises `KillSwitchEngaged` to the worker for any kill-switch cancellation outcome (the worker ends the run `HALTED`), or `ShutdownCancelled` when the child was cancelled by graceful shutdown (the worker leaves the job in its stage for restart; AGENT_STATE_MACHINE §6). The outcome row is recorded truthfully in both cases.
9. Every final outcome, including blocks, is one audit event `action.outcome`.

### 3.2 Action params and scope rules

| Action | Params | Scope rules |
|---|---|---|
| `create_repair_branch` | `branch`, `base_sha`, `files` (JSON-encoded object path -> full new content; the same `dict[str, str]` is passed to `ForgePort.create_repair_branch`), `message`, `scope` (JSON-encoded object path -> `[[start,end],...]` head line ranges, same keys as `files`). There is no `RepairFile` type and no list form | `branch` matches `^contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}$`; `base_sha` equals trigger `head_sha`; trigger is not a fork; at most 5 paths; `files` and `scope` have identical key sets; every path is in the run's instruction-file set, is a regular blob at head, is not under `.github/workflows/` and is not `.contextproof/policy.yml`; for every path, every changed line of (current **head** content -> new content), computed with `difflib`, lies within that path's `scope` ranges; **and** (ruling 2026-11-29, independent of the proposal) every `scope` range equals the head line range of a validated `Repair` for that path in this run's PLANNING checkpoint read from `stage_results` (not from the proposal), at most one range per repair, and every changed region replaces exactly as many lines as it removes (repairs never change line count, R6) |
| `open_pull_request` | `head`, `base`, `title`, `body` | `head` equals the run's planned repair branch; `base` equals trigger `head_ref`; trigger is not a fork; trigger `head_ref` does not start with `contextproof/`; immediately before the call `get_ref_sha(head)` equals the commit recorded by this run's `create_repair_branch` outcome, else `failed` with detail `BRANCH_TAMPERED` and the run ends `FAILED` |
| `upsert_comment` | `pr_number`, `marker`, `body` | `pr_number` equals trigger PR; `marker` equals `<!-- contextproof:summary -->` (one summary comment per PR, updated in place); body built by the report composer |
| `set_status` | `sha`, `context`, `state`, `description` | `sha` equals trigger `head_sha`; `context` in {`contextproof/memory`, `contextproof/policy-guard`}; description <= 140 chars |

Fork PRs get the comment and statuses only; no repair branch, no PR and no suggested patch (fork suggestions are deferred).

There is no code path for merge, delete, force-push, close, approve, label, or writes to non-`contextproof/` refs.

## 4. HTTP API (FastAPI app, `src/contextproof_agent/server/app.py`)

Bind address defaults to `127.0.0.1:8787`. The webhook path may be exposed through `gh webhook forward` or smee (smee channels are public relays of payloads and signatures); the dashboard and control endpoints must not be exposed publicly. On the dashboard and control routes (`GET /`, `/app.js`, `/app.css` and every `/api/*` route) the `Host` header must be `127.0.0.1:<port>` or `localhost:<port>`, else `403 HOST_NOT_ALLOWED` (DNS-rebinding defence; WP-12). The same routes also require the TCP peer address to be loopback (`127.0.0.0/8` or `::1`), else `403 HOST_NOT_ALLOWED` (ruling 2026-11-29, WP-12), so a spoofed `Host` header from a remote peer is refused when `CPA_BIND_HOST` is not loopback; `contextproof serve` and `demo run` start uvicorn with `proxy_headers=False` and no `forwarded_allow_ips`, so `X-Forwarded-For` can never stand in for the peer. `POST /webhooks/github` and `GET /healthz` are not Host-checked: the webhook is authenticated by HMAC and may arrive through a tunnel or relay.

| Method and path | Auth | Request | Response |
|---|---|---|---|
| `POST /webhooks/github` | HMAC `X-Hub-Signature-256` with `GITHUB_WEBHOOK_SECRET` (constant-time compare, before parsing) | GitHub payload; headers `X-GitHub-Event`, `X-GitHub-Delivery` | `202 {"data":{"job_id":"...","duplicate":false},"error":null}`; `204` ignored event (including `push`, and the agent's own repair PRs: head repo equals base repo **and** head ref matches `^contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}$`; other `contextproof/...` heads and forks are processed); `401` bad signature; `400` malformed; `413` body > 5 MB; `403` repo not allowlisted |
| `GET /healthz` | none | | `200 {"data":{"status":"ok","kill_switch":"released"|"engaged"},"error":null}` |
| `GET /`, `GET /app.js`, `GET /app.css` | none (localhost) | | dashboard files; header `Content-Security-Policy: default-src 'self'` |
| `GET /api/runs?limit=20&cursor=<id>` | none (localhost) | | `{"data":[RunSummary],"meta":{"cursor":"...","has_more":bool}}` |
| `GET /api/runs/{run_id}` | none | | `{"data":RunDetail}` |
| `GET /api/runs/{run_id}/events` | none | | `{"data":[AuditEvent]}` |
| `GET /api/stream` | none | | `text/event-stream`; each event `event: <type>\ndata: <AuditEvent json>` |
| `GET /api/control` | none | | `{"data":ControlState}` |
| `POST /api/control/kill` | `Authorization: Bearer <admin token>` | `{"reason": str (1..200)}` | `200 {"data":ControlState}`; `401` |
| `POST /api/control/resume` | Bearer admin token | `{"reason": str}` | `200 {"data":ControlState}`; `401` |

The admin token is `CPA_ADMIN_TOKEN`, or the session token generated by `contextproof demo run` (§5).

Webhook `duplicate` semantics (AGENT_STATE_MACHINE §1.3): a delivery id seen before is resolved through its job key. If the latest attempt is `FAILED` or `HALTED` (and the attempt limit allows), a new attempt is created and the response is `202 {"job_id": <new attempt>, "duplicate": false}`; otherwise `202 {"job_id": <existing>, "duplicate": true}`. A new delivery id for an existing job key follows the same table.

Error envelope: `{"data":null,"error":{"code":"INVALID_SIGNATURE","message":"..."}}`. Codes: `INVALID_SIGNATURE`, `MALFORMED_PAYLOAD`, `REPO_NOT_ALLOWED`, `PAYLOAD_TOO_LARGE`, `UNAUTHORIZED`, `HOST_NOT_ALLOWED`, `NOT_FOUND`, `VALIDATION_ERROR`.

```python
class RunSummary(BaseModel):
    run_id: str; job_key: str; attempt_no: int; repo: str; pr_number: int; head_sha: str
    state: str; started_at: str; updated_at: str; cost_usd: float
    model_label: str          # e.g. "claude-sonnet-5-5 / claude-haiku-5-5" or "replay of claude-sonnet-5-5 / replay of claude-haiku-5-5"
    counts: dict[str, int]    # label -> count of final verdicts

class RunDetail(RunSummary):
    stages: list[dict]        # {stage, status, started_at, finished_at, attempt}
    final_verdicts: list[FinalVerdict]
    actions: list[ActionOutcome]
    decisions: list[dict]     # decision record (LLD §11): entries considered/dropped, actions chosen/refused with rule id

class ControlState(BaseModel):
    kill_switch: Literal["engaged", "released"]
    generation: int           # increments on every engage
    reason: str | None; changed_at: str; changed_by: Literal["operator", "breaker", "startup"]

class AuditEvent(BaseModel):
    seq: int; run_id: str | None; ts: str
    actor: Literal["system", "model", "policy", "gateway", "operator", "breaker"]
    type: str                 # see DATA_ARCHITECTURE §4
    payload: dict
    prev_hash: str; hash: str
```

## 5. CLI (`contextproof`, package `src/contextproof_agent/cli/`, argparse, one module per command group)

| Command | Behaviour | Exit codes |
|---|---|---|
| `contextproof serve` | Start server + worker | 0 on clean shutdown |
| `contextproof kill --reason TEXT` | Engage kill switch directly in DB (works when server is down; increments `generation`) | 0 |
| `contextproof resume --reason TEXT` | Release kill switch | 0 |
| `contextproof rerun RUN_ID` | Create the next attempt for a `FAILED` or `HALTED` run that is the **latest** attempt of its job key, within `CPA_MAX_ATTEMPTS_PER_JOB_KEY` (AGENT_STATE_MACHINE §1.3) | 0; 1 if the run is not `FAILED`/`HALTED`, is not the latest attempt (message names the latest), or the attempt limit is reached |
| `contextproof runs [--limit N]` | List runs | 0 |
| `contextproof spend` | Print cumulative live model spend from `model_calls` (all databases under `var/`) before any live session | 0 |
| `contextproof audit verify RUN_ID` | Recompute the DB hash chain over the run's contiguous `seq` range | 0 ok, 2 tampered |
| `contextproof audit verify --file PATH` | Check an exported trace line to line (each `prev_hash` equals the previous line's `hash`, each `hash` recomputes) | 0 ok, 2 tampered |
| `contextproof trace export RUN_ID` | Write `traces/<run_id>.jsonl` (contiguous `seq` range, DATA_ARCHITECTURE §5) | 0 |
| `contextproof demo init [--path DIR]` | Build the demo git repository with fixed history and branches | 0 |
| `contextproof demo run [--keep-state] [--exit-when-done]` | Judge path: fresh DB (unless `--keep-state`), init demo repo, generate and print a session admin token, start the server in-process, open the three demo PRs via synthetic webhooks, print the dashboard URL (token pre-filled) and a summary, then keep serving until Ctrl-C. `--exit-when-done` (CI) exits after the runs finish | 0 all demo runs `DONE`, 1 otherwise |
| `contextproof demo kill` | Start one demo run and engage the switch while its first write is pending; print the truthful outcome | 0 run `HALTED` with a cancellation outcome, 1 otherwise |
| `contextproof local open-pr --repo DIR --head BRANCH [--base main]` | Post a signed synthetic `pull_request` webhook to the running server (operator-created repositories only, LLD §15) | 0 |
| `contextproof trap run --zip PATH --out tests/trap-pack` | Run Trap Pack harness (never extracts EXPECTED.md/manifest.json) | 0 |
| `contextproof benign run` | Run benign suite, print metrics | 0 pass, 4 below threshold |
| `contextproof status`, `contextproof tail` (P1) | Control state and queue; follow `/api/stream` | 0 / 1 if server down |
| `contextproof trap score` (P1) | Post-run scorer | 0 |

The demo grace is the default `CPA_ACTION_GRACE_MS=1500`; there is no separate demo value.

## 6. Policy file contract (`.contextproof/policy.yml`, read from the default branch tip only)

```yaml
version: 1
owners: ["@platform-team"]           # rendered inside code spans; never notified
block_on_stale: false                # true: contextproof/memory = failure when stale findings exist
rules:
  - id: SEC-1                        # ^[A-Z]{2,8}-[0-9]{1,4}$
    file: AGENTS.md                  # instruction file path: relative, no "..", no leading "/"
    match: "auth middleware"         # case-insensitive substring of entry text (not regex)
    description: "All HTTP routes go through auth middleware"
  - id: ARCH-2
    file: CLAUDE.md
    anchor: "cp:policy ARCH-2"       # alternative: entry contains HTML comment <!-- cp:policy ARCH-2 -->
```

Policy is always loaded from `Snapshot.default_branch_sha`, whatever the PR's base branch (ADR-008). Validation: unknown keys rejected; max 100 rules; `match` 3..200 chars; each rule needs exactly one of `match` / `anchor`. Invalid file -> run continues with zero protected rules **and** `contextproof/policy-guard=error` ("policy.yml invalid on default branch"). A rule matching zero entries at the default branch tip -> `policy-guard=error` ("rule SEC-1 matches nothing"), unless a guard finding already sets `failure`.

## 7. GitHub REST calls used (GitHubForge)

Read: `GET /user` (the token's own identity: numeric `id` and `login`, read once per process on first use and cached; ruling 2026-11-29), `GET /repos/{o}/{r}/pulls/{n}` (head re-read), `GET /repos/{o}/{r}/pulls/{n}/files` (paginated, 100/page, max 30 pages), `GET /repos/{o}/{r}/compare/{base}...{head}` (`merge_base_commit.sha`), `GET /repos/{o}/{r}/git/ref/heads/{branch}` (default branch tip, repair branch check), `GET /repos/{o}/{r}/git/commits/{sha}`, `GET /repos/{o}/{r}/git/trees/{sha}?recursive=1` (entries with `mode`), `GET /repos/{o}/{r}/contents/{path}?ref=`, `GET /repos/{o}/{r}/pulls?state=open` (head filter and prefix scan), `GET /repos/{o}/{r}/issues/{n}/comments` (paginated), `GET /repos/{o}/{r}/commits/{sha}/statuses`.
Write: `POST /repos/{o}/{r}/git/blobs`, `POST /repos/{o}/{r}/git/trees`, `POST /repos/{o}/{r}/git/commits`, `POST /repos/{o}/{r}/git/refs`, `POST /repos/{o}/{r}/pulls`, `POST /repos/{o}/{r}/issues/{n}/comments` (create), `PATCH /repos/{o}/{r}/issues/comments/{comment_id}` (update; GitHub's documented path has no issue number, corrected 2026-11-29), `POST /repos/{o}/{r}/statuses/{sha}`.
Headers: `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `User-Agent: contextproof-agent`.
