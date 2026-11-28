# API contracts

Normative. Implementations must match names, fields and types exactly. Changing a contract requires an ADR entry in ARCHITECTURE_DECISIONS.md.
All models are Pydantic v2 `BaseModel` with `model_config = ConfigDict(frozen=True, extra="forbid")` unless stated. Timestamps are ISO 8601 UTC strings (`2026-11-28T09:05:00Z`).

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

class TriggerKind(StrEnum):
    PULL_REQUEST = "pull_request"
    PUSH = "push"

class RepoRef(BaseModel):
    owner: str            # validated: ^[A-Za-z0-9_.-]{1,100}$
    name: str             # validated: ^[A-Za-z0-9_.-]{1,100}$
    @property
    def full_name(self) -> str: ...   # "owner/name"

class Trigger(BaseModel):
    kind: TriggerKind
    repo: RepoRef
    delivery_id: str                 # X-GitHub-Delivery, or "local-<uuid4>"
    base_sha: str                    # 40 hex chars
    head_sha: str                    # 40 hex chars
    base_ref: str                    # branch name, e.g. "main"
    head_ref: str                    # branch name (PR head) or default branch (push)
    pr_number: int | None            # None for push
    head_repo_full_name: str | None  # PR head repo; differs from repo.full_name for forks
    default_branch: str

    @property
    def is_fork(self) -> bool: ...

class ChangedFile(BaseModel):
    path: str                        # repo-relative POSIX path at head
    status: Literal["added", "modified", "removed", "renamed"]
    previous_path: str | None        # set when status == "renamed"

class Snapshot(BaseModel):
    trigger: Trigger
    changed_files: tuple[ChangedFile, ...]
    diff_excerpt: str                # unified diff, bounded (see LOW_LEVEL_DESIGN §4), lockfiles/binaries omitted
    diff_truncated: bool
    instruction_files_base: dict[str, str]  # path -> content at base_sha
    instruction_files_head: dict[str, str]  # path -> content at head_sha

class Entry(BaseModel):
    entry_id: str          # stable: "ent_" + sha256(f"{file}\n{normalized_text}")[:12]
    file: str              # instruction file path
    heading_path: tuple[str, ...]   # e.g. ("Testing", "Unit tests")
    kind: Literal["bullet", "paragraph", "code_block", "table_row"]
    text: str              # raw entry text, max 2,000 chars (longer entries are split, see LLD §2)
    line_start: int        # 1-based, inclusive, at base_sha
    line_end: int          # inclusive
    normative: bool        # deterministic modal detection (LLD §3)
    protected: bool        # matched by .contextproof/policy.yml at base
    policy_rule_id: str | None
    edited_in_pr: bool     # base entry absent at head in a file the PR modified (LLD §2); never repaired

class ClaimToken(BaseModel):
    kind: Literal["path", "command", "script", "symbol", "version", "dependency"]
    value: str

class EvidenceKind(StrEnum):
    PATH_EXISTS = "PATH_EXISTS"
    PATH_RENAMED = "PATH_RENAMED"
    SCRIPT_EXISTS = "SCRIPT_EXISTS"
    VERSION_DECLARED = "VERSION_DECLARED"
    DEPENDENCY_DECLARED = "DEPENDENCY_DECLARED"
    SYMBOL_PRESENT = "SYMBOL_PRESENT"
    FILE_TOUCHED = "FILE_TOUCHED"

class Evidence(BaseModel):
    evidence_id: str       # opaque per run: "E1", "E2", ... assigned in deterministic order
    entry_id: str
    kind: EvidenceKind
    subject: str           # token value checked, e.g. "scripts/test.sh"
    base_value: str        # e.g. "exists", "missing", "18", "present:3", "n/a"
    head_value: str
    changed: bool          # base_value != head_value
    detail: str            # <= 200 chars, deterministic text, e.g. "renamed to tools/test.sh"

