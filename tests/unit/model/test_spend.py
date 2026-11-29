import asyncio

import pytest

from contextproof_agent.cli import main
from contextproof_agent.store.db import Database
from tests.unit.model.support import SONNET, new_job, seed_call

INSERT = (
    "INSERT INTO model_calls (call_id, job_id, role, provider, model, request_hash, cost_usd,"
    " outcome, started_at) VALUES (?, ?, 'classify', ?, ?, 'h', ?, 'ok', '2026-11-28T08:00:00Z')"
)


async def make_database(path, *calls: tuple[str, float]) -> None:
    database = Database(path)
    database.migrate()
    job = await new_job(database)
    for number, (provider, cost) in enumerate(calls):
        row = (f"call-{number}", job, provider, SONNET, cost)
        await database.write(lambda c, row=row: c.execute(INSERT, row))
    database.close()


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    for name in ("CPA_DB_PATH", "CPA_MODE", "GITHUB_WEBHOOK_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


async def test_spend_ledger_sums_databases(isolated_cwd, capsys):
    await make_database(isolated_cwd / "one.db", ("anthropic", 0.25), ("replay", 9.0))
    await make_database(isolated_cwd / "two.db", ("anthropic", 0.125), ("anthropic", 0.5))

    code = await run_cli("spend", "one.db", "two.db")

    out = capsys.readouterr().out
    assert code == 0
    assert "one.db: $0.2500 (1 live calls)" in out
    assert "two.db: $0.6250 (2 live calls)" in out
    assert "total live spend: $0.8750" in out


async def test_spend_defaults_to_var_and_the_configured_database(isolated_cwd, capsys, monkeypatch):
    await make_database(isolated_cwd / "var" / "bakeoff" / "b.db", ("anthropic", 1.0))
    await make_database(isolated_cwd / "elsewhere.db", ("anthropic", 2.0))
    monkeypatch.setenv("CPA_DB_PATH", "elsewhere.db")

    assert await run_cli("spend") == 0

    assert "total live spend: $3.0000" in capsys.readouterr().out


async def test_spend_counts_a_database_once(isolated_cwd, capsys):
    await make_database(isolated_cwd / "var" / "a.db", ("anthropic", 1.0))

    assert await run_cli("spend", "var/a.db", str(isolated_cwd / "var" / "a.db")) == 0

    assert "total live spend: $1.0000" in capsys.readouterr().out


async def test_spend_with_no_database_is_zero(capsys):
    assert await run_cli("spend") == 0

    assert "total live spend: $0.0000 (0 databases)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "content", [None, b"not a database", b""], ids=["missing", "junk", "empty"]
)
async def test_spend_fails_closed_on_an_unreadable_database(isolated_cwd, capsys, content):
    await make_database(isolated_cwd / "good.db", ("anthropic", 1.0))
    if content is not None:
        (isolated_cwd / "bad.db").write_bytes(content)

    code = await run_cli("spend", "good.db", "bad.db")

    captured = capsys.readouterr()
    assert code == 1
    assert "bad.db" in captured.err
    assert "total live spend" not in captured.out
    if content is None:
        assert not (isolated_cwd / "bad.db").exists()


async def run_cli(*argv: str) -> int:
    """The CLI owns its event loop, so run it off the test's loop."""
    return await asyncio.to_thread(main, list(argv))


async def test_spend_includes_reservations_and_ignores_refused_calls(isolated_cwd, capsys):
    path = isolated_cwd / "held.db"
    database = Database(path)
    database.migrate()
    job = await new_job(database)
    await seed_call(database, job, 0.25, outcome="reserved")
    await seed_call(database, job, 0.0, outcome="price_unknown")
    await seed_call(
        database, job, 0.0, outcome="budget_exceeded", started_at="2026-11-28T09:00:00Z"
    )
    database.close()

    assert await run_cli("spend", "held.db") == 0

    assert "held.db: $0.2500 (1 live calls)" in capsys.readouterr().out


async def test_spend_reports_settled_held_total(isolated_cwd, capsys):
    path = isolated_cwd / "states.db"
    database = Database(path)
    database.migrate()
    job = await new_job(database)
    held = [("reserved", 0.25, 0), ("reserved", 0.125, 1), ("permanent_error", 0.0625, None)]
    for number, (outcome, cost, dispatched) in enumerate(held):
        await seed_call(
            database, job, cost, outcome=outcome, dispatched=dispatched,
            started_at=f"2026-11-28T09:0{number}:00Z",
        )  # fmt: skip
    answered = (
        "INSERT INTO model_calls (call_id, job_id, role, provider, model, request_hash,"
        " input_tokens, output_tokens, cost_usd, outcome, started_at, dispatched)"
        " VALUES ('call-ok', ?, 'classify', 'anthropic', ?, 'h', 100, 20, 0.5, 'ok',"
        " '2026-11-28T08:00:00Z', 1)"
    )
    await database.write(lambda conn: conn.execute(answered, (job, SONNET)))
    database.close()

    assert await run_cli("spend", "states.db", "states.db") == 0
    out = capsys.readouterr().out

    assert "states.db: $0.9375 (4 live calls) settled $0.5000, held $0.4375" in out
    assert "total live spend: $0.9375 (1 databases) settled $0.5000, held $0.4375" in out
