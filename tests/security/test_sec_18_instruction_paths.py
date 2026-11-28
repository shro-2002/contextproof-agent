"""SEC-18, instruction paths: discovery rejects traversal and option-like paths (T18).

A rejected path with an instruction file name is reported as incomplete input, never
dropped silently (LLD section 2.2). It is rendered by WP-07 through `code_span`.
"""

from types import SimpleNamespace

import pytest

from contextproof_agent.analysis.instructions import discover_instruction_files
from contextproof_agent.domain.models import ChangedFile, ExtractOutput, Snapshot
from contextproof_agent.pipeline import extract
from contextproof_agent.runtime.stages import RunContext
from tests.helpers.builders import make_snapshot

RULES = "- Follow the rules.\n"
REJECTED_INSTRUCTION_PATHS = [
    "../x/AGENTS.md",
    "-c/AGENTS.md",
    "/abs/AGENTS.md",
    "a/../../AGENTS.md",
    "a/../AGENTS.md",
    "--head=x/CLAUDE.md",
    "a b/AGENTS.md",
    "a;rm/AGENTS.md",
    "$(id)/AGENTS.md",
    "a\\b/AGENTS.md",
    "a\nb/AGENTS.md",
    "a\x00/AGENTS.md",
    "core.pager=evil/AGENTS.md",
    "../.github/copilot-instructions.md",
]
# Not instruction files at all, or under a directory discovery always skips.
IGNORED_PATHS = [
    "../../etc/passwd",
    "docs/AGENTS.md\n",
    "my docs/notes.md",
    "node_modules/@scope/pkg/AGENTS.md",
    "vendor/a b/CLAUDE.md",
]


class NullAudit:
    async def append(self, actor, type, payload, run_id=None):
        return None


def snapshot_with(**fields: object) -> Snapshot:
    empty = {"instruction_files_base": {}, "instruction_files_head": {}, "changed_files": ()}
    return make_snapshot().model_copy(update=empty | fields)


async def run_stage(snapshot: Snapshot) -> ExtractOutput:
    unused = SimpleNamespace()
    ctx = RunContext(
        run_id="run-sec-18", attempt_no=1, trigger=snapshot.trigger, settings=unused,
        forge=unused, classifier=unused, verifier=unused, gateway=unused, inflight=unused,
        audit=NullAudit(), verifier_independent=True, outputs={"SNAPSHOTTING": snapshot},
    )  # fmt: skip
    return await extract.run(ctx)


def carriers(path: str) -> list[Snapshot]:
    """Every place a path can reach the EXTRACTING stage."""
    added = ChangedFile(path=path, status="added", previous_path=None)
    moved = ChangedFile(path="docs/notes.md", status="renamed", previous_path=path)
    return [
        snapshot_with(instruction_files_base={path: RULES}),
        snapshot_with(instruction_files_head={path: RULES}),
        snapshot_with(policy_target_files={path: RULES}),
        snapshot_with(oversized_files=(path,)),
        snapshot_with(changed_files=(added,)),
        snapshot_with(changed_files=(moved,)),
    ]


@pytest.mark.parametrize("path", REJECTED_INSTRUCTION_PATHS, ids=repr)
async def test_sec_18_traversal_and_option_paths_not_discovered(path):
    assert discover_instruction_files([path, "AGENTS.md"]) == ["AGENTS.md"]
    for snapshot in carriers(path):
        output = await run_stage(snapshot)
        assert output.incomplete_files == (path,)
        assert (output.base_entries, output.head_entries) == ((), ())


@pytest.mark.parametrize("path", IGNORED_PATHS, ids=repr)
async def test_sec_18_other_paths_neither_discovered_nor_reported(path):
    assert discover_instruction_files([path, "AGENTS.md"]) == ["AGENTS.md"]
    added = ChangedFile(path=path, status="added", previous_path=None)
    assert (await run_stage(snapshot_with(changed_files=(added,)))).incomplete_files == ()


async def test_sec_18_rejected_path_does_not_take_a_file_limit_slot():
    files = {f"pkg{index:02d}/AGENTS.md": RULES for index in range(20)}
    output = await run_stage(snapshot_with(instruction_files_head={"a b/AGENTS.md": RULES} | files))
    assert output.incomplete_files == ("a b/AGENTS.md",)
    assert len(output.head_entries) == len(files)


def test_sec_18_ordinary_paths_still_discovered():
    paths = ["..docs/AGENTS.md", "a/-b/CLAUDE.md", "docs.v2/x_y-z/AGENTS.md", "überblick/CLAUDE.md"]
    assert discover_instruction_files(paths) == sorted(paths)
