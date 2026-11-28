"""FastAPI app factory. Every server module exposing `router` is included. WP-01 stub; owner WP-15."""

import importlib
import pkgutil

from fastapi import FastAPI

from contextproof_agent import __version__, server
from contextproof_agent.config import Settings
from contextproof_agent.runtime.wiring import Runtime


def create_app(settings: Settings, runtime: Runtime) -> FastAPI:
    # No generated docs pages: they load third-party scripts.
    app = FastAPI(
        title="ContextProof Agent",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.runtime = runtime
    for info in pkgutil.iter_modules(server.__path__):
        module = importlib.import_module(f"{server.__name__}.{info.name}")
        if router := getattr(module, "router", None):
            app.include_router(router)
    return app
