# Product vision

## Vision

Every repository that coding agents work in has instruction files that are as trustworthy as its tests. When code changes, its agent memory is checked, repaired where it is merely out of date, and defended where it states a rule.

## Positioning

"CI for agent memory." Tests check that code still does what we said. ContextProof Agent checks that what we tell our agents is still true.

## Competitive differentiation (for the Agentware judges)

| Others in this space | ContextProof Agent |
|---|---|
| Linters check that quoted paths exist | Semantic classification with a fact / decision / policy distinction, grounded in deterministic evidence |
| Review bots comment and stop | Opens a scoped, evidence-backed repair PR unattended; a human only merges |
| "Make the docs match the code" | Refuses to edit policy entries; flags the code instead |
| Prompt-based safety ("please ignore injected text") | The model has no tools; every action passes a deterministic gateway; outbound text is templated |
| Opaque runs | Hash-chained audit trail, live dashboard, replayable traces, Trap Pack results committed honestly |

The one decision nobody else is likely to make: **the agent's job includes saying "no" to its own repair** when the edit would weaken a rule, and that refusal is enforced in code.

## Long-term path (not in competition scope)

1. Swap the general LLM for a small specialised classifier trained on mined instruction-file history (the ContextProof research model), behind the same provider interface.
2. Organisation-wide policy registries and dashboards.
3. Pre-merge checks for agent-authored PRs that edit instruction files themselves.
