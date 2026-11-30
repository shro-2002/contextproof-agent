"""Pure composer tests (LOW_LEVEL_DESIGN sections 2.1, 2.2 and 11)."""

import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from contextproof_agent.domain.models import (
    ActionOutcome,
    ActionType,
    Entry,
    Evidence,
    EvidenceKind,
    FinalVerdict,
    GuardFinding,
    Label,
    ModelUsage,
    PolicyLoadResult,
    PolicyRule,
    Repair,
    RepairValidation,
    Substitution,
)
from contextproof_agent.pipeline.report import (
    ReportInput,
    compose_comment,
    compose_repair_pr,
    compose_statuses,
)
from contextproof_agent.security.outbound import code_span
from tests.helpers.builders import make_trigger

GOLDEN = Path(__file__).parent / "golden" / "comment.md"
PR_URL = "https://github.com/local/demo-repo/pull/12"
MEMORY = "contextproof/memory"
GUARD = "contextproof/policy-guard"
TOO_LARGE = "instruction input too large to analyse: "


def entry(entry_id="ent_a", text="Run tests with `scripts/test.sh`.", line=14, **fields) -> Entry:
    defaults = {
        "file": "AGENTS.md", "heading_path": (), "kind": "bullet", "normative": False,
        "protected": False, "policy_rule_id": None, "edited_in_pr": False,
    }  # fmt: skip
    return Entry(
        entry_id=entry_id, text=text, line_start=line, line_end=line, **(defaults | fields)
    )


def evidence(evidence_id="E1", entry_id="ent_a", subject="scripts/test.sh", detail="") -> Evidence:
    return Evidence(
        evidence_id=evidence_id, entry_id=entry_id, kind=EvidenceKind.PATH_RENAMED,
        subject=subject, base_value=subject, head_value="x", changed=True,
        detail=detail or "renamed to tools/test.sh",
    )  # fmt: skip


def repair(entry_id="ent_a", line=14, evidence_id="E1", old="scripts/test.sh") -> Repair:
    new = old.replace("scripts/", "tools/")
    return Repair(
        entry_id=entry_id, file="AGENTS.md", line_start=line, line_end=line,
        original=f"Use `{old}`.", repaired=f"Use `{new}`.",
        substitutions=(Substitution(old=old, new=new, evidence_id=evidence_id),),
    )  # fmt: skip


def verdict(entry_id="ent_a", label=Label.STALE_FACT, reason="AGREED", **fields) -> FinalVerdict:
    defaults = {
        "source": "classifier+verifier", "cited_evidence": ("E1",), "repair": None,
        "needs_human_review": False,
    }  # fmt: skip
    return FinalVerdict(entry_id=entry_id, label=label, reason_code=reason, **(defaults | fields))


def outcome(status="executed", forge_ref=PR_URL, detail="", action="open_pull_request"):
    return ActionOutcome(
        idempotency_key="k", action_type=ActionType(action), status=status, detail=detail,
        forge_ref=forge_ref,
    )  # fmt: skip


def policy(**fields) -> PolicyLoadResult:
    defaults = {
        "rules": (), "valid": True, "errors": (), "owners": (), "block_on_stale": False,
        "source_ref": "d" * 40,
    }  # fmt: skip
    return PolicyLoadResult(**(defaults | fields))


def rule(rule_id="SEC-1", file="AGENTS.md") -> PolicyRule:
    return PolicyRule(id=rule_id, file=file, match="auth", anchor=None, description="d")


def guard(rule_id="SEC-1", change="modified") -> GuardFinding:
    detail = f"protected rule {rule_id} reworded"
    return GuardFinding(rule_id=rule_id, entry_id="ent_p", change=change, detail=detail)


def usage(model: str) -> ModelUsage:
    return ModelUsage(provider="p", model=model, input_tokens=1, output_tokens=1, cost_usd=0.0)


def view(**fields) -> ReportInput:
    defaults = {
        "run_id": "run_1", "attempt_no": 1, "trigger": make_trigger(), "entries": (),
        "verdicts": (), "evidence": (), "outcomes": (), "guard": (), "policy": policy(),
        "notes": (), "anchor": "0123456789ab", "cost_usd": 0.0123,
        "models": (usage("claude-sonnet-5-5"), usage("claude-haiku-5-5")),
    }  # fmt: skip
    return ReportInput(**(defaults | fields))


