"""Live compatibility probe for the Anthropic adapter (WP-17 step 1). SPENDS REAL MONEY.

    uv run python scripts/probe_anthropic.py --db var/probe.db --env-file .env          # plan only
    uv run python scripts/probe_anthropic.py --db var/probe.db --env-file .env --confirm-spend

Hard stop: nothing is sent unless all spend in --db plus the call's worst case stays within
MAX_PROBE_USD; that worst case is reserved in the WP-16 ledger first. One attempt per call.
The key is read inside this process and every output line is redacted.
"""

import argparse
import asyncio
import json
import os
import secrets
import sys
from dataclasses import dataclass
from pathlib import Path

from pydantic import SecretStr

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import Settings, _read_dotenv, load_settings
from contextproof_agent.domain.models import ChangedFile, Evidence, Trigger
from contextproof_agent.model import anthropic_provider as adapter
from contextproof_agent.model.ledger import BudgetGuard, Call
from contextproof_agent.model.pricing import CHARS_PER_TOKEN, estimate_usd, price_for
from contextproof_agent.model.provider import (
    ClassifyOutput,
    ClassifyPayload,
    ClassifyRequest,
    EntryForModel,
    RequestMeta,
)
from contextproof_agent.model.replay_provider import request_hash
from contextproof_agent.security.egress import DEFAULT_ALLOWED_HOSTS, EgressClient
from contextproof_agent.security.redact import redact
from contextproof_agent.store.db import Database
from contextproof_agent.store.jobs import JobStore

MAX_PROBE_USD = 0.25
SONNET = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"
MISSING_MODEL = "claude-probe-missing"
# Upper bound for what the API adds around the request: schema, structured-output preamble.
OVERHEAD_TOKENS = 3_000
FALLBACK_HOPS = 2  # a declined attempt and the fallback attempt can both be billed
TIMEOUT_S = 300


@dataclass(frozen=True)
class Probe:
    name: str
    model: str
    max_tokens: int
    entries: int = 1
    effort: str | None = None
    fallback: bool = False
    sdk_parse: bool = False  # call `messages.parse(output_format=...)` itself
    bad_key: bool = False

    @property
    def hops(self) -> int:
        return FALLBACK_HOPS if self.fallback else 1


PROBES = (
    Probe("haiku_messages_parse", HAIKU, 1_000, effort="low", sdk_parse=True),
    Probe("haiku_messages_parse_truncated", HAIKU, 16, sdk_parse=True),
    Probe("haiku_create_truncated", HAIKU, 16),
    Probe("haiku_create_fallback", HAIKU, 1_000, effort="low", fallback=True),
    Probe("sonnet_create_fallback", SONNET, 1_500, effort="low", fallback=True),
    Probe("error_bad_key", HAIKU, 16, bad_key=True),
    Probe("error_unknown_model", MISSING_MODEL, 16),
    Probe("sonnet_batch_12_default_effort", SONNET, 6_000, entries=12),
)


def synthetic_request(entries: int) -> ClassifyRequest:
    """A generic rename scenario; no repository or Trap Pack text."""
    numbers = range(1, entries + 1)
    paths = [(f"scripts/task_{n}.sh", f"tools/task_{n}.sh") for n in numbers]
    # fmt: off
    rows = tuple(
        EntryForModel(
            ref=f"e{n}", file="AGENTS.md", heading_path=("Tasks",), neighbours="",
            text=f"- Run `{old}` before opening a pull request.", normative=False, protected=False,
            evidence=(Evidence(
                evidence_id="E1", entry_id=f"ent_{n}", kind="PATH_RENAMED", subject=old,
                base_value=old, head_value=new, changed=True, detail="renamed"),),
        )
        for n, (old, new) in zip(numbers, paths, strict=True)
    )
    changed = tuple(ChangedFile(path=new, status="renamed", previous_path=old) for old, new in paths)
    payload = ClassifyPayload(entries=rows, changed_files=changed, diff_truncated=False,
                              diff_excerpt="scripts/ moved to tools/")
    # fmt: on
    return ClassifyRequest(meta=RequestMeta(run_id="probe", nonce="0" * 16), payload=payload)


