import pytest

from contextproof_agent.store.db import Database
from tests.helpers.clock import FrozenClock


@pytest.fixture
def clock():
    return FrozenClock()


@pytest.fixture
def db(tmp_path, clock):
    database = Database(tmp_path / "store.db", now=clock)
    database.migrate()
    yield database
    database.close()
