"""WP-21 judge path: demo repository, `demo run` and `demo kill` (no network, no live model)."""

import asyncio
import hashlib
import shutil
import socket
from pathlib import Path

import pytest

from contextproof_agent.cli import main
from contextproof_agent.config import load_settings
from contextproof_agent.domain.models import EvidenceBundle, EvidenceKind, Label, PlanOutput
from contextproof_agent.gitutil import run_git
from contextproof_agent.harness.demo import DemoSession, RunSummary, demo_runs
from contextproof_agent.harness.demo_repo import (
    AGENTS_LINES,
    DEMO_PR_BRANCHES,
    DROP_AUTH_RULE,
    KILL_DEMO,
    MAIN,
    MOVE_TESTS,
    SEC_1_LINE,
    SWAP_TEST_RUNNER,
    DemoRepoError,
    build_demo_repo,
)
from contextproof_agent.model.provider import (
    ClassifyOutput,
    ClassifyRequest,
    ClassifyResult,
    EntryForModel,
    ModelUsage,
    ModelVerdict,
    ModelVerification,
    VerifyOutput,
    VerifyRequest,
    VerifyResult,
)
from contextproof_agent.security.egress import EgressClient
from contextproof_agent.security.outbound import scan_outbound

ROOT = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = ROOT / ".env.example"
REPLAY_DIR = ROOT / "examples" / "replay"
REPAIR_REFS = "refs/heads/contextproof/"
REPAIR = "create_repair_branch"
MEMORY = "contextproof/memory"
POLICY_GUARD = "contextproof/policy-guard"
FAST_GRACE_MS = "50"
DEMO_GRACE_MS = "1500"

HOSTILE_GITCONFIG = """[user]
    name = Hostile
    email = hostile@example.invalid
[commit]
    gpgsign = true
[core]
    hooksPath = /nonexistent
[init]
    defaultBranch = trunk
"""


@pytest.fixture
def hostile_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(HOSTILE_GITCONFIG)
    monkeypatch.setenv("HOME", str(home))
    return home


async def test_demo_repo_shas_reproducible(tmp_path, hostile_home):
    first = await build_demo_repo(tmp_path / "one" / "demo-repo")
    second = await build_demo_repo(tmp_path / "two" / "demo-repo")
    rebuilt = await build_demo_repo(tmp_path / "one" / "demo-repo")

    assert first == second == rebuilt
    assert set(first) == {MAIN, KILL_DEMO, *DEMO_PR_BRANCHES}


def test_demo_init_twice_prints_identical_shas(tmp_path, monkeypatch, capsys, hostile_home):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "s" * 32)
    outputs = []
    for _ in range(2):
        assert main(["demo", "init", "--path", "repo"]) == 0
        outputs.append(capsys.readouterr().out)

    assert outputs[0] == outputs[1]
    assert "feature/kill-demo" in outputs[0]


async def test_demo_init_refuses_foreign_directory(tmp_path):
    foreign = tmp_path / "not-a-demo"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("mine")

    with pytest.raises(DemoRepoError):
        await build_demo_repo(foreign)
    assert (foreign / "keep.txt").read_text() == "mine"


# --- demo run and demo kill -----------------------------------------------------------------


