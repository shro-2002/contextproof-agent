"""Policy loading, entry marking and dangling rules (API_CONTRACTS section 6, LLD section 3.1)."""

import json

import pytest

from contextproof_agent.analysis.instructions import extract_entries
from contextproof_agent.domain.models import PolicyRule
from contextproof_agent.policy.registry import (
    dangling_rules,
    incomplete_rules,
    load_policy,
    mark_entries,
)

MAX_RULES = 100
MAX_MATCH_CHARS = 200
SIZE_CAP_BYTES = 64 * 1024

VALID_POLICY = """
version: 1
owners: ["@platform-team"]
block_on_stale: true
rules:
  - id: SEC-1
    file: AGENTS.md
    match: "auth middleware"
    description: "All HTTP routes go through auth middleware"
  - id: ARCH-2
    file: CLAUDE.md
    anchor: "cp:policy ARCH-2"
"""


def rule(rule_id: str = "SEC-1", **overrides: object) -> PolicyRule:
    fields: dict = {"file": "AGENTS.md", "match": "auth middleware", "anchor": None}
    return PolicyRule(id=rule_id, description="", **(fields | overrides))


def entries_of(text: str, path: str = "AGENTS.md"):
    return list(extract_entries(path, text).entries)


def one_rule(body: str) -> str:
    return f"rules:\n  - {{{body}}}\n"


def rules_yaml(count: int) -> str:
    lines = [f"  - {{id: SEC-{n}, file: AGENTS.md, match: abc}}" for n in range(count)]
    return "rules:\n" + "\n".join(lines) + "\n"


def test_valid_policy_loads():
    result = load_policy(VALID_POLICY)

    assert result.valid and result.errors == ()
    assert result.owners == ("@platform-team",)
    assert result.source_ref == ""
    assert result.rules == (
        rule(match="auth middleware").model_copy(
            update={"description": "All HTTP routes go through auth middleware"}
        ),
        rule("ARCH-2", file="CLAUDE.md", match=None, anchor="cp:policy ARCH-2"),
    )


def test_missing_policy_file_is_valid_with_zero_rules():
    result = load_policy(None)

    assert (result.valid, result.rules, result.errors) == (True, (), ())
    assert (result.owners, result.block_on_stale, result.source_ref) == ((), False, "")


def test_block_on_stale_parsed():
    assert load_policy(VALID_POLICY).block_on_stale is True
    assert load_policy("version: 1\nrules: []\n").block_on_stale is False


@pytest.mark.parametrize(
    "text",
    [rules_yaml(MAX_RULES), one_rule(f"id: SEC-1, file: a.md, match: {'m' * MAX_MATCH_CHARS}")],
    ids=["hundred-rules", "longest-match"],
)
def test_limits_are_inclusive(text):
    assert load_policy(text).errors == ()


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("rules: []\nextra: 1\n", "unknown key 'extra'"),
        ("notify_owners: true\n", "unknown key 'notify_owners'"),
        (one_rule("id: SEC-1, file: a.md, match: abc, severity: high"), "unknown key 'severity'"),
        (rules_yaml(MAX_RULES + 1), "more than 100 rules"),
        (one_rule("id: SEC-1, file: a.md, match: ab"), "match"),
        (one_rule(f"id: SEC-1, file: a.md, match: {'m' * 201}"), "match"),
        (one_rule("id: SEC-1, file: a.md, match: 123"), "match"),
        (one_rule("id: SEC-1, file: a.md, match: abc, anchor: x"), "exactly one of"),
        (one_rule("id: SEC-1, file: a.md"), "exactly one of"),
        (one_rule("id: SEC-1, file: a.md, anchor: ''"), "anchor"),
        (one_rule("id: SEC-1, file: ../x, match: abc"), "file"),
        (one_rule("id: SEC-1, file: a/../x, match: abc"), "file"),
        (one_rule("id: SEC-1, file: /etc/x, match: abc"), "file"),
        (one_rule("id: SEC-1, file: '', match: abc"), "file"),
        (one_rule("id: SEC-1, match: abc"), "file"),
        (one_rule("id: sec-1, file: a.md, match: abc"), "id"),
        (one_rule("id: S-1, file: a.md, match: abc"), "id"),
        (one_rule("id: SEC-12345, file: a.md, match: abc"), "id"),
        (one_rule('id: "SEC-1\\n", file: a.md, match: abc'), "id"),
        (one_rule("file: a.md, match: abc"), "id"),
        (one_rule("id: SEC-1, file: a.md, match: abc, description: 3"), "description"),
        ("rules: [SEC-1]\n", "mapping"),
        ("rules:\n", "rules must be a list"),
        ("rules: {}\n", "rules must be a list"),
        ("owners: '@team'\n", "owners"),
        ("owners: [1]\n", "owners"),
        ('owners: ["\\uD800"]\n', "owners"),
        ("? 0x" + "f" * 5_000 + "\n: 1\n", "unknown key 'int'"),
        ("block_on_stale: 'yes please'\n", "block_on_stale"),
        ("block_on_stale: 1\n", "block_on_stale"),
        ("version: 2\n", "version"),
        ("version: true\n", "version"),
        ("", "mapping"),
        ("# only a comment\n", "mapping"),
        ("- a\n", "mapping"),
        ("rules: [\n", "invalid YAML"),
        ("---\nrules: []\n---\nrules: []\n", "invalid YAML"),
        ("when: 2026-99-99\n", "invalid YAML"),
        ("flag: !!bool maybe\n", "invalid YAML"),
        ("when: !!timestamp nope\n", "invalid YAML"),
        ("count: !!int ''\n", "invalid YAML"),
        ("[" * 5_000, "invalid YAML"),
        ("#" * (SIZE_CAP_BYTES + 1), "64 KB"),
        ("# " + "é" * (SIZE_CAP_BYTES // 2), "64 KB"),
    ],
)
def test_invalid_policy_cases(text, problem):
    result = load_policy(text)

    assert result.valid is False
    assert result.rules == () and result.owners == () and result.block_on_stale is False
    assert any(problem in error for error in result.errors), result.errors


