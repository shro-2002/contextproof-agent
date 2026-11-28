"""Two runs over the same repository state ask the same questions (REG ARCH-01)."""

from contextproof_agent.model.replay_provider import request_hash
from tests.helpers.builders import make_snapshot, make_trigger
from tests.unit.model.test_prompts import build, make_entry

MODEL = "claude-sonnet-5-5"


def hashes(run_id: str, delivery_id: str) -> list[str]:
    entries = [make_entry(i) for i in range(1, 31)]
    snapshot = make_snapshot(make_trigger(delivery_id=delivery_id))
    batches = build(entries, snapshot=snapshot, run_id=run_id)
    return [request_hash("classify", MODEL, request.payload) for request, _ in batches]


def test_request_hash_stable_across_runs():
    first = hashes("run_0000000000001_aaaaaaaa", "delivery-1")
    second = hashes("run_0000000000002_bbbbbbbb", "delivery-2")

    assert first == second
    assert len(set(first)) == 3
