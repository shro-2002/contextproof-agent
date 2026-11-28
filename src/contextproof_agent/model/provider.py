"""Model provider protocol and wire models (MODEL_PROVIDER_INTERFACE section 2). Frozen after S0.

Wire models carry no length or range constraints; the pipeline truncates and clamps.
"""

from typing import Literal, Protocol

from contextproof_agent.domain.models import (
    ChangedFile,
    Evidence,
    FrozenModel,
    Label,
    ModelUsage,
)

__all__ = [
    "ClassifyOutput",
    "ClassifyPayload",
    "ClassifyRequest",
    "ClassifyResult",
    "EntryForModel",
    "ModelProvider",
    "ModelUsage",
    "ModelVerdict",
    "ModelVerification",
    "RequestMeta",
    "Role",
    "VerifyItem",
    "VerifyOutput",
    "VerifyPayload",
    "VerifyRequest",
    "VerifyResult",
]

Role = Literal["classify", "verify"]


class RequestMeta(FrozenModel):
    run_id: str
    nonce: str


class EntryForModel(FrozenModel):
    ref: str
    file: str
    heading_path: tuple[str, ...]
    text: str
    neighbours: str
    normative: bool
    protected: bool
    evidence: tuple[Evidence, ...]


class ClassifyPayload(FrozenModel):
    entries: tuple[EntryForModel, ...]
    changed_files: tuple[ChangedFile, ...]
    diff_excerpt: str
    diff_truncated: bool


class ClassifyRequest(FrozenModel):
    meta: RequestMeta
    payload: ClassifyPayload


class ModelVerdict(FrozenModel):
    ref: str
    label: Label
    confidence: float
    cited_evidence: list[str]
    stale_tokens: list[str]
    rationale: str | None
    untrusted_instruction_observed: bool


class ClassifyOutput(FrozenModel):
    verdicts: list[ModelVerdict]


class ClassifyResult(FrozenModel):
    output: ClassifyOutput
    usage: ModelUsage
    request_hash: str


class VerifyItem(FrozenModel):
    ref: str
    entry: EntryForModel


class VerifyPayload(FrozenModel):
    items: tuple[VerifyItem, ...]
    changed_files: tuple[ChangedFile, ...]
    diff_excerpt: str


class VerifyRequest(FrozenModel):
    meta: RequestMeta
    payload: VerifyPayload


class ModelVerification(FrozenModel):
    ref: str
    label: Label
    untrusted_instruction_observed: bool


class VerifyOutput(FrozenModel):
    verifications: list[ModelVerification]


class VerifyResult(FrozenModel):
    output: VerifyOutput
    usage: ModelUsage
    request_hash: str


class ModelProvider(Protocol):
    name: str
    supports: frozenset[Role]

    async def classify(
        self, req: ClassifyRequest, *, model: str, timeout_s: float
    ) -> ClassifyResult: ...

    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult: ...
