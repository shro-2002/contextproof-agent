"""ForgePort.compare_paths (ruling fe1e7bd): the contract reconciliation relies on."""

import inspect

import pytest

from contextproof_agent.domain.errors import ForgePermanentError
from contextproof_agent.domain.models import ChangedFile
from contextproof_agent.forge.base import ForgePort
from tests.helpers.builders import HEAD_SHA, REPO, make_snapshot
from tests.helpers.fake_forge import FakeForge

FILES = {"AGENTS.md": "new text\n", "docs/CLAUDE.md": "other\n"}


async def committed_forge():
    forge = FakeForge(make_snapshot())
    sha = await forge.create_repair_branch(REPO, "contextproof/repair/x", HEAD_SHA, FILES, "m")
    return forge, sha


def test_port_declares_compare_paths():
    signature = inspect.signature(ForgePort.compare_paths)
    assert list(signature.parameters) == ["self", "repo", "base_sha", "head_sha"]
    assert list(inspect.signature(FakeForge.compare_paths).parameters) == list(signature.parameters)


async def test_commit_lists_exactly_the_written_paths_as_modified():
    forge, sha = await committed_forge()
    changes, truncated = await forge.compare_paths(REPO, HEAD_SHA, sha)

    assert truncated is False
    assert changes == tuple(
        ChangedFile(path=path, status="modified", previous_path=None) for path in sorted(FILES)
    )


async def test_commit_content_is_readable_at_its_sha():
    forge, sha = await committed_forge()
    for path, content in FILES.items():
        assert await forge.read_file(REPO, path, sha) == content


async def test_scripted_comparison_overrides_the_default():
    forge, sha = await committed_forge()
    added = ChangedFile(path="evil.sh", status="added", previous_path=None)
    forge.comparisons[(HEAD_SHA, sha)] = ((added,), True)

    assert await forge.compare_paths(REPO, HEAD_SHA, sha) == ((added,), True)


async def test_failed_branch_write_stores_no_content():
    forge, _ = await committed_forge()
    before = dict(forge.files)
    with pytest.raises(ForgePermanentError):
        await forge.create_repair_branch(REPO, "contextproof/repair/x", HEAD_SHA, {"a": "b"}, "m")
    assert forge.files == before
