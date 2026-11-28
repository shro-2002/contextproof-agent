"""code_span: inert rendering of untrusted fragments (LLD section 9; REG SECF-07)."""

import re
import unicodedata

import pytest

from contextproof_agent.security.outbound import code_span

NASTY = [
    "a`b``c",
    "@alice",
    "@org/team",
    "#1",
    "org/repo#1",
    "https://github.com/octocat/repo/issues/1",
    "![i](u)",
    "<img src=x>",
    "a|b`c@d.sh",
    "`",
    "``",
    "```",
    "`leading",
    "trailing`",
    "x ``` y",
    "``` fenced",
    "a\u202eb",
    "line1\nline2",
    "back\\slash\\",
    "a\\|b",
    "   ",
    "<!-- contextproof:summary -->",
    "x" + "`" * 40,
    "`" * 200 + " @alice",
]


def backtick_runs(text: str) -> list[int]:
    return [len(run) for run in re.findall(r"`+", text)]


def span_content(rendered: str) -> str:
    """Parse as CommonMark would: the first run of equal length after the opener closes."""
    fence = len(rendered) - len(rendered.lstrip("`"))
    assert fence >= 1
    closer = re.search(rf"(?<!`)`{{{fence}}}(?!`)", rendered[fence:])
    assert closer, "no closing fence"
    assert fence + closer.end() == len(rendered), "text escapes the code span"
    content = rendered[fence:-fence]
    padded = content.startswith(" ") and content.endswith(" ") and content.strip(" ") != ""
    return content[1:-1] if padded else content


@pytest.mark.parametrize("text", NASTY)
def test_always_one_inert_code_span(text):
    rendered = code_span(text)
    content = span_content(rendered)
    assert "\n" not in rendered
    fence = len(rendered) - len(rendered.lstrip("`"))
    assert fence > max(backtick_runs(content), default=0)
    assert all(ch.isprintable() for ch in rendered)
    assert re.search(r"(?<!\\)\|", rendered) is None


def test_code_span_fence_longer_than_content():
    assert code_span("a`b``c") == "```a`b``c```"
    assert code_span("a`b``c ") == "```a`b``c ```"
    assert code_span("plain") == "`plain`"


@pytest.mark.parametrize(
    "text", ["@alice", "org/repo#1", "![i](u)", "<img src=x>", "https://e.invalid/a.png"]
)
def test_markdown_and_references_kept_literal(text):
    assert code_span(text) == f"`{text}`"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("`a", "`` `a ``"), ("a`", "`` a` ``"), ("`", "`` ` ``"), ("``x``", "``` ``x`` ```")],
)
def test_padding_when_text_touches_the_fence(text, expected):
    assert code_span(text) == expected
    assert span_content(expected) == text


def test_code_span_non_printable_replaced():
    assert code_span("a\u202eb") == "`a?b`"
    assert code_span("a\x00b\x1bc\x7fd") == "`a?b?c?d`"
    assert code_span("a\u2028b\u2029c\x85d\x0be\x0cf") == "`a?b?c?d?e?f`"
    assert code_span("a\u00a0b\ud800c\ue000d") == "`a?b?c?d`"


@pytest.mark.parametrize("codepoint", [0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD, 0xE0041])
def test_format_characters_replaced_never_kept(codepoint):
    assert unicodedata.category(chr(codepoint)) == "Cf"
    assert code_span(f"@{chr(codepoint)}user") == "`@?user`"


def test_every_format_character_replaced():
    formats = [chr(i) for i in range(0x110000) if unicodedata.category(chr(i)) == "Cf"]
    assert code_span("".join(formats)) == "`" + "?" * len(formats) + "`"


def test_newlines_and_tabs_become_spaces():
    assert code_span("a\nb\tc\r\nd") == "`a b c  d`"


def test_printable_unicode_kept():
    assert (
        code_span("na\u00efve caf\u00e9 \u4e2d\u6587 e\u0301")
        == "`na\u00efve caf\u00e9 \u4e2d\u6587 e\u0301`"
    )


def test_pipe_escaped_so_table_cells_cannot_be_split():
    assert code_span("a|b") == "`a\\|b`"
    assert code_span("a|b`c@d.sh") == "``a\\|b`c@d.sh``"


def test_empty_text_is_still_a_code_span():
    assert code_span("") == "` `"
    assert code_span("abc", max_chars=0) == "` `"


def test_max_chars_truncates_the_source_text():
    assert code_span("abcdef", max_chars=3) == "`abc`"
    assert code_span("abc", max_chars=120) == "`abc`"
    assert code_span("ab|cd", max_chars=3) == "`ab\\|`"
    assert code_span("a``````b", max_chars=1) == "`a`"


@pytest.mark.parametrize("run", [79, 80, 81, 1000])
def test_fence_never_exceeds_the_github_limit(run):
    """cmark-gfm ignores fences longer than 80 backticks, which would render the text live."""
    rendered = code_span("`" * run + " @alice <img src=x>")
    assert max(backtick_runs(rendered)) <= 80
    assert span_content(rendered).startswith("`" * 79 + " @alice")


TOKEN = "ghp" + "_" + "t" * 36


@pytest.mark.parametrize("max_chars", [1, 8, 20, len(TOKEN) + 2])
def test_truncation_never_leaves_part_of_a_token(max_chars):
    assert code_span(f"ab{TOKEN}cd", max_chars=max_chars) in {"`a`", "`ab`"}


def test_truncation_keeps_a_whole_token_for_the_outbound_scan():
    assert code_span(f"ab{TOKEN} cd", max_chars=len(TOKEN) + 2) == f"`ab{TOKEN}`"


def test_truncation_drops_overlapping_token_shapes_completely():
    nested = "xo" + "xb-" + "1" * 6 + "AK" + "IA" + "B" * 16 + "2" * 6
    assert code_span(f"ab {nested}", max_chars=len(nested)) == "`ab `"


def test_negative_max_chars_rejected():
    with pytest.raises(ValueError, match="max_chars"):
        code_span("abc", max_chars=-1)
