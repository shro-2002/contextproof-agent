# CLAUDE.md

Read and follow [AGENTS.md](AGENTS.md); it is the single source of instructions for coding agents in this repository. This file adds only Claude-specific notes.

- Implementation is done by Claude Sonnet 5.5 sessions, one story at a time, following [docs/HANDOFF_SONNET.md](docs/HANDOFF_SONNET.md). Architecture review is done by Claude Fable 5.2 following [docs/HANDOFF_FABLE.md](docs/HANDOFF_FABLE.md).
- When writing Anthropic SDK code (CPA-031 only), use `client.messages.parse(..., output_format=<PydanticModel>)` and check `stop_reason` before reading `parsed_output`. Do not send `thinking` with `disabled` or `budget_tokens`. Do not declare tools.
- Commands that spend model credits (live tests, `CPA_RECORD_REPLAY=1`, Trap Pack live runs) are approved up to **$25 total** for the hackathon (2026-11-28). Announce each live session to the owner first, report cumulative spend, and stop at the cap.
- Work only inside this repository. The sibling research workspace is read-only context and must not be modified.
