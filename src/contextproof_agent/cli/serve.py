"""`contextproof serve`: the HTTP server, the worker and the control watcher in one process."""

import argparse
import asyncio
import contextlib
import signal
from functools import partial

import uvicorn

from contextproof_agent.config import load_settings
from contextproof_agent.runtime.wiring import Runtime, build_runtime
from contextproof_agent.server.app import create_app

STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM)


class _Server(uvicorn.Server):
    """uvicorn re-raises the signals it captures, which would kill the process before the
    worker had recorded its outcomes, so this process handles them itself."""

    def capture_signals(self):
        return contextlib.nullcontext()


async def run_service(runtime: Runtime, server: uvicorn.Server, stop: asyncio.Event) -> int:
    """Serve until `server` exits, then stop the worker and the watcher (ASM section 6)."""
    mode = {"mode": runtime.settings.mode}
    await runtime.audit.append("system", "system.started", mode)
    await runtime.worker.recover_on_startup()
    tasks = [
        asyncio.create_task(runtime.watcher.run(stop)),
        asyncio.create_task(runtime.worker.run_forever(stop)),
    ]
    for task in tasks:  # a server without its worker or watcher must not keep accepting work
        task.add_done_callback(lambda _: setattr(server, "should_exit", True))
    try:
        await server.serve()
    finally:
        stop.set()
        await asyncio.gather(*tasks)
    return 0 if server.started else 1


def _request_stop(server: uvicorn.Server, stop: asyncio.Event) -> None:
    server.should_exit = True
    stop.set()  # at once: open connections must not delay cancelling in-flight calls


async def _serve(runtime: Runtime) -> int:
    settings = runtime.settings
    app = create_app(settings, runtime)
    server = _Server(uvicorn.Config(app, host=settings.bind_host, port=settings.port))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in STOP_SIGNALS:
        loop.add_signal_handler(signum, partial(_request_stop, server, stop))
    try:
        return await run_service(runtime, server, stop)
    finally:
        await runtime.aclose()


def _run(args: argparse.Namespace) -> int:
    return asyncio.run(_serve(build_runtime(load_settings())))


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser("serve", help="start the server and the worker")
    parser.set_defaults(handler=_run)
