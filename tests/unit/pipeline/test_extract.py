"""EXTRACTING stage: Snapshot in, ExtractOutput out (API_CONTRACTS section 1.0)."""

import asyncio
import gc
import threading
import time
from types import SimpleNamespace

import pytest

from contextproof_agent.domain.models import (
    ChangedFile,
    ExtractOutput,
    GuardFinding,
    PolicyLoadResult,
    PolicyRule,
    Snapshot,
)
from contextproof_agent.pipeline import extract
from contextproof_agent.runtime.stages import RunContext
from tests.helpers.builders import DEFAULT_SHA, make_snapshot, make_trigger

RUN_ID = "run-1"
LOOP_WAIT_S = 2
MAX_FILES = 20
OVERSIZED_LINES = 40_000
SIZE_CAP_BYTES = 200 * 1024
STAGE_TIMEOUT_S = 60
PROBE_LIMIT_S = 0.5
PROBE_INTERVAL_S = 0.01
RULE = PolicyRule(id="SEC-1", file="AGENTS.md", match="secrets", anchor=None, description="d")


class RecordingAudit:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    async def append(self, actor, type, payload, run_id=None):
        self.events.append((actor, type, payload, run_id))


def make_context(snapshot: Snapshot) -> RunContext:
    unused = SimpleNamespace()  # any forge, model or gateway access raises AttributeError
    return RunContext(
        run_id=RUN_ID, attempt_no=1, trigger=snapshot.trigger, settings=unused, forge=unused,
        classifier=unused, verifier=unused, gateway=unused, inflight=unused,
        audit=RecordingAudit(), verifier_independent=True,
        outputs={"SNAPSHOTTING": snapshot},
    )  # fmt: skip


def changed(path: str, status: str = "modified", previous: str | None = None) -> ChangedFile:
    return ChangedFile(path=path, status=status, previous_path=previous)


def snapshot_with(**overrides: object) -> Snapshot:
    return make_snapshot().model_copy(update=overrides)


async def test_extract_stage_builds_extract_output():
    snapshot = snapshot_with(
        instruction_files_base={"docs/CLAUDE.md": "- b\n", "AGENTS.md": "## T\n- a\n- old\n"},
        instruction_files_head={"AGENTS.md": "## T\n- a\n- new\n", "docs/CLAUDE.md": "- b\n"},
        changed_files=(changed("AGENTS.md"),),
    )
    ctx = make_context(snapshot)

    output = await extract.run(ctx)

    assert extract.name == "EXTRACTING"
    assert isinstance(output, ExtractOutput)
    assert [(e.file, e.text, e.edited_in_pr) for e in output.base_entries] == [
        ("AGENTS.md", "- a", False),
        ("AGENTS.md", "- old", True),
        ("docs/CLAUDE.md", "- b", False),
    ]
    assert [e.text for e in output.head_entries] == ["- a", "- new", "- b"]
    assert not any(e.edited_in_pr for e in output.head_entries)
    assert output.policy.source_ref == DEFAULT_SHA
    assert output.guard_findings == ()
    assert output.dangling_rule_ids == ()
    assert output.policy_file_changed_in_pr is False
    assert ctx.audit.events[0] == (
        "system",
        "entries.extracted",
        {"count_base": 3, "count_head": 3, "files": ["AGENTS.md", "docs/CLAUDE.md"]},
        RUN_ID,
    )
    assert [event[1] for event in ctx.audit.events] == ["entries.extracted", "policy.loaded"]
    assert ExtractOutput.model_validate_json(output.model_dump_json()) == output


async def test_base_entries_from_merge_base():
    trigger = make_trigger()
    snapshot = snapshot_with(
        instruction_files_base={"AGENTS.md": "- text at merge base\n"},
        instruction_files_head={"AGENTS.md": "- text at head\n"},
    )
    assert snapshot.merge_base_sha != trigger.base_sha

    output = await extract.run(make_context(snapshot))

    assert [e.text for e in output.base_entries] == ["- text at merge base"]
    assert [e.text for e in output.head_entries] == ["- text at head"]


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ((changed(".contextproof/policy.yml"),), True),
        ((changed(".contextproof/policy.yml", "removed"),), True),
        ((changed("old.yml", "renamed", ".contextproof/policy.yml"),), True),
        ((changed(".contextproof/policy.yml", "added"),), True),
        ((changed("docs/.contextproof/policy.yml"),), False),
        ((), False),
    ],
)
async def test_policy_file_changed_in_pr(files, expected):
    output = await extract.run(make_context(snapshot_with(changed_files=files)))
    assert output.policy_file_changed_in_pr is expected


