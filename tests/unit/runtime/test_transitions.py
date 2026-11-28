import itertools

import pytest

from contextproof_agent.domain.errors import InvalidTransition
from contextproof_agent.runtime.state_machine import TRANSITIONS, RunState, check_transition

STAGES = [
    "SNAPSHOTTING",
    "EXTRACTING",
    "EVIDENCE",
    "CLASSIFYING",
    "VERIFYING",
    "PLANNING",
    "ACTING",
    "REPORTING",
]
NON_TERMINAL = ["QUEUED", "RETRY_WAIT", *STAGES]
PRE_ACTING = ["QUEUED", "RETRY_WAIT", *STAGES[:6]]
LINEAR = """
QUEUED SNAPSHOTTING; SNAPSHOTTING EXTRACTING; EXTRACTING SKIPPED; EXTRACTING REPORTING;
EXTRACTING EVIDENCE; EVIDENCE PLANNING; EVIDENCE CLASSIFYING; CLASSIFYING VERIFYING;
CLASSIFYING PLANNING; VERIFYING PLANNING; PLANNING ACTING; PLANNING REPORTING;
ACTING REPORTING; REPORTING DONE
"""
EXPECTED = {tuple(pair.split()) for pair in LINEAR.split(";")}
EXPECTED |= {(stage, "RETRY_WAIT") for stage in STAGES}
EXPECTED |= {("RETRY_WAIT", stage) for stage in STAGES}
EXPECTED |= {(state, end) for state in NON_TERMINAL for end in ("FAILED", "HALTED")}
EXPECTED |= {(state, "SUPERSEDED") for state in PRE_ACTING}


def test_transition_table_enumerated():
    assert [row_id for row_id, _, _ in TRANSITIONS] == [f"T{n}" for n in range(1, 21)]
    allowed = set()
    for pair in itertools.product(RunState, repeat=2):
        try:
            check_transition(*pair)
        except InvalidTransition:
            continue
        allowed.add(tuple(str(state) for state in pair))
    assert allowed == EXPECTED


def test_unknown_state_rejected():
    with pytest.raises(InvalidTransition):
        check_transition("QUEUED", "LOST")
