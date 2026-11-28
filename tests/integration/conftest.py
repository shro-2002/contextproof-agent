"""A real app, runtime and temporary database for the integration tests."""

import httpx
import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.runtime.wiring import build_runtime
from contextproof_agent.server.app import create_app
from tests.helpers.builders import SECRET, make_snapshot
from tests.helpers.fake_forge import FakeForge
from tests.helpers.scripted_provider import ScriptedProvider


@pytest.fixture
def runtime(tmp_path):
    settings = load_settings(
        {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_DB_PATH": str(tmp_path / "ingress.db")}
    )
    built = build_runtime(settings, forge=FakeForge(make_snapshot()), provider=ScriptedProvider())
    yield built
    built.close()


@pytest.fixture
def app(runtime):
    return create_app(runtime.settings, runtime)


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787") as opened:
        yield opened
