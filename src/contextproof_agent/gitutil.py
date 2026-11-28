"""`run_git()`: the only way this project starts git (LOW_LEVEL_DESIGN section 14.1, ADR-020)."""

import asyncio
import os
import signal
from collections.abc import Mapping, Sequence
from pathlib import Path

from contextproof_agent.domain.errors import ForgePermanentError, PolicyViolation

GIT_C_FLAGS = (
    "-c", "core.hooksPath=/dev/null",
    "-c", "commit.gpgsign=false",
    "-c", "core.fsmonitor=false",
    "-c", "core.quotePath=false",
)  # fmt: skip
DIFF_FLAGS = (
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--diff-algorithm=myers",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)
AGENT_NAME = "ContextProof Agent"
AGENT_EMAIL = "agent@contextproof.invalid"
IDENTITY_ENV = {
    "GIT_AUTHOR_NAME": AGENT_NAME,
    "GIT_AUTHOR_EMAIL": AGENT_EMAIL,
    "GIT_COMMITTER_NAME": AGENT_NAME,
    "GIT_COMMITTER_EMAIL": AGENT_EMAIL,
}
# Applied last so no caller can switch user or system configuration back on.
ISOLATION_ENV = {
    "LANG": "C",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}
DEFAULT_TIMEOUT_S = 20
MAX_ERROR_CHARS = 500


def ensure_safe_ref(ref: str) -> str:
    """Reject refs that git would read as options."""
    if not ref or ref.startswith("-"):
        raise PolicyViolation(f"unsafe git ref: {ref!r}", ref=ref)
    return ref


def _git_env(extra_env: Mapping[str, str] | None) -> dict[str, str]:
    path = {"PATH": os.environ.get("PATH", os.defpath)}
    return path | IDENTITY_ENV | dict(extra_env or {}) | ISOLATION_ENV


async def _kill_and_reap(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        try:
            # The whole group: a helper holding the pipes would otherwise delay the reap.
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass  # exited between the check and the signal
    await process.wait()


async def run_git(
    args: Sequence[str],
    *,
    repo_dir: Path,
    input: bytes | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    extra_env: Mapping[str, str] | None = None,
) -> bytes:
    """Run one git subcommand in an isolated environment and return its stdout."""
    if not args or args[0].startswith("-"):
        raise PolicyViolation("git arguments must start with a subcommand", args=list(args))
    process = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(repo_dir),
        *GIT_C_FLAGS,
        *args,
        env=_git_env(extra_env),
        stdin=asyncio.subprocess.DEVNULL if input is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(input), timeout_s)
    except BaseException:
        await _kill_and_reap(process)
        raise
    if process.returncode != 0:
        detail = stderr.decode(errors="replace").strip()[:MAX_ERROR_CHARS]
        raise ForgePermanentError(f"git {args[0]} failed: {detail}", status=process.returncode)
    return stdout
