"""Provider registry (MPI section 3). WP-01 stub; owner WP-16."""

from contextproof_agent.config import Settings
from contextproof_agent.domain.errors import ConfigError
from contextproof_agent.model.provider import ModelProvider, Role

PROVIDER_VARIABLES = {"classify": "CPA_CLASSIFIER_PROVIDER", "verify": "CPA_VERIFIER_PROVIDER"}


def get_provider(role: Role, settings: Settings) -> tuple[ModelProvider, str]:
    """Return (provider, model id). No provider is registered until WP-16."""
    raise ConfigError(PROVIDER_VARIABLES[role], "no model provider is registered yet (WP-16)")
