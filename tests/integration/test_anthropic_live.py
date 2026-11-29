"""WP-17 AC6: one real 12-entry classify batch. SPENDS REAL MONEY.

Runs only with CPA_LIVE_TESTS=1 and ANTHROPIC_API_KEY, after the owner approved the session.
The call is admitted and recorded by the metered provider in CPA_DB_PATH, under its caps.
"""

import logging
import os
import uuid

import pytest

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import load_settings
from contextproof_agent.model.anthropic_provider import AnthropicProvider
from contextproof_agent.model.registry import MeteredProvider
from contextproof_agent.store.db import Database
from tests.unit.model.support import classify_request, new_job

LIVE_TIMEOUT_S = 120
BATCH = 12

logger = logging.getLogger(__name__)

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("CPA_LIVE_TESTS") != "1",
        reason="spends model credits; set CPA_LIVE_TESTS=1 with the owner's approval",
    ),
]


async def test_live_classify_batch_12_records_output_tokens(record_property):
    settings = load_settings()
    db = Database(settings.db_path)
    db.migrate()
    try:
        run_id = await new_job(db, head=uuid.uuid4().hex[0])
        refs = tuple(f"e{number}" for number in range(1, BATCH + 1))
        request = classify_request(*refs, run_id=run_id)
        audit = AuditLog(db, settings.secret_values())
        inner = AnthropicProvider.from_settings(settings)
        provider = MeteredProvider(inner, db, audit, settings)

        result = await provider.classify(
            request, model=settings.classifier_model, timeout_s=LIVE_TIMEOUT_S
        )

        usage = result.usage
        answered = [verdict.ref for verdict in result.output.verdicts]
        assert set(answered) <= set(refs)
        assert usage.output_tokens > 0 and usage.cost_usd > 0
        record_property("output_tokens", usage.output_tokens)
        logger.info(
            "live batch: model=%s input_tokens=%d output_tokens=%d cost_usd=%.6f",
            usage.model, usage.input_tokens, usage.output_tokens, usage.cost_usd,
        )  # fmt: skip
    finally:
        db.close()
