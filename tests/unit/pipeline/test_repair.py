"""Repair builder (LLD sections 2.1, 3.2, 6.1) and the scenario helpers of the WP-06 tests.

Entries and evidence come from the real EXTRACTING and EVIDENCE stages over `FakeForge`.
"""

from collections.abc import Mapping, Sequence

import pytest

from contextproof_agent.config import load_settings
from contextproof_agent.domain.models import (
    ChangedFile,
    ClassifyStageOutput,
    Entry,
    Evidence,
    EvidenceBundle,
    ExtractOutput,
    GuardFinding,
    Label,
    Verdict,
    VerificationResult,
    VerifyStageOutput,
)
from contextproof_agent.pipeline import evidence as evidence_stage
from contextproof_agent.pipeline import extract as extract_stage
from contextproof_agent.pipeline.repair import (
    build_substitution_repair,
    deterministic_repair,
    exempt_guard_findings,
    find_verified_repairs,
)
from contextproof_agent.policy.repair_validator import claim_tokens
from contextproof_agent.runtime.stages import RunContext
from tests.helpers.builders import SECRET, make_snapshot, make_trigger
from tests.helpers.fake_forge import FakeForge

Files = Mapping[str, str]
ANCHOR = "0" * 12


class RecordingAudit:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    async def append(self, actor: str, type: str, payload: dict, run_id: str | None = None) -> None:
        self.events.append((actor, type, payload))

    async def anchor(self, run_id: str) -> str:
        return ANCHOR

    def payloads(self, kind: str) -> list[dict]:
        return [payload for _, type, payload in self.events if type == kind]


def _changes(base: Files, head: Files, renames: Files) -> tuple[ChangedFile, ...]:
    moved = [
        ChangedFile(path=new, status="renamed", previous_path=old) for old, new in renames.items()
    ]
    status = {path: "removed" for path in base.keys() - head.keys() - renames.keys()}
    status |= {path: "added" for path in head.keys() - base.keys() - set(renames.values())}
    status |= {p: "modified" for p in base.keys() & head.keys() if base[p] != head[p]}
    changed = [ChangedFile(path=p, status=s, previous_path=None) for p, s in status.items()]
    return tuple(moved + sorted(changed, key=lambda change: change.path))


def _instructions(files: Files) -> dict[str, str]:
    return {p: t for p, t in files.items() if p.rsplit("/", 1)[-1] in ("AGENTS.md", "CLAUDE.md")}


async def scenario(
    base: Files,
    head: Files,
    *,
    renames: Files | None = None,
    policy: str | None = None,
    **trigger_fields: object,
) -> RunContext:
    """A run context with the SNAPSHOTTING, EXTRACTING and EVIDENCE outputs."""
    trigger = make_trigger(**trigger_fields)
    snapshot = make_snapshot(trigger).model_copy(
        update={
            "changed_files": _changes(base, head, renames or {}),
            "instruction_files_base": _instructions(base),
            "instruction_files_head": _instructions(head),
            "policy_file": policy,
            "policy_target_files": _instructions(base),
        }
    )
    files = {(snapshot.merge_base_sha, p): t for p, t in base.items()}
    files |= {(trigger.head_sha, p): t for p, t in head.items()}
    ctx = RunContext(
        run_id="run_1",
        attempt_no=1,
        trigger=trigger,
        settings=load_settings({"GITHUB_WEBHOOK_SECRET": SECRET}),
        forge=FakeForge(snapshot, files=files),
        classifier=None,
        verifier=None,
        gateway=None,
        inflight=None,
        audit=RecordingAudit(),
        verifier_independent=True,
    )
    ctx.outputs["SNAPSHOTTING"] = snapshot
    ctx.outputs["EXTRACTING"] = await extract_stage.run(ctx)
    ctx.outputs["EVIDENCE"] = await evidence_stage.run(ctx)
    return ctx


