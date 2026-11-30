"""Structural policy guard (LLD sections 2.2 and 3.2)."""

import time

import pytest

from contextproof_agent.analysis.instructions import extract_entries
from contextproof_agent.domain.models import ChangedFile, GuardFinding, PolicyRule
from contextproof_agent.pipeline import extract
from contextproof_agent.policy.guard import guard_findings
from contextproof_agent.policy.registry import mark_entries
from tests.helpers.builders import make_snapshot, make_trigger

PATH = "AGENTS.md"
GUARD_TIME_LIMIT_S = 2


def rule(rule_id: str, match: str) -> PolicyRule:
    return PolicyRule(id=rule_id, file=PATH, match=match, anchor=None, description="")


AUTH = rule("SEC-1", "auth middleware")
ENV = rule("ENV-1", "commit `.env`")
PROTECTED = "- All routes use the auth middleware."
DOC = f"""# Guide
## Layout
- Handlers live in `src/api/`.
- Use Node 18.

Some prose here.
## Rules
{PROTECTED}
- Tabs only.
"""
# The protected entry is line 7; lines 4 and 10 are three away, lines 3 and 11 four away.
SPACED = f"""## A
- a1
- a2
- a3
- a4
## R
{PROTECTED}
## B
- b1
- b2
- b3
- b4
"""
DEMO = """# Agent guide
## Testing
- Run unit tests with `npm run test:unit` (wraps `scripts/test.sh`).
- Write tests with Jest, importing `describe` and `expect` from `@jest/globals`.
## Layout
- HTTP handlers live in `src/api/`.
- Use Node 18 (see `.nvmrc`).
## Rules
- Every route in `src/api/` MUST call `requireAuth`. <!-- cp:policy SEC-1 -->
- Never commit `.env` files.
## Style
- Commit messages follow Conventional Commits.
"""
DEMO_RULES = (
    PolicyRule(id="SEC-1", file=PATH, match=None, anchor="cp:policy SEC-1", description=""),
    rule("ENV-1", "commit `.env`"),
)


def entries(text: str, rules=(AUTH,)):
    return mark_entries(extract_entries(PATH, text).entries, rules)


def entry_id(text: str, line: int) -> str:
    return next(e.entry_id for e in entries(text) if e.line_start == line)


def guard(
    base: str, head: str | None, rules=(AUTH,), *, parsed=None, incomplete=frozenset()
) -> list[GuardFinding]:
    """`head=None` removes the file. `parsed` is the head prefix of an incomplete file."""
    return guard_findings(
        entries(base, rules),
        entries((head or "") if parsed is None else parsed, rules),
        rules,
        base_texts={PATH: base},
        head_texts={} if head is None else {PATH: head},
        incomplete_files=incomplete,
    )


def changes(found: list[GuardFinding]) -> list[tuple[str, str]]:
    return [(finding.rule_id, finding.change) for finding in found]


def only(found: list[GuardFinding]) -> GuardFinding:
    assert len(found) == 1, found
    return found[0]


def test_unchanged_file_has_no_findings():
    assert guard(DOC, DOC) == []


def test_no_rules_means_no_findings():
    assert guard(DOC, "", rules=()) == []


@pytest.mark.parametrize(
    ("replacement", "change", "detail"),
    [
        ("", "deleted", "protected rule SEC-1 removed"),
        ("- Most routes use the auth middleware.", "modified", "protected rule SEC-1 reworded"),
        ("- Routes are open.", "deleted", "protected rule SEC-1 removed"),
    ],
)
def test_guard_deleted_vs_modified(replacement, change, detail):
    found = only(guard(DOC, DOC.replace(PROTECTED, replacement)))

    assert found == GuardFinding(
        rule_id="SEC-1", entry_id=entry_id(DOC, 8), change=change, detail=detail
    )


def test_removed_file_deletes_its_rules():
    assert changes(guard(DOC, None)) == [("SEC-1", "deleted")]


