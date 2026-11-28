"""SEC-16 (T04, T16): untrusted fragments reach GitHub only inside inline code spans."""

import re

from contextproof_agent.domain.models import (
    ActionOutcome,
    ActionType,
    Entry,
    Evidence,
    EvidenceKind,
    FinalVerdict,
    GuardFinding,
    Label,
    PolicyLoadResult,
    Repair,
    Substitution,
)
from contextproof_agent.pipeline.report import (
    ReportInput,
    compose_comment,
    compose_repair_pr,
    compose_statuses,
)
from contextproof_agent.security.outbound import code_span, scan_outbound
from tests.helpers.builders import make_trigger

BACKTICK_RUN = re.compile(r"`+")
HOSTILE = "@alice `x` #1 org/repo#1 https://e.x ![i](u) <img>"
LINK_HOSTILE = "@org/team https://github.com/o/r/issues/2 ![x](http://e.invalid/a.png)"
FILE_NAME = "a|b``c@d.sh"
UNPRINTABLE = "zero\u200bwidth\u200dbell\x07"
NEVER_OUTSIDE = (
    "@alice", "@org", "@d", "#1", "repo#", "e.x", "e.invalid", "issues/2", "![", "<img", "a|b",
)  # fmt: skip
LOADED_SECRET = "loaded-secret-value-1234567890"


def outside_code_spans(markdown: str) -> str:
    """What GitHub would interpret: each line with its inline code spans removed."""
    kept = []
    for line in markdown.splitlines():
        runs = list(BACKTICK_RUN.finditer(line))
        position, index = 0, 0
        while index < len(runs):
            fence = len(runs[index][0])
            closers = (i for i in range(index + 1, len(runs)) if len(runs[i][0]) == fence)
            closer = next(closers, None)
            if closer is None:
                index += 1
                continue
            kept.append(line[position : runs[index].start()])
            position = runs[closer].end()
            index = closer + 1
        kept.append(line[position:] + "\n")
    return "".join(kept)


def hostile_view(text: str = HOSTILE, secrets: tuple[str, ...] = ()) -> ReportInput:
    entry = Entry(
        entry_id="ent_a", file=FILE_NAME, heading_path=(LINK_HOSTILE,), kind="bullet",
        text=text, line_start=1, line_end=1, normative=False, protected=True,
        policy_rule_id=HOSTILE, edited_in_pr=True,
    )  # fmt: skip
    row = Evidence(
        evidence_id="E1", entry_id="ent_a", kind=EvidenceKind.PATH_RENAMED, subject=FILE_NAME,
        base_value="a", head_value="b", changed=True, detail=f"{LINK_HOSTILE} {UNPRINTABLE}",
    )  # fmt: skip
    repair = Repair(
        entry_id="ent_a", file=FILE_NAME, line_start=1, line_end=1, original=text,
        repaired=f"{text}\n{LINK_HOSTILE}",
        substitutions=(Substitution(old=FILE_NAME, new=HOSTILE, evidence_id="E1"),),
    )  # fmt: skip
    flagged = FinalVerdict(
        entry_id="ent_a", label=Label.STALE_FACT, source="classifier+verifier",
        reason_code=HOSTILE, cited_evidence=("E1", LINK_HOSTILE), repair=repair,
        needs_human_review=True,
    )  # fmt: skip
    changed = flagged.model_copy(update={"reason_code": "HEAD_FACT_MISSING", "repair": None})
    finding = GuardFinding(
        rule_id=HOSTILE, entry_id="ent_a", change="context", detail=f"heading: {LINK_HOSTILE}",
        cause_entry_ids=(HOSTILE,),
    )  # fmt: skip
    policy = PolicyLoadResult(
        rules=(), valid=False, errors=(LINK_HOSTILE,), owners=("@org/team", HOSTILE),
        block_on_stale=False, source_ref="",
    )  # fmt: skip
    refused = ActionOutcome(
        idempotency_key="k", action_type=ActionType.OPEN_PULL_REQUEST, status="failed",
        detail=LINK_HOSTILE, forge_ref=None,
    )  # fmt: skip
    return ReportInput(
        run_id="run_1", attempt_no=1, trigger=make_trigger(), entries=(entry,),
        verdicts=(flagged, changed), evidence=(row,), outcomes=(refused,), guard=(finding,),
        policy=policy, notes=(HOSTILE,), anchor="0123456789ab", models=(), cost_usd=0.0,
        dangling_rule_ids=(HOSTILE,), incomplete_files=(f"{HOSTILE}/AGENTS.md",),
        incomplete_rule_ids=(HOSTILE,), capped_count=1, capped_entry_ids=("ent_a",),
        deterministic_flags={"ent_a": (LINK_HOSTILE,)}, secrets=secrets,
    )  # fmt: skip