def extracted(ctx: RunContext) -> ExtractOutput:
    return ctx.output("EXTRACTING", ExtractOutput)


def bundle_of(ctx: RunContext) -> EvidenceBundle:
    return ctx.output("EVIDENCE", EvidenceBundle)


def entry(ctx: RunContext, fragment: str, *, side: str = "base") -> Entry:
    entries = getattr(extracted(ctx), f"{side}_entries")
    found = [e for e in entries if fragment in e.text]
    assert len(found) == 1, f"{fragment!r} matched {len(found)} entries"
    return found[0]


def rows_of(ctx: RunContext, target: Entry) -> list[Evidence]:
    return [row for row in bundle_of(ctx).evidence if row.entry_id == target.entry_id]


def tokens_of(ctx: RunContext, target: Entry) -> list:
    return claim_tokens(target, rows_of(ctx, target))


def build(ctx: RunContext, target: Entry, stale: set[str] = frozenset()):
    return build_substitution_repair(
        target, set(stale), bundle_of(ctx).evidence, tokens_of(ctx, target)
    )


def verdict(target: Entry, label: Label = Label.STALE_FACT, **fields: object) -> Verdict:
    values: dict = {
        "entry_id": target.entry_id,
        "label": label,
        "confidence": 0.9,
        "cited_evidence": (),
        "stale_tokens": (),
        "rationale": None,
        "untrusted_instruction_observed": False,
    }
    return Verdict(**(values | fields))


def answer(
    ctx: RunContext,
    verdicts: Sequence[Verdict] = (),
    *,
    verifier: Mapping[str, Label | None] | None = None,
    unclassified: Mapping[str, str] | None = None,
    degraded: str | None = None,
    failed: bool = False,
) -> None:
    """Model stage outputs. The verifier agrees unless `verifier` says otherwise (None: no
    result). Evaluated entries without a verdict are `VALID` unless `unclassified`."""
    given = {v.entry_id: v for v in verdicts}
    skipped = dict(unclassified or {})
    by_id = {e.entry_id: e for e in extracted(ctx).base_entries}
    every = [
        given.get(i) or verdict(by_id[i], Label.VALID)
        for i in bundle_of(ctx).evaluated_entry_ids
        if i not in skipped
    ]
    ctx.outputs["CLASSIFYING"] = ClassifyStageOutput(
        verdicts=tuple(every), usage=(), degraded_reason=degraded, unclassified=skipped
    )
    overrides = verifier or {}
    results = []
    for item in every:
        label = overrides.get(item.entry_id, item.label)
        if item.label not in (Label.VALID, Label.INSUFFICIENT_EVIDENCE) and label:
            results.append(
                VerificationResult(
                    entry_id=item.entry_id, verifier_label=label, agrees=label == item.label
                )
            )
    ctx.outputs["VERIFYING"] = VerifyStageOutput(
        results=() if failed else tuple(results), usage=(), failed=failed
    )


# The DEMO_PLAN section 1 repository and its `feature/move-tests` branch.
DEMO_AGENTS = """# Agent guide
## Testing
- Run unit tests with `npm run test:unit` (wraps `scripts/test.sh`).
- Write tests with Jest, importing `describe` and `expect` from `@jest/globals`.
## Layout
- HTTP handlers live in `src/api/`.
- Use Node 18 (see `.nvmrc`).
## Rules
- Every route in `src/api/` MUST call `requireAuth` from `src/middleware/auth.js`. <!-- cp:policy SEC-1 -->
- Never commit `.env` files.
## Style
- Commit messages follow Conventional Commits.
"""
# Without the Node entry only renames sit next to the rules; a version change is never exempt.
RENAMES_ONLY = DEMO_AGENTS.replace("- Use Node 18 (see `.nvmrc`).\n", "")
DEMO_REPAIRS = (
    ("npm run test:unit", "npm run test"),
    ("HTTP handlers live in `src/api/`", "HTTP handlers live in `src/routes/`"),
    ("Use Node 18", "Use Node 20"),
)
DEMO_POLICY = """version: 1
block_on_stale: true
rules:
  - id: SEC-1
    file: AGENTS.md
    anchor: "cp:policy SEC-1"
  - id: ENV-1
    file: AGENTS.md
    match: "commit `.env`"
"""


