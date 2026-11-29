"""`make_git_repo`: a real repository with a scripted history. Every git call uses `run_git()`."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from contextproof_agent.gitutil import run_git

GITLINK_MODE = "160000"


@dataclass(frozen=True)
class Symlink:
    target: str


@dataclass(frozen=True)
class Submodule:
    sha: str = "1" * 40


@dataclass(frozen=True)
class Commit:
    """`files`: path to content, a `Symlink`, a `Submodule`, or None to delete.

    `start` names the branch a new `branch` is cut from.
    """

    branch: str
    files: dict[str, object]
    start: str | None = None


@dataclass(frozen=True)
class GitRepo:
    path: Path
    heads: dict[str, str]  # branch -> tip sha

    async def git(self, *args: str) -> str:
        return (await run_git(args, repo_dir=self.path)).decode().strip()


async def _apply(path: Path, name: str, value: object) -> None:
    target = path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.is_file():
        target.unlink()
    if isinstance(value, Symlink):
        target.symlink_to(value.target)
    elif isinstance(value, Submodule):
        target.mkdir()  # an empty directory keeps `add -A` from removing the gitlink
        entry = f"{GITLINK_MODE},{value.sha},{name}"
        await run_git(["update-index", "--add", "--cacheinfo", entry], repo_dir=path)
    elif isinstance(value, bytes):
        target.write_bytes(value)
    elif isinstance(value, str):
        target.write_text(value)


async def make_git_repo(tmp_path: Path, spec: Sequence[Commit], name: str = "demo-repo") -> GitRepo:
    """Build `tmp_path / name` from `spec`, applied in order, and leave `main` checked out."""
    path = tmp_path / name
    path.mkdir(parents=True)
    await run_git(["init", "-q", "-b", spec[0].branch], repo_dir=path)
    repo = GitRepo(path, {})
    for number, commit in enumerate(spec):
        if commit.start:
            await repo.git("checkout", "-q", "-b", commit.branch, commit.start)
        elif number:
            await repo.git("checkout", "-q", commit.branch)
        for file_name, value in commit.files.items():
            await _apply(path, file_name, value)
        await repo.git("add", "-A")
        await repo.git("commit", "-q", "--allow-empty", "-m", f"commit {number}")
        repo.heads[commit.branch] = await repo.git("rev-parse", "HEAD")
    await repo.git("checkout", "-q", spec[0].branch)
    return repo
