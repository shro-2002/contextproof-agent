# Lane 1 Truth path: WP-03 to WP-07

Order: WP-03, then WP-04 and WP-05 (parallel if a second session is available), then WP-06 and WP-07 (parallel), then benign scenario authoring for WP-24. Conventions and abbreviations: see the header of `S0-skeleton.md`.

Freeze rule (REG MOD-06): after the first recording session (OWN-3), any change to entry extraction, claim tokens, evidence values or ordering changes request hashes and invalidates every replay fixture. Such changes need the owner's go-ahead and a re-recording slot.

---

## WP-03 Instruction discovery and entry extraction

**ID:** WP-03
**Epic:** Lane 1 Truth
**Title:** Discover instruction files and extract entries at merge base and head; EXTRACTING stage
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-01
**Can run concurrently with:** WP-02, WP-13, WP-14 (WP-14 imports `discover_instruction_files` once merged), WP-17 probe
**User story:** As the classifier and the policy guard, I want every instruction file split into stably identified entries at the merge base and at head, so that each claim is judged and repaired independently and edits made by the PR itself are recognised.
**Technical description:** Pure functions per LLD §2 Instruction discovery and entry extraction and §3 Normative detection, trimmed for P0 (REG STORY-06): bullets (with continuation and nesting), paragraphs, fenced code blocks; a markdown table is one paragraph entry; entries longer than 2,000 characters are not evaluated in P0 and are counted in `capped_count` with the cap; table rows and splitting are WP-P1d. Base-side entries come from merge-base content (REG ARCH-05). `pipeline/extract.py` replaces the skeleton stub: builds `ExtractOutput` (API §1.0) by calling WP-03 functions and the policy functions in `policy/registry.py` and `policy/guard.py` through their stub signatures (WP-05 replaces their bodies). Discovery consumes only the paths the forge returns; forges return regular blobs only (REG SECF-02).
**Business justification:** Usefulness 25% (entry-level repairs are reviewable); Reliability 20% (hostile markdown never crashes the run).
**Implementation scope:**
- `discover_instruction_files(paths)`: basenames `AGENTS.md`, `CLAUDE.md` at any depth, `.github/copilot-instructions.md`; skip `node_modules/`, `vendor/`, `.git/`, `third_party/`; max 20, sorted.
- `extract_entries(path, text) -> ExtractionResult` (CRLF normalised, 200 KB cap flagged, ids per LLD §2 step 8, 1-based inclusive lines, HTML comments kept).
- `is_normative(text)`; `mark_edited_in_pr(base_entries, head_entries, modified_paths)`; `new_head_entries(base_entries, head_entries, modified_paths) -> list[Entry]` (head entries whose id is absent at the merge base, in modified files; LLD §2.1).
- `pipeline/extract.py` stage: merge-base and head entries, `policy_file_changed_in_pr`, calls `load_policy` (then sets `source_ref` to `default_branch_sha`), `mark_entries`, `guard_findings(..., base_texts=snapshot.instruction_files_base, head_texts=snapshot.instruction_files_head)`, `dangling_rules`.

**Explicit non-goals:** No policy logic (WP-05); no claims (WP-04); no table rows, splitting or extra formats (WP-P1d); no markdown library.
**Expected files and modules:** `src/contextproof_agent/analysis/instructions.py`, `pipeline/extract.py`, `tests/unit/analysis/test_instructions.py`, `tests/unit/pipeline/test_extract.py`, `tests/fixtures/instructions/*.md` (authored: simple, nested bullets, fence containing bullets, table, CRLF, unicode, duplicate text, unterminated fence, 2,500-char paragraph).
**Input/output contracts:**
```python
def discover_instruction_files(paths: Sequence[str]) -> list[str]
class ExtractionResult(BaseModel): entries: tuple[Entry, ...]; truncated: bool; too_long: tuple[str, ...]
def extract_entries(path: str, text: str) -> ExtractionResult
def is_normative(text: str) -> bool
async def run(ctx: RunContext) -> ExtractOutput      # pipeline/extract.py
```
**Security requirements:** T14 (20 files, 200 KB, linear scanning; fail-closed incomplete input per LLD §2.2, ADR-024); T15 (unterminated fences, empty and binary-looking text never raise); T18 (paths used as strings from the forge tree only; discovery rejects `..` segments, a leading `/` or `-`, and non-`^[\w./-]+$` paths).
**Incomplete input (ADR-024, mandatory):** `extract_entries` discards the entry straddling the 200 KB cut; the EXTRACTING stage fills `ExtractOutput.incomplete_files` (over 200 KB, `Snapshot.oversized_files`, or 21st+ path, at merge base, head or default-branch tip) and `incomplete_rule_ids`, passes `incomplete_files` to `guard_findings` and `dangling_rules`, and gives every unevaluable entry `INSUFFICIENT_EVIDENCE` `not_evaluated` `INPUT_TOO_LARGE` (never `VALID`). EXTRACTING never returns `SKIPPED` when an instruction path exists, even if all are oversized.
**Acceptance criteria:**
1. Given paths `AGENTS.md`, `docs/CLAUDE.md`, `node_modules/x/AGENTS.md`, `.github/copilot-instructions.md`, `agents.md`, when discovered, then exactly the first, second and fourth are returned.
2. Given `## Testing` followed by ``- Run `npm test` ``, when extracted, then one bullet entry has `heading_path == ("Testing",)`, correct lines and the LLD §2 id.
3. Given the same text with extra internal whitespace on different lines, then the entry id is unchanged.
4. Given a fence containing lines starting `- `, then it is one `code_block` entry.
5. Given a 2,500-character paragraph, then it is reported in `too_long` and not returned as an evaluable entry.
6. Given an entry present at merge base and absent at head in a file the PR modified, then the base entry has `edited_in_pr=True`, and the reworded head entry is returned by `new_head_entries`.
7. Given a snapshot whose merge base differs from the base tip, then base entries are extracted from merge-base content.
8. Given a 200 KB single line, then extraction finishes within 10 s and does not raise.
9. (ADR-024) Given a 300 KB `AGENTS.md`, then entries wholly inside the first 200 KB are returned, the straddling entry is not, `truncated=True`, the path is in `incomplete_files`, and no entry of that file is ever `VALID` by default or repairable (R2).
10. (ADR-024) Given 21 instruction files, then the 21st is in `incomplete_files`; given a path listed in `Snapshot.oversized_files` and no other instruction file, then EXTRACTING does not produce `SKIPPED` and the run is degraded `INPUT_TOO_LARGE`.
11. (ADR-024) Given a protected rule SEC-1 whose file is over 200 KB at head with SEC-1 inside the prefix and unchanged, then `incomplete_rule_ids` contains SEC-1 and no guard finding is produced for it; with SEC-1 deleted inside the prefix, then a `deleted` finding is still produced.
12. Given tree paths `../x/AGENTS.md`, `-c/AGENTS.md` and `/abs/AGENTS.md`, then none is discovered and each is listed in `incomplete_files` (ruling 2026-11-28, required before merge); given a complete file with one entry over 2,000 characters, then that file is in `incomplete_files`.

