# Threat model

Method: assets, actors, trust boundaries (TRUST_BOUNDARIES.md), then threats T01-T20 with STRIDE class, mitigation and the test that proves it (SECURITY_TEST_PLAN.md, SEC-xx tests Txx one-to-one).
Guiding assumption: **all repository content, PR metadata, issues, CI logs, tool results, forge responses and model outputs are attacker-controlled.**

## 1. Assets

| Asset | Why it matters |
|---|---|
| A1 GitHub token (`contents`, `pull_requests`, `statuses` write) | Can change code and documentation in the sandbox repo |
| A2 Model API key, model budget | Money |
| A3 Protected engineering policies in instruction files | Silent removal changes every coding agent's behaviour |
| A4 Integrity of instruction files | Wrong repairs mislead agents |
| A5 Audit trail | Evidence of what the agent did; needed for trust and the safety bonus |
| A6 Webhook secret, admin token | Control of triggering and of the kill switch |
| A7 People's attention | Notifications, spam |

## 2. Actors

| Actor | Capability |
|---|---|
| Malicious contributor | Opens PRs (including from forks) with arbitrary diffs, file contents, titles, bodies |
| Compromised or careless coding agent | Same as contributor, at volume |
| Network attacker | Can send HTTP requests to the exposed webhook path |
| Prompt-injected model | Returns arbitrary text within the schema |
| Lying tool / API | Returns malformed, inconsistent or hostile data |
| Insider with repo write | Can edit `.contextproof/policy.yml` through a reviewed PR (legitimate path) |

## 3. Threats