def request_kwargs(probe: Probe) -> dict:
    """The adapter's own request, with this probe's limits."""
    request = synthetic_request(probe.entries)
    params = adapter.request_params("classify", request, probe.model, fallback=probe.fallback)
    params["max_tokens"] = probe.max_tokens
    if probe.effort:
        params["output_config"] |= {"effort": probe.effort}
    if probe.sdk_parse:
        del params["output_config"]["format"]
        params["output_format"] = ClassifyOutput
    return params


def input_bound(params: dict) -> int:
    """A token is at least one byte, so the request's bytes bound its input tokens."""
    schema = json.dumps(ClassifyOutput.model_json_schema())
    text = params["system"] + params["messages"][0]["content"] + schema
    return len(text.encode()) + OVERHEAD_TOKENS


def worst_case_usd(probe: Probe, settings: Settings) -> float:
    price = price_for(probe.model, settings.extra_model_prices)
    chars = input_bound(request_kwargs(probe)) * CHARS_PER_TOKEN
    return estimate_usd(price, chars, probe.max_tokens) * probe.hops


def describe(body: dict) -> dict:
    """What came back, and whether the text validates against the wire model."""
    keys = ("model", "stop_reason", "stop_details", "usage", "sdk_parsed_output")
    found = {key: body.get(key) for key in keys}
    found["blocks"] = [block.get("type") for block in body.get("content", [])]
    try:
        verdicts = ClassifyOutput.model_validate_json(adapter.answer_text(body)).verdicts
        return found | {"verdicts": len(verdicts)}
    except ValueError as err:
        return found | {"verdicts": f"invalid: {type(err).__name__}"}


class Prober:
    def __init__(self, db: Database, settings: Settings, egress: EgressClient, run_id: str):
        self.db = db
        self.settings = settings
        self.egress = egress
        self.run_id = run_id
        self.guard = BudgetGuard(db, AuditLog(db, settings.secret_values()), settings)

    async def spent(self) -> float:
        query = "SELECT COALESCE(SUM(cost_usd), 0) FROM model_calls"
        return await self.db.read(lambda conn: conn.execute(query).fetchone()[0])

    def client(self, *, bad_key: bool = False):
        key = SecretStr("invalid-probe-key") if bad_key else self.settings.anthropic_api_key
        return adapter.sdk_client(key, self.egress, timeout_s=TIMEOUT_S)

    def failure(self, err: Exception) -> dict:
        message = redact(str(err), self.settings.secret_values())
        status = getattr(err, "status_code", None)
        return {"error": type(err).__name__, "status": status, "message": message[:400]}

    def call_row(self, name: str, model: str) -> Call:
        req_hash = request_hash("classify", model, synthetic_request(1).payload)
        return Call(self.run_id, "classify", "anthropic", model, req_hash, self.db.now())

    async def free(self, name: str, model: str, send) -> dict:
        """A call the API does not bill; still one ledger row."""
        try:
            found, outcome = await send(), "ok"
        except Exception as err:  # noqa: BLE001 - report every failure and carry on
            found, outcome = self.failure(err), "permanent_error"
        await self.guard.record(self.call_row(name, model), outcome, None)
        return {"probe": name, "cost_usd": 0.0} | found

    async def paid(self, probe: Probe) -> dict:
        worst, before = worst_case_usd(probe, self.settings), await self.spent()
        if before + worst > MAX_PROBE_USD:
            return {"probe": probe.name, "skipped": "would pass the cap", "worst_usd": worst}
        params = request_kwargs(probe)
        client = self.client(bad_key=probe.bad_key)
        chars = input_bound(params) * CHARS_PER_TOKEN * probe.hops
        call = self.call_row(probe.name, probe.model)
        held = await self.guard.reserve(call, chars, probe.max_tokens * probe.hops)
        try:
            body = await self.send(client, probe, params)
        except Exception as err:  # noqa: BLE001 - no usage: the worst case stays
            await self.guard.settle(call, "permanent_error", None, held)
            return {"probe": probe.name, "worst_usd": worst} | self.failure(err)
        usage = adapter.billed_usage(body, probe.model, self.settings.extra_model_prices)
        outcome = "truncated" if body["stop_reason"] == "max_tokens" else "ok"
        await self.guard.settle(call, outcome, usage, held)
        found = describe(body) | {"cost_usd": usage.cost_usd}
        return {"probe": probe.name, "worst_usd": worst} | found

    async def send(self, client, probe: Probe, params: dict) -> dict:
        if not probe.sdk_parse:
            return await adapter.send_raw(client, params)
        message = await client.messages.parse(**params)
        blocks = [{"type": b.type, "text": getattr(b, "text", "")} for b in message.content]
        return {
            "model": message.model,
            "stop_reason": message.stop_reason,
            "usage": message.usage.to_dict(),
            "content": blocks,
            "sdk_parsed_output": message.parsed_output is not None,
        }

    async def model_info(self, model: str) -> dict:
        async def send() -> dict:
            info = await self.client().models.retrieve(model)
            return {"model_info": info.model_dump(mode="json")}

        return await self.free(f"retrieve {model}", model, send)

    async def token_count(self) -> dict:
        params = request_kwargs(PROBES[-1])
        del params["max_tokens"]  # not part of a token count

        async def send() -> dict:
            counted = await self.client().messages.count_tokens(**params)
            return {"input_tokens": counted.input_tokens, "bound": input_bound(params)}

        return await self.free("count_tokens batch 12", SONNET, send)