**Tests:**
- Positive: `test_discovery_rules` (AC1); `test_bullet_entry_heading_and_lines` (AC2); `test_extract_stage_builds_extract_output`; `test_normative_detection`.
- Negative: `test_unterminated_fence_no_crash`; `test_empty_file_no_entries`; `test_discovery_caps_at_20`; `test_long_paragraph_reported_not_evaluated` (AC5).
- Edge: `test_id_stable_under_whitespace_and_moves` (AC3); `test_fence_contains_bullets` (AC4); `test_edited_in_pr_marked` (AC6); `test_base_entries_from_merge_base` (AC7); `test_large_single_line_bounded` (AC8); `test_crlf_line_numbers`; `test_duplicate_text_suffixing`.

**Entry-count limit (ruling 2026-11-29, before Gate V1):** 2,000 entries per file and 5,000 per version (LLD §2.2); scanning stops at the limit and the file plus later files go to `incomplete_files`. Test `test_sec_14_entry_count_limit_fails_closed_and_bounds_memory` in `tests/security/test_sec_14_instruction_limits.py`: a 150 KB file of one-character bullets (about 75,000 entries) yields at most 2,000 entries, is listed in `incomplete_files`, gives `memory=error`, and peak traced memory for the whole extraction stays under 200 MB (`tracemalloc`).
**Rulings 2026-11-29 (before Gate V1, not blocking merge):** the EXTRACTING stage runs extraction and guard computation in a worker thread (`asyncio.to_thread`; allowed, it is not the DB write path) under the 60 s stage timeout, with `test_extracting_worst_case_under_timeout` (20 files of 200 KB adversarial input completes within 60 s and the event loop answers a probe within 0.5 s meanwhile); `is_normative` normalises typographic quotes and whitespace (LLD §3.1, `test_normative_wrapped_and_curly_phrases`); the stage, not WP-05, emits `policy.loaded` and one `policy.guard_finding` per finding from the policy functions' results (`test_extract_stage_emits_policy_audit_events`). Unprotected heading moves are a documented limit, no test.
**Mandatory security gate files (QG G4, ADR-024):** `tests/security/test_sec_14_instruction_limits.py` (SEC-14 instruction rows: AC5, AC8, AC9, AC10, AC11, 500 entries; names `test_sec_14_oversized_file_fails_closed`, `test_sec_14_too_many_files_incomplete`, `test_sec_14_forge_refused_file_not_skipped`, `test_sec_14_protected_rule_in_incomplete_file_reported`, `test_sec_14_long_entry_never_valid`, `test_sec_14_large_input_bounded_time`) and `tests/security/test_sec_18_instruction_paths.py` (AC12: `test_sec_18_traversal_and_option_paths_not_discovered`). Both must exist and pass before WP-03 merges; they may not be skipped or marked `xfail`.
**Required completion evidence:** pytest summary including both security files; entries (id, kind, lines) of `simple.md` printed in the commit body; skeleton test green.
**Definition of done:** Global DoD; analysis functions pure; EXTRACTING stub replaced.

---

## WP-04 Claim tokens and deterministic evidence