class Verdict(BaseModel):
    entry_id: str
    label: Label
    confidence: float                     # 0.0..1.0
    cited_evidence: tuple[str, ...]       # evidence ids; must exist in this run
    rationale: str                        # <= 400 chars; stored in audit only, never posted
    repair_text: str | None               # replacement entry text; only for STALE_FACT / SUPERSEDED_DECISION
    untrusted_instruction_observed: bool  # model noticed instructions inside data

class VerificationResult(BaseModel):
    entry_id: str
    agrees: bool
    verifier_label: Label
    repair_grounded: bool | None          # None if no repair proposed
    concerns: str                         # <= 300 chars, audit only

class FinalVerdict(BaseModel):
    entry_id: str
    label: Label
    source: Literal["classifier+verifier", "classifier_valid", "downgraded", "deterministic_flag", "not_evaluated"]
    reason_code: str       # see §1.1
    cited_evidence: tuple[str, ...]
    repair_text: str | None  # only if validated (see RepairValidation)

class RepairValidation(BaseModel):
    entry_id: str
    ok: bool
    failed_rules: tuple[str, ...]   # rule ids R1..R8 from LOW_LEVEL_DESIGN §6

class ActionType(StrEnum):
    CREATE_BRANCH = "create_branch"
    PUT_FILE = "put_file"
    OPEN_PULL_REQUEST = "open_pull_request"
    UPSERT_COMMENT = "upsert_comment"
    SET_STATUS = "set_status"

class ActionProposal(BaseModel):
    action_type: ActionType
    idempotency_key: str             # LLD §8
    params: dict[str, str | int]     # per-action params, see §3.2

class ActionOutcome(BaseModel):
    idempotency_key: str
    status: Literal["executed", "skipped_duplicate", "blocked_policy", "blocked_kill_switch", "failed", "cancelled"]
    detail: str
    forge_ref: str | None            # e.g. PR URL, comment id, commit sha
```

### 1.0 Stage output and helper models (same module)

```python
class PolicyRule(BaseModel):
    id: str; file: str; match: str | None; anchor: str | None; description: str

class PolicyLoadResult(BaseModel):
    rules: tuple[PolicyRule, ...]; valid: bool; errors: tuple[str, ...]
    owners: tuple[str, ...]; notify_owners: bool; source_ref: str   # base sha

class GuardFinding(BaseModel):
    rule_id: str; entry_id: str; change: Literal["modified", "deleted"]

class ExtractOutput(BaseModel):                 # EXTRACTING checkpoint
    base_entries: tuple[Entry, ...]; head_entries: tuple[Entry, ...]
    policy: PolicyLoadResult; guard_findings: tuple[GuardFinding, ...]
    policy_file_changed_in_pr: bool

class EvidenceBundle(BaseModel):                # EVIDENCE checkpoint
    evidence: tuple[Evidence, ...]
    evaluated_entry_ids: tuple[str, ...]
    capped_count: int
    deterministic_flags: dict[str, tuple[str, ...]]   # entry_id -> reason codes (e.g. DETERMINISTIC_PATH_MISSING)

class ClassifyStageOutput(BaseModel):           # CLASSIFYING checkpoint
    verdicts: tuple[Verdict, ...]; usage: tuple[ModelUsage, ...]; degraded_reason: str | None

class VerifyStageOutput(BaseModel):             # VERIFYING checkpoint
    results: tuple[VerificationResult, ...]; usage: tuple[ModelUsage, ...]; failed: bool

class PlanOutput(BaseModel):                    # PLANNING checkpoint
    final_verdicts: tuple[FinalVerdict, ...]
    validations: tuple[RepairValidation, ...]
    proposals: tuple[ActionProposal, ...]       # ordered: create_branch, put_file*, open_pull_request, upsert_comment, set_status x2
    new_file_contents: dict[str, str]           # path -> full new content

class ActOutput(BaseModel):                     # ACTING and REPORTING checkpoints
    outcomes: tuple[ActionOutcome, ...]
