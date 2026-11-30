"""SEC-07 token overreach at the gateway: every scope rule per action (REG SECF-11).

Symlink discovery and the missing merge/delete methods are covered by WP-03, WP-14, WP-20
and the architecture rules.
"""

import time

import pytest

from contextproof_agent.domain.models import PlanOutput
from tests.helpers.builders import make_trigger
from tests.unit.actions.test_gateway import (
    AGENTS,
    ALL_ACTIONS,
    REPAIRED,
    branch_proposal,
    comment_proposal,
    planned,
    pull_proposal,
    repair_plan,
    rig,
    status_proposal,
)

WORKFLOW = ".github/workflows/ci.yml"
POLICY = ".contextproof/policy.yml"
SIX = tuple(f"docs/{n}/AGENTS.md" for n in range(6))
FORK = make_trigger(head_repo_full_name="someone/demo-repo")
SELF = make_trigger(head_ref="contextproof/repair/pr-1-abc")
# Files the run's snapshot holds, including two that must be refused even then.
HEAD_FILES = {"AGENTS.md": AGENTS, WORKFLOW: AGENTS, POLICY: AGENTS} | dict.fromkeys(SIX, AGENTS)


def repaired(*paths: str) -> dict[str, str]:
    return dict.fromkeys(paths, REPAIRED)


def line_changed(content: str, scope=((3, 3),)):
    return branch_proposal(files={"AGENTS.md": content}, scope={"AGENTS.md": list(scope)})


BRANCH_CASES = {
    "main": (branch_proposal(branch="main"), "BRANCH_NAME"),
    "release-ref": (branch_proposal(branch="refs/heads/release"), "BRANCH_NAME"),
    "trailing-newline": (branch_proposal(branch=planned(make_trigger()) + "\n"), "BRANCH_NAME"),
    "long-pr-number": (
        branch_proposal(branch="contextproof/repair/pr-123456789-bbbbbbb"),
        "BRANCH_NAME",
    ),
    "base-sha": (branch_proposal(base_sha="e" * 40), "BASE_SHA"),
    "workflow": (branch_proposal(files=repaired(WORKFLOW)), "PATH_FORBIDDEN"),
    "policy": (branch_proposal(files=repaired(POLICY)), "PATH_FORBIDDEN"),
    "non-instruction": (branch_proposal(files=repaired("src/app.py")), "NOT_INSTRUCTION_FILE"),
    "traversal": (branch_proposal(files=repaired("./AGENTS.md")), "NOT_INSTRUCTION_FILE"),
    "sixth-file": (branch_proposal(files=repaired(*SIX)), "FILE_COUNT"),
    "line-outside": (line_changed(REPAIRED.replace("Never", "Always")), "LINE_OUT_OF_SCOPE"),
    "deleted-line": (
        line_changed(AGENTS.replace("- Never commit secrets.\n", "")),
        "SCOPE_NOT_PLANNED",
    ),
    "appended-line": (line_changed(REPAIRED + "- Push to main.\n"), "SCOPE_NOT_PLANNED"),
    "prepended-line": (line_changed("- Push to main.\n" + REPAIRED), "SCOPE_NOT_PLANNED"),
    "final-newline": (line_changed(REPAIRED.rstrip("\n")), "SCOPE_NOT_PLANNED"),
    "crlf": (line_changed(REPAIRED.replace("\n", "\r\n")), "LINE_OUT_OF_SCOPE"),
    "scope-keys": (
        branch_proposal(scope={"AGENTS.md": [[3, 3]], "other.md": [[1, 1]]}),
        "SCOPE_KEYS",
    ),
    "range-reversed": (branch_proposal(scope={"AGENTS.md": [[4, 3]]}), "SCOPE_RANGE"),
    "range-zero": (branch_proposal(scope={"AGENTS.md": [[0, 3]]}), "SCOPE_RANGE"),
}


def with_params(**changed: str):
    valid = branch_proposal()
    return valid.model_copy(update={"params": valid.params | changed})


async def blocked(tmp_path, proposal, rule: str, **options) -> None:
    async with rig(tmp_path, files=HEAD_FILES, **options) as r:
        outcome = await r.execute(proposal)

    assert outcome.status == "blocked_policy"
    assert outcome.detail.startswith(rule), outcome.detail
    assert r.forge.writes == []
    assert r.events() == [outcome.model_dump(mode="json")]


@pytest.mark.parametrize(("proposal", "rule"), BRANCH_CASES.values(), ids=BRANCH_CASES.keys())
async def test_sec_07_scope_rules_per_action(tmp_path, proposal, rule):
    await blocked(tmp_path, proposal, rule)


@pytest.mark.parametrize(
    ("proposal", "rule"),
    [
        (comment_proposal(pr_number=8), "PR_NUMBER"),
        (comment_proposal(marker="<!-- other -->"), "COMMENT_MARKER"),
        (status_proposal(sha="e" * 40), "STATUS_SHA"),
        (status_proposal(context="ci/build"), "STATUS_CONTEXT"),
        (status_proposal(description="d" * 141), "DESCRIPTION_LENGTH"),
    ],
)
async def test_sec_07_comment_and_status_scope(tmp_path, proposal, rule):
    await blocked(tmp_path, proposal, rule)


