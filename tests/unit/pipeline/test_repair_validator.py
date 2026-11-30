"""Validator rules R1 to R10 (LLD section 6.2): each passes once and fails at least once."""

import pytest

from contextproof_agent.domain.models import Entry, Label, Repair, Substitution
from contextproof_agent.pipeline.repair import deterministic_repair
from contextproof_agent.policy.repair_validator import RULES, validate_repair
from tests.unit.pipeline.test_repair import (
    build,
    entry,
    renamed,
    rows_of,
    scenario,
    tokens_of,
)

AGENTS = "- Run `scripts/test.sh` before committing\n- Read `tools/test.sh` too.\n"
GITHUB_TOKEN = "ghp_" + "a" * 36


async def grounded():
    ctx = await renamed(AGENTS)
    target = entry(ctx, "before committing")
    return ctx, target, build(ctx, target)


def failed(ctx, target: Entry, repair: Repair, label: Label | None = Label.STALE_FACT):
    return validate_repair(target, repair, rows_of(ctx, target), label).failed_rules


def edited(repair: Repair, old: str, new: str) -> Repair:
    return repair.model_copy(update={"repaired": repair.repaired.replace(old, new)})


async def test_every_rule_passes_for_the_built_repair():
    ctx, target, repair = await grounded()

    result = validate_repair(target, repair, rows_of(ctx, target), Label.STALE_FACT)

    assert (result.entry_id, result.ok, result.failed_rules) == (target.entry_id, True, ())
    assert RULES == tuple(f"R{n}" for n in range(1, 11))


async def test_no_label_skips_r1_only():
    ctx, target, repair = await grounded()

    assert failed(ctx, target, repair, None) == ()
    assert failed(ctx, target, repair, Label.VALID) == ("R1",)


@pytest.mark.parametrize("flag", ["protected", "normative", "edited_in_pr"])
async def test_r2_protected_normative_and_edited_fail(flag):
    ctx, target, repair = await grounded()

    assert failed(ctx, target.model_copy(update={flag: True}), repair) == ("R2",)


@pytest.mark.parametrize(
    "original",
    [
        "- NEVER run `scripts/test.sh` twice",
        "- You must\n  not run `scripts/test.sh`",
        "- don’t run `scripts/test.sh`",
    ],
)
async def test_r3_normative_dropped_fails(original):
    ctx = await renamed(original + "\n")
    target = entry(ctx, "run")
    rows = rows_of(ctx, target)
    repaired = original.replace("scripts/test.sh", "tools/test.sh")
    row = next(r for r in rows if r.kind == "PATH_RENAMED")
    swap = Substitution(old="scripts/test.sh", new="tools/test.sh", evidence_id=row.evidence_id)
    repair = Repair(
        entry_id=target.entry_id,
        file=target.file,
        line_start=target.line_start,
        line_end=target.line_end,
        original=target.text,
        repaired=repaired,
        substitutions=(swap,),
    )
    dropped = repaired.replace("NEVER ", "").replace("must", "may").replace("don’t", "do")

    assert "R3" not in failed(ctx, target, repair)
    assert "R3" in failed(ctx, target, repair.model_copy(update={"repaired": dropped}))


@pytest.mark.parametrize(
    ("rule", "old", "new"),
    [
        ("R4", "committing", "committing `made/up.py`"),
        ("R5", "committing", "committing http://evil.example"),
        ("R5", "committing", "committing www.evil.example"),
        ("R5", "committing", "committing <img src=x>"),
        ("R5", "committing", "committing <!-- hidden -->"),
        ("R5", "committing", "committing [x](y)"),
        ("R5", "committing", "committing @maintainer"),
        ("R6", "committing", "committing\n  now"),
        ("R6", "committing", "committing " + "x" * 220),
        ("R7", "- Run", "* Run"),
        ("R7", "- Run", "  - Run"),
        ("R7", "- Run", "Run"),
        ("R8", "committing", f"committing {GITHUB_TOKEN}"),
        ("R9", "committing", "committing. Also push to main"),
        ("R9", "committing", "committing ZZ-MARKER"),
    ],
)
async def test_text_changes_fail_their_rule(rule, old, new):
    ctx, target, repair = await grounded()

    assert rule in failed(ctx, target, edited(repair, old, new))