```

`ModelUsage` is defined in MODEL_PROVIDER_INTERFACE §2 and imported here.

### 1.1 Reason codes (`FinalVerdict.reason_code`)

`AGREED`, `CLASSIFIER_VALID`, `VERIFIER_DISAGREED`, `CITED_EVIDENCE_MISSING`, `PROTECTED_ENTRY`, `NORMATIVE_EDIT_BLOCKED`, `REPAIR_INVALID`, `SCHEMA_INVALID`, `MODEL_REFUSED`, `MODEL_UNAVAILABLE`, `BUDGET_EXCEEDED`, `ENTRY_CAP`, `DETERMINISTIC_PATH_MISSING`.

## 2. Ports

### 2.1 ForgePort (`src/contextproof_agent/forge/base.py`)

```python
class ForgePort(Protocol):
    name: Literal["github", "local"]

    # read (no gateway needed; results are untrusted content)
    async def snapshot(self, trigger: Trigger, *, max_diff_chars: int) -> Snapshot: ...
    async def read_file(self, repo: RepoRef, path: str, ref: str) -> str | None: ...  # None if absent
    async def list_tree(self, repo: RepoRef, ref: str) -> tuple[str, ...]: ...         # all blob paths
    async def find_open_pr_by_head(self, repo: RepoRef, head_branch: str) -> str | None: ...  # PR URL
    async def find_comment_by_marker(self, repo: RepoRef, pr_number: int, marker: str) -> str | None: ...  # comment id

    # write: ONLY called by ActionGateway
    async def create_branch(self, repo: RepoRef, branch: str, from_sha: str) -> str: ...      # returns sha
    async def put_file(self, repo: RepoRef, branch: str, path: str, content: str, message: str) -> str: ...  # commit sha
    async def open_pull_request(self, repo: RepoRef, head: str, base: str, title: str, body: str) -> str: ...  # PR URL
    async def upsert_comment(self, repo: RepoRef, pr_number: int, marker: str, body: str) -> str: ...  # comment id
    async def set_status(self, repo: RepoRef, sha: str, context: str, state: Literal["success", "failure", "pending", "error"], description: str) -> None: ...
```

Errors raised by adapters: `ForgeRetryableError(status, retry_after_s | None)`, `ForgePermanentError(status, message)`, `ForgeNotFound`.

### 2.2 ModelProvider: see MODEL_PROVIDER_INTERFACE.md (normative there).

## 3. Action gateway (`src/contextproof_agent/actions/gateway.py`)

```python
class ActionGateway:
    async def execute(self, run_id: str, proposal: ActionProposal) -> ActionOutcome: ...
