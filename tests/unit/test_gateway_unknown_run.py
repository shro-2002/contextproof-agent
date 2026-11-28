import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import PolicyViolation
from contextproof_agent.domain.models import ActionProposal, ActionType
from contextproof_agent.runtime.wiring import build_runtime
from tests.helpers.builders import SECRET, make_snapshot
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider


async def test_unknown_run_is_refused_without_a_forge_call(tmp_path):
    settings = load_settings(
        {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_DB_PATH": str(tmp_path / "g.db")}
    )
    forge = FakeForge(make_snapshot())
    runtime = build_runtime(settings, forge=forge, provider=ScriptedProvider())
    proposal = ActionProposal(action_type=ActionType.SET_STATUS, idempotency_key="k", params={})
    try:
        with pytest.raises(PolicyViolation, match="unknown run"):
            await runtime.gateway.execute("run_missing", proposal)
    finally:
        runtime.close()
    assert forge.writes == []
