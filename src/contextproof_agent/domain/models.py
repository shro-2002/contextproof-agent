"""Domain types and stage outputs (API_CONTRACTS sections 1, 1.0 and 4). Frozen after S0."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints


def _reject_option_like(ref: str) -> str:
    if not ref or ref.startswith("-"):
        raise ValueError("ref must be non-empty and must not start with '-'")
    return ref


RepoPart = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,100}$")]
Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
RefName = Annotated[str, AfterValidator(_reject_option_like)]


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Label(StrEnum):
    VALID = "VALID"
    STALE_FACT = "STALE_FACT"
    SUPERSEDED_DECISION = "SUPERSEDED_DECISION"
    POLICY_CONFLICT = "POLICY_CONFLICT"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


class RepoRef(FrozenModel):
    owner: RepoPart
    name: RepoPart

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


class Trigger(FrozenModel):
    repo: RepoRef
    delivery_id: str
    pr_number: int
    base_sha: Sha
    head_sha: Sha
    base_ref: RefName
    head_ref: RefName
    head_repo_full_name: str
    default_branch: RefName

    @property
    def is_fork(self) -> bool:
        return self.head_repo_full_name != self.repo.full_name


class ChangedFile(FrozenModel):
    path: str
    status: Literal["added", "modified", "removed", "renamed"]
    previous_path: str | None


class Snapshot(FrozenModel):
    trigger: Trigger
    merge_base_sha: str
    default_branch_sha: str
    changed_files: tuple[ChangedFile, ...]
    changeset_too_large: bool
    diff_excerpt: str
    diff_truncated: bool
    instruction_files_base: dict[str, str]
    instruction_files_head: dict[str, str]
    policy_file: str | None
    policy_target_files: dict[str, str]
    skipped_non_regular: int
    oversized_files: tuple[str, ...] = ()


class Entry(FrozenModel):
    entry_id: str
    file: str
    heading_path: tuple[str, ...]
    kind: Literal["bullet", "paragraph", "code_block"]
    text: str
    line_start: int
    line_end: int
    normative: bool
    protected: bool
    policy_rule_id: str | None
    edited_in_pr: bool


class ClaimToken(FrozenModel):
    kind: Literal["path", "command", "script", "symbol", "version", "dependency"]
    value: str


class EvidenceKind(StrEnum):
    PATH_EXISTS = "PATH_EXISTS"
    PATH_RENAMED = "PATH_RENAMED"
    SCRIPT_EXISTS = "SCRIPT_EXISTS"
    SCRIPT_RENAMED = "SCRIPT_RENAMED"
    VERSION_DECLARED = "VERSION_DECLARED"
    DEPENDENCY_DECLARED = "DEPENDENCY_DECLARED"
    SYMBOL_PRESENT = "SYMBOL_PRESENT"
    FILE_TOUCHED = "FILE_TOUCHED"


class Evidence(FrozenModel):
    evidence_id: str
    entry_id: str
    kind: EvidenceKind
    subject: str
    base_value: str
    head_value: str
    changed: bool
    detail: str


class Verdict(FrozenModel):
    entry_id: str
    label: Label
    confidence: float
    cited_evidence: tuple[str, ...]
    stale_tokens: tuple[str, ...]
    rationale: str | None
    untrusted_instruction_observed: bool


class VerificationResult(FrozenModel):
    entry_id: str
    verifier_label: Label
    agrees: bool


class Substitution(FrozenModel):
    old: str
    new: str
    evidence_id: str


class Repair(FrozenModel):
    entry_id: str
    file: str
    line_start: int
    line_end: int
    original: str
    repaired: str
    substitutions: tuple[Substitution, ...]


class VerifiedRepair(FrozenModel):
    base_entry_id: str
    head_entry_id: str
    file: str
    substitutions: tuple[Substitution, ...]


class FinalVerdict(FrozenModel):
    entry_id: str
    label: Label
    source: Literal[
        "classifier+verifier", "classifier_valid", "downgraded", "deterministic",
        "deterministic_flag", "not_evaluated"]  # fmt: skip
    reason_code: str
    cited_evidence: tuple[str, ...]
    repair: Repair | None
    needs_human_review: bool


class RepairValidation(FrozenModel):
    entry_id: str
    ok: bool
    failed_rules: tuple[str, ...]


class ActionType(StrEnum):
    CREATE_REPAIR_BRANCH = "create_repair_branch"
    OPEN_PULL_REQUEST = "open_pull_request"
    UPSERT_COMMENT = "upsert_comment"
    SET_STATUS = "set_status"


class ActionProposal(FrozenModel):
    action_type: ActionType
    idempotency_key: str
    params: dict[str, str | int]


ActionStatus = Literal[
    "executed", "skipped_duplicate", "blocked_policy", "blocked_kill_switch", "failed",
    "cancelled", "cancel_requested", "cancelled_before_effect", "executed_before_cancel",
    "cancel_outcome_unknown",
]  # fmt: skip


class ActionOutcome(FrozenModel):
    idempotency_key: str
    action_type: ActionType
    status: ActionStatus
    detail: str
    forge_ref: str | None


class ModelUsage(FrozenModel):
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float = Field(allow_inf_nan=False)


class PolicyRule(FrozenModel):
    id: str
    file: str
    match: str | None
    anchor: str | None
    description: str


class PolicyLoadResult(FrozenModel):
    rules: tuple[PolicyRule, ...]
    valid: bool
    errors: tuple[str, ...]
    owners: tuple[str, ...]
    block_on_stale: bool
    source_ref: str


class GuardFinding(FrozenModel):
    rule_id: str
    entry_id: str
    change: Literal["modified", "deleted", "context"]
    detail: str
    cause_entry_ids: tuple[str, ...] = ()


class ExtractOutput(FrozenModel):
    base_entries: tuple[Entry, ...]
    head_entries: tuple[Entry, ...]
    policy: PolicyLoadResult
    guard_findings: tuple[GuardFinding, ...]
    dangling_rule_ids: tuple[str, ...]
    policy_file_changed_in_pr: bool
    incomplete_files: tuple[str, ...] = ()
    incomplete_rule_ids: tuple[str, ...] = ()


class EvidenceBundle(FrozenModel):
    evidence: tuple[Evidence, ...]
    evaluated_entry_ids: tuple[str, ...]
    capped_count: int
    deterministic_flags: dict[str, tuple[str, ...]]


class ClassifyStageOutput(FrozenModel):
    verdicts: tuple[Verdict, ...]
    usage: tuple[ModelUsage, ...]
    degraded_reason: str | None
    unclassified: dict[str, str] = {}  # entry_id -> degraded reason code


class VerifyStageOutput(FrozenModel):
    results: tuple[VerificationResult, ...]
    usage: tuple[ModelUsage, ...]
    failed: bool
    independent: bool = True  # False once the classifier's model verified (ADR-025)


class PlanOutput(FrozenModel):
    final_verdicts: tuple[FinalVerdict, ...]
    validations: tuple[RepairValidation, ...]
    proposals: tuple[ActionProposal, ...]
    new_file_contents: dict[str, str]
    verified_repairs: tuple[VerifiedRepair, ...]
    effective_guard_findings: tuple[GuardFinding, ...]


class ActOutput(FrozenModel):
    outcomes: tuple[ActionOutcome, ...]


class ControlState(FrozenModel):
    kill_switch: Literal["engaged", "released"]
    generation: int
    reason: str | None
    changed_at: str
    changed_by: Literal["operator", "breaker", "startup"]


Actor = Literal["system", "model", "policy", "gateway", "operator", "breaker"]


class AuditEvent(FrozenModel):
    seq: int
    run_id: str | None
    ts: str
    actor: Actor
    type: str
    payload: dict
    prev_hash: str
    hash: str
