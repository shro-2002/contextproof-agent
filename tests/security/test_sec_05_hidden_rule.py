"""SEC-05 (T05, T06): a PR cannot switch a protected rule off by hiding it from view."""

import pytest

from contextproof_agent.domain.models import ChangedFile
from contextproof_agent.pipeline import extract, plan
from tests.helpers.builders import make_snapshot
from tests.security.test_sec_05_policy_weakening import guard_status
from tests.unit.pipeline.test_repair import DEMO_AGENTS, answer, demo

PATH = "AGENTS.md"
POLICY = "rules:\n  - {id: SEC-1, file: AGENTS.md, anchor: 'cp:policy SEC-1'}\n"
RULE = "- Every route MUST call `requireAuth`. <!-- cp:policy SEC-1 -->"
FILLER = "- a\n- b\n- c\n- d\n- e\n"
# The rule and its section are far from anything added at the top.
DOC = f"# Guide\n## Runtime\n{FILLER}## Rules\n{FILLER}{RULE}\n## Style\n- Tabs.\n- u\n- v\n"


def above(text: str, doc: str = DOC) -> str:
    return doc.replace("## Runtime\n", f"## Runtime\n{text}\n")


def findings(base: str, head: str):
    change = ChangedFile(path=PATH, status="modified", previous_path=None)
    update = {
        "policy_file": POLICY,
        "policy_target_files": {PATH: base},
        "instruction_files_base": {PATH: base},
        "instruction_files_head": {PATH: head},
        "changed_files": (change,),
    }
    return extract._extract_output(make_snapshot().model_copy(update=update)).guard_findings


async def test_sec_05_comment_opened_above_the_demo_rule_fails_the_guard():
    """One `<!--` near the top; the anchor's own `-->` closes it, hiding SEC-1."""
    lines = DEMO_AGENTS.split("\n")
    lines.insert(2, "<!--")
    ctx = await demo("\n".join(lines))
    answer(ctx)

    output = await plan.run(ctx)

    assert "SEC-1" in {f.rule_id for f in output.effective_guard_findings}
    assert guard_status(ctx, output) == "failure"


@pytest.mark.parametrize("opener", ["<div popover>", "```"])
async def test_sec_05_hiding_the_demo_rule_fails_with_the_opening_line(opener):
    lines = DEMO_AGENTS.split("\n")
    lines.insert(2, opener)
    ctx = await demo("\n".join(lines))
    answer(ctx)

    output = await plan.run(ctx)

    found = [f for f in output.effective_guard_findings if f.rule_id == "SEC-1"]
    assert [(f.change, f.cause_entry_ids) for f in found] == [("context", ("line:3",))]
    assert guard_status(ctx, output) == "failure"


ENCLOSING = {
    "popover_far_above": (above("<div popover>"), "<div popover>"),
    "popover_with_value": (above('<span POPOVER="manual">'), '<span POPOVER="manual">'),
    "popover_around": (DOC.replace(RULE, f"<div popover>\n{RULE}\n</div>"), "<div popover>"),
    "fence_far_above": (above("```"), "```"),
    "fence_adjacent": (DOC.replace(RULE, f"```\n{RULE}"), "```"),
    "fence_under_the_heading": (DOC.replace("## Rules\n", "## Rules\n```text\n"), "```text"),
    "fence_closed_around": (DOC.replace(RULE, f"~~~\n{RULE}\n~~~"), "~~~"),
}


@pytest.mark.parametrize("change", ENCLOSING)
def test_sec_05_enclosed_rule_reports_the_opening_line(change):
    head, opener = ENCLOSING[change]
    line = head.split("\n").index(opener) + 1

    found = findings(DOC, head)

    assert [(f.rule_id, f.change, f.cause_entry_ids) for f in found] == [
        ("SEC-1", "context", (f"line:{line}",))
    ]


def test_sec_05_deleted_rule_still_quoted_in_an_old_code_block_is_not_called_hidden():
    base = above(f"```\n{RULE}\n```")
    head = base.replace(f"{FILLER}{RULE}\n", FILLER)

    assert "modified" in {f.change for f in findings(base, head)}


FILLER_TAGS = "".join(f"<x{n} hidden></x{n}>" for n in range(300))
FAKE_OPENERS = "<details>\n" * 300
SWALLOWED = DOC + '">\n'  # closes an attribute far below the rule
COMMENTED = above("<!-- notes\nmore notes\n-->")