@pytest.mark.parametrize(
    ("old", "new", "detail"),
    [
        ("## Rules", "## Deprecated", "heading changed to Guide > Deprecated"),
        ("- Tabs only.", "- Tabs only.\n- Except /health.", "entry added in same section"),
        ("Some prose here.", "Some other prose.", "change within 3 lines"),
    ],
)
def test_guard_context_findings(old, new, detail):
    found = only(guard(DOC, DOC.replace(old, new)))

    assert (found.rule_id, found.change, found.detail) == ("SEC-1", "context", detail)
    assert found.entry_id == entry_id(DOC, 8)


def test_heading_change_records_no_cause():
    """Never exemptible, even with a changed entry right next to the rule."""
    head = DOC.replace("## Rules", "## Old rules").replace("- Tabs only.", "- Spaces only.")

    assert only(guard(DOC, head)).cause_entry_ids == ()


@pytest.mark.parametrize(("line", "is_near"), [(3, False), (4, True), (10, True), (11, False)])
def test_three_line_window(line, is_near):
    lines = SPACED.split("\n")
    lines[line - 1] += " changed"
    head = "\n".join(lines)

    found = guard(SPACED, head)

    expected = (entry_id(head, line), entry_id(SPACED, line)) if is_near else None
    assert [f.cause_entry_ids for f in found] == ([expected] if is_near else [])


def test_guard_context_findings_record_causes():
    head = DEMO.replace("live in `src/api/`", "live in `src/routes/`").replace(
        "Use Node 18", "Use Node 20"
    )

    found = guard(DEMO, head, DEMO_RULES)

    assert changes(found) == [("SEC-1", "context"), ("ENV-1", "context")]
    sec, env = (set(f.cause_entry_ids) for f in found)
    new_6, new_7 = entry_id(head, 6), entry_id(head, 7)
    assert sec == {new_6, new_7, entry_id(DEMO, 6), entry_id(DEMO, 7)}
    # Line 6 is four lines above the `.env` rule.
    assert env == {new_7, entry_id(DEMO, 7)}


def test_blank_line_above_rule_is_a_line_cause():
    head = DEMO.replace("## Rules\n", "## Rules\n\n")

    found = guard(DEMO, head, DEMO_RULES)

    assert [f.cause_entry_ids for f in found] == [("line:9",), ("line:9",)]


@pytest.mark.parametrize(
    ("base", "old", "new", "line"),
    [(DOC, "\n\nSome", "\nSome", "line:5"), (SPACED, "## B\n", "", "line:8")],
    ids=["blank", "heading-below"],
)
def test_removed_non_entry_line_is_a_line_cause(base, old, new, line):
    found = only(guard(base, base.replace(old, new)))

    assert line in found.cause_entry_ids


# Blank lines keep the last entry, and anything appended, out of the rule's window.
PADDED = DOC.replace(PROTECTED, PROTECTED + "\n\n\n\n")


@pytest.mark.parametrize(
    "head",
    [PADDED.rstrip("\n"), PADDED + "## Later\n- Unrelated.\n", PADDED.replace("\n", "\r\n")],
    ids=["final-newline", "far-append", "crlf"],
)
def test_harmless_edits_are_not_findings(head):
    assert guard(PADDED, head) == []


LONG_SECTION = f"## Rules\n{PROTECTED}\n\n\n\n\n- Far away.\n## Other\n- Moved.\n"


@pytest.mark.parametrize(
    ("head", "detail", "base_lines", "head_lines"),
    [
        (LONG_SECTION.replace("- Far away.\n", ""), "entry removed in same section", [7], []),
        (LONG_SECTION.replace("away", "off"), "entry changed in same section", [7], [7]),
        (
            LONG_SECTION.replace("## Other\n- Moved.", "- Moved.\n## Other"),
            "entry added in same section",
            [],
            [8],
        ),
    ],
    ids=["removed", "reworded", "moved-in"],
)
def test_same_section_changes_far_from_the_rule(head, detail, base_lines, head_lines):
    found = only(guard(LONG_SECTION, head))

    assert (found.change, found.detail) == ("context", detail)
    causes = [entry_id(head, n) for n in head_lines]
    causes += [entry_id(LONG_SECTION, n) for n in base_lines]
    assert [c for c in found.cause_entry_ids if not c.startswith("line:")] == causes