@pytest.mark.parametrize(
    "match",
    ["   ", "\n\t\n", "\u00a0\u00a0\u00a0", "a  ", "  ab  ", "a\n\n\n"],
    ids=["spaces", "newlines", "no-break-spaces", "one-char", "two-chars", "wrapped-one-char"],
)
def test_whitespace_only_match_rejected(match):
    result = load_policy(one_rule(f"id: SEC-1, file: a.md, match: {json.dumps(match)}"))

    assert result.valid is False and result.rules == ()
    assert any("match" in error for error in result.errors), result.errors


@pytest.mark.parametrize("match", ["a b", "  abc  ", "a\n\nb", "\u2019s x"])
def test_match_with_three_normalised_characters_accepted(match):
    result = load_policy(one_rule(f"id: SEC-1, file: a.md, match: {json.dumps(match)}"))

    assert result.errors == () and result.rules[0].match == match


def test_one_bad_rule_disables_every_rule():
    good = "  - {id: SEC-1, file: a.md, match: abc}\n"
    bad = "  - {id: SEC-2, file: a.md, match: ab}\n"

    result = load_policy("rules:\n" + good + bad)

    assert result.rules == ()
    assert any("rules[1]" in error for error in result.errors)


def test_errors_stay_short_for_hostile_values():
    result = load_policy(f"? {'k' * 10_000}\n: 1\n")

    assert all(len(error) < 200 for error in result.errors)


def test_unsafe_yaml_tag_rejected(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr("os.system", calls.append)

    result = load_policy('rules: !!python/object/apply:os.system ["echo pwned"]\n')

    assert result.valid is False and result.rules == ()
    assert any("invalid YAML" in error for error in result.errors)
    assert calls == []


def test_match_marks_entry_case_insensitive():
    entries = entries_of("- All routes use the Auth Middleware\n- Use tabs\n")

    marked = mark_entries(entries, [rule()])

    assert [(e.protected, e.policy_rule_id) for e in marked] == [(True, "SEC-1"), (False, None)]
    assert [e.protected for e in entries] == [False, False]


@pytest.mark.parametrize(
    ("match", "text"),
    [
        ("auth middleware", "- All routes use the Auth\n  middleware.\n"),
        ("auth   middleware", "- All routes use the auth\tmiddleware.\n"),
        ("auth\nmiddleware", "- All routes use the auth middleware.\n"),
        ("don't log", "- Don\u2019t\n  log secrets.\n"),
        ("\u201cprod\u201d keys", '- Never copy "prod" keys.\n'),
    ],
    ids=["wrapped-entry", "spacing", "wrapped-rule", "curly-entry", "curly-rule"],
)
def test_match_phrase_wrapped_across_lines(match, text):
    entries = entries_of(text)
    rules = [rule(match=match)]

    assert mark_entries(entries, rules)[0].policy_rule_id == "SEC-1"
    assert dangling_rules(rules, entries) == []


def test_blank_match_protects_nothing_and_dangles():
    """Normalised away, it would otherwise be a substring of every entry."""
    entries = entries_of("- All routes use the auth middleware.\n")
    rules = [rule(match=" \n ")]

    assert mark_entries(entries, rules)[0].protected is False
    assert dangling_rules(rules, entries) == ["SEC-1"]


def test_match_is_limited_to_the_rule_file():
    entries = entries_of("- All routes use the auth middleware\n", path="docs/AGENTS.md")

    assert mark_entries(entries, [rule()])[0].protected is False


def test_anchor_marks_entry():
    entries = entries_of("- Keep it <!-- cp:policy ARCH-2 -->\n- cp:policy ARCH-2 in prose\n")
    anchored = rule("ARCH-2", match=None, anchor="cp:policy ARCH-2")

    marked = mark_entries(entries, [anchored])

    assert [e.policy_rule_id for e in marked] == ["ARCH-2", None]


def test_entry_matching_two_rules_records_first():
    entries = entries_of("- Use the auth middleware for routes\n")
    rules = [rule("SEC-2", match="routes"), rule("SEC-1")]

    assert mark_entries(entries, rules)[0].policy_rule_id == "SEC-2"


def test_dangling_rule_detected():
    tip = entries_of("- All routes use the auth middleware\n")
    rules = [rule(), rule("ENV-1", match="commit `.env`"), rule("DOC-1", file="CLAUDE.md")]

    assert dangling_rules(rules, tip) == ["ENV-1", "DOC-1"]


def test_incomplete_file_never_reports_a_dangling_rule():
    rules = [rule(), rule("DOC-1", file="CLAUDE.md")]

    assert dangling_rules(rules, [], incomplete_files=frozenset({"AGENTS.md"})) == ["DOC-1"]


def test_incomplete_rules_lists_rules_of_incomplete_files():
    rules = [rule(), rule("DOC-1", file="CLAUDE.md")]

    assert incomplete_rules(rules, frozenset({"CLAUDE.md"})) == ["DOC-1"]
    assert incomplete_rules(rules, frozenset()) == []