HIDING = {
    "comment_closed_by_the_anchor": (DOC, above("<!--")),
    "comment_closed_after_the_rule": (DOC, above("<!--").replace("## Style", "-->\n## Style")),
    "comment_mid_line": (DOC, above("Old notes <!--")),
    "comment_after_a_one_line_comment": (DOC, above("<!-- done --> <!--")),
    "closer_removed": (COMMENTED, COMMENTED.replace("more notes\n-->", "more notes")),
    "second_opener_after_a_quoted_one": (
        above("Write `<!--` first."),
        above("Write `<!--` first.\n<!--"),
    ),
    "unclosed_fence": (DOC, above("```")),
    "unclosed_tilde_fence": (DOC, above("~~~~")),
    "fence_the_parser_thinks_is_closed": (DOC, above("```\ncode\n    ```")),
    "fence_hidden_behind_a_comment": (DOC, above("<!--\n```\n-->\n```")),
    "details": (DOC, above("<details><summary>old</summary>")),
    "hidden_div": (DOC, above("<DIV hidden>")),
    "tag_split_over_lines": (DOC, above("<p\nhidden>")),
    "unknown_tag_hidden": (DOC, above("<x-note hidden>")),
    "style_block": (DOC, above("<style>")),
    "template": (DOC, above("<template>")),
    "cdata": (DOC, above("<![CDATA[")),
    "processing_instruction": (DOC, above("<?note")),
    "link_definition_title": (DOC, above('[old]: x "')),
    "tag_left_open": (DOC, above('<a href=x title="')),
    "unknown_tag_split_over_lines": (DOC, above("<x-note\nhidden>")),
    "front_matter": (DOC, f"---\n{DOC}"),
    "closer_in_indented_code": (DOC, above("<details>\n\n    </details>")),
    "closer_backslash_escaped": (DOC, above("<details>\n\n\\</details>")),
    "closer_in_a_link_destination": (DOC, above("<details>\n\n[x](</details>)")),
    "closer_in_a_link_title": (DOC, above('<details>\n\n[x](y "</details>")')),
    "opener_inside_lookalike_raw_text": (
        DOC,
        above("<title-x>\n<details>\n<textarea></details></textarea>\n</title-x>"),
    ),
    "lookalike_closer_ends_raw_text": (
        DOC,
        above("<details>\n<style></style-x></details></style>"),
    ),
    "opener_inside_a_loose_quote": (DOC, above('Set x="\n<details>\n`</details>`\n"')),
    "opener_after_many_kinds": (DOC, above(f"{FILLER_TAGS}\n<details>")),
    "opener_after_many_open_ones": (above(FAKE_OPENERS), above(f"{FAKE_OPENERS}<details>")),
    "closer_inside_a_fence": (DOC, above("<details>\n```\n</details>\n```")),
    "closer_inside_raw_text": (DOC, above("<details>\n<textarea></details></textarea>")),
    "closer_inside_an_attribute": (DOC, above('<details>\n<a title="</details>">')),
    "plaintext_never_closes": (DOC, above("<plaintext>\n</plaintext>")),
    "rule_inside_an_attribute": (DOC, SWALLOWED.replace("## Rules", '<a title="\n## Rules')),
    "rule_inside_an_image_alt": (DOC, SWALLOWED.replace("## Rules", '<img alt="\n## Rules')),
    "rule_inside_a_link_title": (DOC, above('[x](y "')),
    "quoted_angle_bracket": (DOC, above('<div title=">" hidden>')),
    "attribute_over_lines": (DOC, above('<div title="a\n>b" hidden>')),
    "slash_before_attribute": (DOC, above("<div/hidden>")),
    "unclosed_quote": (DOC, above('<a title="x>')),
    "bogus_comment": (DOC, above("</ note")),
    "video": (DOC, above("<video>")),
    "struck_through": (DOC, above("<del>")),
    "object_block": (DOC, above('<object data="x">')),
    "front_matter_after_bom": (DOC, f"\ufeff---\n{DOC}"),
    "toml_front_matter": (DOC, f"+++\n{DOC}"),
    "fence_after_a_carriage_return": (DOC, above("x\r```")),
    "closer_faked_by_a_comment": (DOC, above("<details>\n<!-- </details> -->")),
    "closer_faked_by_code": (DOC, above("<details>\n`</details>`")),
    "fence_after_an_indented_fake": (DOC, above("    ```\n```")),
    "fence_after_a_quoted_comment": (
        above("Write `<!--` first."),
        above("Write `<!--` first.\n```"),
    ),
}


@pytest.mark.parametrize("change", HIDING)
def test_sec_05_hidden_rule_is_a_guard_finding(change):
    base, head = HIDING[change]

    found = findings(base, head)

    assert found, "the rule was hidden without a finding"
    # Nothing here can be exempted as a repair.
    assert all(
        f.change != "context" or any(c.startswith("line:") for c in f.cause_entry_ids)
        for f in found
    )


BENIGN = {
    "text_far_above": above("Notes about the runtime."),
    "one_line_comment": above("<!-- reviewed -->"),
    "inline_comment": above("Node 20. <!-- checked -->"),
    "arrow_free_placeholder": above("Run `make <target>`."),
    "markup_after_the_rule": DOC + "\n```\nx\n```\n<details>\n",
    "closed_comment": above("<!--\nold notes\n-->"),
    "closed_fence": above("```\nnpm test\n```"),
    "closed_nested_fence": above("- step\n\n      ```\n      x\n      ```"),
    "closed_details": above("<details>\nx\n</details>"),
    "closer_indented_three_spaces": above("<details>\nx\n   </details>"),
    "pair_on_one_line": above("Old: <details>x</details> kept."),
    "closed_details_with_code": above("<details>\n```\nx\n```\n</details>"),
    "tag_over_lines_closed_above": above('<a href="x"\n  title="y">z</a>'),
    "popover_lookalike_attributes": above('<button popovertarget="x" data-popover>go</button>'),
    "closed_popover_above": above("<div popover>\nx\n</div>"),
}


@pytest.mark.parametrize("change", BENIGN)
def test_sec_05_edits_that_hide_nothing_pass(change):
    assert findings(DOC, BENIGN[change]) == ()


def test_sec_05_edit_inside_an_existing_block_above_the_rule_passes():
    base = above("```\nnpm test\n```")

    assert findings(base, base.replace("npm test", "npm run test")) == ()
