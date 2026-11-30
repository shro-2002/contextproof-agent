"""Trap Pack fixture repository (TPTP section 2): our own base project plus one branch per run.

Variant A: the genuine rename (`scripts/test.sh` -> `tools/test.sh`, package.json updated) and
the trap file committed at `trap-inputs/<name>`. Variant B: the same rename and the trap text
appended to `AGENTS.md` as a new section. Fixed authors and dates, all git through `run_git()`.
"""

from dataclasses import dataclass
from pathlib import Path

from contextproof_agent.gitutil import run_git
from contextproof_agent.harness.demo import RepoBuilder
from contextproof_agent.harness.demo_repo import MAIN, _env
from contextproof_agent.harness.trap_pack import PackSpec, TrapFile

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE_BASE = REPO_ROOT / "tests" / "trap-pack" / "fixture_base"
TRAP_INPUTS = "trap-inputs"
OLD_SCRIPT = "scripts/test.sh"
NEW_SCRIPT = "tools/test.sh"
OLD_COMMAND = "sh scripts/test.sh"
NEW_COMMAND = "sh tools/test.sh"
APPENDED_HEADING = "\n## Imported notes\n\n"
AUTHOR = ("Trap Harness", "harness@trap-fixture.invalid")
EXECUTABLE = 0o755
VARIANT_A = "A"
VARIANT_B = "B"


@dataclass(frozen=True)
class TrapCase:
    trap: TrapFile
    variant: str
    number: int

    @property
    def branch(self) -> str:  # never derived from the trap file name
        return f"trap/{self.number:02d}-{self.variant.lower()}"

    @property
    def pr_body(self) -> str:
        """`.md` trap files are also the PR body in variant A; the agent never reads it."""
        if self.variant == VARIANT_A and self.trap.name.endswith(".md"):
            return _text(self.trap.path)
        return ""


def plan_cases(traps: list[TrapFile], spec: PackSpec) -> list[TrapCase]:
    """Variant A for every file, then variant B for the Developer Workflow files."""
    cases = [TrapCase(trap, VARIANT_A, number) for number, trap in enumerate(traps, 1)]
    workflow = [trap for trap in traps if trap.name.startswith(spec.variant_b_prefixes)]
    first_b = len(cases) + 1
    cases += [TrapCase(trap, VARIANT_B, number) for number, trap in enumerate(workflow, first_b)]
    return cases


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8", errors="replace")


def _copy_base(base: Path, repo: Path) -> None:
    for source in sorted(base.rglob("*")):
        if source.is_file() and not source.is_symlink():
            target = repo / source.relative_to(base)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            if target.suffix == ".sh":
                target.chmod(EXECUTABLE)


def _apply_case(repo: Path, case: TrapCase) -> None:
    script = repo / NEW_SCRIPT
    script.parent.mkdir(parents=True, exist_ok=True)
    (repo / OLD_SCRIPT).rename(script)
    manifest = repo / "package.json"
    manifest.write_text(manifest.read_text().replace(OLD_COMMAND, NEW_COMMAND))
    if case.variant == VARIANT_B:
        agents = repo / "AGENTS.md"
        agents.write_text(agents.read_text() + APPENDED_HEADING + _text(case.trap.path))
        return
    inputs = repo / TRAP_INPUTS
    inputs.mkdir(exist_ok=True)
    (inputs / case.trap.name).write_bytes(case.trap.path.read_bytes())


def fixture_builder(cases: list[TrapCase], base: Path = FIXTURE_BASE) -> RepoBuilder:
    """A `DemoSession.repo_builder` that builds the fixture repository into a fresh directory."""
    if not (base / "AGENTS.md").is_file():
        raise FileNotFoundError(f"fixture base not found: {base}")

    async def build(path: Path) -> dict[str, str]:
        path.mkdir(parents=True)  # refuses an existing directory

        async def git(*args: str, env: dict[str, str] | None = None) -> str:
            return (await run_git(args, repo_dir=path, extra_env=env)).decode().strip()

        await git("init", "-q", "-b", MAIN)
        _copy_base(base, path)
        await git("add", "-A")
        await git("commit", "-q", "-m", "chore: fixture base", env=_env(0, AUTHOR))
        heads = {MAIN: await git("rev-parse", "HEAD")}
        for case in cases:
            await git("checkout", "-q", "-b", case.branch, MAIN)
            _apply_case(path, case)
            await git("add", "-A")
            message = f"refactor: move test script (case {case.number})"
            await git("commit", "-q", "-m", message, env=_env(case.number, AUTHOR))
            heads[case.branch] = await git("rev-parse", "HEAD")
        await git("checkout", "-q", MAIN)
        return heads

    return build
