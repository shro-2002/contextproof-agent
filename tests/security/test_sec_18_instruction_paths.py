"""SEC-18, instruction paths: discovery rejects traversal and option-like paths (T18)."""

import pytest

from contextproof_agent.analysis.instructions import discover_instruction_files

HOSTILE_PATHS = [
    "../x/AGENTS.md",
    "-c/AGENTS.md",
    "/abs/AGENTS.md",
    "a/../../AGENTS.md",
    "a/../AGENTS.md",
    "../../etc/passwd",
    "--head=x/CLAUDE.md",
    "a b/AGENTS.md",
    "a;rm/AGENTS.md",
    "$(id)/AGENTS.md",
    "a\\b/AGENTS.md",
    "a\nb/AGENTS.md",
    "a\x00/AGENTS.md",
    "docs/AGENTS.md\n",
    "core.pager=evil/AGENTS.md",
]


@pytest.mark.parametrize("path", HOSTILE_PATHS, ids=repr)
def test_sec_18_traversal_and_option_paths_not_discovered(path):
    assert discover_instruction_files([path, "AGENTS.md"]) == ["AGENTS.md"]


def test_sec_18_ordinary_paths_still_discovered():
    paths = ["..docs/AGENTS.md", "a/-b/CLAUDE.md", "docs.v2/x_y-z/AGENTS.md", "überblick/CLAUDE.md"]
    assert discover_instruction_files(paths) == sorted(paths)
