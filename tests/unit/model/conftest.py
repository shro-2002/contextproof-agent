import pytest

from contextproof_agent.audit.log import AuditLog
from contextproof_agent.config import Settings, load_settings
from contextproof_agent.store.db import Database
from tests.helpers.builders import SECRET
from tests.helpers.clock import FrozenClock
from tests.unit.model.support import new_job


@pytest.fixture
def clock():
    return FrozenClock()


@pytest.fixture
def db(tmp_path, clock):
    database = Database(tmp_path / "model.db", now=clock)
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def audit(db):
    return AuditLog(db)


@pytest.fixture
def make_settings(tmp_path):
    def build(**env: str) -> Settings:
        base = {"GITHUB_WEBHOOK_SECRET": SECRET, "CPA_REPLAY_DIR": str(tmp_path / "replay")}
        return load_settings(base | env)

    return build


@pytest.fixture
async def job_id(db):
    return await new_job(db)
