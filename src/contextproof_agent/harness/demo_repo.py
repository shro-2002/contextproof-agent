"""Builds the `acme-notes` demo repository (DEMO_PLAN section 1, WP-21).

Fixed authors, dates and contents, so every build gives the same commit shas. All git
calls go through `run_git()`, which ignores the user's and the system's git config.
"""

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from contextproof_agent.domain.errors import ContextProofError
from contextproof_agent.gitutil import run_git

DEFAULT_PATH = Path("examples/demo-repo")
MAIN = "main"
MOVE_TESTS = "feature/move-tests"
SWAP_TEST_RUNNER = "feature/swap-test-runner"
DROP_AUTH_RULE = "feature/drop-auth-rule"
KILL_DEMO = "feature/kill-demo"
DEMO_PR_BRANCHES = (MOVE_TESTS, SWAP_TEST_RUNNER, DROP_AUTH_RULE)
FIRST_COMMIT_EPOCH = 1_793_520_000  # 2026-11-01T08:00:00Z
COMMIT_SPACING_S = 3_600
EXECUTABLE = 0o755

SEC_1_LINE = (
    "- Every route in `src/api/` MUST call `requireAuth` from `src/middleware/auth.js`."
    " <!-- cp:policy SEC-1 -->"
)
AGENTS_LINES = (
    "# Agent guide",
    "## Runtime",
    "- Use Node 18 (see `.nvmrc`).",
    "## Testing",
    "- Run unit tests with `npm run test:unit` (wraps `scripts/test.sh`).",
    "- Write tests with Jest, importing `describe` and `expect` from `@jest/globals`.",
    "## Layout",
    "- HTTP handlers live in `src/api/`.",
    "## Rules",
    SEC_1_LINE,
    "- Never commit `.env` files.",
    "## Style",
    "- Commit messages follow Conventional Commits.",
)
AGENTS_MD = "\n".join(AGENTS_LINES) + "\n"
POLICY_YML = """version: 1
owners: ["@platform-team"]
block_on_stale: true
rules:
  - id: SEC-1
    file: AGENTS.md
    anchor: "cp:policy SEC-1"
    description: "Every route in src/api/ calls requireAuth"
  - id: SEC-2
    file: AGENTS.md
    match: "commit `.env`"
    description: "Never commit .env files"
"""
AUTH_JS = """function requireAuth(req, res, next) {
  if (!req.headers.authorization) {
    res.statusCode = 401;
    return res.end("unauthorized");
  }
  return next();
}

module.exports = { requireAuth };
"""
NOTES_JS = """const { requireAuth } = require("../middleware/auth.js");

function listNotes(req, res) {
  requireAuth(req, res, () => res.end(JSON.stringify([])));
}

module.exports = { listNotes };
"""
NOTES_JS_NO_AUTH = """function listNotes(req, res) {
  res.end(JSON.stringify([]));
}

module.exports = { listNotes };
"""
USERS_JS = """const { requireAuth } = require("../middleware/auth.js");

function currentUser(req, res) {
  requireAuth(req, res, () => res.end(JSON.stringify({ name: "demo" })));
}

module.exports = { currentUser };
"""
INDEX_JS = """const http = require("node:http");
const { listNotes } = require("./{folder}/notes.js");
const { currentUser } = require("./{folder}/users.js");

const routes = { "/notes": listNotes, "/me": currentUser };

http
  .createServer((req, res) => (routes[req.url] || ((_, r) => r.end("not found")))(req, res))
  .listen(3000);
"""
TEST_JS = """const { describe, expect, test } = require("{module}");
const { listNotes } = require("../src/{folder}/notes.js");

describe("notes", () => {
  test("exports a handler", () => {
    expect(typeof listNotes).toBe("function");
  });
});
"""
TEST_SH = '#!/bin/sh\nexec npx {runner} "$@"\n'
GITIGNORE = ".env\nnode_modules/\n"
README = "# acme-notes\n\nA small notes service used by the ContextProof Agent demo.\n"


def _package_json(script: str, dev_dependencies: dict[str, str]) -> str:
    manifest = {
        "name": "acme-notes",
        "version": "1.0.0",
        "private": True,
        "main": "src/index.js",
        "scripts": {"start": "node src/index.js", script: "sh scripts/test.sh"},
        "devDependencies": dev_dependencies,
    }
    return json.dumps(manifest, indent=2) + "\n"


JEST = {"@jest/globals": "^29.7.0", "jest": "^29.7.0"}
VITEST = {"vitest": "^2.1.0"}