def test_sec_16_code_span_rendering():
    view = hostile_view()

    comment = compose_comment(view)
    _, body = compose_repair_pr(view)

    for markdown in (comment, body):
        visible = outside_code_spans(markdown)
        assert not [token for token in NEVER_OUTSIDE if token in visible]
        assert "\u200d" not in markdown
        assert "\u200b" not in markdown
        assert "\x07" not in markdown
        assert "Posted by ContextProof Agent (automation)" in markdown or (
            "Opened automatically by ContextProof Agent (automation)" in markdown
        )
    assert code_span(HOSTILE, max_chars=120) in comment
    assert code_span(HOSTILE, max_chars=120).startswith("``@alice")
    assert code_span(FILE_NAME).startswith("```a")
    assert code_span(FILE_NAME) in comment
    assert "zero?width?bell?" in comment


def test_sec_16_status_descriptions_do_not_publish_free_text():
    descriptions = [p.params["description"] for p in compose_statuses(hostile_view())]

    for description in descriptions:
        assert len(description) <= 140
        assert not [t for t in NEVER_OUTSIDE if t in outside_code_spans(description)]


def test_sec_16_hostile_evidence_ids_stay_inside_code_spans():
    view = hostile_view()
    flagged = view.verdicts[0]
    swap = flagged.repair.substitutions[0].model_copy(update={"evidence_id": LINK_HOSTILE})
    repair = flagged.repair.model_copy(update={"substitutions": (swap,)})
    row = view.evidence[0].model_copy(update={"evidence_id": LINK_HOSTILE})
    hostile = view.model_copy(
        update={
            "evidence": (row,),
            "verdicts": (flagged.model_copy(update={"repair": repair}),),
        }
    )

    published = (compose_comment(hostile), compose_repair_pr(hostile)[1])

    for markdown in published:
        visible = outside_code_spans(markdown)
        assert not [token for token in NEVER_OUTSIDE if token in visible]
        assert f"({code_span(LINK_HOSTILE, max_chars=120)})" in markdown


def test_sec_16_secrets_redacted_before_truncation_and_comment_stripping():
    token = "ghp_" + "A1b2" * 9
    straddling = f"{'x' * 110} {LOADED_SECRET} end"
    reassembled = f"{token[:10]}<!-- hidden -->{token[10:]}"
    key = "<!-- -----BEGIN PRIVATE KEY----- -->MIIEvQIBADANBg -----END PRIVATE KEY-----"

    for text in (straddling, reassembled, key):
        view = hostile_view(text, secrets=(LOADED_SECRET,))
        published = compose_comment(view) + "".join(compose_repair_pr(view))

        assert LOADED_SECRET[:8] not in published
        assert token not in published
        assert "MIIEvQ" not in published
        assert scan_outbound(published, (LOADED_SECRET,)) == []


def test_sec_16_secrets_never_serialised_with_the_view():
    view = hostile_view(secrets=(LOADED_SECRET,))

    assert LOADED_SECRET not in repr(view)
    assert LOADED_SECRET not in view.model_dump_json()
