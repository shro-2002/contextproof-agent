# Deployment architecture

## 1. Topology

Single process on the operator's machine (laptop or a small VPS). No container required; a Dockerfile is not in P0 scope.

```mermaid
flowchart LR
  subgraph Host[Operator host]
    P[contextproof serve\n127.0.0.1:8787]
    DB[(var/contextproof.db)]
    T[traces/]
    P --- DB
    P --- T
  end
  GH[GitHub] -->|webhook| FWD[gh webhook forward\nor smee client] -->|http://127.0.0.1:8787/webhooks/github| P
  P -->|HTTPS| GHAPI[api.github.com]
  P -->|HTTPS| ANT[api.anthropic.com]
  Browser[Operator browser] -->|http://127.0.0.1:8787/| P
```

The webhook forwarder is the only path from the internet to the process, and it only delivers to `/webhooks/github`. The dashboard and control API stay on loopback and reject any `Host` header other than `127.0.0.1:<port>` or `localhost:<port>`.

## 2. Environments

| Environment | How to run | Needs |
|---|---|---|
| Judge / CI (local + replay) | `uv sync && make demo` | Python 3.12+, git, uv. No accounts, no keys, no edits to `.env`. |
| Development (local + anthropic) | `.env` with `CPA_*_PROVIDER=anthropic` | Anthropic API key in the developer's own shell |
| Live demo (github + anthropic) | DEMO_PLAN.md §2 and `docs/LIVE_SETUP.md` | Sandbox GitHub repo, fine-grained PAT, webhook secret, `gh` CLI with the `gh-webhook` extension (preferred) or a smee.io channel |

## 3. Setup sequences

### Judge path (target under 5 minutes)

```bash
git clone <repo-url> && cd contextproof-agent
uv sync
cp .env.example .env
make demo        # = uv run contextproof demo run
```

`contextproof demo run` (a Python entry point, so it works without `make`):

1. Uses a fresh database unless `--keep-state` is given, so running it twice gives `DONE` runs both times.
2. Builds `examples/demo-repo` (fixed author and dates, reproducible shas).
3. Generates a session admin token, prints it, and serves the dashboard with the token pre-filled (Host-checked).
4. Starts the server in-process and opens the **three** demo PRs via signed synthetic webhooks: `feature/move-tests`, `feature/swap-test-runner`, `feature/drop-auth-rule` (DEMO_PLAN.md §1).
5. Prints the dashboard URL and a summary, then keeps serving until Ctrl-C, so the judge can watch runs, press Kill and Resume.
6. Uses `CPA_ACTION_GRACE_MS=1500`, the default everywhere: each privileged action is visibly pending for 1.5 s.

`--exit-when-done` exits after the runs finish (CI and the fresh-clone release gate, which must report 0 `ReplayMiss`).

`contextproof demo kill` reproduces the kill switch with one command: it starts one demo run and engages the switch while its first write is pending, then prints the truthful outcome (`cancelled`, or after a send `cancelled_before_effect` / `executed_before_cancel`).

### Live GitHub path (detail in `docs/LIVE_SETUP.md`)

1. Create a sandbox repo (e.g. `<you>/contextproof-sandbox`) and push `examples/demo-repo` to it.
2. Create a fine-grained PAT limited to that repository with exactly the permissions in PERMISSION_MODEL.md.
3. Add a ruleset on `main` that requires a pull request, and a ruleset on `contextproof/**` that restricts updates and deletions and blocks force pushes. The agent only ever creates complete repair branches (API_CONTRACTS §2.1), so creation stays allowed while later pushes onto a repair branch are refused.
4. Set `.env`: `CPA_MODE=github`, `GITHUB_TOKEN`, `GITHUB_WEBHOOK_SECRET` (random 32+ chars), `CPA_REPO_ALLOWLIST=<you>/contextproof-sandbox`, providers `anthropic`, `CPA_ADMIN_TOKEN`; `ANTHROPIC_API_KEY` in your own shell.
5. `uv run contextproof serve`.
6. `gh webhook forward --repo=<you>/contextproof-sandbox --events=pull_request --url=http://127.0.0.1:8787/webhooks/github --secret=$GITHUB_WEBHOOK_SECRET`. A smee.io channel also works (`smee -u <channel> -t http://127.0.0.1:8787/webhooks/github`), but smee channels are public relays: anyone with the URL sees payloads and signatures.
7. Open a PR in the sandbox repo and watch `http://127.0.0.1:8787/`. The live smoke script is `scripts/live_smoke.py` (enabled by `CPA_LIVE_TESTS=1`).

## 4. Process lifecycle

- Start: load settings (exit 78 on invalid), migrate DB, audit `system.started`, re-read the kill switch, mark every non-terminal job runnable from its checkpoint (AGENT_STATE_MACHINE §6), start the control watcher and the worker task, start uvicorn.
- Stop (SIGINT/SIGTERM): stop picking jobs, cancel in-flight model calls and git subprocesses (killed and reaped), allow an in-flight privileged forge call up to 5 s then cancel it with the normal truthful-outcome handling, audit `system.stopped`.
- Crash: the next start resumes non-terminal jobs from their checkpoints and reconciles actions left `attempted` or `cancel_requested`.

## 5. Capacity and cost

- Throughput: one run at a time; a run makes one classify call per batch of 12 entries (plus a split on truncation), one verify call per batch of flagged entries, and no model call when nothing changed; under 60 GitHub API calls. Target trigger-to-PR <= 60 s live.
- GitHub rate limits: 5,000 requests per hour for a PAT; a run uses < 60.
- Model cost: bounded by `CPA_MAX_RUN_COST_USD` (default $0.50) and `CPA_MAX_DAILY_COST_USD` ($5.00). Hackathon live spend: $15 total, approved by the owner on 2026-11-28 (MODEL_PROVIDER_INTERFACE §5.2).

## 6. Repository files, backup and reset

- `var/` can be deleted to reset all state (the kill switch resets to released; this is a deliberate operator action, audited at next start as `system.started` with `fresh_db: true`). `demo run` does this for its own database unless `--keep-state`.
- Traces worth keeping are exported with `contextproof trace export` and committed: `traces/demo/` (replay runs) and `traces/live/` (live runs only).
- Other committed files: `Makefile` (targets `demo`, `test`, `lint`), `docs/LIVE_SETUP.md`, `scripts/live_smoke.py`.
- The Trap Pack zip is committed unextracted at `tests/trap-pack/agentware-trap-pack.zip`; nobody extracts it or reads `EXPECTED.md`/`manifest.json` before the first recorded run (ADR-015).