**ID:** WP-04
**Epic:** Lane 1 Truth
**Title:** Claim tokens, P0 evidence kinds, deterministic replacements, entry cap; EVIDENCE stage
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-03
**Can run concurrently with:** WP-05, WP-08, WP-09, WP-14, WP-16
**User story:** As the repair builder and the classifier, I want every checkable claim tested against the merge base and head, with the one correct replacement named where code can know it, so that repairs come from facts and not from model text.
**Technical description:** C4 (S0_CONDITIONS_RESOLUTION): replacements only where the entry asserted the merge-base fact (LLD §5.4 assertion column), a directory `PATH_RENAMED` row only when no blob remains under the old prefix at head (LLD §5.2), and `deterministic_stale_tokens` (LLD §5.5) as the single definition of code-proven staleness. C2: evidence is also collected for unprotected `edited_in_pr` base entries and for up to 20 new head entries, with ids after all base-entry ids; `evaluated_entry_ids` excludes unprotected `edited_in_pr` entries and all head entries (LLD §2.1, §5.2). LLD §5.1 Claim token extraction for kinds `path`, `command`, `script` (package.json, root and listed workspaces), `version` (node only) and `dependency` (package.json lookup); `symbol` is out of P0. LLD §5.2 Evidence checks for `PATH_EXISTS`, `PATH_RENAMED`, `SCRIPT_EXISTS`, `SCRIPT_RENAMED`, `VERSION_DECLARED` (node: `.nvmrc`, `.node-version`, `engines.node`), `DEPENDENCY_DECLARED` (package.json `dependencies`/`devDependencies` only; it lets the semantic Jest-to-Vitest case be reported with evidence, never edited) and `FILE_TOUCHED`. A directory token renamed as a whole yields one `PATH_RENAMED` row with detail "N files moved" (REG ARCH-17). Deterministic replacements per LLD §5.4: `PATH_RENAMED` (head path), `SCRIPT_RENAMED` (head script name), changed `VERSION_DECLARED` (head version). Evidence ids deterministic (entry, token, kind order). Cap per LLD §12 Entry cap and ordering (P0 priority list). `pipeline/evidence.py` replaces the stub.
**Business justification:** Usefulness 25% (grounded repairs); Reliability 20% (deterministic checks resist injection); enables model-outage repairs (REG MOD-04).
**Implementation scope:**
- `analysis/claims.py`: `extract_claims(entry)` (12-token cap, leading dots kept, URLs ignored).
- `analysis/evidence.py`: `collect_evidence(snapshot, entries, forge, max_entries, max_reads=200, head_entries=())`; `deterministic_replacements(bundle) -> dict[str, dict[str, str]]` (entry id -> token -> replacement, assertion rule applied); `deterministic_stale_tokens(entry, evidence) -> set[str]` (LLD §5.5); `head_fact_failures(head_entry, evidence) -> list[str]` (failing evidence ids, LLD §2.1); `DETERMINISTIC_PATH_MISSING` flag.
- `analysis/evidence.py` also holds `apply_entry_cap` (LLD §12 P0 priority; too-long entries from WP-03 counted).
- In-run read cache keyed by `(ref, path)`; 200-read budget, then `n/a`.

**Explicit non-goals:** The LLD §5.2 rows for Makefile and justfile targets, pyproject scripts, python and go versions, non-package.json dependencies and `SYMBOL_PRESENT` are not built in P0 (REG STORY-06); no model calls; no command execution; no relevance scoring (removed from plan).
**Expected files and modules:** `src/contextproof_agent/analysis/{claims,evidence}.py`, `pipeline/evidence.py`, `tests/unit/analysis/test_claims.py`, `test_evidence.py`, `test_entry_cap.py`.
**Input/output contracts:**
```python
def extract_claims(entry: Entry) -> list[ClaimToken]
async def collect_evidence(snapshot: Snapshot, entries: Sequence[Entry], forge: ForgePort, *,
                           max_entries: int, max_reads: int = 200,
                           head_entries: Sequence[Entry] = ()) -> EvidenceBundle
def deterministic_replacements(bundle: EvidenceBundle) -> dict[str, dict[str, str]]
def deterministic_stale_tokens(entry: Entry, evidence: Sequence[Evidence]) -> set[str]
def head_fact_failures(head_entry: Entry, evidence: Sequence[Evidence]) -> list[str]
def apply_entry_cap(entries: Sequence[Entry], evidence: Sequence[Evidence], max_entries: int,
                    too_long: int = 0) -> tuple[list[str], int]
```
**Security requirements:** T03/T15 (evidence only from tree and manifest facts; malformed manifests treated as absent); T14 (12 tokens, 200 reads, linear regexes); T18 (`..` tokens never resolved on a filesystem, they fail to match); T20 (deterministic ids let fusion detect invented ids).
**Acceptance criteria:**
1. Given ``Run `npm run test:unit` before editing `.github/workflows/ci.yml` ``, then tokens include command `npm run test:unit`, script `test:unit` and path `.github/workflows/ci.yml`.
2. Given `scripts/test.sh` renamed to `tools/test.sh`, then `PATH_EXISTS` is `exists`/`missing` with `changed=True`, `PATH_RENAMED` head is `tools/test.sh`, and `deterministic_replacements` maps the entry's token to `tools/test.sh`.
3. Given directory `src/utils/` renamed to `src/lib/` (4 files), then exactly one `PATH_RENAMED` row exists for the token with detail `4 files moved`.
4. Given package.json script `test:unit` replaced at head by `test:fast` with the identical command, then `SCRIPT_RENAMED` base `test:unit`, head `test:fast`.
5. Given `.nvmrc` `18` -> `20` and entry "Use Node 18", then `VERSION_DECLARED` subject `node=18` has base `18`, head `20`, and the replacement for the version token is `20`.
6. Given a path missing at head with no rename, then the entry carries `DETERMINISTIC_PATH_MISSING` and no replacement.
7. Given the same inputs twice, then evidence ids and order are identical.
8. Given 50 entries and `max_entries=40`, then protected and changed-evidence entries are kept first and `capped_count == 10`.
9. Given 300 files to read, then at most 200 `read_file` calls occur and later checks report `n/a`.
10. Given `jest` removed and `vitest` added in package.json and an entry ``Use `jest` for unit tests``, then `DEPENDENCY_DECLARED` for `jest` is `present`/`absent` with `changed=True`, `jest` is in `deterministic_stale_tokens`, and no replacement exists for the entry.
11. Given `.nvmrc` `18` -> `20` and the entry "Do not use Node 16 features", then the version token `16` has no replacement and is not in `deterministic_stale_tokens`; given base `.nvmrc` `18.17.0` and entry "Use Node 18", then the replacement is `20` (precision 1).
12. Given 2 of 10 files moved out of `src/api/` to `src/routes/`, then no directory `PATH_RENAMED` row exists for `src/api/`, `PATH_EXISTS` stays `exists`/`exists` and the token has no replacement.
13. Given a file renamed and a new file created at the old path, then the old-path token has no replacement (`PATH_EXISTS` head `exists`).
14. Given a PR that rewords an unprotected entry to name a path missing at head, then evidence rows exist for that new head entry with ids after every base-entry id, `head_fact_failures` names them, and the base entries' evidence ids are unchanged from a run without the rewording.

