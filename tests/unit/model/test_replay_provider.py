import json
from pathlib import Path

import pytest

from contextproof_agent.domain.errors import ModelOutputTruncated, ModelSchemaError, ReplayMiss
from contextproof_agent.model.registry import MeteredProvider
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
    ledger,
    verify_request,
    verify_result,
)

BATCH = tuple(f"e{n}" for n in range(1, 13))
COMMITTED = Path(__file__).resolve().parents[2] / "fixtures" / "replay"


@pytest.fixture
def replay_dir(tmp_path):
    return tmp_path / "replay"


def record(replay_dir, req, result=None, *, role="classify", model=SONNET, recorded=None):
    """Record `result` (default: an answer for every ref) the way record mode would."""
    req_hash = request_hash(role, model, req.payload)
    if result is None:
        result = classify_result(*(e.ref for e in req.payload.entries), req_hash=req_hash)
    payload = req.payload.model_dump(mode="json")
    return write_replay_fixture(
        role, req_hash, payload, result, replay_dir, recorded_model=recorded or model
    )


async def classify(replay_dir, req, model=SONNET):
    return await ReplayProvider(replay_dir).classify(req, model=model, timeout_s=1)


async def test_replay_returns_fixture_output(replay_dir):
    req = classify_request("e1", "e2")
    path = record(replay_dir, req)

    result = await classify(replay_dir, req)

    assert path == replay_dir / "classify" / f"{result.request_hash}.json"
    assert result.output == classify_result("e1", "e2").output


async def test_replay_verify_role_uses_its_own_directory(replay_dir):
    req = verify_request("e1")
    path = record(replay_dir, req, verify_result("e1"), role="verify", model=HAIKU)

    result = await ReplayProvider(replay_dir).verify(req, model=HAIKU, timeout_s=1)

    assert path.parent == replay_dir / "verify"
    assert result.output == verify_result("e1").output


async def test_replay_runs_labelled(replay_dir):
    req = classify_request("e1")
    record(replay_dir, req)

    usage = (await classify(replay_dir, req)).usage

    assert (usage.provider, usage.model) == ("replay", "replay of claude-sonnet-5-5")
    assert usage.cost_usd == 0.0
    assert (usage.input_tokens, usage.output_tokens) == (100, 20)


def test_fixture_contains_request_payload(replay_dir):
    req = classify_request("e1", run_id="run_secret_id", nonce="f" * 16)

    text = record(replay_dir, req).read_text(encoding="utf-8")
    fixture = json.loads(text)

    assert fixture["request"] == req.payload.model_dump(mode="json")
    assert fixture["recorded_model"] == SONNET
    assert fixture["prompt_version"] == "classify-v2"
    assert fixture["schema_version"] and fixture["recorded_at"].endswith("Z")
    assert set(fixture) == {
        "request", "output", "usage", "recorded_at", "recorded_model",
        "prompt_version", "schema_version",
    }  # fmt: skip
    # `meta` is never recorded.
    assert "run_secret_id" not in text and "f" * 16 not in text


def test_rerecording_replaces_the_fixture_without_leftovers(replay_dir):
    req = classify_request("e1")
    record(replay_dir, req)

    path = record(replay_dir, req, "truncated")

    assert json.loads(path.read_text())["outcome"] == "truncated"
    assert [p.name for p in path.parent.iterdir()] == [path.name]


async def test_replay_miss_raises_and_records_row(replay_dir, db, audit, make_settings, job_id):
    provider = MeteredProvider(ReplayProvider(replay_dir), db, audit, make_settings())
    req = classify_request("e1", run_id=job_id)

    with pytest.raises(ReplayMiss) as caught:
        await provider.classify(req, model=SONNET, timeout_s=1)

    (row,) = await ledger(db)
    assert row["outcome"] == "replay_miss"
    assert row["request_hash"] == caught.value.request_hash
    assert (row["job_id"], row["role"], row["provider"]) == (job_id, "classify", "replay")
    assert (row["model"], row["cost_usd"]) == (SONNET, 0.0)


