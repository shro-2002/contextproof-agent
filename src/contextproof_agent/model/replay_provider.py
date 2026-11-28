"""Request hash, replay fixtures and the ReplayProvider (MPI sections 2.1 and 5.2).

Replay matches the exact request hash only. A fixture is repository content: it is
re-validated on every read and gets no trust beyond what a live answer gets.
"""

import hashlib
import json
import os
import re
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Self, TypeVar

from pydantic import BaseModel, ValidationError

from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import (
    ModelOutputTruncated,
    ModelPermanentError,
    ModelSchemaError,
    ReplayMiss,
)
from contextproof_agent.domain.models import FrozenModel, ModelUsage
from contextproof_agent.model.provider import (
    ClassifyOutput,
    ClassifyRequest,
    ClassifyResult,
    Role,
    VerifyOutput,
    VerifyRequest,
    VerifyResult,
)
from contextproof_agent.store.db import utc_now_iso

# LLD section 10 values. Any prompt text change bumps its role's version; any wire-model
# change bumps SCHEMA_VERSION. Both change every request hash.
PROMPT_VERSIONS = MappingProxyType({"classify": "classify-v2", "verify": "verify-v2"})
SCHEMA_VERSION = "1"

HASH_PATTERN = re.compile(r"[0-9a-f]{64}")
# The recorded model is printed in the comment footer, so it must look like a model id.
MODEL_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
TRUNCATED = "truncated"

OutputT = TypeVar("OutputT", ClassifyOutput, VerifyOutput)


class _Fixture(FrozenModel):
    request: dict
    outcome: Literal["truncated"] | None = None
    output: dict | None = None
    usage: ModelUsage | None = None
    recorded_at: str
    recorded_model: str
    prompt_version: str
    schema_version: str


def _canonical_json(value: object) -> str:
    """DATA_ARCHITECTURE section 2 encoding."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def request_hash(role: str, model: str, payload: BaseModel) -> str:
    """Hash of what is asked. `meta` (run id, nonce) is not an argument, so never hashed."""
    source = {
        "role": role,
        "model": model,
        "prompt_version": PROMPT_VERSIONS[role],
        "schema_version": SCHEMA_VERSION,
        "payload": payload.model_dump(mode="json"),
    }
    return hashlib.sha256(_canonical_json(source).encode()).hexdigest()


def _check_target(role: str, req_hash: str, recorded_model: str) -> None:
    if role not in PROMPT_VERSIONS:
        raise ModelPermanentError(f"unknown model role {role!r}")
    if not HASH_PATTERN.fullmatch(req_hash):
        raise ModelPermanentError("request hash must be 64 lowercase hex characters")
    if not MODEL_ID_PATTERN.fullmatch(recorded_model):
        raise ModelPermanentError("recorded model is not a model id")


def _answer(result: ClassifyResult | VerifyResult | Literal["truncated"]) -> dict:
    if result == TRUNCATED:
        return {"outcome": TRUNCATED}
    return {
        "output": result.output.model_dump(mode="json"),
        "usage": result.usage.model_dump(mode="json"),
    }


def write_replay_fixture(
    role: str,
    req_hash: str,
    payload: dict,
    result: ClassifyResult | VerifyResult | Literal["truncated"],
    dir: Path,
    *,
    recorded_model: str,
) -> Path:
    """Write `<dir>/<role>/<req_hash>.json`.

    `payload` must already be redacted (LLD section 9): it is stored exactly as given.
    `req_hash` is the original request's hash, even when another model answered (R2-07).
    """
    _check_target(role, req_hash, recorded_model)
    fixture = {"request": payload} | _answer(result)
    fixture |= {
        "recorded_at": utc_now_iso(),
        "recorded_model": recorded_model,
        "prompt_version": PROMPT_VERSIONS[role],
        "schema_version": SCHEMA_VERSION,
    }
    path = Path(dir) / role / f"{req_hash}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Write then rename, so an interrupted recording never leaves half a fixture.
    partial = path.with_suffix(".tmp")
    partial.write_text(json.dumps(fixture, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(partial, path)
    return path


def _read_fixture(path: Path, req_hash: str) -> tuple[_Fixture, str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError as err:
        raise ReplayMiss(req_hash) from err
    except OSError as err:
        raise ModelSchemaError(f"unreadable fixture {path.name}") from err
    text = raw.decode("utf-8", errors="replace")
    try:
        fixture = _Fixture.model_validate_json(raw)
    except ValidationError as err:
        raise ModelSchemaError(text) from err
    if not MODEL_ID_PATTERN.fullmatch(fixture.recorded_model):
        raise ModelSchemaError(text)
    return fixture, text


class ReplayProvider:
    name = "replay"
    supports: frozenset[Role] = frozenset({"classify", "verify"})

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(settings.replay_dir)

    def _replay(
        self, role: Role, model: str, payload: BaseModel, wire: type[OutputT]
    ) -> tuple[OutputT, ModelUsage, str]:
        req_hash = request_hash(role, model, payload)
        fixture, text = _read_fixture(self.directory / role / f"{req_hash}.json", req_hash)
        if fixture.outcome == TRUNCATED:
            raise ModelOutputTruncated(request_hash=req_hash)
        if fixture.output is None or fixture.usage is None:
            raise ModelSchemaError(text)
        try:
            output = wire.model_validate(fixture.output)
        except ValidationError as err:
            raise ModelSchemaError(text) from err
        usage = ModelUsage(
            provider=self.name,
            model=f"replay of {fixture.recorded_model}",
            input_tokens=fixture.usage.input_tokens,
            output_tokens=fixture.usage.output_tokens,
            cost_usd=0.0,
        )
        return output, usage, req_hash

    async def classify(
        self, req: ClassifyRequest, *, model: str, timeout_s: float
    ) -> ClassifyResult:
        output, usage, req_hash = self._replay("classify", model, req.payload, ClassifyOutput)
        return ClassifyResult(output=output, usage=usage, request_hash=req_hash)

    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult:
        output, usage, req_hash = self._replay("verify", model, req.payload, VerifyOutput)
        return VerifyResult(output=output, usage=usage, request_hash=req_hash)
