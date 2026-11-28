"""SEC-14, instruction rows: oversized instruction input fails closed (LLD section 2.2).

WP-03 covers what extraction and the EXTRACTING stage can show. Statuses (WP-07),
guard findings (WP-05) and run transitions (WP-11) are tested by their packages.
"""

import time
import tracemalloc
from types import SimpleNamespace

import pytest

from contextproof_agent.analysis.instructions import extract_entries
from contextproof_agent.domain.models import (
    ChangedFile,
    ExtractOutput,
    PolicyLoadResult,
    PolicyRule,
    Snapshot,
)
from contextproof_agent.pipeline import extract
from contextproof_agent.pipeline.report import ReportInput, compose_statuses
from contextproof_agent.runtime.stages import RunContext
from tests.helpers.builders import make_snapshot

SIZE_CAP_BYTES = 200 * 1024
OVERSIZED_BYTES = 300 * 1024
MAX_FILES = 20
MANY_ENTRIES = 500
TIME_LIMIT_S = 10.0
LINE = "- Run the checks before committing.\n"
# Long enough that 200 KB of them stay under the entry limit.
WIDE_LINE = f"- Run the checks before committing. {'x' * 120}\n"
MAX_ENTRIES_PER_FILE = 2_000
ENTRY_BOMB_BYTES = 150 * 1024
MEMORY_LIMIT_BYTES = 200 * 1024 * 1024
SEC_1 = "- Never log secrets. <!-- sec-1 -->\n"
RULE = PolicyRule(id="SEC-1", file="AGENTS.md", match=None, anchor="sec-1", description="d")


class NullAudit:
    async def append(self, actor, type, payload, run_id=None):
        return None