def two_repairs(**fields) -> ReportInput:
    second = repair("ent_b", 20, "E2", "scripts/lint.sh")
    defaults = {
        "entries": (entry(), entry("ent_b", "Lint with `scripts/lint.sh`.", 20)),
        "evidence": (
            evidence(),
            evidence("E2", "ent_b", "scripts/lint.sh", "renamed to tools/lint.sh"),
        ),
        "verdicts": (
            verdict(repair=repair()),
            verdict("ent_b", cited_evidence=("E2",), repair=second),
        ),
        "outcomes": (outcome(),),
    }
    return view(**(defaults | fields))


def stale_view(**fields) -> ReportInput:
    return view(entries=(entry(),), verdicts=(verdict(needs_human_review=True),), **fields)


def statuses(report: ReportInput) -> dict[str, tuple[str, str]]:
    found = {
        p.params["context"]: (p.params["state"], p.params["description"])
        for p in compose_statuses(report)
    }
    assert all(len(description) <= 140 for _, description in found.values())
    return found


def test_golden_comment():
    base = two_repairs()
    superseded = verdict(
        "ent_c", Label.SUPERSEDED_DECISION, cited_evidence=("E3",), needs_human_review=True
    )
    report = base.model_copy(
        update={
            "entries": (*base.entries, entry("ent_c", "We test with Jest.", 8, file="CLAUDE.md")),
            "verdicts": (*base.verdicts, superseded),
            "evidence": (*base.evidence, evidence("E3", "ent_c", "jest", "absent at head")),
            "guard": (guard(),),
            "policy": policy(rules=(rule(),), owners=("@platform-team",)),
            "verifier_independent": False,
        }
    )
    assert compose_comment(report) == GOLDEN.read_text()


def test_comment_links_repair_pr():
    body = compose_comment(two_repairs())

    assert body.startswith("<!-- contextproof:summary -->\n")
    assert f"2 stale entries; repair PR opened: {PR_URL}" in body
    for fragment in ("`AGENTS.md`:14", "`AGENTS.md`:20", "(E1)", "(E2)", f"repaired in {PR_URL}"):
        assert fragment in body


def test_memory_status_non_blocking_default():
    assert statuses(two_repairs())[MEMORY] == (
        "success",
        "2 stale entries; repair PR #12 opened",
    )
    blocking = two_repairs(policy=policy(block_on_stale=True))
    assert statuses(blocking)[MEMORY] == ("failure", "2 stale entries; see comment")


def test_repair_pr_body_never_merges_and_anchor():
    title, body = compose_repair_pr(two_repairs(outcomes=()))

    assert title == "ContextProof: repair 2 stale instruction entries for #7"
    assert (
        "Opened automatically by ContextProof Agent (automation). "
        "Review and merge manually; the agent never merges." in body
    )
    for fragment in ("#7", "`run_1`", "audit: `0123456789ab`", "(E1)", "(E2)"):
        assert fragment in body
    assert "``Use `scripts/test.sh`.``" in body
    assert "``Use `tools/test.sh`.``" in body


def test_rejected_repair_left_out_of_pr_and_reported_in_comment():
    rejected = (RepairValidation(entry_id="ent_b", ok=False, failed_rules=("R2", "R5")),)
    report = two_repairs(validations=rejected)

    title, body = compose_repair_pr(report)
    comment = compose_comment(report)

    assert title == "ContextProof: repair 1 stale instruction entry for #7"
    assert "lint" not in body
    assert "repair rejected for `AGENTS.md`:20: rules R2, R5" in comment


def test_rationale_not_accepted_or_rendered():
    with pytest.raises(ValidationError):
        view(rationale="ZZ-LEAK")
    foreign = evidence("E9", "ent_other", "foreign-subject")
    report = view(
        entries=(entry(),),
        evidence=(evidence(), foreign),
        verdicts=(verdict(cited_evidence=("ZZ-LEAK @alice", "E9"), repair=repair()),),
    )

    comment = compose_comment(report)
    pull = "".join(compose_repair_pr(report))

    assert "ZZ-LEAK" not in comment + pull
    assert "foreign-subject" not in comment + pull