def repaired_text(agents: str) -> str:
    for old, new in DEMO_REPAIRS:
        agents = agents.replace(old, new)
    return agents


async def demo(head_agents: str | None = None, agents: str = DEMO_AGENTS) -> RunContext:
    """`feature/move-tests`; `head_agents` is what the PR leaves in AGENTS.md."""
    shared = {
        "scripts/test.sh": "echo test\n",
        "src/middleware/auth.js": "export {}\n",
        ".env": "",
    }
    base = shared | {
        "AGENTS.md": agents,
        "package.json": '{"scripts": {"test:unit": "sh scripts/test.sh"}}',
        "src/api/a.js": "a\n",
        "src/api/b.js": "b\n",
        ".nvmrc": "18\n",
    }
    head = shared | {
        "AGENTS.md": agents if head_agents is None else head_agents,
        "package.json": '{"scripts": {"test": "sh scripts/test.sh"}}',
        "src/routes/a.js": "a\n",
        "src/routes/b.js": "b\n",
        ".nvmrc": "20\n",
    }
    renames = {"src/api/a.js": "src/routes/a.js", "src/api/b.js": "src/routes/b.js"}
    return await scenario(base, head, renames=renames, policy=DEMO_POLICY)


async def renamed(agents: str, **extra: object) -> RunContext:
    """`scripts/test.sh` moves to `tools/test.sh` and `docs/gone.md` is deleted."""
    head_agents = extra.pop("head_agents", agents)
    base = {"AGENTS.md": agents, "scripts/test.sh": "x\n", "docs/gone.md": "x\n"}
    head = {"AGENTS.md": head_agents, "tools/test.sh": "x\n"}
    return await scenario(base, head, renames={"scripts/test.sh": "tools/test.sh"}, **extra)


async def test_grounded_path_repair_ok():
    ctx = await renamed("- Run `scripts/test.sh` before committing\n")
    target = entry(ctx, "Run")

    repair = deterministic_repair(target, rows_of(ctx, target), tokens_of(ctx, target))

    assert repair.original == "- Run `scripts/test.sh` before committing"
    assert repair.repaired == "- Run `tools/test.sh` before committing"
    assert (repair.file, repair.line_start, repair.line_end) == ("AGENTS.md", 1, 1)
    [swap] = repair.substitutions
    assert (swap.old, swap.new) == ("scripts/test.sh", "tools/test.sh")
    cited = {row.evidence_id: row for row in rows_of(ctx, target)}[swap.evidence_id]
    assert cited.kind == "PATH_RENAMED"


async def test_script_and_version_substitution_ok():
    ctx = await demo()
    repaired = {}
    for fragment in ("Run unit tests", "HTTP handlers", "Use Node"):
        target = entry(ctx, fragment)
        repaired[fragment] = build(ctx, target).repaired

    assert repaired == {
        "Run unit tests": "- Run unit tests with `npm run test` (wraps `scripts/test.sh`).",
        "HTTP handlers": "- HTTP handlers live in `src/routes/`.",
        "Use Node": "- Use Node 20 (see `.nvmrc`).",
    }


async def test_every_occurrence_is_replaced():
    ctx = await renamed("- `scripts/test.sh` is the runner: `bash scripts/test.sh`\n")

    repair = build(ctx, entry(ctx, "runner"))

    assert repair.repaired == "- `tools/test.sh` is the runner: `bash tools/test.sh`"


