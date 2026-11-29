"""Generic model requests, outputs and ledger helpers for the WP-16 tests."""

import asyncio
from pathlib import Path

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import BudgetExceeded
from contextproof_agent.domain.models import ChangedFile, Evidence, Label, ModelUsage, Trigger
from contextproof_agent.model.ledger import BudgetGuard, Call
from contextproof_agent.model.pricing import estimate_usd, price_for
from contextproof_agent.model.provider import (
    ClassifyOutput,
    ClassifyPayload,
    ClassifyRequest,
    ClassifyResult,
    EntryForModel,
    ModelVerdict,
    ModelVerification,
    RequestMeta,
    VerifyItem,
    VerifyOutput,
    VerifyPayload,
    VerifyRequest,
    VerifyResult,
)
from contextproof_agent.model.registry import MAX_OUTPUT_TOKENS
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import JobStore

SONNET = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"
OPUS = "claude-opus-5-5"
CHANGED = (ChangedFile(path="tools/test.sh", status="renamed", previous_path="scripts/test.sh"),)


def entry(ref: str) -> EntryForModel:
    evidence = Evidence(
        evidence_id="E1", entry_id=f"ent_{ref}", kind="PATH_RENAMED", subject="scripts/test.sh",
        base_value="scripts/test.sh", head_value="tools/test.sh", changed=True, detail="renamed",
    )  # fmt: skip
    return EntryForModel(
        ref=ref, file="AGENTS.md", heading_path=("Testing",),
        text="- Run `scripts/test.sh` — before pushing.", neighbours="", normative=False,
        protected=False, evidence=(evidence,),
    )  # fmt: skip


def classify_request(*refs: str, run_id: str = "run_a", nonce: str = "0" * 16) -> ClassifyRequest:
    payload = ClassifyPayload(
        entries=tuple(entry(ref) for ref in refs or ("e1",)), changed_files=CHANGED,
        diff_excerpt="rename scripts/test.sh -> tools/test.sh", diff_truncated=False,
    )  # fmt: skip
    return ClassifyRequest(meta=RequestMeta(run_id=run_id, nonce=nonce), payload=payload)


def verify_request(*refs: str, run_id: str = "run_a") -> VerifyRequest:
    payload = VerifyPayload(
        items=tuple(VerifyItem(ref=ref, entry=entry(ref)) for ref in refs or ("e1",)),
        changed_files=CHANGED, diff_excerpt="rename",
    )  # fmt: skip
    return VerifyRequest(meta=RequestMeta(run_id=run_id, nonce="1" * 16), payload=payload)


def usage(model: str = SONNET, cost: float = 0.001, provider: str = "anthropic") -> ModelUsage:
    return ModelUsage(
        provider=provider, model=model, input_tokens=100, output_tokens=20, cost_usd=cost
    )


def classify_result(*refs: str, req_hash: str = "", model: str = SONNET) -> ClassifyResult:
    verdicts = [
        ModelVerdict(
            ref=ref,
            label=Label.STALE_FACT,
            confidence=0.9,
            cited_evidence=["E1"],
            stale_tokens=["scripts/test.sh"],
            rationale="renamed",
            untrusted_instruction_observed=False,
        )
        for ref in refs or ("e1",)
    ]
    output = ClassifyOutput(verdicts=verdicts)
    return ClassifyResult(output=output, usage=usage(model), request_hash=req_hash)


def verify_result(*refs: str, req_hash: str = "", model: str = HAIKU) -> VerifyResult:
    checks = [
        ModelVerification(ref=ref, label=Label.STALE_FACT, untrusted_instruction_observed=False)
        for ref in refs or ("e1",)
    ]
    output = VerifyOutput(verifications=checks)
    return VerifyResult(output=output, usage=usage(model), request_hash=req_hash)


async def new_job(db: Database, head: str = "a") -> str:
    trigger = Trigger.model_validate(
        {
            "delivery_id": f"d-{head}",
            "repo": {"owner": "local", "name": "demo-repo"},
            "pr_number": 7,
            "base_ref": "main",
            "base_sha": "b" * 40,
            "head_ref": "feature",
            "head_sha": head * 40,
            "head_repo_full_name": "local/demo-repo",
            "default_branch": "main",
        }
    )
    return (await JobStore(db).create_or_get(trigger))[0]


async def ledger(db: Database) -> list[dict]:
    query = "SELECT * FROM model_calls ORDER BY started_at, rowid"
    return [dict(row) for row in await db.read(lambda c: c.execute(query).fetchall())]


class FakeProvider:
    """Priced live-provider stand-in: answers, or raises `error`."""

    name = "anthropic"
    supports = frozenset({"classify", "verify"})
    marks_dispatch = False

    def __init__(self, error: BaseException | None = None, answer: str = SONNET, cost=0.003):
        self.error, self.answer, self.cost = error, answer, cost
        self.calls = 0

    @classmethod
    def from_settings(cls, settings):
        return cls()

    async def classify(self, req, *, model, timeout_s):
        self.calls += 1
        if self.error:
            raise self.error
        result = classify_result("e1", model=self.answer)
        return result.model_copy(update={"usage": usage(self.answer, self.cost)})

    async def verify(self, req, *, model, timeout_s):
        self.calls += 1
        return verify_result("e1", model=self.answer)


def expected_estimate(req, model: str = SONNET) -> float:
    """What admission reserves for `req`: two attempts when server fallback applies."""
    chars = len(req.payload.model_dump_json())
    attempts = 2 if model == SONNET else 1
    return attempts * estimate_usd(price_for(model), chars, MAX_OUTPUT_TOKENS)


async def seed_call(
    db, job_id, cost, *, outcome="ok", started_at="2026-11-28T08:00:00Z", dispatched=None
):
    call_id = f"call-{job_id}-{started_at}-{cost}"
    row = (call_id, job_id, SONNET, cost, outcome, started_at, dispatched)
    query = (
        "INSERT INTO model_calls (call_id, job_id, role, provider, model, request_hash,"
        " cost_usd, outcome, started_at, dispatched)"
        " VALUES (?, ?, 'classify', 'anthropic', ?, 'h', ?, ?, ?, ?)"
    )
    await db.write(lambda conn: conn.execute(query, row))


def reserve_in_child(db_path, run_id, env, ready, go, results):
    """Second-process half of the reservation race: one admission attempt on a shared file."""

    async def attempt():
        db = Database(Path(db_path))
        guard = BudgetGuard(db, AuditLog(db), load_settings(env))
        call = Call(run_id, "classify", "anthropic", SONNET, "h", db.now())
        ready.put(run_id)
        go.wait(timeout=30)
        try:
            await guard.reserve(call, 0, MAX_OUTPUT_TOKENS)
            results.put("admitted")
        except BudgetExceeded as err:
            results.put(err.context["scope"])
        finally:
            db.close()

    asyncio.run(attempt())
