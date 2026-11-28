"""Instruction discovery and entry extraction (LLD sections 2 and 3.1)."""

import hashlib
import random
import time
from pathlib import Path

import pytest

from contextproof_agent.analysis import instructions
from contextproof_agent.analysis.instructions import (
    discover_instruction_files,
    extract_entries,
    is_normative,
    mark_edited_in_pr,
    new_head_entries,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "instructions"
TIME_LIMIT_S = 10.0
SIZE_CAP_BYTES = 200 * 1024
MAX_ENTRY_CHARS = 2000
MAX_ENTRIES_PER_FILE = 2000


def read_fixture(name: str) -> str:
    return (FIXTURES / name).read_bytes().decode()


def entry_id(path: str, normalized: str) -> str:
    return "ent_" + hashlib.sha256(f"{path}\n{normalized}".encode()).hexdigest()[:12]


def shapes(text: str) -> list[tuple]:
    entries = extract_entries("AGENTS.md", text).entries
    return [(e.kind, e.line_start, e.line_end, e.heading_path) for e in entries]


def assert_well_formed(text: str) -> None:
    """Entries are verbatim line blocks: ordered, disjoint, uniquely identified."""
    result = extract_entries("AGENTS.md", text)
    lines = text.replace("\r\n", "\n").split("\n")
    previous_end = 0
    for entry in result.entries:
        assert previous_end < entry.line_start <= entry.line_end <= len(lines)
        assert entry.text == "\n".join(lines[entry.line_start - 1 : entry.line_end])
        assert entry.text.strip()
        assert len(entry.text) <= MAX_ENTRY_CHARS
        previous_end = entry.line_end
    assert len({e.entry_id for e in result.entries}) == len(result.entries)
    result.model_dump_json()


def test_discovery_rules():
    paths = [
        "AGENTS.md",
        "docs/CLAUDE.md",
        "node_modules/x/AGENTS.md",
        ".github/copilot-instructions.md",
        "agents.md",
    ]
    assert discover_instruction_files(paths) == [
        ".github/copilot-instructions.md",
        "AGENTS.md",
        "docs/CLAUDE.md",
    ]


@pytest.mark.parametrize(
    "path",
    [
        "vendor/AGENTS.md",
        "a/third_party/b/CLAUDE.md",
        ".git/AGENTS.md",
        "web/node_modules/AGENTS.md",
        "docs/.github/copilot-instructions.md",
        "copilot-instructions.md",
        "CLAUDE.md.bak",
        "MYAGENTS.md",
        "AGENTS.md/readme.txt",
        "../../etc/passwd",
        "",
    ],
)
def test_discovery_ignores_other_paths(path):
    assert discover_instruction_files([path]) == []


def test_discovery_matches_directory_names_exactly():
    paths = ["vendored/AGENTS.md", "my_vendor/CLAUDE.md"]
    assert discover_instruction_files(paths) == sorted(paths)


def test_discovery_caps_at_20():
    paths = [f"pkg{index:02d}/AGENTS.md" for index in range(30)]
    assert discover_instruction_files(list(reversed(paths)) + paths) == paths[:20]


def test_bullet_entry_heading_and_lines():
    (entry,) = extract_entries("AGENTS.md", "## Testing\n- Run `npm test`\n").entries
    assert entry.kind == "bullet"
    assert entry.heading_path == ("Testing",)
    assert (entry.line_start, entry.line_end) == (2, 2)
    assert entry.text == "- Run `npm test`"
    assert entry.entry_id == entry_id("AGENTS.md", "- Run `npm test`")
    assert entry.file == "AGENTS.md"
    assert (entry.protected, entry.policy_rule_id, entry.edited_in_pr) == (False, None, False)


def test_simple_fixture_entries():
    assert shapes(read_fixture("simple.md")) == [
        ("paragraph", 3, 3, ("Project guide",)),
        ("bullet", 7, 7, ("Project guide", "Testing")),
        ("bullet", 8, 8, ("Project guide", "Testing")),
        ("code_block", 12, 14, ("Project guide", "Build")),
    ]


def test_heading_path_pops_deeper_levels():
    text = "# A\n## B\n### C\none\n\n## D\ntwo\n\n# E\nthree\n"
    assert [s[3] for s in shapes(text)] == [("A", "B", "C"), ("A", "D"), ("E",)]


def test_setext_heading_and_hashtag_are_paragraphs():
    assert shapes("Title\n=====\n\n#nospace\n\n####### seven\n") == [
        ("paragraph", 1, 2, ()),
        ("paragraph", 4, 4, ()),
        ("paragraph", 6, 6, ()),
    ]


def test_nested_bullets_and_continuation():
    assert [s[:3] for s in shapes(read_fixture("nested_bullets.md"))] == [
        ("bullet", 3, 4),
        ("bullet", 5, 5),
        ("bullet", 6, 6),
        ("bullet", 7, 7),
        ("bullet", 8, 8),
    ]


def test_unindented_line_after_bullet_is_a_paragraph():
    assert [s[:3] for s in shapes("- item\nnot indented\n\n  indented alone\n")] == [
        ("bullet", 1, 1),
        ("paragraph", 2, 2),
        ("paragraph", 4, 4),
    ]


def test_table_is_one_paragraph():
    assert shapes(read_fixture("table.md")) == [("paragraph", 3, 6, ("Commands",))]


def test_fence_contains_bullets():
    assert shapes(read_fixture("fence_with_bullets.md")) == [
        ("code_block", 3, 6, ("Examples",)),
        ("code_block", 8, 11, ("Examples",)),
        ("bullet", 13, 13, ("Examples",)),
    ]


def test_inline_triple_backticks_do_not_open_a_fence():
    text = "``` npm test ``` runs the suite.\n\n- Still a bullet.\n"
    assert [s[0] for s in shapes(text)] == ["paragraph", "bullet"]


def test_fence_opened_on_a_bullet_line_closes_normally():
    text = "- ```sh\n  make test\n  ```\n\n- Next rule.\n"
    assert [s[:3] for s in shapes(text)] == [("code_block", 1, 3), ("bullet", 5, 5)]


def test_unterminated_fence_no_crash():
    assert shapes(read_fixture("unterminated_fence.md")) == [("code_block", 3, 5, ("Broken",))]


@pytest.mark.parametrize("text", ["", "\n", "   \n\t\n", "# Only a heading\n", "\ufeff"])
def test_empty_file_no_entries(text):
    result = extract_entries("AGENTS.md", text)
    assert (result.entries, result.truncated, result.too_long) == ((), False, ())


def test_byte_order_mark_does_not_hide_the_first_heading():
    assert shapes("\ufeff# Rules\n- Run tests.\n") == [("bullet", 2, 2, ("Rules",))]


def test_html_comment_is_kept_in_entry_text():
    (entry,) = extract_entries("AGENTS.md", "- Keep keys safe. <!-- sec-1 -->\n").entries
    assert "<!-- sec-1 -->" in entry.text


def test_unicode_fixture():
    entries = extract_entries("AGENTS.md", read_fixture("unicode.md")).entries
    assert [e.heading_path for e in entries] == [("Überblick",)] * 2
    assert entries[1].text == "- テストを実行する。"


def test_binary_looking_text_never_raises():
    raw = "\x00\x01 PNG \udcff\ud800\n\n```\x00\n- \x0c\u2028x\n"
    result = extract_entries("AGENTS.md", raw)
    assert [e.kind for e in result.entries] == ["paragraph", "code_block"]
    assert "PNG ??" in result.entries[0].text
    result.model_dump_json()


def test_unicode_line_separators_do_not_shift_line_numbers():
    assert [s[1:3] for s in shapes("a\u2028b\x0cc\n\n- d\n")] == [(1, 1), (3, 3)]


def test_crlf_line_numbers():
    raw = read_fixture("crlf.md")
    assert "\r\n" in raw
    assert [s[:3] for s in shapes(raw)] == [("bullet", 3, 4), ("paragraph", 6, 6)]
    result = extract_entries("AGENTS.md", raw)
    assert all("\r" not in e.text for e in result.entries)
    assert result == extract_entries("AGENTS.md", raw.replace("\r\n", "\n"))


def test_id_stable_under_whitespace_and_moves():
    before = extract_entries("AGENTS.md", "## Testing\n- Run `npm test` now\n").entries
    after = extract_entries(
        "AGENTS.md", "intro\n\n## Other\n\n\n-   Run  `npm test`\n    now   \n"
    ).entries
    assert after[-1].entry_id == before[0].entry_id
    assert after[-1].line_start != before[0].line_start
    other_file = extract_entries("CLAUDE.md", "- Run `npm test` now\n").entries
    assert other_file[0].entry_id != before[0].entry_id


def test_duplicate_text_suffixing():
    entries = extract_entries("AGENTS.md", read_fixture("duplicate_text.md")).entries
    base = "- Run the linter."
    assert [e.entry_id for e in entries] == [
        entry_id("AGENTS.md", base),
        entry_id("AGENTS.md", f"{base}#1"),
        entry_id("AGENTS.md", f"{base}#2"),
    ]


def test_text_that_imitates_a_duplicate_suffix_keeps_ids_unique():
    text = "- same#1\n- same\n- same\n- same#1\n"
    assert_well_formed(text)
    assert len(extract_entries("AGENTS.md", text).entries) == 4


def test_long_paragraph_reported_not_evaluated():
    result = extract_entries("AGENTS.md", read_fixture("long_paragraph.md"))
    assert [e.text for e in result.entries] == ["- Short bullet."]
    assert result.too_long == ("AGENTS.md:3-3",)


def test_entry_length_boundary():
    fits = extract_entries("AGENTS.md", "x" * MAX_ENTRY_CHARS)
    over = extract_entries("AGENTS.md", "x" * (MAX_ENTRY_CHARS + 1))
    assert (len(fits.entries), fits.too_long) == (1, ())
    assert (over.entries, over.too_long) == ((), ("AGENTS.md:1-1",))


def test_oversized_file_truncated_and_flagged():
    line = "- rule\n"
    kept = SIZE_CAP_BYTES // len(line)
    result = extract_entries("AGENTS.md", line * (kept + 500))
    assert result.truncated is True
    assert result.entries[-1].line_start <= kept + 1


@pytest.mark.parametrize("bytes_left", [5, 4])  # the cut falls after, then inside, the last \u00e9
def test_size_cap_counts_bytes_and_splits_no_character(bytes_left):
    padding = "\n" * (SIZE_CAP_BYTES - bytes_left)
    result = extract_entries("AGENTS.md", f"{padding}x\n\n\u00e9\u00e9")
    assert result.truncated is True
    assert [e.text for e in result.entries] == ["x"]


@pytest.mark.parametrize(
    ("before_cut", "after_cut", "expected"),
    [
        ("- done\n- cut", " short\n", ["- done"]),
        ("- done\n\ncut in", " half\n", ["- done"]),
        ("- may continue\n", "  more\n", []),
        ("may continue\n", "more\n", []),
        ("- may continue\n  ", "more\n", []),
        ("- done\n\n", "next\n", ["- done"]),
        ("```\ndone\n```\n", "next\n", ["```\ndone\n```"]),
        ("```\ndone\n```", " not a closing line\n", []),
        ("- done\n```\nopen\n\n", "```\n", ["- done"]),
        ("- done\n```\nopen\n", "```\n", ["- done"]),
        # A cut backtick fence may turn out to be inline code that continues the entry.
        ("may continue\n```x", "`y\n", []),
        ("- may continue\n  ```x", "`y\n", []),
    ],
)
def test_truncation_discards_only_entries_the_cut_may_have_split(before_cut, after_cut, expected):
    padding = "\n" * (SIZE_CAP_BYTES - len(before_cut))
    result = extract_entries("AGENTS.md", padding + before_cut + after_cut)
    assert result.truncated is True
    assert [e.text for e in result.entries] == expected


def test_truncated_entries_always_match_the_full_parse(monkeypatch):
    """At every cut point, a returned entry is exactly what the whole file would give."""
    fragments = [
        "", "  ", "# H", "- item", "  - nested", "    continued", "text", "1. one", "```",
        "~~~", "```py", "```x`y", "  ```x`y", "- ```", "``` a ` b", "> quote", "#tag",
    ]  # fmt: skip
    chooser = random.Random(2026)
    for _ in range(250):
        text = chooser.choice(["\n", "\r\n"]).join(chooser.choices(fragments, k=8))
        monkeypatch.undo()
        whole = [e.model_dump() for e in extract_entries("AGENTS.md", text).entries]
        for cut in range(1, len(text)):
            monkeypatch.setattr(instructions, "MAX_FILE_BYTES", cut)
            for entry in extract_entries("AGENTS.md", text).entries:
                assert entry.model_dump() in whole, (text, cut)


def test_untruncated_file_keeps_its_last_entry():
    assert [e.text for e in extract_entries("AGENTS.md", "- last").entries] == ["- last"]


def test_file_at_size_cap_is_not_flagged():
    assert extract_entries("AGENTS.md", "a" * SIZE_CAP_BYTES).truncated is False


@pytest.mark.parametrize(
    "unit",
    ["a", " ", "`", "~", "#", "- ", "1", "<!--", "```a`"],
)
def test_large_single_line_bounded(unit):
    text = (unit * SIZE_CAP_BYTES)[:SIZE_CAP_BYTES]
    started = time.monotonic()
    extract_entries("AGENTS.md", text)
    assert time.monotonic() - started < TIME_LIMIT_S


@pytest.mark.parametrize("unit", ["- a\n", "# h\n", "```\n", "a\n\n", "- same#1\n- same\n"])
def test_many_short_lines_bounded(unit):
    text = unit * (SIZE_CAP_BYTES // len(unit))
    started = time.monotonic()
    extract_entries("AGENTS.md", text)
    assert time.monotonic() - started < TIME_LIMIT_S


def test_random_markdown_stays_well_formed():
    fragments = [
        "", "  ", "# H", "### Deep", "- item", "  - nested", "    continued", "text",
        "1. one", "```", "```py", "~~~", "| a | b |", "<!-- x -->", "* * *", "\ttab",
        "#", "-", "> quote", "- ```", "x" * 2100,
    ]  # fmt: skip
    chooser = random.Random(2026)
    for _ in range(400):
        lines = chooser.choices(fragments, k=chooser.randint(0, 25))
        assert_well_formed(chooser.choice(["\n", "\r\n"]).join(lines))


@pytest.mark.parametrize(
    "text",
    [
        "You MUST sign commits.",
        "Clients SHALL NOT retry.",
        "This step is REQUIRED.",
        "DON'T edit generated files.",
        "never push to main",
        "Always run tests",
        "You must not log tokens",
        "Do not skip tests.",
        "Direct database access is Forbidden",
        "Force pushes are not allowed",
        "A review is required to merge",
        "Only use the shared client",
        "no direct writes",
    ],
)
def test_normative_detection(text):
    assert is_normative(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Run tests with `npm test`.",
        "You must restart the server.",
        "This is required.",
        "Nevertheless, the build passes.",
        "MUSTARD and ALWAYSON are product names.",
    ],
)
def test_non_normative_text(text):
    assert is_normative(text) is False


def test_extracted_entries_carry_normative_flag():
    entries = extract_entries("AGENTS.md", read_fixture("simple.md")).entries
    assert [e.normative for e in entries] == [False, False, True, False]


def entries_of(files: dict[str, str]) -> list:
    return [e for path, text in files.items() for e in extract_entries(path, text).entries]


def test_edited_in_pr_marked():
    base = entries_of({"AGENTS.md": "- keep\n- old wording\n", "CLAUDE.md": "- gone\n"})
    head = entries_of({"AGENTS.md": "- keep\n- new wording\n"})
    marked = mark_edited_in_pr(base, head, {"AGENTS.md"})
    assert [(e.text, e.edited_in_pr) for e in marked] == [
        ("- keep", False),
        ("- old wording", True),
        ("- gone", False),
    ]
    assert [e.text for e in new_head_entries(base, head, {"AGENTS.md"})] == ["- new wording"]
    assert [e.edited_in_pr for e in base] == [False, False, False]


def test_removed_file_marks_all_its_base_entries():
    base = entries_of({"CLAUDE.md": "- one\n- two\n"})
    assert [e.edited_in_pr for e in mark_edited_in_pr(base, [], {"CLAUDE.md"})] == [True, True]


def test_unmodified_file_has_no_new_head_entries():
    head = entries_of({"AGENTS.md": "- only at head\n"})
    assert new_head_entries([], head, set()) == []


def test_moved_entry_is_neither_edited_nor_new():
    base = entries_of({"AGENTS.md": "## A\n- rule\n"})
    head = entries_of({"AGENTS.md": "## B\n\n\n- rule\n"})
    assert mark_edited_in_pr(base, head, {"AGENTS.md"})[0].edited_in_pr is False
    assert new_head_entries(base, head, {"AGENTS.md"}) == []


@pytest.mark.parametrize(
    "text",
    [
        "You must\nnot push to main.",
        "Commits MUST\n  NOT be amended.",
        "Do\n  not skip tests.",
        "This is not\t\tallowed.",
        "Never mind the gap; only\r\nuse the shared client.",
        "Don\u2019t edit generated files.",
        "DON\u2019T edit generated files.",
        "don\u2018t commit secrets",
        "Mark it \u201crequired\u00a0to\u201d review.",
    ],
)
def test_normative_wrapped_and_curly_phrases(text):
    assert is_normative(text) is True


def test_normalisation_changes_neither_entry_text_nor_id():
    (entry,) = extract_entries("AGENTS.md", "- Don\u2019t\n  push.\n").entries
    assert entry.normative is True
    assert entry.text == "- Don\u2019t\n  push."
    assert entry.entry_id == entry_id("AGENTS.md", "- Don\u2019t push.")


def test_entry_limit_boundary():
    at_limit = extract_entries("AGENTS.md", "- a\n" * MAX_ENTRIES_PER_FILE)
    over = extract_entries("AGENTS.md", "- a\n" * (MAX_ENTRIES_PER_FILE + 1))
    assert (len(at_limit.entries), at_limit.truncated) == (MAX_ENTRIES_PER_FILE, False)
    assert (len(over.entries), over.truncated) == (MAX_ENTRIES_PER_FILE, True)
    assert over.entries == at_limit.entries


def test_scanning_stops_at_the_entry_limit():
    text = "- a\n" * MAX_ENTRIES_PER_FILE + "\n" + "x" * (MAX_ENTRY_CHARS + 1)
    result = extract_entries("AGENTS.md", text)
    assert (result.truncated, result.too_long) == (True, ())