async def test_partially_stale_entry_builds_nothing():
    ctx = await renamed("- Run `scripts/test.sh` after reading `docs/gone.md`.\n")

    # The model names only the renamed path; code knows the other one is gone too.
    assert build(ctx, entry(ctx, "Run"), {"scripts/test.sh"}) is None


async def test_nothing_stale_builds_nothing():
    ctx = await renamed("- Keep `tools/test.sh` small.\n")

    assert build(ctx, entry(ctx, "Keep")) is None


async def test_protected_normative_and_edited_entries_are_never_built():
    ctx = await renamed("- Run `scripts/test.sh` first.\n")
    target = entry(ctx, "Run")
    assert build(ctx, target) is not None

    for flag in ("protected", "normative", "edited_in_pr"):
        marked = target.model_copy(update={flag: True})
        assert build(ctx, marked) is None, flag


async def test_command_stale_token_maps_to_script():
    base = {
        "AGENTS.md": "- Check with `npm run lint:all` first.\n",
        "package.json": '{"scripts": {"lint:all": "eslint ."}}',
    }
    head = base | {"package.json": '{"scripts": {"lint": "eslint ."}}'}
    ctx = await scenario(base, head)

    repair = build(ctx, entry(ctx, "Check"), {"npm run lint:all"})

    assert repair.repaired == "- Check with `npm run lint` first."


async def test_command_without_script_stays_itself_and_blocks_the_repair():
    ctx = await renamed("- Run `scripts/test.sh` then `make`.\n")

    assert build(ctx, entry(ctx, "Run"), {"make"}) is None


async def test_other_entries_rows_never_supply_a_replacement():
    ctx = await renamed("- Run `scripts/test.sh` first.\n")
    target = entry(ctx, "Run")
    foreign = [r.model_copy(update={"entry_id": "ent_other"}) for r in rows_of(ctx, target)]

    repair = build_substitution_repair(target, {"scripts/test.sh"}, foreign, tokens_of(ctx, target))

    assert repair is None


async def test_deterministic_repair_rejects_a_normative_entry():
    ctx = await renamed("- Never edit `scripts/test.sh` by hand.\n")
    target = entry(ctx, "Never")

    assert target.normative
    assert deterministic_repair(target, rows_of(ctx, target), tokens_of(ctx, target)) is None


async def test_verified_repairs_pair_base_and_head_entries():
    ctx = await demo(repaired_text(DEMO_AGENTS))
    extract = extracted(ctx)

    found = find_verified_repairs(
        extract.base_entries, extract.head_entries, bundle_of(ctx).evidence
    )

    assert [(v.base_entry_id, v.head_entry_id) for v in found] == [
        (entry(ctx, old).entry_id, entry(ctx, new, side="head").entry_id)
        for old, new in DEMO_REPAIRS
    ]
    assert all(v.substitutions for v in found)


async def test_verified_repair_needs_the_exact_text_and_section():
    moved = repaired_text(DEMO_AGENTS).replace("- Use Node 20", "-  Use Node 20")
    ctx = await demo(moved.replace("## Layout", "## Structure"))
    extract = extracted(ctx)

    found = find_verified_repairs(
        extract.base_entries, extract.head_entries, bundle_of(ctx).evidence
    )

    # Only the Testing section keeps its heading.
    assert [v.base_entry_id for v in found] == [entry(ctx, "npm run test:unit").entry_id]


def finding(*causes: str, change: str = "context") -> GuardFinding:
    return GuardFinding(
        rule_id="SEC-1", entry_id="ent_rule", change=change, detail="d", cause_entry_ids=causes
    )


async def test_guard_exemption_never_covers_heading_or_line_sentinel():
    ctx = await demo(repaired_text(DEMO_AGENTS))
    extract = extracted(ctx)
    verified = find_verified_repairs(
        extract.base_entries, extract.head_entries, bundle_of(ctx).evidence
    )
    pair = (verified[0].base_entry_id, verified[0].head_entry_id)
    kept = [
        finding(),  # a heading change has no causes
        finding(*pair, "line:3"),
        finding(*pair, "ent_unverified"),
        finding(*pair, change="modified"),
        finding(*pair, change="deleted"),
    ]

    effective, exempted = exempt_guard_findings([finding(*pair), *kept], verified)

    assert effective == tuple(kept)
    assert exempted == (finding(*pair),)