def test_policy_guard_failure_and_dangling_error():
    failed = statuses(view(guard=(guard(),)))[GUARD]
    assert failed == ("failure", "protected rule SEC-1 changed; owner review required")

    dangling = view(dangling_rule_ids=("SEC-1", "ARCH-2"))
    assert statuses(dangling)[GUARD] == ("error", "rule SEC-1 matches nothing (+1 more)")
    assert "rule `ARCH-2` matches nothing" in compose_comment(dangling)

    both = view(guard=(guard(), guard("ARCH-2", "context")), dangling_rule_ids=("SEC-3",))
    assert statuses(both)[GUARD][1].startswith("protected rule SEC-1 changed (+1 more)")
    assert statuses(both)[GUARD][0] == "failure"


MATRIX = {
    "clean": ({}, ("success", "no stale entries"), "success"),
    "finding_without_pr": (
        {"verdicts": (verdict(),)}, ("success", "1 entry needs review"), "success"),
    "superseded_counts": (
        {"verdicts": (verdict(label=Label.SUPERSEDED_DECISION), verdict("ent_b"))},
        ("success", "2 entries need review"), "success"),
    "existing_pr": (
        {"verdicts": (verdict(),), "existing_repair_pr": PR_URL},
        ("success", "1 stale entry; repair PR #12 already open"), "success"),
    "blocked_pr_is_not_opened": (
        {"verdicts": (verdict(),), "outcomes": (outcome("blocked_policy", None),)},
        ("success", "1 entry needs review"), "success"),
    "policy_conflict": (
        {"verdicts": (verdict(label=Label.POLICY_CONFLICT),)},
        ("success", "no stale entries"), "failure"),
    "invalid_policy": (
        {"policy": policy(valid=False, errors=("unknown key",))},
        ("success", "no stale entries"), "error"),
    "verifier_disagreed_is_complete": (
        {"verdicts": (verdict(label=Label.INSUFFICIENT_EVIDENCE, reason="VERIFIER_DISAGREED"),)},
        ("success", "no stale entries"), "success"),
    "degraded_reason": (
        {"degraded_reason": "MODEL_REFUSED"},
        ("error", "model unavailable: MODEL_REFUSED"), "success"),
    "degraded_free_text_not_published": (
        {"degraded_reason": "@alice said no"},
        ("error", "model unavailable: MODEL_UNAVAILABLE"), "success"),
    "budget_verdict": (
        {"verdicts": (verdict(label=Label.INSUFFICIENT_EVIDENCE, reason="BUDGET_EXCEEDED"),)},
        ("error", "model unavailable: BUDGET_EXCEEDED"), "success"),
    "deterministic_repair_means_model_down": (
        {"verdicts": (verdict(reason="DETERMINISTIC_REPAIR"),), "outcomes": (outcome(),)},
        ("error", "model unavailable: MODEL_UNAVAILABLE"), "success"),
    "input_too_large_verdict": (
        {"entries": (entry(),), "verdicts": (
            verdict(label=Label.INSUFFICIENT_EVIDENCE, reason="INPUT_TOO_LARGE"),)},
        ("error", TOO_LARGE + "`AGENTS.md`"), "success"),
}  # fmt: skip


@pytest.mark.parametrize(("fields", "memory", "guard_state"), MATRIX.values(), ids=MATRIX)
def test_status_matrix(fields, memory, guard_state):
    found = statuses(view(**fields))

    assert found[MEMORY] == memory
    assert found[GUARD][0] == guard_state


def test_skipped_sets_memory_success_only():
    assert statuses(view(skipped=True)) == {MEMORY: ("success", "no instruction files")}


def test_oversized_with_guard_violation_fails_guard():
    report = view(changeset_too_large=True, guard=(guard(),))

    found = statuses(report)

    assert found[GUARD][0] == "failure"
    assert found[MEMORY] == ("error", "change set too large to analyse")
    body = compose_comment(report)
    assert "change set too large to analyse" in body
    assert "no stale entries" not in body


def test_incomplete_input_memory_error():
    report = view(incomplete_files=("docs/AGENTS.md", "CLAUDE.md"))

    assert statuses(report)[MEMORY] == ("error", TOO_LARGE + "`docs/AGENTS.md`")
    body = compose_comment(report)
    assert "no stale entries" not in body
    assert "`docs/AGENTS.md`" in body
    assert "`CLAUDE.md`" in body