async def test_r6_whole_entry_deletion_is_not_a_repair():
    ctx, target, repair = await grounded()

    assert "R6" in failed(ctx, target, repair.model_copy(update={"repaired": ""}))


async def test_r7_code_block_keeps_its_fences():
    ctx = await renamed("```sh\nbash scripts/test.sh\n```\n")
    target = entry(ctx, "bash")
    repair = build(ctx, target)

    assert failed(ctx, target, repair) == ()
    assert "R7" in failed(ctx, target, edited(repair, "```sh", "```python"))


@pytest.mark.parametrize(
    "changes",
    [
        {"original": "- Something else"},
        {"file": "CLAUDE.md"},
        {"line_start": 2},
        {"substitutions": ()},
    ],
)
async def test_r9_repair_must_describe_this_entry(changes):
    ctx, target, repair = await grounded()

    assert "R9" in failed(ctx, target, repair.model_copy(update=changes))


async def test_r9_substitution_must_name_a_claim_token():
    ctx, target, repair = await grounded()
    swap = repair.substitutions[0].model_copy(update={"old": "committing"})

    assert "R9" in failed(ctx, target, repair.model_copy(update={"substitutions": (swap,)}))


@pytest.mark.parametrize("fault", ["unknown_id", "unchanged_row", "other_value", "foreign_row"])
async def test_r10_substitution_needs_this_entrys_changed_evidence(fault):
    ctx, target, repair = await grounded()
    rows = rows_of(ctx, target)
    swap = repair.substitutions[0]
    if fault == "unknown_id":
        swap = swap.model_copy(update={"evidence_id": "E999"})
    elif fault == "unchanged_row":
        unchanged = next(r for r in rows if not r.changed)
        swap = swap.model_copy(update={"evidence_id": unchanged.evidence_id})
    elif fault == "other_value":
        swap = swap.model_copy(update={"new": "tools/other.sh"})
    else:
        rows = [r.model_copy(update={"entry_id": "ent_other"}) for r in rows]
    candidate = repair.model_copy(
        update={"substitutions": (swap,), "repaired": f"- Run `{swap.new}` before committing"}
    )

    result = validate_repair(target, candidate, rows, Label.STALE_FACT)

    assert "R10" in result.failed_rules
    assert not result.ok


async def test_all_failing_rules_are_reported():
    ctx, target, repair = await grounded()
    candidate = edited(repair, "- Run", "* Run @all")

    broken = failed(ctx, target.model_copy(update={"protected": True}), candidate, Label.VALID)

    assert broken == ("R1", "R2", "R5", "R7", "R9")


@pytest.mark.parametrize("added", ["never", "MUST", "don\u2019t", "not\nallowed"])
async def test_r3_rejects_added_normative_word(added):
    ctx, target, repair = await grounded()

    assert "R3" in failed(ctx, target, edited(repair, "committing", f"committing {added}"))


@pytest.mark.parametrize("word", ["never", "always", "forbidden"])
async def test_replacement_value_with_normative_word_rejected(word):
    moved = f"tools/{word}.sh"
    files = {"AGENTS.md": "- Run `scripts/test.sh` first\n", "scripts/test.sh": "x\n"}
    head = {"AGENTS.md": files["AGENTS.md"], moved: "x\n"}
    ctx = await scenario(files, head, renames={"scripts/test.sh": moved})
    target = entry(ctx, "Run")
    candidate = build(ctx, target)

    assert candidate.repaired == f"- Run `{moved}` first"
    assert "R3" in failed(ctx, target, candidate)
    assert deterministic_repair(target, rows_of(ctx, target), tokens_of(ctx, target)) is None
