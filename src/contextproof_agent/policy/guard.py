"""Structural policy guard. WP-01 stub; owner WP-05."""

from collections.abc import Mapping, Sequence

from contextproof_agent.domain.models import Entry, GuardFinding, PolicyRule


def guard_findings(
    base_entries: Sequence[Entry],
    head_entries: Sequence[Entry],
    rules: Sequence[PolicyRule],
    *,
    base_texts: Mapping[str, str],
    head_texts: Mapping[str, str],
    incomplete_files: frozenset[str] = frozenset(),
) -> list[GuardFinding]:
    return []