async def test_renamed_instruction_file_marks_base_entries_edited():
    snapshot = snapshot_with(
        instruction_files_base={"CLAUDE.md": "- rule\n"},
        instruction_files_head={"docs/CLAUDE.md": "- rule\n"},
        changed_files=(changed("docs/CLAUDE.md", "renamed", "CLAUDE.md"),),
    )
    output = await extract.run(make_context(snapshot))
    assert [e.edited_in_pr for e in output.base_entries] == [True]


async def test_extraction_does_not_block_the_event_loop(monkeypatch):
    """Worst-case files take seconds; the kill-switch watcher must keep polling."""
    loop_ran = threading.Event()
    real_load_policy = extract.load_policy

    def load_policy_after_the_loop_runs(text):
        assert loop_ran.wait(timeout=LOOP_WAIT_S), "extraction blocked the event loop"
        return real_load_policy(text)

    monkeypatch.setattr(extract, "load_policy", load_policy_after_the_loop_runs)
    stage = asyncio.create_task(extract.run(make_context(make_snapshot())))
    await asyncio.sleep(0)
    loop_ran.set()
    await stage


@pytest.fixture
def policy_spies(monkeypatch):
    """Replace the WP-05 functions to observe how the stage wires them."""
    calls: dict = {}
    finding = GuardFinding(rule_id="SEC-1", entry_id="ent_x", change="deleted", detail="removed")

    def load_policy(text):
        calls["policy_text"] = text
        return PolicyLoadResult(
            rules=(RULE,), valid=True, errors=(), owners=(), block_on_stale=False, source_ref=""
        )

    def mark_entries(entries, rules):
        assert rules == (RULE,)
        return [e.model_copy(update={"protected": True}) for e in entries]

    def guard_findings(base, head, rules, *, base_texts, head_texts, incomplete_files):
        calls["guard"] = (base, head, rules, base_texts, head_texts)
        calls["guard_incomplete"] = incomplete_files
        return [finding]

    def dangling_rules(rules, default_tip_entries, *, incomplete_files):
        calls["dangling"] = (rules, default_tip_entries)
        calls["dangling_incomplete"] = incomplete_files
        return ["SEC-1"]

    for spy in (load_policy, mark_entries, guard_findings, dangling_rules):
        monkeypatch.setattr(extract, spy.__name__, spy)
    return calls, finding


async def test_stage_wires_policy_functions(policy_spies):
    calls, finding = policy_spies
    snapshot = snapshot_with(
        policy_file="rules: []\n",
        policy_target_files={"AGENTS.md": "- Keep secrets out of logs.\n"},
        instruction_files_base={"AGENTS.md": "- base\n"},
        instruction_files_head={"AGENTS.md": "- head\n"},
        changed_files=(changed("AGENTS.md"),),
    )

    output = await extract.run(make_context(snapshot))

    assert calls["policy_text"] == "rules: []\n"
    base, head, rules, base_texts, head_texts = calls["guard"]
    assert [(e.text, e.protected, e.edited_in_pr) for e in base] == [("- base", True, True)]
    assert [(e.text, e.protected) for e in head] == [("- head", True)]
    assert rules == (RULE,)
    assert base_texts == snapshot.instruction_files_base
    assert head_texts == snapshot.instruction_files_head
    assert [e.text for e in calls["dangling"][1]] == ["- Keep secrets out of logs."]
    assert output.base_entries == tuple(base)
    assert output.head_entries == tuple(head)
    assert output.guard_findings == (finding,)
    assert output.dangling_rule_ids == ("SEC-1",)
    assert output.policy.source_ref == DEFAULT_SHA
    assert calls["guard_incomplete"] == calls["dangling_incomplete"] == frozenset()
    assert output.incomplete_files == output.incomplete_rule_ids == ()


async def test_dangling_sees_only_default_tip_incompleteness(policy_spies):
    """A file oversized at head only must still be checked for dangling rules."""
    calls, _ = policy_spies
    snapshot = snapshot_with(
        instruction_files_head={"AGENTS.md": "- rule\n" * OVERSIZED_LINES},
        policy_target_files={"AGENTS.md": "- rule\n"},
    )

    output = await extract.run(make_context(snapshot))

    assert calls["dangling_incomplete"] == frozenset()
    assert calls["guard_incomplete"] == frozenset({"AGENTS.md"})
    assert output.incomplete_rule_ids == ("SEC-1",)


