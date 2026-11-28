"""FastAPI app factory. Every server module exposing `router` is included. Owner WP-15."""

import asyncio
import importlib
import pkgutil

from fastapi import FastAPI, Request

from contextproof_agent import __version__, server
from contextproof_agent.config import Settings
from contextproof_agent.runtime.wiring import Runtime
from contextproof_agent.server.webhook import RejectionLog


async def healthz(request: Request) -> dict:
    """Not Host-checked (API_CONTRACTS section 4). The kill switch is read from the database."""
    control = await request.app.state.runtime.control.get()
    return {"data": {"status": "ok", "kill_switch": control.kill_switch}, "error": None}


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
    app.state.rejections = RejectionLog()
    app.state.enqueue_lock = asyncio.Lock()
    app.add_api_route("/healthz", healthz, methods=["GET"])
    for info in pkgutil.iter_modules(server.__path__):
        module = importlib.import_module(f"{server.__name__}.{info.name}")
        if router := getattr(module, "router", None):
            app.include_router(router)
    return app
