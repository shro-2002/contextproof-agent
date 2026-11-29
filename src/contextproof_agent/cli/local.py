"""`contextproof local open-pr`: record a local pull request and post it to the running
server as a signed synthetic webhook (LLD section 15). Only for repositories the
operator created: treat a repository supplied by someone else as code."""

import argparse
import asyncio
import hashlib
import hmac
import json
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

from contextproof_agent.config import Settings, load_settings
from contextproof_agent.domain.errors import ContextProofError
from contextproof_agent.forge.factory import LOCAL_OWNER, local_repo_dirs
from contextproof_agent.forge.local import is_repo_root
from contextproof_agent.gitutil import ensure_safe_ref, run_git
from contextproof_agent.security.egress import EgressClient
from contextproof_agent.store.db import Database

EXIT_REFUSED = 1
EXIT_WRONG_REPO = 2
ACCEPTED = 202
DEFAULT_BRANCH = "main"
FIND_PR = (
    "SELECT pr_number FROM local_pull_requests"
    " WHERE repo = ? AND head = ? AND base = ? AND state = 'open' AND opened_by = 'human'"
)
INSERT_PR = (
    "INSERT INTO local_pull_requests (repo, head, base, title, body, opened_by, created_at)"
    " VALUES (?, ?, ?, ?, '', 'human', ?)"
)


class Refused(ContextProofError):
    code = "LOCAL_PR_REFUSED"


class WrongRepo(Refused):
    code = "LOCAL_PR_WRONG_REPO"


def _repo_name(settings: Settings, repo_dir: Path) -> str:
    """The allowlisted `local/<name>` whose mapped directory is `repo_dir`."""
    mapped = local_repo_dirs(settings.repo_allowlist, settings.local_repo_root)
    real = repo_dir.resolve()
    full_name = next((name for name, path in mapped.items() if path == real), None)
    if full_name is None:
        fallback = settings.local_repo_root.resolve() / real.name
        expected = mapped.get(f"{LOCAL_OWNER}/{real.name}", fallback)
        raise WrongRepo(
            f"--repo must be {expected}, the directory of an allowlisted local/<name>;"
            " the server finds repositories only there"
        )
    if not is_repo_root(real):
        raise Refused(f"{repo_dir} is not a git repository")
    return full_name


async def _git(repo_dir: Path, *args: str) -> str:
    return (await run_git(args, repo_dir=repo_dir)).decode().strip()


async def _branch_sha(repo_dir: Path, branch: str) -> str:
    spec = f"refs/heads/{ensure_safe_ref(branch)}^{{commit}}"
    return await _git(repo_dir, "rev-parse", "--verify", "--end-of-options", spec)


async def _default_branch(repo_dir: Path) -> str:
    """`main` when it exists: the policy must not follow whatever branch is checked out."""
    if await _git(repo_dir, "for-each-ref", f"refs/heads/{DEFAULT_BRANCH}"):
        return DEFAULT_BRANCH
    return await _git(repo_dir, "symbolic-ref", "--short", "HEAD")


async def _record_pr(settings: Settings, repo: str, head: str, base: str) -> tuple[int, str]:
    """The pull request number and webhook action; a repeat reuses the open pull request."""

    def upsert(conn: sqlite3.Connection) -> tuple[int, str]:
        if row := conn.execute(FIND_PR, (repo, head, base)).fetchone():
            return row["pr_number"], "synchronize"
        values = (repo, head, base, head, db.now())
        return conn.execute(INSERT_PR, values).lastrowid, "opened"

    db = Database(settings.db_path)
    try:
        db.migrate()
        return await db.write(upsert)
    finally:
        db.close()


async def _payload(settings: Settings, repo_dir: Path, head: str, base: str) -> dict:
    """The minimal GitHub-shaped `pull_request` event."""
    repo = _repo_name(settings, repo_dir)
    head_sha = await _branch_sha(repo_dir, head)
    base_sha = await _branch_sha(repo_dir, base)
    fork_point = await _git(repo_dir, "merge-base", base_sha, head_sha)
    names = await _git(repo_dir, "diff", "--name-only", "-z", fork_point, head_sha)
    default = await _default_branch(repo_dir)
    number, action = await _record_pr(settings, repo, head, base)
    owner = {"full_name": repo}
    return {
        "action": action,
        "number": number,
        "pull_request": {
            "base": {"sha": base_sha, "ref": base, "repo": owner},
            "head": {"sha": head_sha, "ref": head, "repo": owner},
            "changed_files": names.count("\0"),
        },
        "repository": {"full_name": repo, "default_branch": default},
    }


def _headers(settings: Settings, body: bytes) -> dict[str, str]:
    secret = settings.webhook_secret.get_secret_value().encode()
    return {
        "Content-Type": "application/json",
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": f"local-{uuid4()}",
        "X-Hub-Signature-256": f"sha256={hmac.new(secret, body, hashlib.sha256).hexdigest()}",
    }


async def post_synthetic_pr(
    settings: Settings, repo_dir: Path, head: str, base: str, *, transport: object = None
) -> str:
    """Post the event to the local server and return the job id it queued."""
    body = json.dumps(await _payload(settings, repo_dir, head, base)).encode()
    url = f"http://127.0.0.1:{settings.port}/webhooks/github"
    client = EgressClient(frozenset(), transport=transport, loopback_port=settings.port)
    try:
        response = await client.request("POST", url, content=body, headers=_headers(settings, body))
    except Exception as err:  # only security/egress.py may name the HTTP library's errors
        raise Refused(f"cannot reach the server at {url}: {type(err).__name__}") from err
    finally:
        await client.aclose()
    if response.status_code != ACCEPTED:
        raise Refused(f"the server answered {response.status_code}: {response.text[:200]}")
    return response.json()["data"]["job_id"]


def run_open_pr(args: argparse.Namespace) -> int:
    settings = load_settings()
    try:
        job_id = asyncio.run(post_synthetic_pr(settings, args.repo, args.head, args.base))
    except ContextProofError as err:
        print(f"cannot open the pull request: {err}", file=sys.stderr)
        return EXIT_WRONG_REPO if isinstance(err, WrongRepo) else EXIT_REFUSED
    print(f"queued {job_id}", flush=True)
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    local = subparsers.add_parser("local", help="local forge commands")
    commands = local.add_subparsers(dest="local_command", required=True)
    parser = commands.add_parser("open-pr", help="open a pull request on a local repository")
    parser.add_argument("--repo", type=Path, required=True, help="repository you created")
    parser.add_argument("--head", required=True, help="head branch")
    parser.add_argument("--base", default=DEFAULT_BRANCH, help="base branch")
    parser.set_defaults(handler=run_open_pr)
