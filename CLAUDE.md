# CLAUDE.md

Read and follow [AGENTS.md](AGENTS.md); it is the single source of instructions for coding agents in this repository. This file adds only Claude-specific notes.

- Implementation is done by Claude Sonnet 5.5 sessions, one work package at a time from `docs/planning/packages/`, following [docs/HANDOFF_SONNET.md](docs/HANDOFF_SONNET.md). Architecture is by Claude Opus 5.5; review by Claude Fable 5.2 ([docs/HANDOFF_FABLE.md](docs/HANDOFF_FABLE.md)).
- When writing Anthropic SDK code (WP-17 only), use `client.messages.parse(..., output_format=<PydanticModel>)` with `max_tokens=16000` and `http_client` from `security/egress.py`; check `stop_reason` (`max_tokens` -> `ModelOutputTruncated`, `refusal` -> fallback rules) before reading `parsed_output`. Do not send `thinking` with `disabled` or `budget_tokens`. Do not declare tools. Models never write instruction text.
- Commands that spend model credits (live tests with `CPA_LIVE_TESTS=1`, `CPA_RECORD_REPLAY=1`, the WP-17 probe, the bake-off, Trap Pack live runs) need the owner's approval: **$20 total, approved by the owner on 2026-11-28, raised from $15 to $20 on 2026-11-29**. Announce each live session to the owner first, report cumulative spend (`contextproof spend`), and stop at the cap.
- Never open the Trap Pack answers or trap files before the first recorded harness run (AGENTS.md hard rules).
- Work only inside this repository. The sibling research workspace is read-only context and must not be modified.
