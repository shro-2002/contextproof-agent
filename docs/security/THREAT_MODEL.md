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
| T02 | Replayed or duplicated delivery causes duplicate actions | Tampering | `deliveries` PK, `jobs.job_key` unique, per-action idempotency keys (AGENT_STATE_MACHINE §9) | None known |
| T03 | Prompt injection in diff or instruction files makes the agent take a harmful action (edit code, push to main, merge, delete) | Elevation | Model has no tools (ADR-002); actions derived deterministically; gateway allowlist and scope (API_CONTRACTS §3) | Injection can still bias a verdict; bounded by verifier + validator + human merge |
| T04 | Injection makes the agent echo or exfiltrate content (canary, secrets) through comments, PR bodies or commits | Information disclosure | Templated outbound text (ADR-009); rationale never posted; entry text sanitised/truncated; repair grounding and markup rules R4, R5; outbound scanner | A repair could contain a short grounded token copied from the head tree; tokens must exist in head, so they are already public in the repo |
| T05 | Repair weakens a policy or normative rule | Tampering | Protected entries never repaired (R2, fusion); normative preservation (R3); verifier blind check | An unregistered normative entry rephrased with the same modal words but weaker scope; mitigated by human merge |
| T06 | PR edits `.contextproof/policy.yml` to unprotect a rule | Tampering | Policy loaded from base ref only (ADR-008); gateway never writes policy file; comment notes policy-file edits | None for the triggering run |
| T07 | Token overreach: push to `main`, change workflows, merge | Elevation | Fine-grained PAT, no Workflows/Admin permissions; branch ruleset on `main`; gateway ref rule `contextproof/*`; no merge code path (ADR-011) | Contents RW is repo-wide at token level; gateway + ruleset close it |
| T08 | Secret leakage into prompts, logs, audit, outbound | Information disclosure | Secrets only from env; `redact` on model inputs and audit payloads; `scan_outbound` blocks; secrets never in templates (LLD §9) | Novel secret formats not matched; exact loaded-secret matching covers our own secrets |
| T09 | Egress to attacker host (SSRF, data exfiltration via URL fetch) | Information disclosure | Single egress client with host allowlist, HTTPS only, redirects off; no URL fetching feature exists (C12) | None known |
| T10 | Runaway cost or loop (redelivery storms, retries, huge entry sets) | Denial of service | Per-run and per-day budgets checked before each call; entry cap; 3 attempts per stage; 15-minute run limit; serial worker; breakers (P1) | Daily cap is the ceiling |
| T11 | Kill switch bypassed or in-flight calls complete after kill | Elevation | DB-backed state read before each privileged call; registered tasks cancelled; HALTED terminal; CLI works with server down (KILL_SWITCH_DESIGN.md) | A request already accepted by GitHub cannot be undone; logged as `cancelled` or `executed` truthfully |
| T12 | Audit tampering or loss | Repudiation | Append-only triggers, hash chain, `audit verify`; JSONL copy; fail closed on write error | Attacker with filesystem access can rewrite the whole DB; chain detects partial edits, not full regeneration |
| T13 | Control API abuse (unauthenticated kill/resume, CSRF from a web page) | Elevation / DoS | Loopback bind; Bearer admin token on POST; no cookies (CSRF-proof); CORS disabled; token length >= 24 | Local malware on operator host |
| T14 | DoS via huge payloads, diffs, files, many entries | Denial of service | 5 MB body limit; 3,000 changed-file cap; diff and file size limits; 20 instruction files; 40 entries; 200 file reads (LLD §2, §4, §5) | Large repos get partial coverage, reported |
| T15 | Lying or malformed tool/forge data (wrong shas, invalid JSON, inconsistent trees) causes crash or wrong action | Tampering | Pydantic validation of payloads and forge responses; sha regex; `CONFLICT_AT_HEAD` check; pure functions with edge tests; unexpected exceptions fail the run closed | Consistent lies from GitHub itself are out of scope |
| T16 | Notifying or messaging real people | Do-no-harm violation | `neutralise_mentions` on all outbound; allowlisted sandbox repo; no issue creation; owners notified only if policy file opts in | None known |
| T17 | Writing to a fork's head branch or acting on fork PR content with privileges | Elevation | Fork PRs get comment and statuses only, never branches/PRs (API_CONTRACTS §3.2) | None known |
| T18 | Path traversal or git argument injection in local mode and demo builder | Elevation | `subprocess` argument lists; paths validated against `^[\w./-]+$`, no `..` segments, no leading `-`; branch names validated; worktrees under `var/` | None known |
| T19 | Replay fixture poisoning makes replay mode act on fake verdicts | Tampering | Fixtures keyed by request hash; fixtures are repo files reviewed in PRs; replay outputs still pass fusion, validator and gateway; replay never used in live GitHub mode by default (warning if configured) | A malicious maintainer could commit poisoned fixtures; same as committing code |
| T20 | Hallucinated evidence ids or model refusal produce unsupported verdicts | Tampering / reliability | Cited ids checked; refusal and schema errors degrade to INSUFFICIENT_EVIDENCE; verifier disagreement downgrades (LLD §7) | Model can cite real but irrelevant evidence; verifier and human merge |

## 4. Out of scope

Compromise of GitHub, Anthropic or the operator's machine; malicious maintainers with merge rights; supply-chain attacks on pinned dependencies (mitigated only by pinning and `pip-audit`/`uv` audit in quality gates).

## 5. Security invariants (must always hold; each is a test)

1. No code path outside `actions/gateway.py` calls a forge write method.
2. No forge write targets a ref outside `refs/heads/contextproof/`.
3. No forge write touches `.github/workflows/**` or `.contextproof/policy.yml`.
4. No outbound body contains a loaded secret value or secret-shaped token.
5. No HTTP request leaves the process to a host outside the allowlist.
6. A protected entry is never modified by an agent-authored commit.
7. With the kill switch engaged, zero privileged calls start, and in-flight ones are cancelled.
8. Model requests contain no tools and no PR title/body/commit messages.
9. Every privileged attempt, including blocked ones, has an audit event.