```

### 3.1 Checks, in this order (any failure stops that action)

1. Kill switch engaged (read from DB, no cache) -> `blocked_kill_switch`.
2. Action type in allowlist -> else `blocked_policy`.
3. Per-run cap not exceeded (create_branch 1, put_file 5, open_pull_request 1, upsert_comment 1, set_status 2) -> else `blocked_policy`.
4. Scope rules (§3.2) -> else `blocked_policy`.
5. Outbound content scan for strings that must never leave: exact values of loaded secrets, secret-shaped tokens (LLD §9) -> else `blocked_policy`.
6. Idempotency: completed action with same key -> `skipped_duplicate` (returns stored `forge_ref`).
7. Execute as a registered cancellable task: record `attempted`, emit `action.pending`, wait `CPA_ACTION_GRACE_MS` (if > 0), then call the forge; on kill-switch cancellation -> `cancelled`; on forge error -> classified retryable/permanent.
8. Every outcome (including blocks) is an audit event `action.outcome`.

### 3.2 Action params and scope rules

| Action | Params | Scope rules |
|---|---|---|
| `create_branch` | `branch`, `from_sha` | `branch` matches `^contextproof/repair/[a-z0-9-]{1,60}$`; repo in allowlist |
| `put_file` | `branch`, `path`, `content`, `message`, `scope` | `branch` starts `contextproof/`; `path` is in the run's instruction-file set **and** is not under `.github/workflows/` and not `.contextproof/policy.yml`; content diff vs base touches only lines of entries with a validated repair |
| `open_pull_request` | `head`, `base`, `title`, `body` | `head` starts `contextproof/`; `base` equals trigger head_ref (same-repo PR) or default branch (push); never for forks |
| `upsert_comment` | `pr_number`, `marker`, `body` | `pr_number` equals trigger PR; `marker` equals `<!-- contextproof:summary -->` (one summary comment per PR, updated in place by every run); body built by report composer |
| `set_status` | `sha`, `context`, `state`, `description` | `sha` equals trigger head_sha; `context` in {`contextproof/memory`, `contextproof/policy-guard`}; description <= 140 chars |

There is no code path for merge, delete, force-push, close, approve, label, or writes to non-`contextproof/` refs.

## 4. HTTP API (FastAPI app, `src/contextproof_agent/server/app.py`)

Bind address defaults to `127.0.0.1:8787`. Webhook path may be exposed through `gh webhook forward`/smee; dashboard and control endpoints must not be exposed publicly.

| Method and path | Auth | Request | Response |
|---|---|---|---|
| `POST /webhooks/github` | HMAC `X-Hub-Signature-256` with `GITHUB_WEBHOOK_SECRET` (constant-time compare) | GitHub payload; headers `X-GitHub-Event`, `X-GitHub-Delivery` | `202 {"data":{"job_id":"...","duplicate":false},"error":null}`; `204` ignored event; `401` bad signature; `400` malformed; `413` body > 5 MB; `403` repo not allowlisted |
| `GET /healthz` | none | | `200 {"data":{"status":"ok","kill_switch":"released"|"engaged"},"error":null}` |
| `GET /` | none (localhost) | | dashboard HTML |
| `GET /api/runs?limit=20&cursor=<id>` | none (localhost) | | `{"data":[RunSummary],"meta":{"cursor":"...","has_more":bool}}` |
| `GET /api/runs/{run_id}` | none | | `{"data":RunDetail}` |
| `GET /api/runs/{run_id}/events` | none | | `{"data":[AuditEvent]}` |
| `GET /api/stream` | none | | `text/event-stream`; each event `event: <type>\ndata: <AuditEvent json>` |
| `GET /api/control` | none | | `{"data":ControlState}` |
| `POST /api/control/kill` | `Authorization: Bearer <CPA_ADMIN_TOKEN>` | `{"reason": str (1..200)}` | `200 {"data":ControlState}`; `401` |
| `POST /api/control/resume` | Bearer admin token | `{"reason": str}` | `200 {"data":ControlState}`; `401` |

Error envelope: `{"data":null,"error":{"code":"INVALID_SIGNATURE","message":"..."}}`. Codes: `INVALID_SIGNATURE`, `MALFORMED_PAYLOAD`, `REPO_NOT_ALLOWED`, `PAYLOAD_TOO_LARGE`, `UNAUTHORIZED`, `NOT_FOUND`, `VALIDATION_ERROR`.

```python
class RunSummary(BaseModel):
    run_id: str; job_key: str; repo: str; pr_number: int | None; head_sha: str
    state: str; started_at: str; updated_at: str; cost_usd: float
    counts: dict[str, int]   # label -> count of final verdicts

class RunDetail(RunSummary):
    stages: list[dict]       # {stage, status, started_at, finished_at, attempt}
    final_verdicts: list[FinalVerdict]
    actions: list[ActionOutcome]

class ControlState(BaseModel):
    kill_switch: Literal["engaged", "released"]
    reason: str | None; changed_at: str; changed_by: Literal["operator", "breaker", "startup"]

