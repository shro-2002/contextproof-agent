"""WP-04 claim token extraction (LLD section 5.1)."""

import time

import pytest

from contextproof_agent.analysis.claims import extract_claims
from contextproof_agent.analysis.instructions import extract_entries
from contextproof_agent.domain.models import Entry


def entry_of(text: str, path: str = "AGENTS.md") -> Entry:
    (entry,) = extract_entries(path, text).entries
    return entry


def claims(text: str, names: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    return [(token.kind, token.value) for token in extract_claims(entry_of(text), names)]


def values(text: str, kind: str) -> list[str]:
    return [value for found, value in claims(text) if found == kind]


def test_claims_command_script_path():
    found = claims("- Run `npm run test:unit` before editing `.github/workflows/ci.yml`")

    assert found == [
        ("path", ".github/workflows/ci.yml"),
        ("command", "npm run test:unit"),
        ("script", "test:unit"),
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("See docs/guide.md.", ["docs/guide.md"]),
        ("Edit `src/api/` by hand", ["src/api/"]),
        ("Read README.md, then ./scripts/run.sh:", ["README.md", "./scripts/run.sh"]),
        ("Config lives in `.eslintrc.json`", [".eslintrc.json"]),
        ("Look at (../shared/a.py)", ["../shared/a.py"]),
        ("`scripts/test.sh` then scripts/test.sh", ["scripts/test.sh"]),
        ("Nothing to check here.", []),
    ],
)
def test_path_tokens(text, expected):
    assert values(text, "path") == expected


@pytest.mark.parametrize(
    "text",
    [
        "See https://example.com/docs/guide.md for details",
        "Clone `git://host/org/repo.git`",
        "[docs](http://x.test/a/b.md)",
    ],
)
def test_url_not_path(text):
    assert values(text, "path") == []


@pytest.mark.parametrize(
    ("command", "script"),
    [
        ("npm run build", "build"),
        ("pnpm lint", "lint"),
        ("pnpm run lint", "lint"),
        ("yarn typecheck", "typecheck"),
        ("yarn run typecheck", "typecheck"),
        ("bun run e2e", "e2e"),
        ("npm run test -- --watch", "test"),
    ],
)
def test_script_derived_from_package_manager(command, script):
    assert values(f"Run `{command}` first", "script") == [script]


@pytest.mark.parametrize(
    "command",
    ["make test", "just test", "uv run pytest", "npm test", "yarn --version", "npm run <name>"],
)
def test_no_script_outside_package_json_forms(command):
    found = claims(f"Run `{command}` first")

    assert ("command", command) in found
    assert [value for kind, value in found if kind == "script"] == []


def test_code_block_lines_are_commands():
    text = "```bash\nnpm run build\n\n  bash scripts/ci.sh\n```"

    assert values(text, "command") == ["npm run build", "bash scripts/ci.sh"]
    assert values(text, "script") == ["build"]
    assert values(text, "path") == ["scripts/ci.sh"]


def test_inline_span_without_command_prefix_is_not_a_command():
    assert values("Use `jest` and `npmx run a`", "command") == []


def test_command_value_is_capped():
    (command,) = values("`python " + "a" * 400 + "`", "command")

    assert len(command) == 200


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Use Node 18", ["node=18"]),
        ("Requires node.js v20.1.0 or later", ["node=20.1.0"]),
        ("Do not use Node 16 features", ["node=16"]),
        ("Use Python 3.12 and Go 1.22", []),  # P0 checks node only
    ],
)
def test_node_version_tokens(text, expected):
    assert values(text, "version") == expected


def test_dependency_needs_a_manifest_name_in_a_code_span():
    names = ("jest",)

    assert ("dependency", "jest") in claims("Use `jest` for unit tests", names)
    assert claims("Use jest for unit tests", names) == []
    assert claims("Use `jest` for unit tests") == []


def test_token_cap_12():
    text = "Edit " + " ".join(f"src/f{n}.py" for n in range(20))

    assert values(text, "path") == [f"src/f{n}.py" for n in range(12)]


def test_spans_cover_every_occurrence():
    entry = entry_of("`scripts/test.sh` twice: scripts/test.sh with Node 18, `npm run e2e`")
    spans = {(t.kind, t.value): t.spans for t in extract_claims(entry)}

    def cut(key: tuple[str, str]) -> list[str]:
        return [entry.text[start:end] for start, end in spans[key]]

    assert cut(("path", "scripts/test.sh")) == ["scripts/test.sh", "scripts/test.sh"]
    assert cut(("version", "node=18")) == ["18"]
    assert cut(("script", "e2e")) == ["e2e"]
    assert cut(("command", "npm run e2e")) == ["npm run e2e"]


@pytest.mark.parametrize("unit", ["a-", "a.", "`", "` ``", "x://", "node ", "a/"])
def test_extraction_stays_linear_on_hostile_text(unit):
    entry = entry_of("x").model_copy(update={"text": (unit * 2000)[:2000]})
    started = time.monotonic()

    for _ in range(200):
        extract_claims(entry, ("jest",))

    assert time.monotonic() - started < 5