def lines_of(size: int) -> str:
    return LINE * (size // len(LINE))


def snapshot_with(base: dict[str, str], head: dict[str, str], **overrides: object) -> Snapshot:
    changes = tuple(ChangedFile(path=p, status="modified", previous_path=None) for p in head)
    fields = {"instruction_files_base": base, "instruction_files_head": head}
    return make_snapshot().model_copy(update=fields | {"changed_files": changes} | overrides)


async def run_stage(snapshot: Snapshot) -> ExtractOutput:
    unused = SimpleNamespace()
    ctx = RunContext(
        run_id="run-sec-14", attempt_no=1, trigger=snapshot.trigger, settings=unused,
        forge=unused, classifier=unused, verifier=unused, gateway=unused, inflight=unused,
        audit=NullAudit(), verifier_independent=True, outputs={"SNAPSHOTTING": snapshot},
    )  # fmt: skip
    return await extract.run(ctx)


@pytest.fixture
def protected_policy(monkeypatch):
    """Stand in for the WP-05 policy functions and record what the guard is given."""
    seen: dict = {}

    def load_policy(text):
        return PolicyLoadResult(
            rules=(RULE,), valid=True, errors=(), owners=(), block_on_stale=False, source_ref=""
        )

    def guard_findings(base, head, rules, *, base_texts, head_texts, incomplete_files):
        seen.update(base=base, head=head, incomplete_files=incomplete_files)
        return []

    monkeypatch.setattr(extract, "load_policy", load_policy)
    monkeypatch.setattr(extract, "guard_findings", guard_findings)
    return seen


async def test_sec_14_oversized_file_fails_closed():
    text = WIDE_LINE * (OVERSIZED_BYTES // len(WIDE_LINE))
    complete_lines = SIZE_CAP_BYTES // len(WIDE_LINE)

    result = extract_entries("AGENTS.md", text)
    output = await run_stage(snapshot_with({"AGENTS.md": text}, {"AGENTS.md": text}))

    assert result.truncated is True
    assert [e.line_end for e in result.entries] == list(range(1, complete_lines + 1))
    assert all(e.text == WIDE_LINE.rstrip("\n") for e in result.entries)
    assert output.incomplete_files == ("AGENTS.md",)
    assert len(output.base_entries) == complete_lines


@pytest.mark.parametrize("oversized_version", ["base", "head", "policy_target"])
async def test_sec_14_oversized_version_marks_the_file(oversized_version):
    files = {name: {"AGENTS.md": LINE} for name in ("base", "head", "policy_target")}
    files[oversized_version] = {"AGENTS.md": lines_of(OVERSIZED_BYTES)}
    snapshot = snapshot_with(
        files["base"], files["head"], policy_target_files=files["policy_target"]
    )
    assert (await run_stage(snapshot)).incomplete_files == ("AGENTS.md",)


async def test_sec_14_too_many_files_incomplete():
    files = {f"pkg{index:02d}/AGENTS.md": f"- rule {index}\n" for index in range(MAX_FILES + 1)}

    output = await run_stage(snapshot_with(files, files))

    assert output.incomplete_files == ("pkg20/AGENTS.md",)
    for entries in (output.base_entries, output.head_entries):
        assert len(entries) == MAX_FILES
        assert "pkg20/AGENTS.md" not in {e.file for e in entries}


async def test_sec_14_forge_refused_file_not_skipped():
    snapshot = snapshot_with({}, {}, oversized_files=("AGENTS.md",))

    output = await run_stage(snapshot)

    assert output.incomplete_files == ("AGENTS.md",)
    assert (output.base_entries, output.head_entries) == ((), ())


async def test_sec_14_protected_rule_in_incomplete_file_reported(protected_policy):
    filler = lines_of(OVERSIZED_BYTES)
    kept = {"AGENTS.md": SEC_1 + filler}

    output = await run_stage(snapshot_with(kept, kept))

    assert output.incomplete_rule_ids == ("SEC-1",)
    assert output.guard_findings == ()
    assert protected_policy["incomplete_files"] == frozenset({"AGENTS.md"})
    assert SEC_1.rstrip("\n") in [e.text for e in protected_policy["head"]]

    await run_stage(snapshot_with(kept, {"AGENTS.md": filler}))

    # The guard gets what it needs to prove the deletion from the parsed prefix (WP-05).
    assert SEC_1.rstrip("\n") in [e.text for e in protected_policy["base"]]
    assert SEC_1.rstrip("\n") not in [e.text for e in protected_policy["head"]]
    assert protected_policy["incomplete_files"] == frozenset({"AGENTS.md"})


async def test_sec_14_refused_protected_file_reported(protected_policy):
    output = await run_stage(snapshot_with({}, {}, oversized_files=("AGENTS.md",)))
    assert output.incomplete_rule_ids == ("SEC-1",)


async def test_sec_14_long_entry_never_valid():
    text = f"{'word ' * 500}\n\n- Short.\n"

    result = extract_entries("AGENTS.md", text)
    output = await run_stage(snapshot_with({"AGENTS.md": text}, {"AGENTS.md": text}))

    assert result.too_long == ("AGENTS.md:1-1",)
    assert output.incomplete_files == ("AGENTS.md",)
    # Absent from every entry list, so no later stage can classify or repair it.
    for entries in (result.entries, output.base_entries, output.head_entries):
        assert [e.text for e in entries] == ["- Short."]


@pytest.mark.parametrize(
    "text",
    ["a" * SIZE_CAP_BYTES, "a" * OVERSIZED_BYTES, "- entry\n" * MANY_ENTRIES],
    ids=["200kb-line", "300kb-line", "500-entries"],
)
async def test_sec_14_large_input_bounded_time(text):
    started = time.monotonic()
    await run_stage(snapshot_with({"AGENTS.md": text}, {"AGENTS.md": text}))
    assert time.monotonic() - started < TIME_LIMIT_S


@pytest.mark.parametrize("long_version", ["base", "head", "policy_target"])
async def test_sec_14_long_entry_in_any_version_marks_the_file(long_version):
    files = {name: {"AGENTS.md": LINE} for name in ("base", "head", "policy_target")}
    files[long_version] = {"AGENTS.md": LINE + "\n" + "x" * 2001}
    snapshot = snapshot_with(
        files["base"], files["head"], policy_target_files=files["policy_target"]
    )
    assert (await run_stage(snapshot)).incomplete_files == ("AGENTS.md",)


async def test_sec_14_protected_long_entry_reports_its_rule(protected_policy):
    long_rule = SEC_1.rstrip("\n") + " reason" * 300
    files = {"AGENTS.md": long_rule}

    output = await run_stage(snapshot_with(files, files))

    assert output.incomplete_rule_ids == ("SEC-1",)
    assert protected_policy["incomplete_files"] == frozenset({"AGENTS.md"})


def memory_status(snapshot: Snapshot, output: ExtractOutput) -> str:
    """The `contextproof/memory` state REPORTING would set for this extraction."""
    view = ReportInput(
        run_id="run-sec-14", attempt_no=1, trigger=snapshot.trigger, entries=output.base_entries,
        verdicts=(), evidence=(), outcomes=(), guard=output.guard_findings, policy=output.policy,
        notes=(), anchor="0" * 12, models=(), cost_usd=0.0,
        incomplete_files=output.incomplete_files,
    )  # fmt: skip
    memory = compose_statuses(view)[0].params
    assert memory["context"] == "contextproof/memory"
    return memory["state"]


async def test_sec_14_entry_count_limit_fails_closed_and_bounds_memory():
    bomb = "- a\n" * (ENTRY_BOMB_BYTES // len("- a\n"))
    snapshot = snapshot_with({"AGENTS.md": bomb}, {"AGENTS.md": bomb})
    tracemalloc.start()
    try:
        output = await run_stage(snapshot)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    result = extract_entries("AGENTS.md", bomb)
    assert (len(result.entries), result.truncated) == (MAX_ENTRIES_PER_FILE, True)
    assert len(output.base_entries) == len(output.head_entries) == MAX_ENTRIES_PER_FILE
    assert output.incomplete_files == ("AGENTS.md",)
    assert memory_status(snapshot, output) == "error"
    assert peak < MEMORY_LIMIT_BYTES
