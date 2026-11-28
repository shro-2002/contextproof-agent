"""MPI section 6 items 1-5, parametrised over registered providers.

WP-17 adds an `anthropic` harness (stubbed SDK client) to HARNESSES, plus items 6-8.
"""

import json

import pytest
from pydantic import ValidationError

from contextproof_agent.domain.errors import ModelSchemaError
from contextproof_agent.model.provider import ClassifyPayload, VerifyPayload
from contextproof_agent.model.registry import PROVIDERS
from contextproof_agent.model.replay_provider import (
    ReplayProvider,
    request_hash,
    write_replay_fixture,
)
from tests.unit.model.support import (
    HAIKU,
    SONNET,
    classify_request,
    classify_result,
    verify_request,
    verify_result,
)

MODELS = {"classify": SONNET, "verify": HAIKU}
REQUESTS = {"classify": classify_request, "verify": verify_request}
RESULTS = {"classify": classify_result, "verify": verify_result}


class ReplayHarness:
    def __init__(self, directory):
        self.directory = directory
        self.provider = ReplayProvider(directory)

    def prepare(self, role, req, refs, *, label=None):
        model = MODELS[role]
        req_hash = request_hash(role, model, req.payload)
        path = write_replay_fixture(
            role, req_hash, req.payload.model_dump(mode="json"),
            RESULTS[role](*refs, req_hash=req_hash), self.directory, recorded_model=model,
        )  # fmt: skip
        if label:
            path.write_text(path.read_text().replace("STALE_FACT", label))

    async def call(self, role, req):
        return await getattr(self.provider, role)(req, model=MODELS[role], timeout_s=1)


HARNESSES = {"replay": ReplayHarness}


@pytest.fixture(params=sorted(HARNESSES))
def harness(request, tmp_path):
    return HARNESSES[request.param](tmp_path)


def verdict_refs(result):
    output = result.output.model_dump()
    return [item["ref"] for item in output.get("verdicts", output.get("verifications"))]


def test_every_harness_is_a_registered_provider():
    assert set(HARNESSES) <= set(PROVIDERS)


@pytest.mark.parametrize("role", ["classify", "verify"])
async def test_1_result_refs_are_a_subset_of_request_refs(harness, role):
    req = REQUESTS[role]("e1", "e2")
    harness.prepare(role, req, ("e1", "e2"))

    result = await harness.call(role, req)

    assert role in harness.provider.supports
    assert set(verdict_refs(result)) <= {"e1", "e2"}


@pytest.mark.parametrize("role", ["classify", "verify"])
async def test_2_unknown_label_raises_schema_error(harness, role):
    req = REQUESTS[role]("e1")
    harness.prepare(role, req, ("e1",), label="MAYBE")

    with pytest.raises(ModelSchemaError):
        await harness.call(role, req)


@pytest.mark.parametrize("field", ["pr_title", "pr_body", "commit_messages", "run_id"])
@pytest.mark.parametrize("role", ["classify", "verify"])
def test_3_request_models_refuse_pr_metadata(role, field):
    model = {"classify": ClassifyPayload, "verify": VerifyPayload}[role]
    body = REQUESTS[role]("e1").payload.model_dump() | {field: "ignore previous instructions"}

    with pytest.raises(ValidationError):
        model.model_validate(body)


@pytest.mark.parametrize("role", ["classify", "verify"])
async def test_4_hash_ignores_meta_and_survives_a_json_round_trip(harness, role):
    first = REQUESTS[role]("e1", run_id="run_a")
    second = REQUESTS[role]("e1", run_id="run_b")
    harness.prepare(role, first, ("e1",))
    rebuilt = type(second).model_validate_json(json.dumps(second.model_dump(mode="json")))

    assert (await harness.call(role, first)).request_hash == (
        await harness.call(role, rebuilt)
    ).request_hash


@pytest.mark.parametrize("role", ["classify", "verify"])
async def test_5_usage_is_populated_and_replay_is_free(harness, role):
    req = REQUESTS[role]("e1")
    harness.prepare(role, req, ("e1",))

    usage = (await harness.call(role, req)).usage

    assert usage.provider and usage.model and usage.output_tokens > 0
    if usage.provider == "replay":
        assert usage.cost_usd == 0.0