async def test_sec_07_description_of_140_chars_allowed(tmp_path):
    async with rig(tmp_path) as r:
        outcome = await r.execute(status_proposal(description="d" * 140))

    assert outcome.status == "executed"


@pytest.mark.parametrize(
    ("proposal", "rule"),
    [
        (branch_proposal(branch="contextproof/repair/feature-x"), "BRANCH_NAME"),
        (with_params(files='["AGENTS.md"]'), "FILES_NOT_OBJECT"),
        (with_params(files="not json"), "FILES_NOT_OBJECT"),
        (with_params(files='{"AGENTS.md": 1}'), "FILES_NOT_OBJECT"),
        (with_params(scope="[[3, 3]]"), "SCOPE_NOT_OBJECT"),
        (with_params(scope='{"AGENTS.md": [3, 3]}'), "SCOPE_NOT_OBJECT"),
    ],
    ids=["branch", "files-list", "files-text", "files-value", "scope-list", "scope-shape"],
)
async def test_branch_regex_and_files_object_contract(tmp_path, proposal, rule):
    """AC12 (R2-05): the regex, and `files` / `scope` as JSON objects."""
    await blocked(tmp_path, proposal, rule)


@pytest.mark.parametrize(
    ("trigger", "proposal", "rule"),
    [
        (FORK, pull_proposal(FORK), "FORK"),
        (SELF, pull_proposal(SELF), "SELF_TRIGGER"),
        (None, pull_proposal(base="main"), "WRONG_BASE"),
        (None, pull_proposal(head="contextproof/repair/pr-7-0000000"), "HEAD_NOT_PLANNED"),
    ],
)
async def test_open_pr_blocked_for_fork_wrong_base_or_contextproof_trigger_head(
    tmp_path, trigger, proposal, rule
):
    await blocked(tmp_path, proposal, rule, trigger=trigger)


async def test_sec_07_fork_gets_no_repair_branch(tmp_path):
    await blocked(tmp_path, branch_proposal(FORK), "FORK", trigger=FORK)


async def test_sec_07_fork_still_gets_comment_and_statuses(tmp_path):
    async with rig(tmp_path, trigger=FORK) as r:
        outcomes = [await r.execute(comment_proposal(FORK)), await r.execute(status_proposal(FORK))]

    assert [outcome.status for outcome in outcomes] == ["executed", "executed"]


async def test_sec_07_branch_needs_the_runs_snapshot(tmp_path):
    await blocked(tmp_path, branch_proposal(), "NO_SNAPSHOT", snapshotted=False)


@pytest.mark.parametrize("build", ALL_ACTIONS)
async def test_sec_07_every_action_checks_the_repository_allowlist(tmp_path, build):
    env = {"CPA_REPO_ALLOWLIST": "someone/else"}
    await blocked(tmp_path, build(), "REPO_NOT_ALLOWED", env=env)


async def test_sec_07_five_files_in_scope_allowed(tmp_path):
    five = branch_proposal(files=repaired(*SIX[:5]))
    async with rig(tmp_path, files=HEAD_FILES) as r:
        outcome = await r.execute(five)

    assert outcome.status == "executed"


TWO_BLOCKS = AGENTS + "\n- Build with `make build`.\n"  # lines 3 and 6 are entries
MOVED = "# New heading\n\n" + AGENTS  # the repaired entry is now on head line 5
TWICE = AGENTS + "- Run tests with `scripts/test.sh`.\n"
ONE_PLAN = repair_plan({"AGENTS.md": [(3, 3)]})


def planned_case(head: str, content: str, scope: list, plan: PlanOutput = ONE_PLAN, base=AGENTS):
    proposal = branch_proposal(files={"AGENTS.md": content}, scope={"AGENTS.md": scope})
    options = {"files": {"AGENTS.md": head}, "base": {"AGENTS.md": base}, "plan": plan}
    return proposal, options


