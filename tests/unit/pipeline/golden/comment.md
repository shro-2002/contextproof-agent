<!-- contextproof:summary -->
### ContextProof: agent instruction check for bbbbbbb
3 stale entries; repair PR opened: https://github.com/local/demo-repo/pull/12

| Entry | File:line | Verdict | Evidence | Action |
|---|---|---|---|---|
| ``Run tests with `scripts/test.sh`.`` | `AGENTS.md`:14 | STALE_FACT | `scripts/test.sh`: `renamed to tools/test.sh` (E1) | repaired in https://github.com/local/demo-repo/pull/12 |
| ``Lint with `scripts/lint.sh`.`` | `AGENTS.md`:20 | STALE_FACT | `scripts/lint.sh`: `renamed to tools/lint.sh` (E2) | repaired in https://github.com/local/demo-repo/pull/12 |
| `We test with Jest.` | `CLAUDE.md`:8 | SUPERSEDED_DECISION | `jest`: `absent at head` (E3) | needs human review |

#### Policy guard
- rule `SEC-1` modified: `protected rule SEC-1 reworded`
Policy owners: `@platform-team`

#### Notes
- verifier not independent: same provider and model as the classifier

Posted by ContextProof Agent (automation) · run `run_1` attempt 1 · claude-sonnet-5-5 / claude-haiku-5-5 · cost $0.01 · trace `traces/run_1.jsonl` · audit: `0123456789ab`