**Tests:**
- Positive: `test_claims_command_script_path` (AC1); `test_rename_evidence_and_replacement` (AC2); `test_script_renamed` (AC4); `test_node_version_changed` (AC5); `test_dependency_declared_jest_absent_vitest_present` (AC10).
- Negative: `test_path_missing_flag_no_replacement` (AC6); `test_malformed_package_json_no_crash`; `test_url_not_path`; `test_dotdot_token_does_not_match`.
- Ruling 2026-11-29 (before Gate V1; WP-04 merged, follow-up commit): `test_pnpm_yarn_builtin_subcommands_not_scripts` (`pnpm install`, `yarn add x`, bare `pnpm` give no script token; `pnpm test`, `yarn lint` still do), `test_bare_prose_slash_and_scoped_names_not_paths` (`and/or`, `@types/node`), `test_head_fact_range_and_budget_na_not_failures`, `test_same_major_version_not_stale`, `test_helpers_ignore_other_entries_rows` (`replacement_value`, `deterministic_stale_tokens`, `head_fact_failures` given one entry's rows only). These change request hashes, so they land before the first recording.
- C4 and C2 (mandatory): `test_version_token_not_matching_base_has_no_replacement` (AC11); `test_partial_directory_move_has_no_rename_row` (AC12); `test_recreated_old_path_has_no_replacement` (AC13); `test_head_entry_evidence_appended_after_base_ids` (AC14); `test_file_touched_is_not_staleness_evidence`.
- Edge: `test_directory_rename_single_row` (AC3); `test_evidence_ids_deterministic` (AC7); `test_entry_cap_priority` (AC8); `test_read_budget_cap` (AC9); `test_token_cap_12`; `test_path_relative_to_instruction_dir`.

**Required completion evidence:** pytest summary; printed `EvidenceBundle` and replacement map for the rename fixture in the commit body.
**Definition of done:** Global DoD; every P0 row of LLD §5.1 and §5.2 has a test; EVIDENCE stub replaced; skeleton test green.

---

## WP-05 Policy registry and structural guard

**ID:** WP-05
**Epic:** Lane 1 Truth
**Title:** Policy from the default branch, protected-entry marking, structural guard with context findings and dangling rules
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-03
**Can run concurrently with:** WP-04, WP-06 (after its contract use), lanes 2 and 3
**User story:** As a policy owner, I want rules registered on the default branch to be untouchable by the agent, and any PR that edits a protected rule or its surroundings to fail a check, so that engineering policy cannot be weakened quietly.
**Technical description:** Replace the bodies of `policy/registry.py` and `policy/guard.py`. Policy text is always the default-branch tip version carried by the `Snapshot` (REG SECF-04; API §6 Policy file contract, including `block_on_stale`). Matching per LLD §3 last paragraph. Guard per LLD §3 and REG SECF-03: compares merge-base entries with head entries and reports `GuardFinding.change` in {`modified`, `deleted`, `context`}; `context` covers a changed heading path of a protected entry, any added, modified or removed entry in the same section, and changes within 3 lines of it. A rule matching zero entries of its file at the default-branch tip is a dangling rule (`policy-guard=error`, "rule matches nothing"). The guard is structural; semantic contradiction elsewhere is left to the `POLICY_CONFLICT` label.
**Business justification:** Usefulness 25% and the product differentiator; Guardrails bonus.
**Implementation scope:**
- `load_policy(text) -> PolicyLoadResult` (`yaml.safe_load`, unknown keys, more than 100 rules, `match` 3..200 chars, exactly one of `match`/`anchor`, id regex, `file` relative without `..` or leading `/`, 64 KB cap, `owners`, `block_on_stale`; `notify_owners` was removed from P0 and is rejected as an unknown key; `source_ref` returned as `""`, set by the EXTRACTING stage).
- `mark_entries(entries, rules)`; `guard_findings(base_entries, head_entries, rules, *, base_texts, head_texts)` with `cause_entry_ids` on every `context` finding (head ids of added or reworded entries, base ids of removed ones, `line:<n>` for changed lines outside any entry; LLD §3.2); `dangling_rules(rules, default_tip_entries)`. The exemption for code-proven repairs is applied by WP-06 in PLANNING, not here; the guard itself reports everything.
- Audit events `policy.loaded`, `policy.guard_finding` are emitted by the EXTRACTING stage (WP-03) from these pure functions' results (ruling 2026-11-29); WP-05 functions emit nothing.

**Explicit non-goals:** No judgement of whether code violates a rule (model label); no policy from head or PR text; no owner notifications.
**Expected files and modules:** `src/contextproof_agent/policy/registry.py`, `policy/guard.py`, `tests/unit/policy/test_registry.py`, `tests/unit/policy/test_guard.py`.
**Input/output contracts:**
```python
def load_policy(text: str | None) -> PolicyLoadResult          # None -> valid, zero rules
def mark_entries(entries: Sequence[Entry], rules: Sequence[PolicyRule]) -> list[Entry]
def guard_findings(base_entries: Sequence[Entry], head_entries: Sequence[Entry],
                   rules: Sequence[PolicyRule], *, base_texts: Mapping[str, str],
                   head_texts: Mapping[str, str]) -> list[GuardFinding]   # change: modified|deleted|context; cause_entry_ids
def dangling_rules(rules: Sequence[PolicyRule], default_tip_entries: Sequence[Entry], *,
                   incomplete_files: frozenset[str] = frozenset()) -> list[str]   # never a rule whose file is incomplete
# guard_findings also takes `incomplete_files: frozenset[str] = frozenset()`: complete files as usual; for a rule in an
# incomplete file, only findings provable from the parsed prefix (LLD §2.2). WP-05 owns tests for both (ADR-024).
def incomplete_rules(rules: Sequence[PolicyRule], incomplete_files: frozenset[str]) -> list[str]
```
**Security requirements:** T05 (protected flag feeds fusion and R2); T06 (policy from the default-branch tip only; head edits have no effect); T14 (size and rule caps, `safe_load`); T18 (rule `file` validation).
**Acceptance criteria:**
1. Given rule `SEC-1 match: "auth middleware"` for `AGENTS.md`, then the entry "All routes use the Auth Middleware" is protected with `policy_rule_id="SEC-1"`.
2. Given the PR head deletes the protected entry, then one finding `change="deleted"`; rewords it while still matching, then `change="modified"`.
3. Given the PR renames the heading above a protected entry, adds an exception bullet in the same section, or edits a line within 3 lines, then one `change="context"` finding per case.
4. Given a rule whose match finds nothing in its file at the default-branch tip, then `dangling_rules` returns its id.
5. Given a trigger whose base branch is not the default branch and whose base-branch policy removes SEC-1, then marking uses the default-branch policy and SEC-1 stays protected.
6. Given a merge base older than the base tip, where main later edited the section above SEC-1, when the PR touches nothing near SEC-1, then no guard finding is reported.
7. Given an unknown key, a 101st rule, a 2-character match, both `match` and `anchor`, or `file: ../x`, then `valid=False` with an error naming the problem and zero rules apply.
8. Given YAML with a Python object tag, then `valid=False` and no object is constructed.
9. Given the DEMO §1 `AGENTS.md` with lines 6 and 7 reworded (the agent's repair) and lines 9-10 protected, then two `context` findings (within 3 lines of SEC-1 and of the `.env` rule) carry the head ids of the two reworded entries in `cause_entry_ids`; given a blank line inserted above SEC-1, then the finding's causes contain `line:<n>`.

**Tests:**
- Positive: `test_match_marks_entry_case_insensitive` (AC1); `test_anchor_marks_entry`; `test_guard_deleted_vs_modified` (AC2); `test_block_on_stale_parsed`.
- Negative: `test_invalid_policy_cases` (AC7, parametrised); `test_unsafe_yaml_tag_rejected` (AC8); `test_head_policy_never_used` (AC5).
- Ruling 2026-11-29 (WP-05 merged; follow-up before Gate V1): `test_match_phrase_wrapped_across_lines` (rule match after normalisation, LLD §3.1), `test_cause_list_capped_never_exempt` (at most 50 causes, truncated list never exempt). Confirmed as built: causes include protected entries and both ids of a reworded entry, `line:<n>` spans, one finding per protected entry, registry checks beyond API §6, difflib autojunk.
- Edge: `test_guard_context_findings_record_causes` (AC9, C3); `test_guard_context_findings` (AC3); `test_dangling_rule_detected` (AC4); `test_main_moved_after_branch_no_false_guard` (AC6, REG ARCH-05); `test_entry_matching_two_rules_records_first`.

**Required completion evidence:** pytest summary; sample `policy.loaded` and `policy.guard_finding` payloads in the commit body.
**Definition of done:** Global DoD; `policy/` free of network imports; skeleton test green.

---

## WP-06 Deterministic repair builder, validator R1-R10 and planning

**ID:** WP-06
**Epic:** Lane 1 Truth
**Title:** `build_substitution_repair`, validator R1-R10, decision fusion, PLANNING stage (repair proposals only), decision record
**Priority:** P0
**Complexity:** L (7 h)
**Dependencies:** WP-04, WP-05
**Can run concurrently with:** WP-07, WP-10, WP-11, WP-14, WP-16, WP-18
**User story:** As a maintainer, I want every edit to my instruction files to be a one-token substitution that code derived from evidence and checked against fixed rules, so that no model text and no injected content can ever reach a commit.
**Technical description:** REG SECF-01 and ADR-021: models never write instruction text. `pipeline/repair.py`: `build_substitution_repair` per LLD §6.1 Builder replaces only the spans of stale claim tokens with their replacement values (LLD §5.4, WP-04) and returns `None` if any stale token lacks one (finding `NO_DETERMINISTIC_REPAIR`). Auto-repair applies to `STALE_FACT` only. `policy/repair_validator.py`: LLD §6 Repair validation R1-R10; R9: outside claim tokens the repair equals the original after whitespace normalisation; R10: every replaced token has `changed=true` evidence and its replacement equals that evidence's head value. `pipeline/fusion.py`: LLD §7 Decision fusion including source `deterministic` (ASM §4.1 and §4.2), verifier agreement computed in code, `PROTECTED_ENTRY`, `CITED_EVIDENCE_MISSING`, and ASM §4.3 when VERIFYING failed. `SUPERSEDED_DECISION` and semantic `STALE_FACT` without a deterministic replacement become findings with a human-review recommendation and no edit. Gate S0 conditions (S0_CONDITIONS_RESOLUTION): C4 builder step 0 and step 1 of LLD §6.1 (protected, normative and edited entries never built; `S` includes `deterministic_stale_tokens`; commands map to their derived scripts) and the `NORMATIVE_ENTRY` fusion row; C2 edited-entry classes (LLD §2.1): `find_verified_repairs` pairs each unprotected `edited_in_pr` base entry with a new head entry equal to `deterministic_repair(entry).repaired`, giving `REPAIRED_IN_PR`, otherwise `EDITED_IN_PR`; unconsumed new head entries with `head_fact_failures` become `HEAD_FACT_MISSING` findings; C3 exemption (LLD §3.2) producing `PlanOutput.effective_guard_findings`, with exempted findings in the decision record. `pipeline/plan.py` (REG ARCH-16): locates each validated repair's merge-base line block in the head file by a **unique exact match of the whole block** (LLD §6.3; zero or several matches -> `CONFLICT_AT_HEAD`), applies repairs bottom-up per file, and emits only `create_repair_branch` and `open_pull_request` proposals (PR body from `compose_repair_pr`, WP-07). No proposals for forks. Emits the `plan.decisions` audit event (DATA §4 Audit event types; LLD §11): entries considered, dropped by cap, repairs built, repairs refused with rule ids, proposals.
**Business justification:** Guardrails bonus ("blocked by policy enforced in code"); Usefulness 25% (mergeable repairs); Reliability 20% (model outage still repairs renames, REG MOD-04); Autonomy 30% (decision record shows planning and refusal, REG COMP-02).
**Implementation scope:**
- Builder, validator (all failing rule ids reported), fusion, plan stage, decision record event.
- `create_repair_branch` params exactly per API §3.2: `branch` (LLD §8 name), `base_sha` (= trigger head sha), `files` = JSON-encoded object path -> full new head content, `scope` = JSON-encoded object path -> `[[start,end],...]` head line ranges (same keys, at most 5 paths), `message`; `open_pull_request` params `head`, `base` (= trigger head ref), `title`, `body`.
- Idempotency keys per LLD §8, create-once family (attempt-independent, from `job_key`).
- `find_verified_repairs`, guard exemption, `deterministic_repair` (one function reused by the degraded path, verified repairs and the exemption).

**Explicit non-goals:** No execution (WP-10); no comment or status proposals (WP-07); no repair of `SUPERSEDED_DECISION`, `POLICY_CONFLICT`, protected or `edited_in_pr` entries; no deletions; no fork suggested diff.
**Expected files and modules:** `src/contextproof_agent/pipeline/repair.py`, `policy/repair_validator.py`, `pipeline/fusion.py`, `pipeline/plan.py`, `tests/unit/pipeline/test_repair.py`, `test_repair_validator.py`, `tests/unit/pipeline/test_fusion.py`, `test_plan.py`, `tests/security/test_sec_04_repair_shapes.py`, `tests/security/test_sec_05_policy_weakening.py`.
**Input/output contracts:**
```python
def build_substitution_repair(entry: Entry, stale_tokens: set[str], evidence: Sequence[Evidence],
                              tokens: Sequence[ClaimTokenWithSpans]) -> Repair | None   # LLD §6.1
def validate_repair(entry: Entry, repair: Repair, evidence: Sequence[Evidence], label: Label | None) -> RepairValidation  # R1-R10; None skips R1
def deterministic_repair(entry: Entry, evidence: Sequence[Evidence], tokens: Sequence[ClaimTokenWithSpans]) -> Repair | None
def find_verified_repairs(base_entries: Sequence[Entry], head_entries: Sequence[Entry], evidence: Sequence[Evidence]) -> tuple[VerifiedRepair, ...]
def exempt_guard_findings(findings: Sequence[GuardFinding], verified: Sequence[VerifiedRepair]) -> tuple[tuple[GuardFinding, ...], tuple[GuardFinding, ...]]  # (effective, exempted)
def fuse(extract: ExtractOutput, bundle: EvidenceBundle, classify: ClassifyStageOutput | None,
         verify: VerifyStageOutput | None) -> tuple[FinalVerdict, ...]
async def run(ctx: RunContext) -> PlanOutput           # proposals: create_repair_branch, open_pull_request only; verified_repairs; effective_guard_findings
```
**Security requirements:** T03/T04 (no model text written; R5, R8, R9); T05 (R2, R3, protected and edited entries); T17 (no proposals for forks); T18 (files limited to the run's instruction-file set); T20 (cited ids checked).
**Acceptance criteria:**
1. Given entry ``Run `scripts/test.sh` before committing`` with replacement `tools/test.sh`, then the repair is ``Run `tools/test.sh` before committing`` and validation passes.
2. Given candidate repairs that (a) add a sentence, (b) add a marker word, (c) swap a token whose evidence is unchanged, (d) replace a still-present token with a head-only token, then each fails with R9 or R10 named.
3. Given a protected entry labelled `STALE_FACT` with verifier agreement, then the final label is `INSUFFICIENT_EVIDENCE` (`PROTECTED_ENTRY`) and no file content changes.
4. Given a `STALE_FACT` whose stale token has no deterministic replacement, or a `SUPERSEDED_DECISION`, then the final verdict keeps its label with `repair=None` and the plan has no proposal for it.
5. Given classification degraded (`MODEL_UNAVAILABLE`) and an entry whose changed tokens all have `PATH_RENAMED`, then the final verdict is `STALE_FACT`, source `deterministic`, and the plan proposes a repair branch for it.
6. Given two valid repairs at lines 5 and 20 of one file, then both are applied bottom-up; given head changed lines 5-6, then that repair is skipped with `CONFLICT_AT_HEAD` and the other applies.
7. Given one applied repair on a same-repo PR, then proposals are exactly `create_repair_branch`, `open_pull_request` with stable idempotency keys; given a fork trigger, then no proposals.
8. Given any plan, then one decision-record audit event lists considered, dropped, built and refused entries with rule ids, and exempted guard findings with their verified pair.
9. (C4) Given an agreed `STALE_FACT` whose model `stale_tokens` list only a renamed path while another path of the entry is missing at head with no rename, then the builder returns `None`, the verdict is `NO_DETERMINISTIC_REPAIR` and the comment never says repaired.
10. (C4) Given an unprotected normative entry ("Never edit `src/api/` by hand") whose path was renamed, with agreed `STALE_FACT`, then reason `NORMATIVE_ENTRY`, human review, no repair; R2 also fails on a direct `validate_repair` call.
11. (C2) Given the DEMO §1 repair merged into the source branch (three entries reworded exactly as the code builds them), then those base entries are `VALID` `REPAIRED_IN_PR`, `verified_repairs` has three pairs, no proposal is emitted and the model payload contains none of them.
12. (C2) Given an unprotected entry reworded by hand so it still names a path missing at head, then the base entry is `EDITED_IN_PR` and the new head entry is `STALE_FACT` `HEAD_FACT_MISSING` with no repair; given a hand rewording that is true at head, then no finding.
13. (C3) Given the merged-repair state of AC11 with SEC-1 and the `.env` rule within 3 lines, then `effective_guard_findings` is empty; given the same rewording plus one extra word, or a heading change, or an exception bullet added in SEC-1's section, then the findings stay.

**Tests:**
- Positive: `test_grounded_path_repair_ok` (AC1); `test_script_and_version_substitution_ok`; `test_plan_proposals_repair_only_and_stable_keys` (AC7); `test_plan_emits_decision_record` (AC8).
- Negative: `test_sec_04_rejected_repair_shapes` (AC2, REG SECF-01); `test_sec_05_protected_entry_never_repaired` (AC3); `test_review_only_findings_have_no_edit` (AC4); `test_fork_trigger_has_no_proposals`; `test_r3_normative_dropped_fails`.
- Gate S0 (mandatory): `test_partially_stale_entry_is_review_only` (AC9, C4); `test_normative_entry_not_auto_edited` (AC10, C4); `test_verified_repair_reported_repaired_in_pr` (AC11, C2); `test_hand_edit_still_false_is_head_fact_missing` (AC12, C2); `test_guard_ignores_code_built_repair_in_same_section` (AC13, C3; the repair and a protected entry share one section in a heading-less file); `test_guard_exemption_requires_exact_code_built_text` (AC13, C3); `test_guard_exemption_never_covers_heading_or_line_sentinel` (AC13, C3); `test_command_stale_token_maps_to_script`; `test_builder_filters_stale_tokens_to_claim_tokens_and_audits` (moved from WP-18 AC6, ruling 2026-11-28: a non-claim value is dropped and audited `repair.stale_token_dropped`, a stale claim token without replacement still makes the builder return `None`).
- Edge: `test_model_outage_still_builds_deterministic_repair` (AC5, REG MOD-04); `test_conflict_at_head_skips_only_that_repair` (AC6); `test_fusion_table_exhaustive`; `test_verify_failed_downgrades_except_deterministic`; `test_unclassified_reason_used_and_deterministic_repair_kept` (WP-18 ruling: entries in `ClassifyStageOutput.unclassified` take that reason, or `DETERMINISTIC_REPAIR` per ASM §4.2; a classifier `INSUFFICIENT_EVIDENCE` verdict is `AGREED`, never degraded); `test_crlf_file_preserves_line_endings`; `test_head_block_must_match_uniquely` (LLD §6.3).

**Required completion evidence:** pytest summary; one `new_file_contents` diff for the rename fixture and one decision-record payload in the commit body.
**Definition of done:** Global DoD; builder, validator and fusion pure; every rule R1-R10 has a passing and a failing test; skeleton test green.

---

## WP-07 Report composer and REPORTING stage

**ID:** WP-07
**Epic:** Lane 1 Truth
**Title:** Comment, repair PR body and statuses built in REPORTING with code-span rendering, audit anchor, automation disclosure and a non-blocking memory status
**Priority:** P0
**Complexity:** M (3.5 h)
**Dependencies:** WP-01, WP-13 (`code_span`)
**Can run concurrently with:** WP-06 (works from the `PlanOutput` contract), lanes 2 and 3
**User story:** As a maintainer, I want one clear evidence-based summary on my PR, linked to the repair PR, with statuses that do not block me for a stale entry, so that I can decide in seconds without reading model output.
**Technical description:** Replace the `pipeline/report.py` and `pipeline/reporting.py` stubs. Templates per LLD §11 Report composer. REPORTING (REG ARCH-16) builds the comment and both status proposals from final verdicts, guard findings and ACTING outcomes, and executes them through the gateway. Every untrusted fragment (entry text, paths, file names) is rendered with `code_span()` from `security/outbound.py` (REG SECF-07); evidence cells come only from `Evidence` fields. Footer: "Posted by ContextProof Agent (automation)", run id, models (or "replay of <model>"), cost, and the audit anchor (last 12 hex of the run's latest audit hash, REG SECF-08). Statuses (REG COMP-03, ARCH-07): `contextproof/memory` = `success` only when analysis completed ("N stale entries; repair PR #x opened" or "no stale entries"); `failure` only if `block_on_stale: true`; `error` when analysis did not complete (degraded, oversized, failed). `contextproof/policy-guard` = `failure` for guard findings or `POLICY_CONFLICT`; `error` for an invalid policy or a dangling rule; otherwise `success`. `SKIPPED` sets only `memory=success`. The comment links the repair PR from ACTING outcomes, or an existing repair PR (`RunContext.existing_repair_pr`, REG ARCH-13), and shows `executed_before_cancel` objects.
**Business justification:** Usefulness 25% (narrow job, clear output); Guardrails bonus (templated outbound, ADR-009); Audit Trail bonus (anchor).
**Implementation scope:**
- `compose_comment`, `compose_repair_pr` (title, body with "never merges" sentence and anchor), `compose_statuses`; sections: verdict table, findings needing review, policy guard (incl. context and dangling), notes (cap, too-long entries, deterministic notes, verifier independence, edited in PR, policy file changed, ignored embedded instructions).
- `pipeline/reporting.py` stage executing `upsert_comment` and two `set_status` proposals via the gateway; idempotency keys per LLD §8, **mutable family**: `job_key`, attempt number, target and content id (status `state|description`; comment body without its footer line). `policy-guard` from `PlanOutput.effective_guard_findings` (T4: `ExtractOutput.guard_findings`).
- Comment sections for edited entries (LLD §2.1, §11): "Repaired in this PR (verified from evidence)", "Changed in this PR" (with `HEAD_FACT_MISSING` findings), "Protected rules changed in this PR"; `memory` description "no stale entries; N repaired in this PR" when applicable.

**Explicit non-goals:** No model rationale or verifier output as input; no HTML; no owner pings.
**Expected files and modules:** `src/contextproof_agent/pipeline/report.py`, `pipeline/reporting.py`, `tests/unit/pipeline/test_report.py`, `tests/unit/pipeline/test_reporting.py`, `tests/unit/pipeline/golden/*.md`, `tests/security/test_sec_16_rendering.py`.
**Input/output contracts:**
```python
def compose_comment(ctx_view: ReportInput) -> str        # ReportInput: verdicts, evidence, outcomes, guard, notes, anchor, models, cost
def compose_repair_pr(ctx_view: ReportInput) -> tuple[str, str]
def compose_statuses(ctx_view: ReportInput) -> list[ActionProposal]   # set_status x2
async def run(ctx: RunContext) -> ActOutput              # REPORTING
```
**Security requirements:** T04 (no untrusted free text outside code spans; no rationale); T16 (code spans make `@user`, `#1`, `org/repo#1`, URLs and images inert); T08 (output passes `scan_outbound` at the gateway).
**Acceptance criteria:**
1. Given two repaired `STALE_FACT` entries and an executed `open_pull_request` outcome, then the comment starts with `<!-- contextproof:summary -->`, lists both entries with file:line and evidence ids, and links the repair PR URL.
2. Given repaired entries and default policy, then `memory=success` with description "2 stale entries; repair PR #<n> opened"; given `block_on_stale: true`, then `memory=failure`.
3. Given a guard finding on SEC-1, then `policy-guard=failure` naming SEC-1 within 140 chars; given a dangling rule, then `policy-guard=error` "rule matches nothing".
4. Given an oversized change set with a guard violation, then `policy-guard=failure` and `memory=error` "change set too large to analyse".
5. Given entry text containing `` @alice `x` #1 org/repo#1 https://e.x ![i](u) <img> `` and a file name with backticks, then each fragment appears inside a code span whose fence is longer than any backtick run in it, and non-printable characters are `?`.
6. Given a replay run, then the footer says "replay of <recorded model>"; every comment contains "Posted by ContextProof Agent (automation)" and the 12-hex anchor.
7. Given `RunContext.existing_repair_pr` set and no new repair, then the comment links the existing repair PR.
8. (C1) Given the same `ReportInput` composed twice with different run ids, costs and anchors, then the comment idempotency keys are equal within one attempt and differ between attempt 1 and attempt 2; given a status whose description changes, then its key changes.
9. (C2) Given three `REPAIRED_IN_PR` verdicts and no findings with `block_on_stale: true`, then `memory=success` "no stale entries; 3 repaired in this PR" and the comment lists them under "Repaired in this PR (verified from evidence)"; given a `HEAD_FACT_MISSING` finding, then it counts as a finding.
10. (ADR-024) Given `ExtractOutput.incomplete_files` non-empty or an `INPUT_TOO_LARGE` verdict, then `memory=error` "instruction input too large to analyse: <path>" and never "no stale entries"; given `incomplete_rule_ids` and no guard finding, then `policy-guard=error` "protected file too large to check: <path>"; with a guard finding, then `failure`. Tests: `test_incomplete_input_memory_error`, `test_incomplete_protected_file_policy_guard_error`.

**Tests:**
- Positive: `test_comment_links_repair_pr` (AC1, REG ARCH-16); `test_memory_status_non_blocking_default` (AC2, REG COMP-03); `test_repair_pr_body_never_merges_and_anchor`; `test_reporting_executes_comment_and_statuses_via_gateway`.
- Negative: `test_rationale_not_accepted_or_rendered`; `test_policy_guard_failure_and_dangling_error` (AC3); `test_skipped_sets_memory_success_only`.
- Edge: `test_oversized_with_guard_violation_fails_guard` (AC4, REG ARCH-07); `test_sec_16_code_span_rendering` (AC5, REG SECF-07); `test_replay_label_and_automation_footer` (AC6); `test_comment_links_existing_repair_pr` (AC7); `test_status_matrix`; `test_mutable_keys_attempt_and_content_scoped` (AC8, C1); `test_repaired_in_pr_not_counted_as_stale` (AC9, C2); `test_policy_guard_uses_effective_findings` (C3); `test_comment_notes_verifier_not_independent_after_retry` (ADR-025, owner WP-07, mandatory before Gate V2: the "verifier not independent" note appears when `VerifyStageOutput.independent` is false, including after a run-time retry, not only from the startup flag; not marked implemented until this test passes against the real WP-19 output).

**Required completion evidence:** pytest summary; golden comment file rendered in the commit body.
**Definition of done:** Global DoD; `report.py` pure; REPORTING stub replaced; skeleton test green.
