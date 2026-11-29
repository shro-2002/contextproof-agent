"""Builds the forge for the configured mode. Classes are resolved by import string, so a
new adapter needs no edit here (DEPENDENCY_GRAPH section 3)."""

import importlib
import re
from collections.abc import Sequence
from pathlib import Path

from contextproof_agent.config import LOCAL_DEMO_REPO, Settings
from contextproof_agent.domain.errors import ConfigError
from contextproof_agent.forge.base import ForgePort

LOCAL_CLASS = "contextproof_agent.forge.local:LocalForge"
GITHUB_CLASS = "contextproof_agent.forge.github:GitHubForge"
LOCAL_OWNER = "local"
LOCAL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}")
LOCAL_REPOS_DIR = Path("var/local-repos")
DEMO_REPO_DIR = Path("examples/demo-repo")


def local_repo_dirs(allowlist: Sequence[str]) -> dict[str, Path]:
    """Directory of each allowlisted `local/<name>` repository.

    Provisional rule awaiting the architect (DATA_ARCHITECTURE section 1): the demo
    repository under `examples/`, every other one under `var/local-repos/`.
    """
    found = {}
    for full_name in allowlist:
        owner, _, name = full_name.partition("/")
        if owner != LOCAL_OWNER or name in {".", ".."} or not LOCAL_NAME.fullmatch(name):
            continue
        is_demo = full_name == LOCAL_DEMO_REPO
        found[full_name] = DEMO_REPO_DIR if is_demo else LOCAL_REPOS_DIR / name
    return found


def _load(target: str) -> type:
    module_name, _, class_name = target.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as err:
        if err.name != module_name:
            raise  # one of its dependencies is missing; do not disguise it
        raise ConfigError("CPA_MODE", f"{class_name} is not available yet") from err
    return getattr(module, class_name)


def make_forge(settings: Settings, **deps: object) -> ForgePort:
    """`deps`: `db` and `inflight` for local mode, `egress` for GitHub mode."""
    if settings.mode == "local":
        repo_dirs = local_repo_dirs(settings.repo_allowlist)
        return _load(LOCAL_CLASS)(deps["db"], repo_dirs, deps["inflight"])
    return _load(GITHUB_CLASS)(deps["egress"], settings.github_token.get_secret_value())
