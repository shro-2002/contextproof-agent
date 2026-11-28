import hashlib
import json

import pytest

from contextproof_agent.model import replay_provider
from contextproof_agent.model.replay_provider import PROMPT_VERSIONS, SCHEMA_VERSION, request_hash
from tests.unit.model.support import HAIKU, SONNET, classify_request, verify_request


def test_request_hash_excludes_meta():
    first = classify_request("e1", run_id="run_a", nonce="a" * 16)
    second = classify_request("e1", run_id="run_b", nonce="b" * 16)

    assert request_hash("classify", SONNET, first.payload) == request_hash(
        "classify", SONNET, second.payload
    )


def test_request_hash_is_the_canonical_json_formula():
    payload = classify_request("e1").payload
    body = {
        "role": "classify", "model": SONNET, "prompt_version": "classify-v2",
        "schema_version": SCHEMA_VERSION, "payload": payload.model_dump(mode="json"),
    }  # fmt: skip
    # DATA_ARCHITECTURE section 2 encoding: sorted keys, no spaces, UTF-8 kept.
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    assert "—" in canonical, "the fixture entry must exercise non-ASCII text"
    assert (
        request_hash("classify", SONNET, payload) == hashlib.sha256(canonical.encode()).hexdigest()
    )


def test_request_hash_differs_by_model_and_role():
    payload = classify_request("e1").payload
    base = request_hash("classify", SONNET, payload)

    assert request_hash("classify", HAIKU, payload) != base
    assert request_hash("verify", SONNET, payload) != base


@pytest.mark.parametrize("name", ["PROMPT_VERSIONS", "SCHEMA_VERSION"])
def test_request_hash_differs_by_prompt_and_schema_version(monkeypatch, name):
    payload = classify_request("e1").payload
    before = request_hash("classify", SONNET, payload)
    bumped = PROMPT_VERSIONS | {"classify": "classify-v3"}
    monkeypatch.setattr(replay_provider, name, bumped if name == "PROMPT_VERSIONS" else "next")

    assert request_hash("classify", SONNET, payload) != before


def test_prompt_versions_match_the_low_level_design():
    assert dict(PROMPT_VERSIONS) == {"classify": "classify-v2", "verify": "verify-v2"}


def test_request_hash_depends_on_payload_content_and_order():
    batches = [("e1",), ("e1", "e2"), ("e2", "e1")]
    hashes = {request_hash("classify", SONNET, classify_request(*refs).payload) for refs in batches}

    assert len(hashes) == len(batches)


def test_verify_request_hash_excludes_meta():
    first = verify_request("e1", run_id="run_a")
    second = verify_request("e1", run_id="run_b")

    assert request_hash("verify", HAIKU, first.payload) == request_hash(
        "verify", HAIKU, second.payload
    )
