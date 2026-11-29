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
DEMO_REPO_DIR = Path("examples/demo-repo")


def _demo_dir() -> Path | None:
    demo = DEMO_REPO_DIR.parent.resolve() / DEMO_REPO_DIR.name
    return demo if demo.resolve() == demo else None


def _mapped_dir(full_name: str, root: Path) -> Path | None:
    """The real directory of `local/<name>`, or None when the name or its target is refused."""
    owner, _, name = full_name.partition("/")
    if owner != LOCAL_OWNER or name in {".", ".."} or not LOCAL_NAME.fullmatch(name):
        return None
    candidate = root / name
    # A dangling link counts as present: it is refused, never replaced by the demo.
    is_present = candidate.exists() or candidate.is_symlink()
    if full_name == LOCAL_DEMO_REPO and not is_present:
        return _demo_dir()
    try:
        real_root, real = root.resolve(), candidate.resolve()
    except (OSError, RuntimeError):  # a link loop
        return None
    return real if real != real_root and real.is_relative_to(real_root) else None


def local_repo_dirs(allowlist: Sequence[str], root: Path) -> dict[str, Path]:
    """Directory of each allowlisted `local/<name>` repository (LLD section 13,
    `local_repo_root`): `<root>/<name>`, and `examples/demo-repo` for `local/demo-repo`
    unless `<root>/demo-repo` exists. Links leaving the root are refused."""
    mapped = {full_name: _mapped_dir(full_name, root) for full_name in allowlist}
    return {full_name: path for full_name, path in mapped.items() if path}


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
        repo_dirs = local_repo_dirs(settings.repo_allowlist, settings.local_repo_root)
        return _load(LOCAL_CLASS)(deps["db"], repo_dirs, deps["inflight"])
    return _load(GITHUB_CLASS)(deps["egress"], settings.github_token.get_secret_value())
