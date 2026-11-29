"""WP-04 entry cap and priority (LLD section 12)."""

from contextproof_agent.analysis.evidence import apply_entry_cap, collect_evidence
from contextproof_agent.domain.models import Entry, Evidence, EvidenceKind
from tests.unit.analysis.test_evidence import changed, entries_of, world


def make_entries(count: int) -> list[Entry]:
    return entries_of("\n".join(f"- rule number {n}" for n in range(count)))


def row(entry: Entry, number: int, **overrides: object) -> Evidence:
    fields: dict = {
        "evidence_id": f"E{number}",
        "entry_id": entry.entry_id,
        "kind": EvidenceKind.PATH_EXISTS,
        "subject": "a.md",
        "base_value": "exists",
        "head_value": "exists",
        "changed": False,
        "detail": "",
    }
    return Evidence(**(fields | overrides))


def test_entry_cap_priority():
    entries = make_entries(50)
    entries[49] = entries[49].model_copy(update={"protected": True})
    entries[46] = entries[46].model_copy(update={"normative": True})
    evidence = [
        row(entries[48], 1, changed=True),
        row(entries[47], 2, kind=EvidenceKind.FILE_TOUCHED, head_value="touched:modified"),
        row(entries[45], 3, kind=EvidenceKind.FILE_TOUCHED, head_value="untouched"),
    ]

    kept, capped = apply_entry_cap(entries, evidence, 40)
    by_priority = [entries[n].entry_id for n in (49, 48, 47, 46)]

    assert capped == 10
    assert set(by_priority) <= set(kept)
    assert kept == [e.entry_id for e in (*entries[:36], *entries[46:])]


def test_each_priority_beats_the_next():
    entries = make_entries(4)
    entries[1] = entries[1].model_copy(update={"normative": True})
    entries[3] = entries[3].model_copy(update={"protected": True})
    evidence = [
        row(entries[0], 1, kind=EvidenceKind.FILE_TOUCHED, head_value="touched:renamed"),
        row(entries[2], 2, changed=True),
    ]
    order = (3, 2, 0, 1)

    for size in range(1, 5):
        kept, _ = apply_entry_cap(entries, evidence, size)
        assert set(kept) == {entries[n].entry_id for n in order[:size]}


def test_under_the_cap_keeps_file_order_and_counts_too_long():
    entries = make_entries(3)

    kept, capped = apply_entry_cap(entries, [], 40, too_long=2)

    assert (kept, capped) == ([e.entry_id for e in entries], 2)


async def test_edited_unprotected_entries_take_no_cap_slot():
    entries = make_entries(4)
    entries[0] = entries[0].model_copy(update={"edited_in_pr": True})
    entries[1] = entries[1].model_copy(update={"edited_in_pr": True, "protected": True})
    snapshot, forge = world({}, {}, (changed("AGENTS.md"),))

    bundle = await collect_evidence(snapshot, entries, forge, max_entries=2)

    assert bundle.evaluated_entry_ids == (entries[1].entry_id, entries[2].entry_id)
    assert bundle.capped_count == 1