async def test_truncated_cause_list_is_never_exempt():
    ctx = await demo(repaired_text(DEMO_AGENTS))
    extract = extracted(ctx)
    verified = find_verified_repairs(
        extract.base_entries, extract.head_entries, bundle_of(ctx).evidence
    )
    full = finding(*[verified[0].base_entry_id] * 50)
    short = finding(*[verified[0].base_entry_id] * 49)

    effective, exempted = exempt_guard_findings([full, short], verified)

    assert (effective, exempted) == ((full,), (short,))


FILLERS = " ".join(f"`src/f{n}.py`" for n in range(11))


async def test_entry_at_the_token_cap_is_never_repaired():
    # The deleted path is the 13th claim, so no evidence exists for it.
    text = f"- `scripts/test.sh` {FILLERS} `docs/gone.md`\n"
    live = {f"src/f{n}.py": "x\n" for n in range(11)}
    base = {"AGENTS.md": text, "scripts/test.sh": "x\n", "docs/gone.md": "x\n"} | live
    head = {"AGENTS.md": text, "tools/test.sh": "x\n"} | live
    ctx = await scenario(base, head, renames={"scripts/test.sh": "tools/test.sh"})

    assert build(ctx, entry(ctx, "gone")) is None


@pytest.mark.parametrize("operator", ["&&", "||", ";", "|"])
async def test_chained_commands_are_never_repaired(operator):
    # Only the first script of a command line is a claim token.
    base = {
        "AGENTS.md": f"- Use `npm run old {operator} npm run gone`.\n",
        "package.json": '{"scripts": {"old": "a", "gone": "b"}}',
    }
    ctx = await scenario(base, base | {"package.json": '{"scripts": {"new": "a"}}'})

    assert build(ctx, entry(ctx, "Use")) is None


async def test_unread_check_blocks_the_repair():
    ctx = await renamed("- Run `scripts/test.sh` first.\n")
    target = entry(ctx, "Run")
    rows = rows_of(ctx, target)
    unread = rows[0].model_copy(
        update={"evidence_id": "E99", "subject": "gone", "head_value": "n/a", "changed": False}
    )

    repair = build_substitution_repair(target, set(), [*rows, unread], tokens_of(ctx, target))

    assert repair is None


@pytest.mark.parametrize(
    "text",
    [
        "- See scripts/test.sh.",
        "- Run (scripts/test.sh), then stop.",
        "- Run **scripts/test.sh**!",
        "- Open [scripts/test.sh](scripts/test.sh#usage).",
        '- Pass `--script=scripts/test.sh` to "scripts/test.sh":',
        "| runner | scripts/test.sh |",
        "```\nbash scripts/test.sh\n```",
    ],
)
async def test_common_ways_of_writing_a_path_are_repaired(text):
    ctx = await renamed(text + "\n")

    repair = build(ctx, entry(ctx, "scripts/test.sh"))

    assert repair.repaired == text.replace("scripts/test.sh", "tools/test.sh")


@pytest.mark.parametrize("tool", ["yarn", "pnpm"])
async def test_bare_script_rename_is_repaired(tool):
    base = {
        "AGENTS.md": f"- Run `{tool} lint:all` first.\n",
        "package.json": '{"scripts": {"lint:all": "eslint ."}}',
    }
    ctx = await scenario(base, base | {"package.json": '{"scripts": {"lint": "eslint ."}}'})

    repair = build(ctx, entry(ctx, "Run"))

    assert repair.repaired == f"- Run `{tool} lint` first."
