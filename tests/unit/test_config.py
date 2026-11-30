import stat
import textwrap

import pytest

from contextproof_agent import cli
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import ConfigError

LONG_SECRET = "s" * 32


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in list(__import__("os").environ):
        if name.startswith(("CPA_", "ANTHROPIC_", "GITHUB_")):
            monkeypatch.delenv(name)


def test_defaults_load_local_replay():
    settings = load_settings({})
    assert (settings.mode, settings.classifier_provider, settings.verifier_provider) == (
        "local",
        "replay",
        "replay",
    )
    assert settings.classifier_model == "claude-sonnet-5-5"
    assert settings.verifier_model == "claude-haiku-5-5"
    assert settings.action_grace_ms == 1500
    assert settings.repo_allowlist == ("local/demo-repo",)


def test_default_spend_caps():
    """Owner decision 2026-11-30: $1 per ordinary live run, $2 only when a session sets it."""
    settings = load_settings({})
    assert (settings.max_run_cost_usd, settings.max_daily_cost_usd) == (1.00, 5.00)
    assert load_settings({"CPA_MAX_RUN_COST_USD": "2"}).max_run_cost_usd == 2.00


def test_local_secret_generated_once_with_mode_0600(tmp_path):
    first = load_settings({})
    second = load_settings({})
    secret_file = tmp_path / "var" / "local-secret"
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    assert first.webhook_secret == second.webhook_secret
    assert first.secret_values() == (secret_file.read_text(),)


def test_dotenv_read_and_environment_wins(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text('# c\nCPA_PORT=9000\nCPA_MAX_DIFF_CHARS="7000"\n')
    monkeypatch.setenv("CPA_PORT", "9100")
    settings = load_settings()
    assert (settings.port, settings.max_diff_chars) == (9100, 7000)


@pytest.mark.parametrize(
    ("env", "variable"),
    [
        ({"CPA_MODE": "github"}, "GITHUB_TOKEN"),
        ({"CPA_MODE": "github", "GITHUB_TOKEN": "t"}, "GITHUB_WEBHOOK_SECRET"),
        (
            {"CPA_MODE": "github", "GITHUB_TOKEN": "t", "GITHUB_WEBHOOK_SECRET": LONG_SECRET},
            "CPA_REPO_ALLOWLIST",
        ),
        ({"CPA_CLASSIFIER_PROVIDER": "anthropic"}, "ANTHROPIC_API_KEY"),
        ({"ANTHROPIC_BASE_URL": "https://evil.example"}, "ANTHROPIC_BASE_URL"),
        ({"CPA_VERIFIER_PROVIDER": "other"}, "CPA_VERIFIER_PROVIDER"),
        ({"CPA_ACTION_GRACE_MS": "30001"}, "CPA_ACTION_GRACE_MS"),
        ({"CPA_EGRESS_EXTRA_HOSTS": "http://x/y"}, "CPA_EGRESS_EXTRA_HOSTS"),
    ],
)
def test_invalid_config_names_variable(env, variable):
    with pytest.raises(ConfigError) as caught:
        load_settings(env)
    assert caught.value.variable == variable


def test_short_admin_token_disables_control_api():
    assert load_settings({"CPA_ADMIN_TOKEN": "short"}).admin_token is None


def test_repr_masks_secrets():
    settings = load_settings({"GITHUB_TOKEN": "tok-abcdefgh", "GITHUB_WEBHOOK_SECRET": LONG_SECRET})
    shown = repr(settings) + str(settings) + settings.model_dump_json()
    assert "tok-abcdefgh" not in shown
    assert LONG_SECRET not in shown


def test_github_mode_requires_token_exit_78(monkeypatch, capsys):
    monkeypatch.setenv("CPA_MODE", "github")
    assert cli.main(["--version"]) == 78
    assert "GITHUB_TOKEN" in capsys.readouterr().err


def test_version_flag(capsys):
    assert cli.main(["--version"]) == 0
    assert "0.1.0" in capsys.readouterr().out


def test_cli_discovers_group_modules(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plugins"
    plugin_dir.mkdir()
    (plugin_dir / "foo.py").write_text(
        textwrap.dedent(
            """
            def register(subparsers):
                subparsers.add_parser("foo").set_defaults(handler=lambda args: 42)
            """
        )
    )
    monkeypatch.setattr(cli, "__path__", [*cli.__path__, str(plugin_dir)])
    assert cli.main(["foo"]) == 42


def test_config_error_from_a_command_exits_78(tmp_path, monkeypatch, capsys):
    plugin_dir = tmp_path / "plugins78"
    plugin_dir.mkdir()
    (plugin_dir / "broken.py").write_text(
        textwrap.dedent(
            """
            from contextproof_agent.domain.errors import ConfigError

            def fail(args):
                raise ConfigError("CPA_DB_PATH", "pragma mismatch")

            def register(subparsers):
                subparsers.add_parser("broken").set_defaults(handler=fail)
            """
        )
    )
    monkeypatch.setattr(cli, "__path__", [*cli.__path__, str(plugin_dir)])
    assert cli.main(["broken"]) == 78
    assert "CPA_DB_PATH" in capsys.readouterr().err