class DemoScriptedProvider:
    """Stands in for the OWN-3 recording: STALE_FACT when an evidence row changed, else VALID."""

    name = "scripted-demo"
    supports = frozenset({"classify", "verify"})

    def _label(self, entry: EntryForModel) -> Label:
        changed = [e for e in entry.evidence if e.changed and e.kind != EvidenceKind.FILE_TOUCHED]
        return Label.STALE_FACT if changed else Label.VALID

    def _usage(self, model: str) -> ModelUsage:
        return ModelUsage(
            provider=self.name, model=model, input_tokens=0, output_tokens=0, cost_usd=0.0
        )

    def _hash(self, req: ClassifyRequest | VerifyRequest) -> str:
        return hashlib.sha256(req.payload.model_dump_json().encode()).hexdigest()

    async def classify(self, req: ClassifyRequest, *, model: str, timeout_s: float):
        verdicts = [
            ModelVerdict(
                ref=entry.ref,
                label=self._label(entry),
                confidence=0.9,
                cited_evidence=[e.evidence_id for e in entry.evidence if e.changed],
                stale_tokens=[],
                rationale="scripted",
                untrusted_instruction_observed=False,
            )
            for entry in req.payload.entries
        ]
        output = ClassifyOutput(verdicts=verdicts)
        return ClassifyResult(output=output, usage=self._usage(model), request_hash=self._hash(req))

    async def verify(self, req: VerifyRequest, *, model: str, timeout_s: float):
        checks = [
            ModelVerification(
                ref=item.ref, label=self._label(item.entry), untrusted_instruction_observed=False
            )
            for item in req.payload.items
        ]
        output = VerifyOutput(verifications=checks)
        return VerifyResult(output=output, usage=self._usage(model), request_hash=self._hash(req))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def demo_env(tmp_path, monkeypatch, hostile_home):
    """A temporary working directory: its own `.env.example`, database, traces, no `.env`."""
    monkeypatch.chdir(tmp_path)
    shutil.copyfile(ENV_EXAMPLE, tmp_path / ".env.example")
    env = {
        "CPA_PORT": str(free_port()),
        "CPA_DB_PATH": str(tmp_path / "var" / "demo.db"),
        "CPA_TRACE_DIR": str(tmp_path / "traces"),
        "CPA_REPLAY_DIR": str(tmp_path / "no-replay"),
        "CPA_ACTION_GRACE_MS": FAST_GRACE_MS,
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return env


def scripted_session(env: dict[str, str], **kwargs) -> tuple[DemoSession, list[str]]:
    lines: list[str] = []
    settings = load_settings({**env, "GITHUB_WEBHOOK_SECRET": "w" * 32})
    session = DemoSession(settings, provider=DemoScriptedProvider(), out=lines.append, **kwargs)
    return session, lines


async def run_scripted(env: dict[str, str], **kwargs) -> tuple[list[RunSummary], list[str]]:
    session, lines = scripted_session(env, **kwargs)
    try:
        await session.start()
        return await demo_runs(session), lines
    finally:
        await session.close()


def by_branch(summaries: list[RunSummary]) -> dict[str, RunSummary]:
    return {run.branch: run for run in summaries}


async def plan_of(session: DemoSession, run_id: str) -> PlanOutput:
    return await session.runtime.jobs.stage_output(run_id, "PLANNING", PlanOutput)


async def git(repo: Path, *args: str) -> str:
    return (await run_git(args, repo_dir=repo)).decode().strip()


async def repair_branch(repo: Path) -> str:
    branches = (await git(repo, "for-each-ref", "--format=%(refname:short)", REPAIR_REFS)).split()
    assert len(branches) == 1, branches
    return branches[0]


async def assert_move_tests_repaired(session: DemoSession, run: RunSummary) -> str:
    """One repair PR, one commit, exactly the three stale lines; SEC-1 untouched."""
    repo = session.repo_dir
    assert len(run.pr_urls) == 1
    branch = await repair_branch(repo)
    assert await git(repo, "rev-list", "--count", f"{MOVE_TESTS}..{branch}") == "1"
    assert await git(repo, "diff", "--name-only", MOVE_TESTS, branch) == "AGENTS.md"
    diff = await git(repo, "diff", "-U0", MOVE_TESTS, branch)
    removed = [line[1:] for line in diff.splitlines() if line.startswith("-- ")]
    added = [line[1:] for line in diff.splitlines() if line.startswith("+- ")]
    assert removed == [AGENTS_LINES[2], AGENTS_LINES[4], AGENTS_LINES[7]]
    assert added == [
        "- Use Node 20 (see `.nvmrc`).",
        "- Run unit tests with `npm run test` (wraps `scripts/test.sh`).",
        "- HTTP handlers live in `src/routes/`.",
    ]
    assert SEC_1_LINE in await git(repo, "show", f"{branch}:AGENTS.md")
    return branch


def reasons(plan: PlanOutput) -> list[str]:
    return [verdict.reason_code for verdict in plan.final_verdicts]


async def test_demo_run_three_prs_done(demo_env):
    session, lines = scripted_session(demo_env)
    try:
        await session.start()
        runs = by_branch(await demo_runs(session))

        assert [run.state for run in runs.values()] == ["DONE"] * 3
        assert sum(run.replay_misses for run in runs.values()) == 0
        move = runs[MOVE_TESTS]
        await assert_move_tests_repaired(session, move)
        move_plan = await plan_of(session, move.run_id)
        assert reasons(move_plan).count("PROTECTED_ENTRY") == 1
        assert move.statuses[POLICY_GUARD][0] == "success"

        drop = runs[DROP_AUTH_RULE]
        assert drop.pr_urls == [] and REPAIR not in [a[0] for a in drop.actions]
        assert drop.statuses[POLICY_GUARD][0] == "failure"
        assert "SEC-1" in drop.statuses[POLICY_GUARD][1]

        swap = runs[SWAP_TEST_RUNNER]
        assert REPAIR not in [a[0] for a in swap.actions]
        flagged = [
            v for v in (await plan_of(session, swap.run_id)).final_verdicts if v.needs_human_review
        ]
        assert [v.reason_code for v in flagged] == ["NO_DETERMINISTIC_REPAIR"]
        bundle = await session.runtime.jobs.stage_output(swap.run_id, "EVIDENCE", EvidenceBundle)
        kinds = {e.kind for e in bundle.evidence if e.evidence_id in flagged[0].cited_evidence}
        assert EvidenceKind.DEPENDENCY_DECLARED in kinds
    finally:
        await session.close()
    assert "model answers: SCRIPTED (scripted-demo): not a live model run" in lines
    assert any(line.startswith("dashboard: http://127.0.0.1:") for line in lines)


async def test_follow_through_after_repair_merge_is_green(demo_env):
    session, _ = scripted_session(demo_env)
    try:
        await session.start()
        run_id = await session.open_pr(MOVE_TESTS)
        assert await session.wait_terminal(run_id) == "DONE"
        first = await session.summary(MOVE_TESTS, run_id)
        branch = await assert_move_tests_repaired(session, first)
        repo = session.repo_dir
        # The human merges the repair PR: the source branch fast-forwards to the repair commit.
        await git(
            repo, "update-ref", f"refs/heads/{MOVE_TESTS}", await git(repo, "rev-parse", branch)
        )

        follow_id = await session.open_pr(MOVE_TESTS)
        assert await session.wait_terminal(follow_id) == "DONE"
        follow = await session.summary(MOVE_TESTS, follow_id)
        plan = await plan_of(session, follow_id)
        repo_ref = (await session.runtime.jobs.get(follow_id)).trigger.repo
        open_repairs = await session.runtime.forge.find_open_prs_by_head_prefix(
            repo_ref, "contextproof/"
        )
    finally:
        await session.close()
    memory_state, memory_text = follow.statuses[MEMORY]
    assert memory_state == "success" and "no stale entries" in memory_text
    assert follow.statuses[POLICY_GUARD][0] == "success"
    assert reasons(plan).count("REPAIRED_IN_PR") == 3
    assert reasons(plan).count("PROTECTED_ENTRY") == 1
    assert [a for a in follow.actions if a[0] == REPAIR] == []
    assert open_repairs == ()


async def test_demo_run_twice_both_done(demo_env):
    for _ in range(2):
        summaries, _ = await run_scripted(demo_env)
        assert [run.state for run in summaries] == ["DONE"] * 3


def test_demo_without_fixtures_still_repairs_rename(demo_env, capsys):
    """CLI path with the replay provider and no fixtures (AC5): deterministic repairs only."""
    exit_code = main(["demo", "run", "--exit-when-done"])
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert "replay of claude-sonnet-5-5 (recorded, $0, not live)" in out
    assert out.count("action create_repair_branch: executed") == 1
    assert "status contextproof/memory: error" in out
    assert "demo ok: 3 runs DONE" in out
    repo = Path("examples/demo-repo")
    diff = asyncio.run(git(repo, "diff", "-U0", MOVE_TESTS, asyncio.run(repair_branch(repo))))
    assert len([line for line in diff.splitlines() if line.startswith("+- ")]) == 3


def test_demo_run_reports_replay_miss_clearly(demo_env, capsys):
    main(["demo", "run", "--exit-when-done"])
    out = capsys.readouterr().out

    assert "had no recorded fixture" in out
    total = next(line for line in out.splitlines() if line.startswith("ReplayMiss total:"))
    assert int(total.split(":")[1]) > 0


def test_demo_run_creates_env_from_example(demo_env, capsys):
    assert not Path(".env").exists()

    main(["demo", "run", "--exit-when-done"])

    assert "created .env from .env.example" in capsys.readouterr().out
    assert Path(".env").read_bytes() == Path(".env.example").read_bytes()


def test_replay_fixtures_have_no_secret_patterns():
    """T08: committed replay fixtures carry no secret-shaped text (none exist before OWN-3)."""
    fixtures = [path for path in REPLAY_DIR.rglob("*") if path.is_file()]
    found = {str(path): scan_outbound(path.read_text(errors="replace"), ()) for path in fixtures}
    assert {path: kinds for path, kinds in found.items() if kinds} == {}


def test_demo_kill_truthful_and_halted(demo_env, monkeypatch, capsys):
    monkeypatch.setenv("CPA_ACTION_GRACE_MS", DEMO_GRACE_MS)

    exit_code = main(["demo", "kill"])
    out = capsys.readouterr().out

    assert exit_code == 0, out
    assert "outcome create_repair_branch: cancelled (sent=false)" in out
    assert "is HALTED (halted runs stay halted)" in out


async def test_demo_serves_dashboard_with_session_token(demo_env):
    session, _ = scripted_session(demo_env)
    port = session.settings.port
    client = EgressClient(frozenset(), loopback_port=port)
    base = f"http://127.0.0.1:{port}"
    body = b'{"reason": "judge pressed Kill"}'
    try:
        await session.start()
        page = await client.request("GET", f"{base}/")
        refused = await client.request("POST", f"{base}/api/control/kill", content=body)
        bearer = {"Authorization": f"Bearer {session.token}"}
        kill = await client.request(
            "POST", f"{base}/api/control/kill", content=body, headers=bearer
        )
    finally:
        await client.aclose()
        await session.close()
    assert page.status_code == 200
    assert refused.status_code == 401
    assert kill.status_code == 200 and kill.json()["data"]["kill_switch"] == "engaged"