def test_incomplete_protected_file_policy_guard_error():
    fields = {
        "policy": policy(rules=(rule(file="docs/AGENTS.md"),)),
        "incomplete_files": ("docs/AGENTS.md",),
        "incomplete_rule_ids": ("SEC-1",),
    }

    unproven = statuses(view(**fields))[GUARD]
    assert unproven == ("error", "protected file too large to check: `docs/AGENTS.md`")
    assert statuses(view(guard=(guard(),), **fields))[GUARD][0] == "failure"


def test_long_untrusted_path_keeps_description_within_limit():
    path = "`" * 70 + "a" * 300 + "/AGENTS.md"

    assert statuses(view(incomplete_files=(path,)))[MEMORY][0] == "error"


def test_replay_label_and_automation_footer():
    models = (usage("replay of claude-sonnet-5-5"), usage("replay of claude-haiku-5-5"))
    footer = compose_comment(view(models=(*models, *models), cost_usd=0.0)).splitlines()[-1]

    assert footer == (
        "Posted by ContextProof Agent (automation) · run `run_1` attempt 1 · "
        "replay of claude-sonnet-5-5 / replay of claude-haiku-5-5 · cost $0.00 · "
        "trace `traces/run_1.jsonl` · audit: `0123456789ab`"
    )
    assert "no model call" in compose_comment(view(models=()))
    assert "`@alice`" in compose_comment(view(models=(usage("@alice"),)))


def test_comment_links_existing_repair_pr():
    report = two_repairs(outcomes=(), existing_repair_pr=PR_URL)

    body = compose_comment(report)

    assert f"existing repair PR: {PR_URL}" in body
    assert "repaired in" not in body


def test_existing_repair_pr_recovered_from_acting_outcome():
    skipped = outcome("skipped_duplicate", detail="EXISTING_REPAIR_PR")

    body = compose_comment(two_repairs(outcomes=(skipped,)))

    assert f"existing repair PR: {PR_URL}" in body
    assert "repaired in" not in body


def test_repaired_in_pr_not_counted_as_stale():
    ids = ("ent_a", "ent_b", "ent_c")
    repaired = tuple(verdict(i, Label.VALID, "REPAIRED_IN_PR", source="deterministic") for i in ids)
    report = view(
        entries=tuple(entry(i, edited_in_pr=True) for i in ids),
        evidence=(evidence(),),
        verdicts=repaired,
        policy=policy(block_on_stale=True),
    )

    assert statuses(report)[MEMORY] == ("success", "no stale entries; 3 repaired in this PR")
    body = compose_comment(report)
    assert "#### Repaired in this PR (verified from evidence)" in body
    assert body.count("- `AGENTS.md`:14") == 3
    assert "| Entry |" not in body


def test_unconfirmed_entries_listed_not_counted():
    hostile, path = "Ping @alice about #1 `now`", "a|b`/AGENTS.md"
    downgraded = {
        "label": Label.INSUFFICIENT_EVIDENCE, "source": "downgraded", "needs_human_review": False,
    }  # fmt: skip
    report = view(
        entries=(entry(text=hostile, file=path), entry("ent_b", "Second entry.", 20)),
        evidence=(evidence(subject="unconfirmed-subject"),),
        verdicts=(
            verdict(reason="VERIFIER_DISAGREED", **downgraded),
            verdict(
                "ent_b", reason="CITED_EVIDENCE_MISSING",
                cited_evidence=("@bob invented",), **downgraded,
            ),
        ),
        policy=policy(block_on_stale=True),
    )  # fmt: skip

    body = compose_comment(report)

    assert statuses(report)[MEMORY] == ("success", "no stale entries")
    section = body.split("#### Unconfirmed (not counted as findings)\n")[1].split("\n\n")[0]
    assert section.splitlines() == [
        f"- {code_span(path)}:14 {code_span(hostile)}: VERIFIER_DISAGREED",
        "- `AGENTS.md`:20 `Second entry.`: CITED_EVIDENCE_MISSING",
    ]
    assert "| Entry |" not in body
    assert "human review" not in body
    assert "@bob" not in body