async def test_refused_policy_target_is_incomplete_at_the_default_tip(policy_spies):
    calls, _ = policy_spies
    snapshot = snapshot_with(oversized_files=("docs/RULES.md",), policy_target_files={})

    output = await extract.run(make_context(snapshot))

    assert calls["dangling_incomplete"] == frozenset({"docs/RULES.md"})
    assert output.incomplete_files == ("docs/RULES.md",)


async def test_refused_instruction_file_counts_towards_the_file_limit():
    files = {f"pkg{index:02d}/AGENTS.md": "- r\n" for index in range(MAX_FILES)}
    snapshot = snapshot_with(
        instruction_files_base={},
        instruction_files_head=files,
        oversized_files=("a/AGENTS.md", "b/NOTES.md"),
    )

    output = await extract.run(make_context(snapshot))

    assert output.incomplete_files == ("a/AGENTS.md", "b/NOTES.md", "pkg19/AGENTS.md")
    assert len(output.head_entries) == MAX_FILES - 1


async def test_extract_stage_emits_policy_audit_events(policy_spies):
    _, finding = policy_spies
    ctx = make_context(snapshot_with(changed_files=(changed(".contextproof/policy.yml"),)))

    await extract.run(ctx)

    loaded = {
        "rules": ["SEC-1"],
        "valid": True,
        "source_ref": DEFAULT_SHA,
        "dangling_rule_ids": ["SEC-1"],
        "policy_file_changed_in_pr": True,
    }
    found = {
        "rule_id": finding.rule_id,
        "entry_id": finding.entry_id,
        "change": finding.change,
        "detail": finding.detail,
    }
    assert ctx.audit.events[1:] == [
        ("policy", "policy.loaded", loaded, RUN_ID),
        ("policy", "policy.guard_finding", found, RUN_ID),
    ]


async def test_one_guard_event_per_finding(monkeypatch):
    findings = [
        GuardFinding(rule_id=f"R-{n}", entry_id=f"ent_{n}", change="context", detail="moved")
        for n in range(3)
    ]
    monkeypatch.setattr(extract, "guard_findings", lambda *args, **kwargs: findings)
    ctx = make_context(make_snapshot())

    await extract.run(ctx)

    emitted = [e[2]["rule_id"] for e in ctx.audit.events if e[1] == "policy.guard_finding"]
    assert emitted == ["R-0", "R-1", "R-2"]


def worst_case_files(bullet: str) -> dict[str, str]:
    """The most entries the caps allow: 20 files of 200 KB, one short bullet per line."""
    text = bullet * (SIZE_CAP_BYTES // len(bullet))
    return {f"pkg{index:02d}/AGENTS.md": text for index in range(MAX_FILES)}


async def longest_loop_gap(stop: asyncio.Event) -> float:
    longest, last = 0.0, time.monotonic()
    while not stop.is_set():
        await asyncio.sleep(PROBE_INTERVAL_S)
        now = time.monotonic()
        longest, last = max(longest, now - last), now
    return longest


async def test_extracting_worst_case_under_timeout():
    base = worst_case_files("- a\n")
    snapshot = snapshot_with(
        instruction_files_base=base,
        instruction_files_head=worst_case_files("- b\n"),
        policy_target_files=base,
        changed_files=tuple(changed(path) for path in base),
    )
    stop = asyncio.Event()
    probe = asyncio.create_task(longest_loop_gap(stop))
    await asyncio.sleep(0)
    started = time.monotonic()

    output = await extract.run(make_context(snapshot))

    elapsed = time.monotonic() - started
    stop.set()
    assert await probe < PROBE_LIMIT_S
    assert elapsed < STAGE_TIMEOUT_S
    assert len(output.base_entries) == len(output.head_entries) > 1_000_000


@pytest.fixture
def known_thresholds():
    """Distinctive settings, so a stage that never restores them cannot go unnoticed."""
    original = gc.get_threshold()
    gc.set_threshold(701, 11, 12)
    yield (701, 11, 12)
    gc.set_threshold(*original)


@pytest.mark.parametrize("is_failing", [False, True])
async def test_garbage_collector_settings_restored(monkeypatch, known_thresholds, is_failing):
    def fail(text):
        raise RuntimeError("policy loader broke")

    if is_failing:
        monkeypatch.setattr(extract, "load_policy", fail)
        with pytest.raises(RuntimeError, match="policy loader broke"):
            await extract.run(make_context(make_snapshot()))
    else:
        await extract.run(make_context(make_snapshot()))

    assert gc.get_threshold() == known_thresholds