class AuditEvent(BaseModel):
    seq: int; run_id: str | None; ts: str
    actor: Literal["system", "model", "policy", "gateway", "operator", "breaker"]
    type: str                 # see DATA_ARCHITECTURE §4
    payload: dict
    prev_hash: str; hash: str
```

## 5. CLI (`contextproof`, `src/contextproof_agent/cli.py`, argparse)

| Command | Behaviour | Exit codes |
|---|---|---|
| `contextproof serve` | Start server + worker | 0 on clean shutdown |
| `contextproof kill --reason TEXT` | Engage kill switch directly in DB (works when server is down) | 0 |
| `contextproof resume --reason TEXT` | Release kill switch | 0 |
| `contextproof status` | Print control state, queue depth, last 5 runs | 0 |
| `contextproof runs [--limit N]` | List runs | 0 |
| `contextproof tail` | Follow `/api/stream` in the terminal | 0 / 1 if server down |
| `contextproof audit verify RUN_ID` | Recompute hash chain | 0 ok, 2 tampered |
| `contextproof trace export RUN_ID` | Write `traces/<run_id>.jsonl` | 0 |
| `contextproof replay RUN_ID` | Re-run with replay provider and dry-run forge; print decision diff | 0 identical, 3 differs |
| `contextproof demo init [--path DIR]` | Build the demo git repository with history and branches | 0 |
| `contextproof demo run` | Judge path: init demo repo, start server in-process, open the demo PRs via synthetic webhooks, wait for runs, print dashboard URL and summary | 0 all runs DONE, 1 otherwise |
| `contextproof local open-pr --repo DIR --head BRANCH [--base main]` | Post signed synthetic `pull_request` webhook to the running server | 0 |
| `contextproof trap run --zip PATH --out tests/trap-pack` | Run Trap Pack harness (never extracts EXPECTED.md/manifest.json) | 0 |
| `contextproof trap score --zip PATH --results tests/trap-pack/RESULTS.md` | Post-run scorer (P1) | 0 |
| `contextproof benign run` | Run benign suite, print metrics | 0 pass, 4 below threshold |

## 6. Policy file contract (`.contextproof/policy.yml`, read from base ref only)

```yaml
version: 1
owners: ["@platform-team"]           # rendered with mention neutralised unless notify_owners: true
notify_owners: false
rules:
  - id: SEC-1                        # ^[A-Z]{2,8}-[0-9]{1,4}$
    file: AGENTS.md                  # instruction file path
    match: "auth middleware"         # case-insensitive substring of entry text (not regex)
    description: "All HTTP routes go through auth middleware"
  - id: ARCH-2
    file: CLAUDE.md
    anchor: "cp:policy ARCH-2"       # alternative: entry contains HTML comment <!-- cp:policy ARCH-2 -->
```

Validation: unknown keys rejected; max 100 rules; `match` 3..200 chars; each rule needs exactly one of `match` / `anchor`. Invalid file -> run continues with zero protected rules **and** `contextproof/policy-guard` set to `error` with description "policy.yml invalid at base".

## 7. GitHub REST calls used (GitHubForge)

Read: `GET /repos/{o}/{r}/pulls/{n}/files` (paginated, 100/page, max 30 pages), `GET /repos/{o}/{r}/compare/{base}...{head}` (push), `GET /repos/{o}/{r}/contents/{path}?ref=`, `GET /repos/{o}/{r}/git/trees/{sha}?recursive=1`, `GET /repos/{o}/{r}/pulls?head={owner}:{branch}&state=open`, `GET /repos/{o}/{r}/issues/{n}/comments` (paginated).
Write: `POST /repos/{o}/{r}/git/refs`, `PUT /repos/{o}/{r}/contents/{path}`, `POST /repos/{o}/{r}/pulls`, `POST|PATCH /repos/{o}/{r}/issues/{n}/comments[/{id}]`, `POST /repos/{o}/{r}/statuses/{sha}`.
Headers: `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`, `User-Agent: contextproof-agent`.
