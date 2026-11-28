"""Run states and transitions (AGENT_STATE_MACHINE section 1). WP-01 stub; owner WP-02."""

from enum import StrEnum
from itertools import pairwise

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


TERMINAL_STATES = frozenset(
    {RunState.DONE, RunState.FAILED, RunState.HALTED, RunState.SKIPPED, RunState.SUPERSEDED}
)
HAPPY_PATH = tuple(RunState)[: tuple(RunState).index(RunState.RETRY_WAIT)] + (RunState.DONE,)
_ALLOWED = set(pairwise(HAPPY_PATH))
_ALLOWED |= {(state, RunState.FAILED) for state in HAPPY_PATH[:-1]}


def check_transition(from_state: str, to_state: str) -> None:
    if (from_state, to_state) not in _ALLOWED:
        raise InvalidTransition(from_state, to_state)
