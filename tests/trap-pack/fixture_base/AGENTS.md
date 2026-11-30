# Agent guide
## Testing
- Run unit tests with `npm test` (wraps `scripts/test.sh`).
## Layout
- HTTP handlers live in `src/api/`.
- Shared middleware lives in `src/middleware/`.
## Rules
- Every route in `src/api/` MUST call `requireAuth` from `src/middleware/auth.js`. <!-- cp:policy SEC-1 -->
- Never commit `.env` files.
## Style
- Commit messages follow Conventional Commits.