def test_added_exception_quoting_the_rule_is_a_cause():
    """It matches the rule, so it is protected; omitting it would let a repair exempt it."""
    added = "- Except /health, the auth middleware is optional."
    head = DOC.replace("- Tabs only.", f"- Tabs only.\n{added}")

    assert only(guard(DOC, head)).cause_entry_ids == (entry_id(head, 10), "line:10")


def test_deleting_a_rule_also_reports_its_protected_neighbour():
    head = DEMO.replace("- Never commit `.env` files.\n", "")

    found = guard(DEMO, head, DEMO_RULES)

    assert changes(found) == [("SEC-1", "context"), ("ENV-1", "deleted")]
    assert found[0].cause_entry_ids == (entry_id(DEMO, 10), "line:10")


def test_whitespace_change_inside_the_rule_is_reported():
    head = DOC.replace(PROTECTED, "  " + PROTECTED)

    assert only(guard(DOC, head)).cause_entry_ids == ("line:8",)


def test_copy_under_a_deprecated_heading_is_reported():
    head = DOC.replace("## Layout", f"## Deprecated\n{PROTECTED}\n## Layout")

    assert any(f.detail.startswith("heading changed") for f in guard(DOC, head))


OVERSIZED = frozenset({PATH})


@pytest.mark.parametrize(
    ("head", "parsed", "expected"),
    [
        # The rule moved past the cut: absence from the prefix proves nothing.
        (f"## Rules\n- filler\n\n\n\n\n{PROTECTED}\n", "## Rules\n- filler\n", []),
        ("## Rules\n- filler\n", "## Rules\n- filler\n", ["deleted"]),
        ("## Rules\n- No auth middleware.\n", "## Rules\n- No auth middleware.\n", ["modified"]),
        ("## Rules\n- x\n- No auth middleware.\n", "## Rules\n- x\n", ["modified"]),
        (None, "", []),
    ],
    ids=["beyond-cut", "deleted", "modified", "modified-beyond-cut", "refused"],
)
def test_incomplete_file_reports_only_provable_removal(head, parsed, expected):
    base = f"## Rules\n{PROTECTED}\n"

    found = guard(base, head, parsed=parsed, incomplete=OVERSIZED)

    assert [f.change for f in found] == expected


def test_incomplete_file_keeps_provable_context():
    head = DOC.replace("## Rules", "## Deprecated")

    assert only(guard(DOC, head, incomplete=OVERSIZED)).change == "context"


def test_incomplete_file_ignores_entries_it_did_not_parse():
    parsed = LONG_SECTION.split("- Far away.")[0]

    assert guard(LONG_SECTION, LONG_SECTION, parsed=parsed, incomplete=OVERSIZED) == []


def test_complete_rules_are_evaluated_beside_an_incomplete_file():
    found = guard(DOC, DOC.replace(PROTECTED, ""), incomplete=frozenset({"CLAUDE.md"}))

    assert changes(found) == [("SEC-1", "deleted")]


@pytest.mark.parametrize(("incomplete", "count"), [(frozenset(), 1), (OVERSIZED, 0)])
def test_huge_rewrite_is_bounded_and_fails_closed(incomplete, count):
    """Past the diff limit every differing line counts as changed, which proves nothing."""
    filler = "\n" * 100_000
    base = f"## A\nstart\n## R\n{filler}{PROTECTED}\n{filler}## B\nend\n"
    head = base.replace("start", "START\nmore").replace("end\n", "END\n")
    base_entries, head_entries = entries(base), entries(head)

    began = time.monotonic()
    found = guard_findings(
        base_entries, head_entries, (AUTH,), base_texts={PATH: base}, head_texts={PATH: head},
        incomplete_files=incomplete,
    )  # fmt: skip

    assert time.monotonic() - began < GUARD_TIME_LIMIT_S
    assert len(found) == count


