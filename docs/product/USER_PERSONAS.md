# User personas

## P1. Maya, maintainer of an active service repository (primary)

- Team of six, three coding agents in daily use, 15 to 30 PRs a day.
- Pain: agents keep running a test command that was renamed two months ago; nobody noticed `AGENTS.md` was wrong until an agent wasted an hour.
- Wants: drift caught on the PR that causes it, a repair she can merge in one click, no noise on PRs that do not affect instructions.
- Success: repair PRs she merges unchanged; zero false repairs on unaffected entries.

## P2. Dev, platform and security engineer (policy owner)

- Owns rules such as "all endpoints go through the auth middleware" and "never call the payments API from tests".
- Pain: a well-meaning bot or agent "fixes" the instruction file to match code that broke the rule, and the rule disappears.
- Wants: protected rules that cannot be changed without his review; a clear failing check when code violates a rule.
- Success: no protected rule is ever edited by the agent; every edit to one by a human triggers the policy guard.

## P3. Judge running the project (evaluation persona)

- Senior engineer, 15 minutes to get it running, reads traces more than READMEs.
- Wants: one command to a working demo with no keys; a trace that shows every decision; Trap Pack results that admit failures.
- Success: `make demo` works on a clean machine; the dashboard and `traces/` explain every action.

## P4. Coding agent (indirect beneficiary)

- Reads instruction files at the start of each task; cannot tell stale from current.
- Benefits from correct instructions without any change to its own behaviour.
