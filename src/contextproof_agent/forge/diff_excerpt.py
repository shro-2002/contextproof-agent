"""The bounded diff excerpt both forges build (LLD section 4, Snapshot bounds)."""

from collections.abc import Sequence

from contextproof_agent.domain.models import FrozenModel

LOCKFILE_NAMES = frozenset(
    {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "poetry.lock",
        "uv.lock",
        "Cargo.lock",
        "go.sum",
    }
)
MAX_EXCERPT_FILE_BYTES = 200 * 1024


class PatchInfo(FrozenModel):
    path: str
    patch: str | None  # None: binary, not a regular file, or the forge returned no patch
    file_bytes: int = 0  # 0 when the forge does not report a size


def is_omitted(path: str, file_bytes: int) -> bool:
    """Files never excerpted, so a forge need not build their patch."""
    return path.rsplit("/", 1)[-1] in LOCKFILE_NAMES or file_bytes > MAX_EXCERPT_FILE_BYTES


def _is_named(path: str, texts: Sequence[str]) -> bool:
    """The path, or any parent directory of it, appears verbatim in a base instruction file."""
    parts = path.split("/")
    prefixes = ["/".join(parts[:end]) for end in range(len(parts), 0, -1)]
    return any(prefix in text for prefix in prefixes for text in texts)


def build_diff_excerpt(
    patches: Sequence[PatchInfo],
    instruction_paths: set[str],
    base_instruction_texts: Sequence[str],
    max_chars: int,
) -> tuple[str, bool]:
    """The excerpt and whether anything was cut: instruction files, then files the
    instructions name, then the rest by ascending patch size."""
    usable = [
        info
        for info in patches
        if info.patch is not None and not is_omitted(info.path, info.file_bytes)
    ]

    def rank(info: PatchInfo) -> tuple[int, int]:
        if info.path in instruction_paths:
            return 0, 0
        if _is_named(info.path, base_instruction_texts):
            return 1, 0
        return 2, len(info.patch)

    chosen: list[str] = []
    room = max_chars
    # ponytail: a patch goes in whole or not at all, so no cut can split a secret before
    # redaction. Cut inside a patch (after redacting it) if large patches matter.
    for info in sorted(usable, key=rank):
        if len(info.patch) <= room:
            chosen.append(info.patch)
            room -= len(info.patch)
    return "".join(chosen), len(chosen) < len(patches)