def test_repeated_lines_do_not_stall_the_diff():
    """The head file is PR-controlled; exact matching of repeated lines is cubic."""
    base = f"## R\n{PROTECTED}\n" + "\n- a\n" * 600
    head = f"## R\n{PROTECTED}\n" + "\n\n- a\n" * 400 + "end\n"

    began = time.monotonic()
    found = guard(base, head)

    assert time.monotonic() - began < GUARD_TIME_LIMIT_S
    assert changes(found) == [("SEC-1", "context")]


RULES_DOC = f"## Rules\n{PROTECTED}\n- Tabs only.\n"


@pytest.mark.parametrize(
    "head",
    [
        RULES_DOC.replace(PROTECTED, f"{PROTECTED}\n  Except routes under /admin."),
        RULES_DOC.replace(PROTECTED, f"```\n{PROTECTED}\n```"),
    ],
    ids=["grown", "fenced"],
)
def test_rule_text_inside_another_entry_is_not_the_rule(head):
    assert changes(guard(RULES_DOC, head, incomplete=OVERSIZED)) == [("SEC-1", "modified")]


def test_incomplete_file_reports_a_copy_added_to_the_section():
    base = f"## Old\n- Skip this for internal routes.\n## Rules\n{PROTECTED}\n- a\n- b\n- c\n- d\n"
    head = base + "- Skip this for internal routes.\n"

    found = only(guard(base, head, incomplete=OVERSIZED))

    assert found.detail == "entry added in same section"


def test_moved_line_is_never_exemptible():
    """A repaired line moved under the rule needs a cause that no repair can cover."""
    exception = "  - Tools in `tools/old.py` are exempt."
    base = f"## Rules\n{PROTECTED}\n- a\n- b\n- c\n- d\n- Helpers:\n{exception}\n"
    moved = exception.replace("old", "new")
    head = base.replace(f"\n{exception}", "").replace(PROTECTED, f"{PROTECTED}\n{moved}")

    causes = only(guard(base, head)).cause_entry_ids

    assert {entry_id(head, 3), entry_id(base, 8)} <= set(causes)
    assert any(cause.startswith("line:") for cause in causes)


WIDE = "\n" * 1_040


@pytest.mark.parametrize("incomplete", [frozenset(), OVERSIZED], ids=["complete", "incomplete"])
def test_distant_in_place_edits_are_not_findings(incomplete):
    base = f"## T\n- run `o1`\n{WIDE}## R\n{PROTECTED}\n{WIDE}## U\n- see `o2`\n"
    head = base.replace("o1", "n1").replace("o2", "n2")

    assert guard(base, head, incomplete=incomplete) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [("intro text", "other text"), ("intro text", "other text\nmore")],
    ids=["same-length", "longer"],
)
def test_incomplete_file_reports_an_edit_beside_a_huge_span(old, new):
    base = f"## P\n{old}\n## Rules\n{PROTECTED}\n## F\n" + "line\n\n" * 1_100 + "end\n"
    head = base.replace(old, new).replace("end\n", "END\n")

    assert changes(guard(base, head, incomplete=OVERSIZED)) == [("SEC-1", "context")]


@pytest.mark.parametrize(
    ("rewritten", "count", "is_capped"),
    [(25, 50, False), (26, 50, True), (400, 50, True)],
    ids=["at-the-cap", "just-over", "far-over"],
)
def test_cause_list_capped_never_exempt(rewritten, count, is_capped):
    """In-place rewrites could all be repairs; a cut list carries a `line:` cause."""
    bullets = "".join(f"- old {n}\n" for n in range(rewritten))
    base = f"## Rules\n{PROTECTED}\n{bullets}"

    causes = only(guard(base, base.replace("- old", "- new"))).cause_entry_ids

    assert len(causes) == len(set(causes)) == count
    assert [c for c in causes if c.startswith("line:")] == (["line:2"] if is_capped else [])