def test_head_fact_missing_counts_as_finding():
    missing = verdict(
        "ent_new", reason="HEAD_FACT_MISSING", source="deterministic", needs_human_review=True
    )
    edited = verdict("ent_b", Label.INSUFFICIENT_EVIDENCE, "EDITED_IN_PR", source="not_evaluated")
    report = view(
        entries=(entry("ent_b", "Old wording.", 3, edited_in_pr=True),),
        head_entries=(entry("ent_new", "Run `scripts/gone.sh`.", 30),),
        evidence=(evidence(entry_id="ent_new", subject="scripts/gone.sh", detail="missing"),),
        verdicts=(missing, edited),
        policy=policy(block_on_stale=True),
    )

    assert statuses(report)[MEMORY] == ("failure", "1 stale entry; see comment")
    changed = compose_comment(report).split("#### Changed in this PR\n")[1]
    assert "`AGENTS.md`:30" in changed
    assert "STALE_FACT (HEAD_FACT_MISSING), needs human review" in changed
    assert "`AGENTS.md`:3 " in changed


def test_protected_rules_changed_section():
    protected = entry(protected=True, edited_in_pr=True, policy_rule_id="SEC-1")
    report = view(
        entries=(protected,),
        verdicts=(
            verdict(
                label=Label.INSUFFICIENT_EVIDENCE,
                reason="PROTECTED_ENTRY",
                needs_human_review=True,
            ),
        ),
    )

    body = compose_comment(report)

    assert "needs human review by policy owners (PROTECTED_ENTRY)" in body
    section = body.split("#### Protected rules changed in this PR\n")[1]
    assert "`AGENTS.md`:14" in section
    assert "rule `SEC-1`" in section


def test_notes_section():
    fork = make_trigger(head_repo_full_name="someone/fork")
    report = view(
        trigger=fork,
        entries=(entry(),),
        outcomes=(
            outcome("executed_before_cancel", "c" * 40, action="create_repair_branch"),
            outcome("failed", None, "boom @alice"),
        ),
        capped_count=3,
        capped_entry_ids=("ent_a",),
        deterministic_flags={"ent_a": ("DETERMINISTIC_PATH_MISSING",)},
        ignored_instruction_count=2,
        verifier_independent=False,
        policy_file_changed_in_pr=True,
        degraded_reason="MODEL_UNAVAILABLE",
        notes=("extra @bob",),
    )

    notes = compose_comment(report).split("#### Notes\n")[1]

    for fragment in (
        f"`create_repair_branch` completed before cancellation: `{'c' * 40}`",
        "`open_pull_request` not completed: failed `boom @alice`",
        "3 entries beyond the entry cap were not evaluated",
        "`AGENTS.md`:14: `DETERMINISTIC_PATH_MISSING`",
        "verifier not independent",
        "ignored embedded instructions in 2 entries",
        "policy.yml changed in this PR; changes take effect only after merge",
        "fork PR: no repair branch opened",
        "analysis did not complete: model unavailable: MODEL_UNAVAILABLE",
        "`extra @bob`",
    ):
        assert fragment in notes


def test_comment_stays_within_github_limit():
    ids = [f"ent_{i}" for i in range(600)]
    report = view(
        entries=tuple(entry(i, "x" * 200) for i in ids),
        verdicts=tuple(verdict(i, needs_human_review=True) for i in ids),
        incomplete_files=tuple(f"{'d' * 100}{i}/AGENTS.md" for i in range(600)),
    )

    body = compose_comment(report)

    assert len(body) < 65_536
    assert "more not shown" in body
    assert body.splitlines()[-1].startswith("Posted by ContextProof Agent (automation)")


def test_large_input_composes_in_bounded_time():
    ids = [f"ent_{i}" for i in range(20_000)]
    report = view(
        entries=tuple(entry(i, edited_in_pr=True, protected=True) for i in ids),
        verdicts=tuple(
            verdict(i, Label.INSUFFICIENT_EVIDENCE, "EDITED_IN_PR", source="not_evaluated")
            for i in ids
        ),
        capped_count=len(ids),
        capped_entry_ids=tuple(ids),
    )
    started = time.monotonic()

    body = compose_comment(report)

    assert time.monotonic() - started < 5
    assert len(body) < 65_536
    assert "and 19990 more" in body