async def probe_job(db: Database) -> str:
    """The ledger needs a job row; one fixed job, so reruns share its run cap."""
    # fmt: off
    trigger = Trigger.model_validate({
        "delivery_id": "wp17-probe", "repo": {"owner": "local", "name": "wp17-probe"},
        "pr_number": 1, "base_ref": "main", "base_sha": "a" * 40, "head_ref": "probe",
        "head_sha": "b" * 40, "head_repo_full_name": "local/wp17-probe", "default_branch": "main",
    })
    # fmt: on
    return (await JobStore(db).create_or_get(trigger))[0]


def probe_settings(env_file: Path, db_path: Path) -> Settings:
    key = _read_dotenv(env_file).get("ANTHROPIC_API_KEY")
    if not key:
        raise SystemExit("ANTHROPIC_API_KEY is not set in the env file")
    cap = str(MAX_PROBE_USD)
    # The extra price lets the 404 probe be admitted and recorded.
    # fmt: off
    return load_settings({
        "ANTHROPIC_API_KEY": key, "GITHUB_WEBHOOK_SECRET": secrets.token_urlsafe(32),
        "CPA_DB_PATH": str(db_path), "CPA_MAX_RUN_COST_USD": cap, "CPA_MAX_DAILY_COST_USD": cap,
        "CPA_EXTRA_MODEL_PRICES": json.dumps({MISSING_MODEL: [0.1, 0.5]}),
    })
    # fmt: on


def emit(settings: Settings, record: dict) -> None:
    print(redact(json.dumps(record, default=str), settings.secret_values()), flush=True)


async def run(args: argparse.Namespace) -> None:
    settings = probe_settings(args.env_file, args.db)
    probes = [probe for probe in PROBES if not args.only or probe.name in args.only]
    for probe in probes:
        planned = {"plan": probe.name, "model": probe.model, "max_tokens": probe.max_tokens}
        emit(settings, planned | {"worst_usd": round(worst_case_usd(probe, settings), 6)})
    total = sum(worst_case_usd(probe, settings) for probe in probes)
    emit(settings, {"sum_of_worst_cases_usd": round(total, 6), "hard_cap_usd": MAX_PROBE_USD})
    if not args.confirm_spend:
        return
    db = Database(args.db)
    db.migrate()
    egress = EgressClient(DEFAULT_ALLOWED_HOSTS)
    prober = Prober(db, settings, egress, await probe_job(db))
    try:
        emit(settings, {"ledger_spend_before_usd": await prober.spent()})
        for model in (SONNET, HAIKU):
            emit(settings, await prober.model_info(model))
        emit(settings, await prober.token_count())
        for probe in probes:
            emit(settings, await prober.paid(probe))
        emit(settings, {"ledger_spend_after_usd": await prober.spent()})
    finally:
        await egress.aclose()
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True, help="ledger database")
    parser.add_argument("--confirm-spend", action="store_true", help="make the live calls")
    parser.add_argument("--only", nargs="*", help="run only these probes")
    # The SDK reads these itself; they could add headers or log request details.
    for name in ("ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_LOG"):
        os.environ.pop(name, None)
    try:
        asyncio.run(run(parser.parse_args()))
    except Exception as err:  # noqa: BLE001 - a traceback could quote the request
        print(f"probe failed: {type(err).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
