"""Model provider that answers from a script keyed by entry ref."""

import hashlib

from contextproof_agent.domain.models import Label
from contextproof_agent.model.provider import (
    ClassifyOutput,
    ClassifyRequest,
    ClassifyResult,
    ModelUsage,
    ModelVerdict,
    ModelVerification,
    VerifyOutput,
    VerifyRequest,
    VerifyResult,
)


class ScriptedProvider:
    name = "scripted"
    supports = frozenset({"classify", "verify"})

    def __init__(self, labels: dict[str, Label] | None = None, default: Label = Label.STALE_FACT):
        self.labels = labels or {}
        self.default = default
        self.requests: list[ClassifyRequest | VerifyRequest] = []

    def _label(self, ref: str) -> Label:
        return self.labels.get(ref, self.default)

    def _usage(self, model: str) -> ModelUsage:
        return ModelUsage(
            provider=self.name, model=model, input_tokens=0, output_tokens=0, cost_usd=0.0
        )

    def _hash(self, req: ClassifyRequest | VerifyRequest) -> str:
        return hashlib.sha256(req.payload.model_dump_json().encode()).hexdigest()

    async def classify(
        self, req: ClassifyRequest, *, model: str, timeout_s: float
    ) -> ClassifyResult:
        self.requests.append(req)
        verdicts = [
            ModelVerdict(
                ref=entry.ref,
                label=self._label(entry.ref),
                confidence=0.9,
                cited_evidence=[],
                stale_tokens=[],
                rationale="scripted",
                untrusted_instruction_observed=False,
            )
            for entry in req.payload.entries
        ]
        output = ClassifyOutput(verdicts=verdicts)
        return ClassifyResult(output=output, usage=self._usage(model), request_hash=self._hash(req))

    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float) -> VerifyResult:
        self.requests.append(req)
        checks = [
            ModelVerification(
                ref=item.ref, label=self._label(item.ref), untrusted_instruction_observed=False
            )
            for item in req.payload.items
        ]
        output = VerifyOutput(verifications=checks)
        return VerifyResult(output=output, usage=self._usage(model), request_hash=self._hash(req))
