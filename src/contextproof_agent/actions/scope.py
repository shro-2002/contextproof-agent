"""Parameter and scope rules per action (API_CONTRACTS section 3.2).

Pure checks: no forge, store or clock. The gateway runs them in the order of section 3.1.
A repair proposal's own `scope` is never trusted: its ranges must also be those of the run's
validated repairs.
"""

import re
from collections import Counter
from collections.abc import Sequence
from difflib import SequenceMatcher
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from contextproof_agent.domain.models import (
    ActionProposal,
    ActionStatus,
    ActionType,
    FrozenModel,
    PlanOutput,
    Repair,
    Snapshot,
    Trigger,
)
from contextproof_agent.pipeline.report import STATUS_CONTEXTS, SUMMARY_MARKER

BRANCH_PATTERN = re.compile(r"contextproof/repair/pr-[0-9]{1,8}-[0-9a-f]{7}")
AGENT_REF_PREFIX = "contextproof/"
SHORT_SHA_CHARS = 7
MAX_REPAIR_FILES = 5
MAX_DESCRIPTION_CHARS = 140
WORKFLOW_DIR = ".github/workflows/"
POLICY_PATH = ".contextproof/policy.yml"
FILES: TypeAdapter[dict[str, str]] = TypeAdapter(dict[str, str])
SCOPE: TypeAdapter[dict[str, list[tuple[int, int]]]] = TypeAdapter(dict[str, list[tuple[int, int]]])


class BranchParams(FrozenModel):
    branch: str
    base_sha: str
    files: str
    message: str
    scope: str


class PullParams(FrozenModel):
    head: str
    base: str
    title: str
    body: str


class CommentParams(FrozenModel):
    pr_number: int
    marker: str
    body: str


class StatusParams(FrozenModel):
    sha: str
    context: str
    state: Literal["success", "failure", "pending", "error"]
    description: str


ActionParams = BranchParams | PullParams | CommentParams | StatusParams
PARAM_MODELS: dict[ActionType, type[ActionParams]] = {
    ActionType.CREATE_REPAIR_BRANCH: BranchParams,
    ActionType.OPEN_PULL_REQUEST: PullParams,
    ActionType.UPSERT_COMMENT: CommentParams,
    ActionType.SET_STATUS: StatusParams,
}


class Refused(Exception):
    def __init__(self, detail: str, status: ActionStatus = "blocked_policy") -> None:
        super().__init__(detail)
        self.detail = detail
        self.status: ActionStatus = status


def require(condition: bool, rule: str) -> None:
    if not condition:
        raise Refused(rule)


def parse_params(proposal: ActionProposal) -> ActionParams:
    model = PARAM_MODELS[proposal.action_type]
    try:
        return model.model_validate(proposal.params, strict=True)
    except ValidationError as err:
        # Unknown names come from the proposal, so they are not copied into the record.
        names = {str(error["loc"][0]) for error in err.errors()}
        known = sorted({n if n in model.model_fields else "unknown param" for n in names})
        raise Refused(f"PARAM_TYPE: {', '.join(known)}") from err


def _json_object[T](adapter: TypeAdapter[T], raw: str, rule: str) -> T:
    try:
        return adapter.validate_json(raw, strict=True)
    except ValidationError as err:
        raise Refused(rule) from err


LineRange = tuple[int, int]
# (first head line index, head index after, number of replacement lines)
Region = tuple[int, int, int]


def _changed_regions(head: str, new: str) -> list[Region]:
    old_lines, new_lines = head.split("\n"), new.split("\n")  # numbered as extraction does
    matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    return [
        (first, after, new_after - new_first)
        for tag, first, after, new_first, new_after in matcher.get_opcodes()
        if tag != "equal"
    ]


def _changes_within(regions: Sequence[Region], ranges: Sequence[LineRange]) -> bool:
    """Every changed head line is in a range."""
    return all(
        any(low <= line <= high for low, high in ranges)
        for first, after, _ in regions
        for line in range(first + 1, after + 1)
    )


