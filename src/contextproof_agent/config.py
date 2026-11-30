"""Settings (LOW_LEVEL_DESIGN section 13). Frozen after S0."""

import json
import logging
import os
import re
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from contextproof_agent.domain.errors import ConfigError

ProviderName = Literal["replay", "anthropic"]
Effort = Literal["low", "medium", "high"]

ENV_PREFIXED = (
    "mode",
    "classifier_provider",
    "classifier_model",
    "verifier_provider",
    "verifier_model",
    "repo_allowlist",
    "admin_token",
    "bind_host",
    "port",
    "db_path",
    "trace_dir",
    "replay_dir",
    "max_run_cost_usd",
    "max_daily_cost_usd",
    "max_entries_per_run",
    "max_diff_chars",
    "egress_extra_hosts",
    "action_grace_ms",
    "record_replay",
    "max_attempts_per_job_key",
    "extra_model_prices",
    "local_repo_root",
    "classifier_effort",
    "verifier_effort",
)
ENV_VARS = {name: f"CPA_{name.upper()}" for name in ENV_PREFIXED} | {
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "anthropic_base_url": "ANTHROPIC_BASE_URL",
    "github_token": "GITHUB_TOKEN",
    "webhook_secret": "GITHUB_WEBHOOK_SECRET",
}
LIST_FIELDS = ("repo_allowlist", "egress_extra_hosts")
SECRET_FIELDS = ("anthropic_api_key", "github_token", "webhook_secret", "admin_token")
MIN_WEBHOOK_SECRET_CHARS = 20
MIN_ADMIN_TOKEN_CHARS = 24
LOCAL_SECRET_PATH = Path("var/local-secret")
LOCAL_DEMO_REPO = "local/demo-repo"
ANTHROPIC_HOST = "api.anthropic.com"
HOSTNAME_PATTERN = re.compile(r"^[A-Za-z0-9.-]+$")
DEFAULT_MAX_ATTEMPTS_PER_JOB_KEY = 5
ModelId = Annotated[str, Field(min_length=1)]
Price = Annotated[float, Field(gt=0, strict=True, allow_inf_nan=False)]  # USD per million tokens
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

logger = logging.getLogger(__name__)


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Literal["local", "github"] = "local"
    classifier_provider: ProviderName = "replay"
    classifier_model: str = "claude-sonnet-5-5"
    verifier_provider: ProviderName = "replay"
    verifier_model: str = "claude-haiku-5-5"
    # Not part of the request hash: frozen with PROMPT_VERSION (MPI section 5.1).
    classifier_effort: Effort = "low"
    verifier_effort: Effort = "low"
    anthropic_api_key: SecretStr | None = None
    anthropic_base_url: str | None = None
    github_token: SecretStr | None = None
    webhook_secret: SecretStr | None = None
    repo_allowlist: tuple[str, ...] = ()
    admin_token: SecretStr | None = None
    bind_host: str = "127.0.0.1"
    port: int = Field(8787, ge=1, le=65535)
    db_path: Path = Path("./var/contextproof.db")
    local_repo_root: Path = Path("var/local-repos")
    trace_dir: Path = Path("./traces")
    replay_dir: Path = Path("./examples/replay")
    max_run_cost_usd: float = Field(1.00, gt=0)
    max_daily_cost_usd: float = Field(5.00, gt=0)
    max_entries_per_run: int = Field(40, ge=1, le=200)
    max_diff_chars: int = Field(60_000, ge=5_000, le=200_000)
    egress_extra_hosts: tuple[str, ...] = ()
    action_grace_ms: int = Field(1500, ge=0, le=30_000)
    record_replay: bool = False
    max_attempts_per_job_key: int = Field(DEFAULT_MAX_ATTEMPTS_PER_JOB_KEY, ge=1, le=20)
    extra_model_prices: dict[ModelId, tuple[Price, Price]] = Field(default_factory=dict)

    def secret_values(self) -> tuple[str, ...]:
        """Loaded secret values, for redaction and outbound scanning."""
        present = (getattr(self, name) for name in SECRET_FIELDS)
        return tuple(secret.get_secret_value() for secret in present if secret is not None)