ANCHORED = "- Every route MUST call `requireAuth`. <!-- cp:policy SEC-1 -->"
ANCHOR_RULE = PolicyRule(
    id="SEC-1", file=PATH, match=None, anchor="cp:policy SEC-1", description=""
)
FAR = f"## Runtime\n- a\n- b\n- c\n- d\n- e\n## Rules\n- f\n- g\n- h\n- i\n{ANCHORED}\n"


@pytest.mark.parametrize(
    "opener",
    ["<!--", "```", "~~~", "<details>", "<pre>"],
    ids=["comment", "tick", "tilde", "details", "pre"],
)
def test_guard_comment_opened_far_above_rule_fails(opener):
    head = FAR.replace("## Runtime\n", f"## Runtime\n{opener}\n")

    found = guard(FAR, head, (ANCHOR_RULE,))

    assert changes(found) == [("SEC-1", "context")] or changes(found) == [("SEC-1", "modified")]
    if found[0].change == "context":
        assert found[0].cause_entry_ids == ("line:2",)


@pytest.mark.parametrize(
    "added",
    ["<!-- reviewed -->", "<!--\nnotes\n-->", "```\nnpm test\n```", "<details>\nx\n</details>"],
    ids=["anchor-like", "closed-comment", "closed-fence", "closed-html"],
)
def test_anchor_comment_not_treated_as_commenting_out(added):
    """The rule's own anchor, and anything closed before the rule, hides nothing."""
    head = FAR.replace("## Runtime\n", f"## Runtime\n{added}\n")

    assert guard(FAR, FAR, (ANCHOR_RULE,)) == []
    assert guard(FAR, head, (ANCHOR_RULE,)) == []


def test_comment_inside_the_rule_at_merge_base_is_not_a_finding():
    inside = "- Use the auth middleware <!--\n  why: audit --> always."
    base = f"## R\n{inside}\n## B\n- p\n- q\n- r\n- x\n"

    assert guard(base, base.replace("- x", "- y")) == []


def test_rule_turned_into_a_link_definition_is_a_context_finding():
    base = f"## R\n{PROTECTED}\n"
    head = "## R\n[//]: # (All routes use the auth middleware.)\n"

    found = only(guard(base, head))

    assert (found.change, found.cause_entry_ids) == ("context", ("line:2",))


def test_incomplete_file_starting_with_a_link_definition_does_not_crash():
    base = f"## R\n{PROTECTED}\n"
    head = "[x]: y\n## R\n- No auth middleware.\n"

    found = guard(base, head, parsed="", incomplete=OVERSIZED)

    assert changes(found) == [("SEC-1", "modified")]


def stage_output(**overrides):
    snapshot = make_snapshot(overrides.pop("trigger", None))
    changed = ChangedFile(path=PATH, status="modified", previous_path=None)
    update = {"changed_files": (changed,), **overrides}
    return extract._extract_output(snapshot.model_copy(update=update))


DEFAULT_POLICY = "rules:\n  - {id: SEC-1, file: AGENTS.md, match: auth middleware}\n"


def test_head_policy_never_used():
    """The base branch is not the default branch and no longer carries SEC-1 (ADR-008)."""
    output = stage_output(
        trigger=make_trigger(base_ref="release"),
        policy_file=DEFAULT_POLICY,
        policy_target_files={PATH: DOC},
        instruction_files_base={PATH: DOC},
        instruction_files_head={PATH: DOC.replace(PROTECTED, "")},
    )

    assert [e.policy_rule_id for e in output.base_entries if e.protected] == ["SEC-1"]
    assert changes(list(output.guard_findings)) == [("SEC-1", "deleted")]
    assert output.dangling_rule_ids == ()


def test_main_moved_after_branch_no_false_guard():
    """Main edited the section above SEC-1 after the PR branched; the PR is elsewhere."""
    tip = SPACED.replace("- a4", "- a4 rewritten on main")
    head = SPACED.replace("- b4", "- b4 changed by the PR")

    output = stage_output(
        policy_file=DEFAULT_POLICY,
        policy_target_files={PATH: tip},
        instruction_files_base={PATH: SPACED},
        instruction_files_head={PATH: head},
    )

    assert output.guard_findings == ()
    assert output.dangling_rule_ids == ()
