"""CLI entry point. Every sibling module exposing `register(subparsers)` is a command group."""

import argparse
import importlib
import pkgutil
import sys
from types import ModuleType

from contextproof_agent import __version__
from contextproof_agent.config import load_settings
from contextproof_agent.domain.errors import ConfigError

EXIT_CONFIG = 78


def _command_modules() -> list[ModuleType]:
    names = sorted(info.name for info in pkgutil.iter_modules(__path__))
    modules = (importlib.import_module(f"{__name__}.{name}") for name in names)
    return [module for module in modules if hasattr(module, "register")]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="contextproof")
    parser.add_argument("--version", action="version", version=f"contextproof {__version__}")
    subparsers = parser.add_subparsers(dest="command")
    for module in _command_modules():
        module.register(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        load_settings()  # invalid configuration stops every command, --version included
        return _dispatch(argv)
    except ConfigError as err:  # also raised later, for example by the database at open
        print(f"configuration error: {err}", file=sys.stderr)
        return EXIT_CONFIG


def _dispatch(argv: list[str] | None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return int(stop.code or 0)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 0
    return handler(args)
