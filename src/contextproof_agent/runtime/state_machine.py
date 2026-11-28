"""Run states and the complete transition table (AGENT_STATE_MACHINE section 1)."""

from enum import StrEnum

from contextproof_agent.domain.errors import InvalidTransition


class RunState(StrEnum):
    QUEUED = "QUEUED"
    SNAPSHOTTING = "SNAPSHOTTING"
    EXTRACTING = "EXTRACTING"
    EVIDENCE = "EVIDENCE"
    CLASSIFYING = "CLASSIFYING"
    VERIFYING = "VERIFYING"
    PLANNING = "PLANNING"
    ACTING = "ACTING"
    REPORTING = "REPORTING"
    RETRY_WAIT = "RETRY_WAIT"
    DONE = "DONE"
    FAILED = "FAILED"
    HALTED = "HALTED"
    SKIPPED = "SKIPPED"
    SUPERSEDED = "SUPERSEDED"


State = RunState
STAGE_STATES = (
    State.SNAPSHOTTING, State.EXTRACTING, State.EVIDENCE, State.CLASSIFYING,
    State.VERIFYING, State.PLANNING, State.ACTING, State.REPORTING,
)  # fmt: skip
TERMINAL_STATES = (State.DONE, State.FAILED, State.HALTED, State.SKIPPED, State.SUPERSEDED)
NON_TERMINAL_STATES = (State.QUEUED, State.RETRY_WAIT, *STAGE_STATES)
PRE_ACTING_STAGES = STAGE_STATES[: STAGE_STATES.index(State.ACTING)]
# RETRY_WAIT is pre-acting only when its resume stage is; JobStore checks that.
PRE_ACTING_STATES = (State.QUEUED, State.RETRY_WAIT, *PRE_ACTING_STAGES)

TRANSITIONS: tuple[tuple[str, tuple[RunState, ...], tuple[RunState, ...]], ...] = (
    ("T1", (State.QUEUED,), (State.SNAPSHOTTING,)),
    ("T2", (State.SNAPSHOTTING,), (State.EXTRACTING,)),
    ("T3", (State.EXTRACTING,), (State.SKIPPED,)),
    ("T4", (State.EXTRACTING,), (State.REPORTING,)),
    ("T5", (State.EXTRACTING,), (State.EVIDENCE,)),
    ("T6", (State.EVIDENCE,), (State.PLANNING,)),
    ("T7", (State.EVIDENCE,), (State.PLANNING,)),
    ("T8", (State.EVIDENCE,), (State.CLASSIFYING,)),
    ("T9", (State.CLASSIFYING,), (State.VERIFYING,)),
    ("T10", (State.CLASSIFYING,), (State.PLANNING,)),
    ("T11", (State.VERIFYING,), (State.PLANNING,)),
    ("T12", (State.PLANNING,), (State.ACTING,)),
    ("T13", (State.PLANNING,), (State.REPORTING,)),
    ("T14", (State.ACTING,), (State.REPORTING,)),
    ("T15", (State.REPORTING,), (State.DONE,)),
    ("T16", STAGE_STATES, (State.RETRY_WAIT,)),
    ("T17", (State.RETRY_WAIT,), STAGE_STATES),
    ("T18", NON_TERMINAL_STATES, (State.FAILED,)),
    ("T19", NON_TERMINAL_STATES, (State.HALTED,)),
    ("T20", PRE_ACTING_STATES, (State.SUPERSEDED,)),
)
_ALLOWED = frozenset(
    (source, target) for _, sources, targets in TRANSITIONS for source in sources
    for target in targets
)  # fmt: skip


def check_transition(from_state: str, to_state: str) -> None:
    if (from_state, to_state) not in _ALLOWED:
        raise InvalidTransition(from_state, to_state)