@pytest.mark.parametrize("change", ["model", "payload"])
async def test_no_fuzzy_match_for_a_near_miss(replay_dir, change):
    record(replay_dir, classify_request("e1"))
    req = classify_request("e2" if change == "payload" else "e1")
    model = HAIKU if change == "model" else SONNET

    with pytest.raises(ReplayMiss):
        await classify(replay_dir, req, model)


def corrupt(path, change) -> None:
    fixture = json.loads(path.read_text(encoding="utf-8"))
    change(fixture)
    path.write_text(json.dumps(fixture), encoding="utf-8")


@pytest.mark.parametrize(
    "change",
    [
        lambda f: f["output"]["verdicts"][0].update(label="MAYBE"),
        lambda f: f["output"]["verdicts"][0].pop("label"),
        lambda f: f.pop("output"),
        lambda f: f.pop("usage"),
        lambda f: f.pop("recorded_model"),
        lambda f: f.update(outcome="refused"),
        lambda f: f.update(surprise=True),
        lambda f: f.update(output=["not", "an", "object"]),
    ],
    ids=[
        "unknown-label",
        "missing-label",
        "no-output",
        "no-usage",
        "no-recorded-model",
        "unknown-outcome",
        "extra-key",
        "wrong-type",
    ],
)
async def test_invalid_fixture_output_raises_schema_error(replay_dir, change):
    req = classify_request("e1")
    corrupt(record(replay_dir, req), change)

    with pytest.raises(ModelSchemaError) as caught:
        await classify(replay_dir, req)

    assert caught.value.raw


@pytest.mark.parametrize(
    "content", [b"", b"{not json", b"[]", b"null", b"\xff\xfe\x00"],
    ids=["empty", "syntax", "array", "null", "not-utf8"],
)  # fmt: skip
async def test_unreadable_fixture_raises_schema_error(replay_dir, content):
    req = classify_request("e1")
    record(replay_dir, req).write_bytes(content)

    with pytest.raises(ModelSchemaError):
        await classify(replay_dir, req)


async def test_directory_in_place_of_fixture_raises_schema_error(replay_dir):
    req = classify_request("e1")
    path = record(replay_dir, req)
    path.unlink()
    path.mkdir()

    with pytest.raises(ModelSchemaError):
        await classify(replay_dir, req)


async def test_replay_truncation_marker_replays_halving(replay_dir):
    """R2-07. The halving loop here stands in for the WP-18 classify stage."""
    full = classify_request(*BATCH)
    halves = [classify_request(*BATCH[:6]), classify_request(*BATCH[6:])]
    marker = record(replay_dir, full, "truncated")
    for half in halves:
        record(replay_dir, half)

    with pytest.raises(ModelOutputTruncated):
        await classify(replay_dir, full)
    results = [await classify(replay_dir, half) for half in halves]

    assert [v.ref for r in results for v in r.output.verdicts] == list(BATCH)
    assert set(json.loads(marker.read_text())) == {
        "request", "outcome", "recorded_at", "recorded_model",
        "prompt_version", "schema_version",
    }  # fmt: skip


async def test_retry_answer_stored_under_original_hash(replay_dir):
    """R2-07: a verify refusal answered by the classifier's model."""
    req = verify_request("e1")
    original = request_hash("verify", HAIKU, req.payload)
    answer = verify_result("e1", req_hash=original, model=SONNET)

    path = record(replay_dir, req, answer, role="verify", model=HAIKU, recorded=SONNET)
    result = await ReplayProvider(replay_dir).verify(req, model=HAIKU, timeout_s=1)

    assert path.stem == original
    assert result.request_hash == original
    assert result.usage.model == "replay of claude-sonnet-5-5"


async def test_committed_generic_fixture_replays():
    """Fails when a prompt, schema or payload change leaves the committed fixture behind."""
    result = await classify(COMMITTED, classify_request("e1"))

    assert result.output == classify_result("e1").output
    assert result.usage.model == f"replay of {SONNET}"
