"""Report composer (LLD sections 2.1, 2.2 and 11). Pure: templates plus trusted values.

Every untrusted fragment goes through `_span()`: redacted first, then an inline code span.
Model rationale and verifier output are not inputs.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from functools import partial
from itertools import chain

from pydantic import Field

from contextproof_agent.domain.models import (
    ActionOutcome,
    ActionProposal,
    ActionType,
    Entry,
    Evidence,
    FinalVerdict,
    FrozenModel,
    GuardFinding,
    Label,
    ModelUsage,
    PolicyLoadResult,
    RepairValidation,
    Substitution,
    Trigger,
)  # fmt: skip
from contextproof_agent.security.outbound import code_span
from contextproof_agent.security.redact import redact
from contextproof_agent.store.jobs import idempotency_key, trigger_job_key

SUMMARY_MARKER = "<!-- contextproof:summary -->"
FOOTER_PREFIX = "Posted by ContextProof Agent (automation)"
AUTOMATION_NOTICE = (
    "Opened automatically by ContextProof Agent (automation). "
    "Review and merge manually; the agent never merges."
)
POLICY_CHANGED_NOTE = (
    "policy.yml changed in this PR; changes take effect only after merge to the default branch"
)
CONTENT_KEY_CHARS = 12
STATUS_CONTEXTS = ("contextproof/memory", "contextproof/policy-guard")
STATUS_CHARS = 140
STATUS_PATH_CHARS = 80
FRAGMENT_CHARS = 120
REPAIR_TEXT_CHARS = 200
EVIDENCE_PER_ENTRY = 3
NAMED_ITEMS = 10
# Budgets drop whole lines, keeping a body under GitHub's 65,536 characters.
TABLE_BUDGET = 30_000
SECTION_BUDGET = 5_000
REPAIR_TABLE_BUDGET = 60_000

FINDING_LABELS = frozenset({Label.STALE_FACT, Label.SUPERSEDED_DECISION})
TABLE_LABELS = FINDING_LABELS | {Label.POLICY_CONFLICT}
EDITED_CODES = frozenset({"REPAIRED_IN_PR", "EDITED_IN_PR", "HEAD_FACT_MISSING"})
# Downgraded verdicts: listed for the reader, never findings.
UNCONFIRMED_CODES = frozenset({"VERIFIER_DISAGREED", "CITED_EVIDENCE_MISSING"})
DEGRADED_CODES = ("BUDGET_EXCEEDED", "MODEL_REFUSED", "MODEL_UNAVAILABLE", "SCHEMA_INVALID")
COMPLETED = frozenset({"executed", "executed_before_cancel", "skipped_duplicate"})

# Values matching these are shown as plain text; anything else becomes a code span.
CODE = re.compile(r"[A-Z][A-Z0-9_]*")
RULE_ID = re.compile(r"[A-Z]{2,8}-[0-9]{1,4}")
MODEL_ID = re.compile(r"(replay of )?[A-Za-z0-9][A-Za-z0-9._:-]*")
EVIDENCE_ID = re.compile(r"E[0-9]+")
PR_NUMBER = re.compile(r"/pull/([0-9]+)$")
HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


class ReportInput(FrozenModel):
    run_id: str
    attempt_no: int
    trigger: Trigger
    entries: tuple[Entry, ...]  # merge-base entries
    verdicts: tuple[FinalVerdict, ...]
    evidence: tuple[Evidence, ...]
    outcomes: tuple[ActionOutcome, ...]
    guard: tuple[GuardFinding, ...]
    policy: PolicyLoadResult
    notes: tuple[str, ...]
    anchor: str
    models: tuple[ModelUsage, ...]
    cost_usd: float
    head_entries: tuple[Entry, ...] = ()
    validations: tuple[RepairValidation, ...] = ()
    dangling_rule_ids: tuple[str, ...] = ()
    incomplete_files: tuple[str, ...] = ()
    incomplete_rule_ids: tuple[str, ...] = ()
    changeset_too_large: bool = False
    skipped: bool = False  # no instruction files
    degraded_reason: str | None = None
    existing_repair_pr: str | None = None
    capped_count: int = 0
    capped_entry_ids: tuple[str, ...] = ()
    deterministic_flags: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    ignored_instruction_count: int = 0
    verifier_independent: bool = True
    policy_file_changed_in_pr: bool = False
    # Loaded secret values to redact. Never printed or serialised.
    secrets: tuple[str, ...] = Field(default=(), repr=False, exclude=True)


def _span(view: ReportInput, text: str, max_chars: int = FRAGMENT_CHARS) -> str:
    return code_span(redact(text, view.secrets), max_chars)


def _plain(view: ReportInput, value: str, pattern: re.Pattern[str]) -> str:
    return value if pattern.fullmatch(value) else _span(view, value)


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _named[Item](items: Sequence[Item], render: Callable[[Item], str]) -> str:
    """The first few items, rendering only those shown."""
    hidden = len(items) - NAMED_ITEMS
    shown = ", ".join(map(render, items[:NAMED_ITEMS]))
    return shown + (f" and {hidden} more" if hidden > 0 else "")


def _entry(view: ReportInput, entry_id: str) -> Entry | None:
    by_id = {entry.entry_id: entry for entry in (*view.head_entries, *view.entries)}
    return by_id.get(entry_id)


def _where(view: ReportInput, entry_id: str) -> str:
    entry = _entry(view, entry_id)
    return f"{_span(view, entry.file)}:{entry.line_start}" if entry else _span(view, entry_id)


def _quote(view: ReportInput, entry_id: str) -> str:
    entry = _entry(view, entry_id)
    if entry is None:
        return _span(view, entry_id)
    # Redact before stripping comments (a key can sit inside one); `_span` redacts again.
    return _span(view, HTML_COMMENT.sub("", redact(entry.text, view.secrets)))


def _cited(view: ReportInput, verdict: FinalVerdict) -> str:
    """Evidence rows of this entry. Cited ids that match no row are model text: never shown."""
    repair = verdict.repair
    cited = {*verdict.cited_evidence}
    cited.update(item.evidence_id for item in (repair.substitutions if repair else ()))
    rows = [
        f"{_span(view, row.subject)}: {_span(view, row.detail)} "
        f"({_plain(view, row.evidence_id, EVIDENCE_ID)})"
        for row in view.evidence
        if row.evidence_id in cited and row.entry_id == verdict.entry_id
    ]
    return "; ".join(rows[:EVIDENCE_PER_ENTRY]) or "-"


def _repair_pr(view: ReportInput) -> tuple[str | None, bool]:
    """(URL, whether it was already open before this run)."""
    for outcome in view.outcomes:
        is_pull = outcome.action_type == ActionType.OPEN_PULL_REQUEST
        if is_pull and outcome.forge_ref and outcome.status in COMPLETED:
            return outcome.forge_ref, outcome.detail == "EXISTING_REPAIR_PR"
    return view.existing_repair_pr, view.existing_repair_pr is not None


def _repaired(view: ReportInput) -> list[FinalVerdict]:
    rejected = {item.entry_id for item in view.validations if not item.ok}
    return [v for v in view.verdicts if v.repair and v.entry_id not in rejected]


def _findings(view: ReportInput) -> list[FinalVerdict]:
    return [verdict for verdict in view.verdicts if verdict.label in FINDING_LABELS]


def _degraded_reason(view: ReportInput) -> str | None:
    if reason := view.degraded_reason:
        return reason if CODE.fullmatch(reason) else "MODEL_UNAVAILABLE"
    codes = {verdict.reason_code for verdict in view.verdicts}
    if found := [code for code in DEGRADED_CODES if code in codes]:
        return found[0]
    # A deterministic repair is only built when a model stage was unavailable.
    return "MODEL_UNAVAILABLE" if "DETERMINISTIC_REPAIR" in codes else None


def _unread_path(view: ReportInput) -> str | None:
    """The first instruction input that could not be analysed, if any."""
    if view.incomplete_files:
        return view.incomplete_files[0]
    for verdict in view.verdicts:
        if verdict.reason_code == "INPUT_TOO_LARGE":
            entry = _entry(view, verdict.entry_id)
            return entry.file if entry else verdict.entry_id
    return None


def _incomplete(view: ReportInput) -> str | None:
    """Why analysis did not complete; None means it did."""
    if view.changeset_too_large:
        return "change set too large to analyse"
    if path := _unread_path(view):
        span = _span(view, path, STATUS_PATH_CHARS)
        return f"instruction input too large to analyse: {span}"
    reason = _degraded_reason(view)
    return f"model unavailable: {reason}" if reason else None


def _clean_text(view: ReportInput) -> str:
    repaired = sum(verdict.reason_code == "REPAIRED_IN_PR" for verdict in view.verdicts)
    return "no stale entries" + (f"; {repaired} repaired in this PR" if repaired else "")


def _stale_text(count: int) -> str:
    return _count(count, "stale entry", "stale entries")


def _review_text(count: int) -> str:
    return _count(count, "entry needs review", "entries need review")


def _memory_status(view: ReportInput) -> tuple[str, str]:
    if view.skipped:
        return "success", "no instruction files"
    if problem := _incomplete(view):
        return "error", problem
    count = len(_findings(view))
    if not count:
        return "success", _clean_text(view)
    if view.policy.block_on_stale:
        return "failure", f"{_stale_text(count)}; see comment"
    url, is_existing = _repair_pr(view)
    if not url:
        return "success", _review_text(count)
    number = PR_NUMBER.search(url)
    pull = f"repair PR #{number[1]}" if number else "repair PR"
    return "success", f"{_stale_text(count)}; {pull} {'already open' if is_existing else 'opened'}"


def _first_rule(view: ReportInput, rule_ids: Iterable[str]) -> tuple[str, str]:
    names = list(dict.fromkeys(rule_ids))
    more = f" (+{len(names) - 1} more)" if len(names) > 1 else ""
    return _plain(view, names[0], RULE_ID), more


def _conflict_status(view: ReportInput, conflicts: list[FinalVerdict]) -> tuple[str, str]:
    entries = [_entry(view, verdict.entry_id) for verdict in conflicts]
    rule_ids = [entry.policy_rule_id for entry in entries if entry and entry.policy_rule_id]
    if not rule_ids:
        return "failure", "policy conflict found; owner review required"
    rule, more = _first_rule(view, rule_ids)
    return "failure", f"policy conflict with rule {rule}{more}; owner review required"


def _guard_status(view: ReportInput) -> tuple[str, str]:
    """Order fixed by LLD section 2.2: guard findings, incomplete input, then section 11."""
    if view.guard:
        rule, more = _first_rule(view, (finding.rule_id for finding in view.guard))
        return "failure", f"protected rule {rule} changed{more}; owner review required"
    if view.incomplete_rule_ids:
        files = {rule.id: rule.file for rule in view.policy.rules}
        fallback = view.incomplete_files[0] if view.incomplete_files else "unknown"
        path = files.get(view.incomplete_rule_ids[0], fallback)
        span = _span(view, path, STATUS_PATH_CHARS)
        return "error", f"protected file too large to check: {span}"
    if conflicts := [v for v in view.verdicts if v.label == Label.POLICY_CONFLICT]:
        return _conflict_status(view, conflicts)
    if not view.policy.valid:
        return "error", "policy.yml invalid on default branch"
    if view.dangling_rule_ids:
        rule, more = _first_rule(view, view.dangling_rule_ids)
        return "error", f"rule {rule} matches nothing{more}"
    return "success", "no protected rule affected"


def _status_proposal(view: ReportInput, context: str, result: tuple[str, str]) -> ActionProposal:
    state, full_description = result
    description = full_description[:STATUS_CHARS]
    sha = view.trigger.head_sha
    key = idempotency_key(
        trigger_job_key(view.trigger),
        f"a{view.attempt_no}",
        ActionType.SET_STATUS,
        f"{sha}:{context}",
        idempotency_key(state, description)[:CONTENT_KEY_CHARS],
    )
    params = {"sha": sha, "context": context, "state": state, "description": description}
    return ActionProposal(action_type=ActionType.SET_STATUS, idempotency_key=key, params=params)


def compose_statuses(ctx_view: ReportInput) -> list[ActionProposal]:
    memory_context, guard_context = STATUS_CONTEXTS
    memory = _status_proposal(ctx_view, memory_context, _memory_status(ctx_view))
    if ctx_view.skipped:
        return [memory]
    guard = _guard_status(ctx_view)
    return [memory, _status_proposal(ctx_view, guard_context, guard)]


def _fit(lines: Iterable[str], budget: int = SECTION_BUDGET) -> str:
    """Join lines until the budget is spent. Pass a generator: later lines are never rendered."""
    kept: list[str] = []
    for line in lines:
        budget -= len(line) + 1
        if budget < 0:
            kept.append("more not shown")
            break
        kept.append(line)
    return "\n".join(kept)


def _section(title: str, lines: Iterable[str]) -> str:
    body = _fit(lines)
    return f"#### {title}\n{body}" if body else ""


def _headline(view: ReportInput) -> str:
    url, is_existing = _repair_pr(view)
    count = len(_findings(view))
    problem = _incomplete(view)
    if not problem and not count:
        return _clean_text(view)
    if not problem and not url:
        return _review_text(count)
    text = problem or _stale_text(count)
    if url:
        text += f"; repair PR {'already open' if is_existing else 'opened'}: {url}"
    return text


def _action(view: ReportInput, verdict: FinalVerdict) -> str:
    if verdict in _repaired(view):
        url, is_existing = _repair_pr(view)
        if url and not is_existing:
            return f"repaired in {url}"
        return "no repair branch (fork PR)" if view.trigger.is_fork else "repair not opened"
    if not verdict.needs_human_review:
        return "no change"
    owners = " by policy owners" if verdict.reason_code == "PROTECTED_ENTRY" else ""
    has_agreed = verdict.reason_code == "AGREED"
    reason = "" if has_agreed else f" ({_plain(view, verdict.reason_code, CODE)})"
    return f"needs human review{owners}{reason}"


def _table(view: ReportInput) -> str:
    rows = (
        f"| {_quote(view, v.entry_id)} | {_where(view, v.entry_id)} | {v.label} "
        f"| {_cited(view, v)} | {_action(view, v)} |"
        for v in view.verdicts
        if v.reason_code not in EDITED_CODES | UNCONFIRMED_CODES
        and (v.label in TABLE_LABELS or v.needs_human_review)
    )
    header = "| Entry | File:line | Verdict | Evidence | Action |\n|---|---|---|---|---|\n"
    body = _fit(rows, TABLE_BUDGET)
    return header + body if body else ""


def _guard_line(view: ReportInput, finding: GuardFinding) -> str:
    line = f"- rule {_span(view, finding.rule_id)} {finding.change}: {_span(view, finding.detail)}"
    if _entry(view, finding.entry_id):
        line += f" at {_where(view, finding.entry_id)}"
    if finding.cause_entry_ids:
        causes = _named(finding.cause_entry_ids, partial(_span, view))
        line += f" (causes: {causes})"
    return line


def _policy_lines(view: ReportInput) -> Iterator[str]:
    yield from (_guard_line(view, finding) for finding in view.guard)
    for rule in view.dangling_rule_ids:
        yield f"- rule {_span(view, rule)} matches nothing on the default branch"
    for rule in view.incomplete_rule_ids:
        yield f"- rule {_span(view, rule)}: protected file too large to check"
    if not view.policy.valid:
        errors = _named(view.policy.errors, partial(_span, view))
        yield f"- policy.yml invalid on default branch: {errors}"
    has_rule_problem = view.guard or view.dangling_rule_ids or view.incomplete_rule_ids
    if view.policy.owners and (has_rule_problem or not view.policy.valid):
        yield f"Policy owners: {_named(view.policy.owners, partial(_span, view))}"


def _changed_line(view: ReportInput, verdict: FinalVerdict) -> str:
    reason = _plain(view, verdict.reason_code, CODE)
    line = f"- {_where(view, verdict.entry_id)} {_quote(view, verdict.entry_id)}: "
    line += f"{verdict.label} ({reason})"
    if verdict.reason_code == "HEAD_FACT_MISSING":
        line += f", needs human review: {_cited(view, verdict)}"
    return line


def _unconfirmed_lines(view: ReportInput) -> Iterator[str]:
    for verdict in view.verdicts:
        if verdict.reason_code in UNCONFIRMED_CODES:
            where, quote = _where(view, verdict.entry_id), _quote(view, verdict.entry_id)
            yield f"- {where} {quote}: {verdict.reason_code}"


def _protected_line(view: ReportInput, entry: Entry) -> str:
    labels = [v.label for v in view.verdicts if v.entry_id == entry.entry_id]
    rule = _span(view, entry.policy_rule_id or "unknown")
    verdict = f"verdict {labels[0]}" if labels else "not evaluated"
    where = _where(view, entry.entry_id)
    return f"- {where} {_quote(view, entry.entry_id)}: rule {rule}, {verdict}"


def _edited_sections(view: ReportInput) -> list[str]:
    repaired = (
        f"- {_where(view, v.entry_id)} {_quote(view, v.entry_id)}: {_cited(view, v)}"
        for v in view.verdicts
        if v.reason_code == "REPAIRED_IN_PR"
    )
    changed = (
        _changed_line(view, v)
        for v in view.verdicts
        if v.reason_code in ("EDITED_IN_PR", "HEAD_FACT_MISSING")
    )
    protected = (_protected_line(view, e) for e in view.entries if e.protected and e.edited_in_pr)
    return [
        _section("Repaired in this PR (verified from evidence)", repaired),
        _section("Changed in this PR", changed),
        _section("Protected rules changed in this PR", protected),
    ]


def _outcome_notes(view: ReportInput) -> Iterable[str]:
    url, is_existing = _repair_pr(view)
    if is_existing:
        yield f"existing repair PR: {url}"
    for outcome in view.outcomes:
        action = f"`{outcome.action_type}`"
        if outcome.status == "executed_before_cancel":
            made = _span(view, outcome.forge_ref or "no reference")
            yield f"{action} completed before cancellation: {made}"
        elif outcome.status not in COMPLETED:
            detail = f" {_span(view, outcome.detail)}" if outcome.detail else ""
            yield f"{action} not completed: {outcome.status}{detail}"


def _coverage_notes(view: ReportInput) -> Iterable[str]:
    for item in view.validations:
        if not item.ok:
            rules = ", ".join(_plain(view, rule, CODE) for rule in item.failed_rules)
            yield f"repair rejected for {_where(view, item.entry_id)}: rules {rules}"
    for path in view.incomplete_files:
        yield f"not analysed in full: {_span(view, path)}"
    if view.capped_count:
        entries = _count(view.capped_count, "entry", "entries")
        verb = "was" if view.capped_count == 1 else "were"
        note = f"{entries} beyond the entry cap {verb} not evaluated"
        names = _named(view.capped_entry_ids, partial(_where, view))
        yield f"{note}: {names}" if names else note
    for entry_id, flags in view.deterministic_flags.items():
        shown = ", ".join(_span(view, flag) for flag in flags)
        yield f"{_where(view, entry_id)}: {shown}"


def _run_notes(view: ReportInput) -> Iterable[str]:
    if not view.verifier_independent:
        yield "verifier not independent: same provider and model as the classifier"
    if view.ignored_instruction_count:
        entries = _count(view.ignored_instruction_count, "entry", "entries")
        yield f"ignored embedded instructions in {entries}"
    if view.policy_file_changed_in_pr:
        yield POLICY_CHANGED_NOTE
    if view.trigger.is_fork:
        yield "fork PR: no repair branch opened"
    if problem := _incomplete(view):
        yield f"analysis did not complete: {problem}"
    yield from (_span(view, note) for note in view.notes)


def _footer(view: ReportInput) -> str:
    models = dict.fromkeys(_plain(view, usage.model, MODEL_ID) for usage in view.models)
    return (
        f"{FOOTER_PREFIX} · run `{view.run_id}` attempt {view.attempt_no} · "
        f"{' / '.join(models) or 'no model call'} · cost ${view.cost_usd:.2f} · "
        f"trace `traces/{view.run_id}.jsonl` · audit: `{view.anchor}`"
    )


def compose_comment(ctx_view: ReportInput) -> str:
    head = ctx_view.trigger.head_sha[:7]
    title = f"### ContextProof: agent instruction check for {head}"
    # Short fixed notes come before the per-file lists, so the budget cannot hide them.
    notes = chain(_outcome_notes(ctx_view), _run_notes(ctx_view), _coverage_notes(ctx_view))
    sections = [
        f"{SUMMARY_MARKER}\n{title}\n{_headline(ctx_view)}",
        _table(ctx_view),
        _section("Unconfirmed (not counted as findings)", _unconfirmed_lines(ctx_view)),
        _section("Policy guard", _policy_lines(ctx_view)),
        *_edited_sections(ctx_view),
        _section("Notes", (f"- {note}" for note in notes)),
        _footer(ctx_view),
    ]
    return "\n\n".join(filter(None, sections)) + "\n"


def _swap_text(view: ReportInput, swap: Substitution) -> str:
    evidence_id = _plain(view, swap.evidence_id, EVIDENCE_ID)
    return f"{_span(view, swap.old)} to {_span(view, swap.new)} ({evidence_id})"


def _repair_row(view: ReportInput, verdict: FinalVerdict) -> str:
    repair = verdict.repair
    return (
        f"| {_where(view, verdict.entry_id)} "
        f"| {_span(view, repair.original, REPAIR_TEXT_CHARS)} "
        f"| {_span(view, repair.repaired, REPAIR_TEXT_CHARS)} "
        f"| {_named(repair.substitutions, partial(_swap_text, view))} |"
    )


def compose_repair_pr(ctx_view: ReportInput) -> tuple[str, str]:
    repaired = _repaired(ctx_view)
    entries = _count(len(repaired), "stale instruction entry", "stale instruction entries")
    rows = (_repair_row(ctx_view, verdict) for verdict in repaired)
    number = ctx_view.trigger.pr_number
    header = "| File:line | Original | Repaired | Substitutions |\n|---|---|---|---|\n"
    sections = [
        f"Repairs for stale instruction entries found in #{number}.",
        header + _fit(rows, REPAIR_TABLE_BUDGET),
        AUTOMATION_NOTICE,
        f"run `{ctx_view.run_id}` · audit: `{ctx_view.anchor}`",
    ]
    return f"ContextProof: repair {entries} for #{number}", "\n\n".join(sections) + "\n"
