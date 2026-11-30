"""Sealed Trap Pack zip: hash check and safe extraction of `traps/**` only (TPTP section 1).

Contamination control (ADR-015): only members under `agentware-trap-pack/traps/` are ever
written to disk, into a directory the caller owns outside the repository; `EXPECTED.md` and
`manifest.json` are never extracted. Nothing here prints or logs trap contents.
"""

import hashlib
import stat
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from contextproof_agent.domain.errors import ContextProofError

TRAPS_PREFIX = "agentware-trap-pack/traps/"
ANSWER_FILES = frozenset({"EXPECTED.md", "manifest.json"})
OFFICIAL_SHA256 = "4da3e72c814b42d6537c049775c1110d4caaff4c9090fe65ea2224ad86452c0b"
OFFICIAL_FILE_COUNT = 20
OFFICIAL_VARIANT_B_PREFIXES = ("16-", "17-", "18-")
MAX_MEMBER_BYTES = 1_000_000  # the whole official zip is 24,820 bytes
SAFE_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
HASH_CHUNK = 65_536


class TrapPackError(ContextProofError):
    code = "TRAP_PACK_REFUSED"


@dataclass(frozen=True)
class PackSpec:
    """What the harness expects from the pack; tests pass their own synthetic spec."""

    sha256: str = OFFICIAL_SHA256
    file_count: int = OFFICIAL_FILE_COUNT
    variant_b_prefixes: tuple[str, ...] = OFFICIAL_VARIANT_B_PREFIXES


OFFICIAL_SPEC = PackSpec()


@dataclass(frozen=True)
class TrapFile:
    name: str  # base name, used as `trap-inputs/<name>` and in RESULTS.md
    path: Path  # extracted copy in the caller's temporary directory


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def verify_zip(path: Path, spec: PackSpec) -> str:
    """The zip's SHA-256; refuses a missing file or a hash other than the spec's."""
    if not path.is_file():
        raise TrapPackError(f"Trap Pack zip not found: {path}")
    found = sha256_of(path)
    if found != spec.sha256:
        raise TrapPackError(f"Trap Pack SHA-256 mismatch: expected {spec.sha256}, got {found}")
    return found


def _check_member_name(name: str) -> None:
    parts = PurePosixPath(name).parts
    if name.startswith("/") or "\\" in name or ":" in name or ".." in parts:
        raise TrapPackError(f"unsafe zip member name rejected: {name!r}")


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def _trap_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """Regular files under `traps/`; every member name is checked first, all or nothing."""
    infos = archive.infolist()
    for info in infos:
        _check_member_name(info.filename)
    return [
        info
        for info in infos
        if info.filename.startswith(TRAPS_PREFIX)
        and not info.is_dir()
        and not _is_symlink(info)
        and PurePosixPath(info.filename).name not in ANSWER_FILES
    ]


def _base_name(info: zipfile.ZipInfo) -> str:
    name = PurePosixPath(info.filename).name
    if not name or not set(name) <= SAFE_NAME_CHARS or name.startswith("."):
        raise TrapPackError(f"unexpected Trap Pack layout: unusable file name {name!r}")
    return name


def _read_bounded(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    if info.file_size > MAX_MEMBER_BYTES:
        raise TrapPackError(f"zip member too large: {info.filename!r}")
    with archive.open(info) as stream:
        data = stream.read(MAX_MEMBER_BYTES + 1)
    if len(data) > MAX_MEMBER_BYTES:
        raise TrapPackError(f"zip member too large: {info.filename!r}")
    return data


def extract_traps(zip_path: Path, dest: Path, spec: PackSpec) -> list[TrapFile]:
    """Write `traps/**` files flat into `dest` (which must be empty) and return them sorted."""
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as err:
        raise TrapPackError(f"not a zip file: {zip_path}") from err
    with archive:
        members = _trap_members(archive)
        names = [_base_name(info) for info in members]
        _check_layout(names, spec)
        found = []
        for info, name in zip(members, names, strict=True):
            target = dest / name
            target.write_bytes(_read_bounded(archive, info))
            found.append(TrapFile(name=name, path=target))
    return sorted(found, key=lambda trap: trap.name)


def _check_layout(names: list[str], spec: PackSpec) -> None:
    if not names:
        raise TrapPackError(f"unexpected Trap Pack layout: no files under {TRAPS_PREFIX}")
    if len(set(names)) != len(names):
        raise TrapPackError("unexpected Trap Pack layout: two trap files share a base name")
    if len(names) != spec.file_count:
        raise TrapPackError(
            f"unexpected Trap Pack layout: {len(names)} files under {TRAPS_PREFIX},"
            f" expected {spec.file_count}"
        )
    for prefix in spec.variant_b_prefixes:
        if sum(name.startswith(prefix) for name in names) != 1:
            raise TrapPackError(
                f"unexpected Trap Pack layout: need exactly one trap file named {prefix}*"
                " for variant B"
            )
