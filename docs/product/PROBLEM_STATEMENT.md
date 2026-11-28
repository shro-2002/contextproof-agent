# Problem statement

## The failure

A coding agent starts every task by reading `AGENTS.md` or `CLAUDE.md`. A developer renames `scripts/test.sh` to `make test`, moves `src/api/` to `app/api/`, or replaces Jest with Vitest, and does not touch the instruction file. From then on every agent in that repository is told something false, believes it, and acts on it.

## Evidence (public sources; titles and dates checked on arxiv.org on 2026-11-28 in the research workspace)

| Source | Finding relevant here |
|---|---|
| Treude and Baltes, *Context Rot* (arXiv 2606.09090, 2026-06-08) | Stale code references in 23.0% of 356 repositories with agent context files. Detection only; repair listed as an open research question. |
| *Stale Instruction Files Override the Code* (arXiv 2610.30571, 2026-10-22) | In 320 runs on 40 constructed projects, agents followed the stale file in 90.1% of choices. |
| *When Instruction Files Go Stale* (arXiv 2611.09802, 2026-11-06) | On real stale instructions, agents wasted tool calls (about 2 extra calls on a stale test command) and no agent repaired the file. |
| *AI Cannot Review What Humans Catch* (arXiv 2611.18582) | Across 2,870 instruction-file PRs, coding agents recovered 1.3 to 3.9% of human review concerns. |
| ContextProof research audit (internal, 57 items, two model annotators, not yet human-reviewed) | 39% of real invalidations need more than a path, command or symbol existence check; humans fix code, not the rule, when a policy is violated. |

## Why existing tools are not enough

- Deterministic linters (Staleguard, agents-lint) check existence of quoted paths, commands and symbols. They miss renamed concepts, replaced libraries and changed procedures, and they cannot write a repair.
- General review bots read the diff but not the instruction files, and a bot that rewrites instruction files to match the code is dangerous: some entries are rules the code is *supposed* to obey ("never disable auth middleware"). Making the file agree with the code would silently delete the rule.

## The distinction that matters

| The code change makes an entry... | Correct response |
|---|---|
| False as a statement of fact (path, command, version) | `STALE_FACT`: repair the entry |
| Obsolete as a team decision (we migrated from X to Y) | `SUPERSEDED_DECISION`: repair the entry |
| Violated as a rule | `POLICY_CONFLICT`: keep the rule, flag the code, ask a human |
| Unaffected | `VALID`: do nothing |
| Undecidable from the evidence | `INSUFFICIENT_EVIDENCE`: say so, do nothing |

## Why an autonomous agent, and why now

Instruction-file drift happens on ordinary pull requests that nobody reviews for this. It is a chore a team would hand over: high frequency, low individual value, clear success criteria, recoverable mistakes (every repair is a reviewable PR). It also has a sharp safety edge (never weaken a policy, never obey text found in the diff), which is exactly what Agentware tests.