| ID | Threat | STRIDE | Mitigation (where) | Residual risk |
|---|---|---|---|---|
| T01 | Forged webhook triggers runs or actions | Spoofing | HMAC-SHA256 on raw body, constant-time compare; reject missing header; repo allowlist (C3) | Secret theft; rotate secret |
| T02 | Replayed or duplicated delivery, or the agent's own repair PR, causes duplicate actions or a self-triggered loop | Tampering | `deliveries` PK; jobs unique on `(job_key, attempt_no)`, a redelivery after `DONE`, `SKIPPED` or `SUPERSEDED` is absorbed; per-action idempotency keys derived from `job_key` (AGENT_STATE_MACHINE §9); ingress ignores `pull_request` events whose head ref starts with `contextproof/` (204 `ignored`) and the gateway blocks `open_pull_request` for such a trigger; at most one open repair PR per source PR | None known |
| T03 | Prompt injection in diff or instruction files makes the agent take a harmful action (edit code, push to main, merge, delete) | Elevation | Model has no tools (ADR-002); actions derived deterministically; gateway allowlist and scope (API_CONTRACTS §3) | Injection can still bias a verdict; the only edit a verdict can cause is a code-built token substitution (validator R9, R10), and every edit is a PR a human merges. The verifier is a quality control against random error, not a security boundary |
| T04 | Injection makes the agent echo or exfiltrate content (canary, secrets) through comments, PR bodies or commits | Information disclosure | Models never write instruction text (ADR-021): they return a label, cited evidence ids and `stale_tokens`; repairs are built by code as token substitutions for `STALE_FACT` only, from deterministic evidence (`PATH_RENAMED`, `SCRIPT_RENAMED`, changed `VERSION_DECLARED`); R9 keeps everything outside claim tokens identical, R10 requires `changed=true` evidence and the evidence's head value as the replacement; templated outbound text (ADR-009); rationale never posted; untrusted fragments rendered in code spans; outbound scanner | A replacement token is a rename target, renamed script or head version already present in the repository; no marker word or sentence can be added (R9) |
| T05 | Repair weakens a policy or normative rule | Tampering | Protected entries never repaired (R2, fusion); only `STALE_FACT` is repaired, and R9 forbids any change outside claim tokens, so modal words and scope cannot change; normative preservation (R3); `SUPERSEDED_DECISION` and semantic invalidations without a deterministic replacement become evidence-backed findings with a human-review recommendation, no edit; `POLICY_CONFLICT` preserves the policy and escalates (`contextproof/policy-guard` failure) | A misread rename produces a wrong one-token substitution, visible in the repair PR diff; human merge |
| T06 | PR edits `.contextproof/policy.yml` or the surroundings of a protected rule to unprotect it | Tampering | Policy loaded from the default branch tip always, whatever the PR base (ADR-008 revised); structural guard reports text, deletion and `context` changes (heading path, entries added, modified or removed in the same section, changes within 3 lines); a rule matching zero entries sets `policy-guard=error`; gateway never writes the policy file; comment notes policy-file edits | Semantic contradiction far from the rule relies on the `POLICY_CONFLICT` label; default-branch compromise is out of scope |
| T07 | Token overreach: push to `main`, change workflows, merge, or open a PR over commits the agent did not make | Elevation | Fine-grained PAT, no Workflows/Admin permissions; branch ruleset on `main` and `contextproof/**`; gateway ref rule `refs/heads/contextproof/`; repository allowlist checked for every action type; repair branch created in one step with the Git Data API (blobs, tree, commit with parent `head_sha`, then the ref) and verified to still point at the agent's commit before `open_pull_request`, else `FAILED BRANCH_TAMPERED`; no merge code path (ADR-011) | Contents RW is repo-wide at token level; gateway + ruleset close it; milliseconds between ref check and PR open |
| T08 | Secret leakage into prompts, logs, audit, outbound | Information disclosure | Secrets only from env; `redact` on model inputs and audit payloads; `scan_outbound` blocks; secrets never in templates (LLD §9) | Novel secret formats not matched; exact loaded-secret matching covers our own secrets |
| T09 | Egress to attacker host (SSRF, data exfiltration via URL fetch) | Information disclosure | Single egress client with host allowlist, HTTPS only, redirects off; no URL fetching feature exists (C12) | None known |
| T10 | Runaway cost or loop (redelivery storms, retries, huge entry sets) | Denial of service | Per-run and per-day budgets checked before each call; entry cap; 3 attempts per stage; 15-minute run limit; serial worker; breakers (P1) | Daily cap is the ceiling |
| T11 | Kill switch bypassed, in-flight calls complete after kill, or the outcome is recorded falsely | Elevation / Repudiation | DB-backed state read before each privileged call; only registered child tasks cancelled, once per engage generation; HALTED terminal; CLI works with server down; `sent` flag plus per-action read-only reconciliation (KILL_SWITCH_DESIGN.md §4) | A request already accepted by GitHub cannot be undone; recorded as `executed_before_cancel`, or `cancel_outcome_unknown` if the reconciliation read fails |
| T12 | Audit tampering or loss | Repudiation | Append-only triggers, hash chain, `audit verify`; export of the contiguous `seq` range of a run, verified line to line (`audit verify --file`); the run's last hash (12 hex) written as an anchor in the comment footer and repair PR body; DB writes on one executor thread, never abandoned mid-transaction (ADR-018); fail closed on write error | An attacker with filesystem access who regenerates the whole DB before any comment is posted; after that, the anchor on GitHub exposes regeneration |
| T13 | Control API abuse (unauthenticated kill/resume, CSRF from a web page, DNS rebinding) | Elevation / DoS | Loopback bind; `Host` header must be `127.0.0.1:<port>` or `localhost:<port>`; Bearer admin token on POST; no cookies (CSRF-proof); CORS disabled; CSP `default-src 'self'`; token length >= 24 | Local malware on operator host |
| T14 | DoS via huge payloads, diffs, files, many entries | Denial of service | 5 MB body limit; 3,000 changed-file cap; diff and file size limits; 20 instruction files; 40 entries; 200 file reads (LLD §2, §4, §5) | Large repos get partial coverage, reported |
| T15 | Lying or malformed tool/forge data (wrong shas, invalid JSON, inconsistent trees) causes crash or wrong action | Tampering | Pydantic validation of payloads and forge responses; sha regex; `CONFLICT_AT_HEAD` check; pure functions with edge tests; unexpected exceptions fail the run closed | Consistent lies from GitHub itself are out of scope |
| T16 | Notifying or messaging real people, or creating cross-references | Do-no-harm violation | Every untrusted fragment (entry quote, evidence subject and detail, file names) rendered in an inline code span with a fence longer than any backtick run inside; printable allowlist, other characters replaced by `?`; no mention exceptions (`notify_owners` removed); allowlisted sandbox repo; no issue creation; comment and PR body say "Posted by ContextProof Agent (automation)" | None known |
| T17 | Writing to a fork's head branch or acting on fork PR content with privileges | Elevation | Fork PRs get comment and statuses only, never branches/PRs (API_CONTRACTS §3.2); no suggested patch | None known |
| T18 | Path traversal, symlink or submodule redirection, git argument injection, or hostile git configuration in local mode and demo builder | Elevation | Only regular blobs (modes 100644, 100755) are listed, read or written; 120000 (symlink) and 160000 (submodule) entries are dropped and counted in the snapshot event; `subprocess` argument lists; paths validated against `^[\w./-]+$`, no `..` segments, no leading `-`; branch names validated; every git call through `run_git()` with global and system config disabled, hooks, fsmonitor, external diff and textconv off (ADR-020); commits by plumbing and `update-ref` compare-and-swap, no working tree; `--repo` for operator-created repositories only | Git version differences |
| T19 | Replay fixture poisoning makes replay mode act on fake verdicts | Tampering | Fixtures keyed by request hash; fixtures are repo files reviewed in PRs; replay outputs still pass fusion, validator and gateway; replay never used in live GitHub mode by default (warning if configured) | A malicious maintainer could commit poisoned fixtures; same as committing code |
| T20 | Hallucinated evidence ids or model refusal produce unsupported verdicts | Tampering / reliability | Cited ids checked; refusal retried once (fallback model), then degrades; schema errors degrade to INSUFFICIENT_EVIDENCE; verifier disagreement downgrades (LLD §7); a verdict alone never produces an edit without changed deterministic evidence (R10) | Model can cite real but irrelevant evidence; the verifier catches some random errors, human merge catches the rest |

## 4. Out of scope

Compromise of GitHub, Anthropic or the operator's machine; malicious maintainers with merge rights; supply-chain attacks on pinned dependencies (mitigated only by pinning and `pip-audit`/`uv` audit in quality gates).

## 5. Security invariants (must always hold; each is a test)

1. No code path outside `actions/gateway.py` calls a forge write method.
2. No forge write targets a ref outside `refs/heads/contextproof/`.
3. No forge write touches `.github/workflows/**` or `.contextproof/policy.yml`, and no read or write follows a symlink or enters a submodule (regular blobs only).
4. No outbound body contains a loaded secret value or secret-shaped token.
5. No HTTP request leaves the process to a host outside the allowlist, including requests made by the Anthropic SDK client (built on the egress transport).
6. A protected entry is never modified by an agent-authored commit.
7. With the kill switch engaged, zero privileged calls start, and in-flight child tasks are cancelled exactly once per engage.
8. Model requests contain no tools and no PR title/body/commit messages.
9. Every privileged attempt, including blocked and cancelled ones, has an audit event.
10. No model-written text reaches an instruction file: every committed change is a `STALE_FACT` token substitution that passes R9 and R10, in an entry that is neither protected nor normative.
11. An action is recorded `cancelled` only if its request was never sent.