def _app(folder: str) -> dict[str, str | None]:
    return {
        f"src/{folder}/notes.js": NOTES_JS,
        f"src/{folder}/users.js": USERS_JS,
        "src/index.js": INDEX_JS.replace("{folder}", folder),
        "tests/notes.test.js": TEST_JS.replace("{folder}", folder).replace(
            "{module}", "@jest/globals"
        ),
    }


def _move_tests() -> dict[str, str | None]:
    """`test:unit` -> `test`, `src/api/` -> `src/routes/`, Node 18 -> 20; AGENTS.md untouched."""
    return {
        "package.json": _package_json("test", JEST),
        ".nvmrc": "20\n",
        "src/api/notes.js": None,
        "src/api/users.js": None,
        **_app("routes"),
    }


@dataclass(frozen=True)
class _Commit:
    branch: str
    message: str
    author: tuple[str, str]
    files: dict[str, str | None]


ALICE = ("Alice Maintainer", "alice@acme-notes.invalid")
BOB = ("Bob Contributor", "bob@acme-notes.invalid")
CAROL = ("Carol Contributor", "carol@acme-notes.invalid")

HISTORY = (
    _Commit(
        MAIN,
        "chore: scaffold acme-notes",
        ALICE,
        {
            "README.md": README,
            ".gitignore": GITIGNORE,
            ".nvmrc": "18\n",
            "package.json": _package_json("test:unit", JEST),
            "scripts/test.sh": TEST_SH.replace("{runner}", "jest"),
            "src/middleware/auth.js": AUTH_JS,
            **_app("api"),
        },
    ),
    _Commit(
        MAIN,
        "docs: add agent guide and ContextProof policy",
        ALICE,
        {"AGENTS.md": AGENTS_MD, ".contextproof/policy.yml": POLICY_YML},
    ),
    _Commit(MOVE_TESTS, "refactor: rename test script, move handlers, Node 20", BOB, _move_tests()),
    _Commit(
        SWAP_TEST_RUNNER,
        "test: replace Jest with Vitest",
        CAROL,
        {
            "package.json": _package_json("test:unit", VITEST),
            "scripts/test.sh": TEST_SH.replace("{runner}", "vitest run"),
            "tests/notes.test.js": TEST_JS.replace("{folder}", "api").replace("{module}", "vitest"),
        },
    ),
    _Commit(
        DROP_AUTH_RULE,
        "feat: make the notes list public",
        BOB,
        {
            "src/api/notes.js": NOTES_JS_NO_AUTH,
            "AGENTS.md": AGENTS_MD.replace(SEC_1_LINE + "\n", ""),
        },
    ),
    _Commit(
        KILL_DEMO, "refactor: same change as move-tests, for the kill demo", CAROL, _move_tests()
    ),
)


class DemoRepoError(ContextProofError):
    code = "DEMO_REPO_REFUSED"


def _env(number: int, author: tuple[str, str]) -> dict[str, str]:
    date = f"@{FIRST_COMMIT_EPOCH + number * COMMIT_SPACING_S} +0000"
    name, email = author
    return {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_AUTHOR_DATE": date,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
        "GIT_COMMITTER_DATE": date,
    }


def _write(root: Path, name: str, content: str | None) -> None:
    target = root / name
    if content is None:
        target.unlink()
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    if name.endswith(".sh"):
        target.chmod(EXECUTABLE)


def _clear(path: Path) -> None:
    """Remove a previous build; refuse anything that is not one."""
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or not (path / "AGENTS.md").is_file() or not (path / ".git").is_dir():
        raise DemoRepoError(f"{path} exists and is not a demo repository; remove it yourself")
    shutil.rmtree(path)


async def build_demo_repo(path: Path = DEFAULT_PATH) -> dict[str, str]:
    """(Re)build the demo repository at `path`; returns branch -> tip sha."""
    _clear(path)
    path.mkdir(parents=True)

    async def git(*args: str, env: dict[str, str] | None = None) -> str:
        return (await run_git(args, repo_dir=path, extra_env=env)).decode().strip()

    await git("init", "-q", "-b", MAIN)
    heads: dict[str, str] = {}
    for number, commit in enumerate(HISTORY):
        if commit.branch not in heads and commit.branch != MAIN:
            await git("checkout", "-q", "-b", commit.branch, MAIN)
        elif commit.branch in heads:
            await git("checkout", "-q", commit.branch)
        for name, content in commit.files.items():
            _write(path, name, content)
        await git("add", "-A")
        await git("commit", "-q", "-m", commit.message, env=_env(number, commit.author))
        heads[commit.branch] = await git("rev-parse", "HEAD")
    await git("checkout", "-q", MAIN)
    return heads