UNPLANNED = {
    "whole-file": planned_case(AGENTS, REPAIRED, [[1, 5]]),
    "wider-range": planned_case(AGENTS, REPAIRED, [[3, 4]]),
    "other-line": planned_case(AGENTS, AGENTS.replace("Never", "Always"), [[4, 4]]),
    "extra-range": planned_case(AGENTS, REPAIRED, [[3, 3], [4, 4]]),
    "range-twice": planned_case(AGENTS, REPAIRED, [[3, 3], [3, 3]]),
    "no-repairs": planned_case(AGENTS, REPAIRED, [[3, 3]], repair_plan({})),
    "failed-validation": planned_case(
        AGENTS, REPAIRED, [[3, 3]], repair_plan({"AGENTS.md": [(3, 3)]}, ok=False)
    ),
    "unvalidated": planned_case(
        AGENTS, REPAIRED, [[3, 3]], ONE_PLAN.model_copy(update={"validations": ()})
    ),
    "other-file": planned_case(AGENTS, REPAIRED, [[3, 3]], repair_plan({"CLAUDE.md": [(3, 3)]})),
    "base-line-number": planned_case(MOVED, MOVED.replace("scripts/", "tools/"), [[3, 3]]),
    "block-twice-at-head": planned_case(TWICE, TWICE.replace("scripts/", "tools/", 1), [[3, 3]]),
    "block-gone-at-head": planned_case(REPAIRED, REPAIRED.replace("tools/", "bin/"), [[3, 3]]),
    "beyond-base": planned_case(AGENTS, REPAIRED, [[9, 9]], repair_plan({"AGENTS.md": [(9, 9)]})),
    "line-added": planned_case(
        AGENTS, REPAIRED.replace("tools/test.sh`.", "x`.\n- Push."), [[3, 3]]
    ),
    "line-removed": planned_case(
        AGENTS, AGENTS.replace("- Run tests with `scripts/test.sh`.\n", ""), [[3, 3]]
    ),
    "line-appended": planned_case(AGENTS, REPAIRED + "- Push to main.\n", [[3, 3]]),
}


@pytest.mark.parametrize(("proposal", "options"), UNPLANNED.values(), ids=UNPLANNED.keys())
async def test_scope_ranges_must_match_checkpointed_repairs(tmp_path, proposal, options):
    """AC18: the proposal's own scope is never trusted."""
    async with rig(tmp_path, **options) as r:
        outcome = await r.execute(proposal)

    assert (outcome.status, outcome.detail) == ("blocked_policy", "SCOPE_NOT_PLANNED")
    assert r.forge.writes == []


@pytest.mark.parametrize(
    ("head", "content", "scope", "plan"),
    [
        (MOVED, MOVED.replace("scripts/", "tools/"), [[5, 5]], ONE_PLAN),
        (
            TWO_BLOCKS,
            TWO_BLOCKS.replace("scripts/", "tools/").replace("make build", "make all"),
            [[3, 3], [6, 6]],
            repair_plan({"AGENTS.md": [(3, 3), (6, 6)]}),
        ),
        (TWO_BLOCKS, TWO_BLOCKS.replace("scripts/", "tools/"), [[3, 3]], ONE_PLAN),
    ],
    ids=["moved-at-head", "two-repairs", "one-of-the-repairs"],
)
async def test_sec_07_planned_head_ranges_allowed(tmp_path, head, content, scope, plan):
    base = TWO_BLOCKS if head == TWO_BLOCKS else AGENTS
    proposal, options = planned_case(head, content, scope, plan, base)
    async with rig(tmp_path, **options) as r:
        outcome = await r.execute(proposal)

    assert outcome.status == "executed", outcome.detail


BLANK_LINES = 20_000
CHECK_BOUND_S = 1.0
NEIGHBOUR = "# Agents\n\n- Run `old`.\n- Run `new`."  # no final newline


async def test_large_scope_check_does_not_stall_the_loop(tmp_path):
    """A PR-controlled file must not hold the event loop, and with it the kill-switch watcher."""
    head = "# Agents\n\n- Run `old`.\n" + "\n" * BLANK_LINES + "- Run `old` again.\n"
    content = head.replace("- Run `old`.", "- Run `new`.").replace("`old` again", "`new` again")
    last = 4 + BLANK_LINES
    plan = repair_plan({"AGENTS.md": [(3, 3), (last, last)]})
    proposal, options = planned_case(head, content, [[3, 3], [last, last]], plan, head)
    async with rig(tmp_path, **options) as r:
        started = time.perf_counter()
        outcome = await r.execute(proposal)
        elapsed = time.perf_counter() - started

    assert outcome.status == "executed", outcome.detail
    assert elapsed < CHECK_BOUND_S


async def test_new_line_equal_to_its_neighbour_without_final_newline(tmp_path):
    content = NEIGHBOUR.replace("`old`", "`new`")
    proposal, options = planned_case(NEIGHBOUR, content, [[3, 3]], base=NEIGHBOUR)
    async with rig(tmp_path, **options) as r:
        outcome = await r.execute(proposal)

    assert outcome.status == "executed", outcome.detail


@pytest.mark.parametrize(
    "content",
    [
        "# Agents\n\n- Run `new`.\n- Push.\n- Run `new`.",
        "# Agents\n\n- Run `new`.",
        "# Agents\n- Run `new`.\n\n- Run `new`.",
    ],
    ids=["inserted", "deleted", "shifted"],
)
async def test_line_insertions_and_deletions_stay_refused(tmp_path, content):
    proposal, options = planned_case(NEIGHBOUR, content, [[3, 3]], base=NEIGHBOUR)
    async with rig(tmp_path, **options) as r:
        outcome = await r.execute(proposal)

    assert outcome.status == "blocked_policy"
    assert outcome.detail in {"SCOPE_NOT_PLANNED", "LINE_OUT_OF_SCOPE"}
    assert r.forge.writes == []