def _read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and not name.startswith("#"):
            values[name.strip()] = value.strip().strip("\"'")
    return values


def _parse(env: Mapping[str, str]) -> dict[str, object]:
    values: dict[str, object] = {
        field: env[variable] for field, variable in ENV_VARS.items() if env.get(variable)
    }
    for field in LIST_FIELDS:
        if field in values:
            items = str(values[field]).split(",")
            values[field] = tuple(item.strip() for item in items if item.strip())
    if "extra_model_prices" in values:
        values["extra_model_prices"] = _parse_json(str(values["extra_model_prices"]))
    return values


def _parse_json(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError as err:
        raise ConfigError("CPA_EXTRA_MODEL_PRICES", "not valid JSON") from err


def _local_webhook_secret() -> str:
    """Generate the local-mode secret once and reuse it (mode 0600)."""
    LOCAL_SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = os.open(LOCAL_SECRET_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        stored = LOCAL_SECRET_PATH.read_text(encoding="utf-8").strip()
        if len(stored) < MIN_WEBHOOK_SECRET_CHARS:
            raise ConfigError("GITHUB_WEBHOOK_SECRET", "var/local-secret is too short") from None
        return stored
    generated = secrets.token_urlsafe(32)
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(generated)
    return generated


def _check_github(values: dict) -> None:
    if not values.get("github_token"):
        raise ConfigError("GITHUB_TOKEN", "required in github mode")
    if len(str(values.get("webhook_secret", ""))) < MIN_WEBHOOK_SECRET_CHARS:
        raise ConfigError("GITHUB_WEBHOOK_SECRET", "required in github mode, at least 20 chars")
    if not values.get("repo_allowlist"):
        raise ConfigError("CPA_REPO_ALLOWLIST", "must name a repository in github mode")


def _check_hosts(values: dict) -> None:
    extra = values.get("egress_extra_hosts", ())
    if not all(HOSTNAME_PATTERN.match(host) for host in extra):
        raise ConfigError("CPA_EGRESS_EXTRA_HOSTS", "hostnames only")
    base_url = values.get("anthropic_base_url")
    if base_url and urlsplit(str(base_url)).hostname not in {ANTHROPIC_HOST, *extra}:
        raise ConfigError("ANTHROPIC_BASE_URL", "host is not in the egress allowlist")


def _apply_requirements(values: dict) -> None:
    if values.get("mode") == "github":
        _check_github(values)
    elif values.get("mode", "local") == "local":
        values.setdefault("repo_allowlist", (LOCAL_DEMO_REPO,))
        values.setdefault("webhook_secret", _local_webhook_secret())
    providers = (values.get("classifier_provider"), values.get("verifier_provider"))
    if "anthropic" in providers and not values.get("anthropic_api_key"):
        raise ConfigError("ANTHROPIC_API_KEY", "required when a role uses anthropic")
    _check_hosts(values)
    if len(str(values.get("admin_token", ""))) < MIN_ADMIN_TOKEN_CHARS:
        # Too short disables the kill/resume API; the CLI still works.
        values.pop("admin_token", None)


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Load and validate settings. `env=None` reads `.env` overlaid with the process environment."""
    if env is None:
        env = _read_dotenv(Path(".env")) | {k: v for k, v in os.environ.items() if v}
    values = _parse(env)
    _apply_requirements(values)
    try:
        settings = Settings.model_validate(values)
    except ValidationError as err:
        problem = err.errors()[0]
        field = str(problem["loc"][0])
        raise ConfigError(ENV_VARS.get(field, field), problem["msg"]) from err
    if settings.bind_host not in LOOPBACK_HOSTS:
        logger.warning("CPA_BIND_HOST %s is not loopback", settings.bind_host)
    return settings