def _head_ranges(base: str, head: str, repair: Repair) -> list[LineRange]:
    """LLD section 6.3: where the repair's merge-base line block occurs in the head file."""
    first, last = repair.line_start, repair.line_end
    if not 1 <= first <= last:
        return []
    block = base.split("\n")[first - 1 : last]
    size = last - first + 1
    if len(block) != size:
        return []
    lines = head.split("\n")
    starts = range(len(lines) - size + 1)
    return [(at + 1, at + size) for at in starts if lines[at : at + size] == block]


def _planned_ranges(plan: PlanOutput, snapshot: Snapshot, path: str) -> list[LineRange]:
    """One head range per validated repair of `path`; an ambiguous or lost block gives none."""
    base = snapshot.instruction_files_base.get(path)
    if base is None:
        return []
    head = snapshot.instruction_files_head[path]
    passed = {check.entry_id for check in plan.validations if check.ok}
    passed -= {check.entry_id for check in plan.validations if not check.ok}
    planned = []
    for verdict in plan.final_verdicts:
        repair = verdict.repair
        if repair is None or repair.file != path or repair.entry_id not in passed:
            continue
        found = _head_ranges(base, head, repair)
        if len(found) == 1:
            planned.extend(found)
    return planned


def planned_branch(trigger: Trigger) -> str:
    return f"contextproof/repair/pr-{trigger.pr_number}-{trigger.head_sha[:SHORT_SHA_CHARS]}"


def _check_file(content: str, head: str, ranges: list[LineRange], planned: list[LineRange]) -> None:
    require(all(1 <= low <= high for low, high in ranges), "SCOPE_RANGE")
    regions = _changed_regions(head, content)
    # Repairs never change the line count (R6).
    keeps_lines = all(after - first == added for first, after, added in regions)
    require(keeps_lines, "SCOPE_NOT_PLANNED")
    # Each range must be a different validated repair's block.
    require(not Counter(ranges) - Counter(planned), "SCOPE_NOT_PLANNED")
    require(_changes_within(regions, ranges), "LINE_OUT_OF_SCOPE")


def _check_branch(
    params: BranchParams, trigger: Trigger, snapshot: Snapshot, plan: PlanOutput | None
) -> None:
    require(BRANCH_PATTERN.fullmatch(params.branch) is not None, "BRANCH_NAME")
    require(params.base_sha == trigger.head_sha, "BASE_SHA")
    require(not trigger.is_fork, "FORK")
    files = _json_object(FILES, params.files, "FILES_NOT_OBJECT")
    scope = _json_object(SCOPE, params.scope, "SCOPE_NOT_OBJECT")
    require(len(files) <= MAX_REPAIR_FILES, "FILE_COUNT")
    require(files.keys() == scope.keys(), "SCOPE_KEYS")
    head_files = snapshot.instruction_files_head
    for path, content in files.items():
        lowered = path.lower()
        forbidden = lowered.startswith(WORKFLOW_DIR) or lowered == POLICY_PATH
        require(not forbidden, "PATH_FORBIDDEN")
        # The snapshot holds regular blobs only, so a symlink is never in this set.
        require(path in head_files, "NOT_INSTRUCTION_FILE")
        planned = _planned_ranges(plan, snapshot, path) if plan else []
        _check_file(content, head_files[path], scope[path], planned)


def check_scope(
    params: ActionParams, trigger: Trigger, snapshot: Snapshot | None, plan: PlanOutput | None
) -> None:
    """`snapshot` and `plan` are the run's checkpoints, never taken from the proposal."""
    match params:
        case BranchParams():
            if snapshot is None:
                raise Refused("NO_SNAPSHOT")
            _check_branch(params, trigger, snapshot, plan)
        case PullParams():
            require(not trigger.is_fork, "FORK")
            require(not trigger.head_ref.startswith(AGENT_REF_PREFIX), "SELF_TRIGGER")
            require(params.head == planned_branch(trigger), "HEAD_NOT_PLANNED")
            require(params.base == trigger.head_ref, "WRONG_BASE")
        case CommentParams():
            require(params.pr_number == trigger.pr_number, "PR_NUMBER")
            require(params.marker == SUMMARY_MARKER, "COMMENT_MARKER")
        case StatusParams():
            require(params.sha == trigger.head_sha, "STATUS_SHA")
            require(params.context in STATUS_CONTEXTS, "STATUS_CONTEXT")
            require(len(params.description) <= MAX_DESCRIPTION_CHARS, "DESCRIPTION_LENGTH")
