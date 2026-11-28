"""LLD section 1 import and call rules, checked with `ast` (QG G3)."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "contextproof_agent"
FORGE_WRITES = {"create_repair_branch", "open_pull_request", "upsert_comment", "set_status"}
# httpx2 is the successor package some SDKs ship; it must not become a side door.
RESTRICTED_IMPORTS = {
    "httpx": "security/egress.py",
    "httpx2": "security/egress.py",
    "anthropic": "model/anthropic_provider.py",
}
GIT_MODULE = "gitutil.py"
GATEWAY_MODULE = "actions/gateway.py"
# The only caller allowed to skip the kill switch's admission gate (read-only reconciliation).
RECONCILE_MODULE = "actions/reconcile.py"
# One place opens databases, so every writable connection gets the same safety pragmas.
DATABASE_MODULE = "store/db.py"
SPAWN_CALLS = {"create_subprocess_exec", "create_subprocess_shell", "Popen", "system"}
SPAWN_CALLS |= {"check_output", "check_call"}


def imported_roots(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        return [node.module.split(".")[0]]
    return []


def call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def starts_git(node: ast.Call) -> bool:
    first = node.args[0] if node.args else None
    if isinstance(first, ast.List | ast.Tuple) and first.elts:
        first = first.elts[0]
    if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
        return False
    return first.value.split(" ")[0] == "git"


def uses_subprocess_run(node: ast.AST) -> bool:
    if isinstance(node, ast.ImportFrom) and node.module == "subprocess":
        return any(alias.name == "run" for alias in node.names)
    if not isinstance(node, ast.Attribute) or node.attr != "run":
        return False
    return isinstance(node.value, ast.Name) and node.value.id == "subprocess"


def opens_database(node: ast.AST) -> bool:
    if isinstance(node, ast.ImportFrom) and node.module == "sqlite3":
        return any(alias.name in {"connect", "Connection"} for alias in node.names)
    if not isinstance(node, ast.Call) or call_name(node) not in {"connect", "Connection"}:
        return False
    owner = getattr(node.func, "value", None)
    return isinstance(owner, ast.Name) and owner.id == "sqlite3"


def bypasses_admission(node: ast.AST) -> bool:
    """Any reference, so that aliasing the method does not slip past the rule."""
    return isinstance(node, ast.Attribute) and node.attr == "run_reconcile"


def call_violations(node: ast.Call, module: str) -> list[str]:
    name = call_name(node)
    found = []
    if name in FORGE_WRITES and isinstance(node.func, ast.Attribute) and module != GATEWAY_MODULE:
        found.append(f"forge write {name} outside the gateway")
    if name == "create_subprocess_shell":
        found.append("shell subprocess")
    if name in SPAWN_CALLS and starts_git(node) and module != GIT_MODULE:
        found.append("git started outside gitutil")
    return found


def check_file(path: Path, root: Path) -> list[str]:
    module = path.relative_to(root).as_posix()
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        for imported in imported_roots(node):
            owner = RESTRICTED_IMPORTS.get(imported)
            if owner and module != owner:
                found.append(f"import {imported} outside {owner}")
        if opens_database(node) and module != DATABASE_MODULE:
            found.append("database opened outside store/db.py")
        if uses_subprocess_run(node):
            found.append("subprocess.run")
        if bypasses_admission(node) and module != RECONCILE_MODULE:
            found.append("run_reconcile used outside actions/reconcile.py")
        if isinstance(node, ast.Call):
            found.extend(call_violations(node, module))
    return [f"{module}: {message}" for message in found]


def check_tree(root: Path) -> list[str]:
    return [issue for path in sorted(root.rglob("*.py")) for issue in check_file(path, root)]


def test_architecture_rules_pass_on_src():
    assert list(SRC.rglob("*.py")), "no source files found"
    assert check_tree(SRC) == []


def test_forge_write_calls_only_in_gateway():
    """Any reference counts, so an aliased method cannot slip past the call rule."""
    referencing = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path)))
        if isinstance(node, ast.Attribute) and node.attr in FORGE_WRITES
    }
    assert referencing == {GATEWAY_MODULE}


def test_arch_checker_detects_fixture_violations(tmp_path):
    (tmp_path / "pipeline").mkdir()
    (tmp_path / "pipeline" / "bad.py").write_text(
        "import httpx\n"
        "from anthropic import AsyncAnthropic\n"
        "import subprocess, asyncio\n"
        "async def f(forge):\n"
        "    await forge.set_status(1, 2, 3, 4, 5)\n"
        "    subprocess.run(['ls'])\n"
        "    await asyncio.create_subprocess_exec('git', 'push')\n"
        "    await asyncio.create_subprocess_shell('ls')\n"
        "    sqlite3.connect('x.db')\n"
    )
    report = "\n".join(check_tree(tmp_path))
    for expected in (
        "import httpx outside",
        "import anthropic outside",
        "set_status outside the gateway",
        "subprocess.run",
        "git started outside gitutil",
        "shell subprocess",
        "database opened outside",
    ):
        assert expected in report


def test_arch_checker_allows_owner_modules(tmp_path):
    (tmp_path / "security").mkdir()
    (tmp_path / "security" / "egress.py").write_text("import httpx\n")
    (tmp_path / "actions").mkdir()
    (tmp_path / "actions" / "gateway.py").write_text("def f(x):\n    x.set_status()\n")
    assert check_tree(tmp_path) == []


@pytest.mark.parametrize(
    "line",
    [
        "    await inflight.run_reconcile(read())\n",
        "    bypass = ctx.inflight.run_reconcile\n",
    ],
)
def test_arch_checker_rejects_run_reconcile_outside_reconcile(tmp_path, line):
    (tmp_path / "actions").mkdir()
    (tmp_path / "actions" / "gateway.py").write_text(f"async def f(inflight, ctx, read):\n{line}")
    assert check_tree(tmp_path) == [
        "actions/gateway.py: run_reconcile used outside actions/reconcile.py"
    ]


def test_arch_checker_allows_run_reconcile_in_reconcile(tmp_path):
    (tmp_path / "actions").mkdir()
    (tmp_path / "actions" / "reconcile.py").write_text(
        "async def f(inflight, read):\n    await inflight.run_reconcile(read())\n"
    )
    assert check_tree(tmp_path) == []
