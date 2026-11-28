"""Policy loading and entry matching. WP-01 stub; owner WP-05."""

from collections.abc import Sequence

from contextproof_agent.domain.models import Entry, PolicyLoadResult, PolicyRule


def load_policy(text: str | None) -> PolicyLoadResult:
    """Stub: zero rules. `source_ref` is filled in by the extract stage."""
    return PolicyLoadResult(
        rules=(), valid=True, errors=(), owners=(), block_on_stale=False, source_ref=""
    )


def mark_entries(entries: Sequence[Entry], rules: Sequence[PolicyRule]) -> list[Entry]:
    return list(entries)


def dangling_rules(
    rules: Sequence[PolicyRule],
    default_tip_entries: Sequence[Entry],
    *,
    incomplete_files: frozenset[str] = frozenset(),
) -> list[str]:
    return []


def incomplete_rules(rules: Sequence[PolicyRule], incomplete_files: frozenset[str]) -> list[str]:
    """Rules whose file could not be read in full (LLD section 2.2)."""
    return [rule.id for rule in rules if rule.file in incomplete_files]
