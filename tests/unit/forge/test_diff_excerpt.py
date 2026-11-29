"""LLD section 4: excerpt ordering, omissions and bounds."""

import pytest

from contextproof_agent.forge.diff_excerpt import PatchInfo, build_diff_excerpt

MAX_FILE_BYTES = 200 * 1024


def patch(path: str, body: str = "+x\n", **fields: object) -> PatchInfo:
    return PatchInfo(path=path, patch=f"== {path}\n{body}", **fields)


def order(excerpt: str) -> list[str]:
    return [line[3:] for line in excerpt.splitlines() if line.startswith("== ")]


def test_diff_excerpt_ordering_and_truncation():
    patches = [
        patch("big.py", "+" * 50 + "\n"),
        patch("small.py"),
        patch("scripts/deep/run.sh", "+" * 80 + "\n"),
        patch("AGENTS.md", "+" * 90 + "\n"),
    ]
    base = ("Run the files under `scripts/deep` first.\n",)

    excerpt, truncated = build_diff_excerpt(patches, {"AGENTS.md"}, base, 10_000)

    assert order(excerpt) == ["AGENTS.md", "scripts/deep/run.sh", "small.py", "big.py"]
    assert truncated is False


def test_patch_that_does_not_fit_is_left_out_whole():
    patches = [patch("a.py"), patch("b.py", "+" * 500 + "\n")]

    excerpt, truncated = build_diff_excerpt(patches, set(), (), 100)

    assert excerpt == patches[0].patch
    assert truncated is True


@pytest.mark.parametrize(
    "omitted",
    [
        patch("package-lock.json"),
        patch("web/pnpm-lock.yaml"),
        patch("yarn.lock"),
        patch("poetry.lock"),
        patch("uv.lock"),
        patch("Cargo.lock"),
        patch("go.sum"),
        patch("data.csv", file_bytes=MAX_FILE_BYTES + 1),
        PatchInfo(path="logo.png", patch=None),
    ],
    ids=lambda info: info.path,
)
def test_omitted_files_mark_the_excerpt_truncated(omitted):
    assert build_diff_excerpt([omitted], set(), (), 10_000) == ("", True)


def test_no_changes_is_not_truncated():
    assert build_diff_excerpt([], set(), (), 10_000) == ("", False)
