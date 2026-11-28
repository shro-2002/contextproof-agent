# Definition of done

## Global (every story)

1. All acceptance criteria of the story pass, demonstrated by named automated tests (or a documented manual check where the story marks one as manual).
2. `uv run pytest -q` passes in full (not only the new tests); `uv run ruff check .` and `uv run ruff format --check .` are clean.
3. New logic has tests for positive, negative and edge cases listed in the story; the security tests (SEC-xx) referenced by the story pass.
4. No contract in API_CONTRACTS.md, MODEL_PROVIDER_INTERFACE.md, DATA_ARCHITECTURE.md or LOW_LEVEL_DESIGN.md changed without an ADR entry.
5. `tests/unit/test_architecture_rules.py` passes (gateway-only writes, egress-only `httpx`, provider-only `anthropic`).
6. No secrets, tokens or real personal data in code, fixtures or commit messages.
7. No Trap Pack file text, `EXPECTED.md` or `manifest.json` content in `src/` or prompts (ADR-015).
8. Errors are typed (domain/errors.py), carry context, and are never swallowed; external calls have timeouts.
9. Audit events specified for the component are emitted.
10. Committed on a branch with a conventional commit message (`feat(scope): ...`), merged to `main` after review, with the story id in the message and the completion evidence pasted in the commit body or PR description.
11. Story status updated in USER_STORIES.md.

## For the whole release (submission)

1. All 32 P0 stories done.
2. QUALITY_GATES.md G1-G8 green.
3. SUBMISSION_CHECKLIST.md complete.
4. Benign metrics meet SUCCESS_METRICS targets, or the shortfall is stated in README.
5. Trap Pack RESULTS.md committed with honest outcomes.
