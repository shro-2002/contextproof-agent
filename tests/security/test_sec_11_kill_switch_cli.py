"""SEC-11 b, h and the CLI's refusals (API_CONTRACTS section 5)."""

import asyncio

import pytest

from contextproof_agent.cli import main
from contextproof_agent.store.control import ControlStore
from contextproof_agent.store.db import Database

USAGE_EXIT = 2


@pytest.fixture
def cli_db(tmp_path, monkeypatch):
    path = tmp_path / "cli.db"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CPA_DB_PATH", str(path))
    monkeypatch.setenv("CPA_MODE", "local")
    return path


def stored_state(path):
    async def read():
        db = Database(path)
        try:
            return await ControlStore(db).get()
        finally:
            db.close()

    return asyncio.run(read())


def test_sec_11h_cli_kill_with_server_stopped(cli_db, capsys):
    assert main(["kill", "--reason", "x"]) == 0

    state = stored_state(cli_db)
    assert (state.kill_switch, state.generation, state.reason) == ("engaged", 1, "x")
    assert state.changed_by == "operator"
    assert "engaged (generation 1)" in capsys.readouterr().out


def test_sec_11b_cli_resume_releases(cli_db, capsys):
    main(["kill", "--reason", "stop"])

    assert main(["resume", "--reason", "go"]) == 0

    state = stored_state(cli_db)
    assert (state.kill_switch, state.generation, state.reason) == ("released", 1, "go")
    assert "halted runs stay halted" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["kill", "resume"])
@pytest.mark.parametrize("reason", ["", "x" * 201])
def test_sec_11_cli_rejects_bad_reason_without_changing_state(cli_db, capsys, command, reason):
    main(["kill", "--reason", "original"])

    assert main([command, "--reason", reason]) == USAGE_EXIT

    state = stored_state(cli_db)
    assert (state.kill_switch, state.generation, state.reason) == ("engaged", 1, "original")
    assert "1 to 200" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["kill", "resume"])
def test_sec_11_cli_requires_a_reason(cli_db, command):
    assert main([command]) == USAGE_EXIT
    assert not cli_db.exists()
