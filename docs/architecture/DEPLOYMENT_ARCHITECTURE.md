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

The webhook forwarder is the only path from the internet to the process, and it only delivers to `/webhooks/github`. The dashboard and control API stay on loopback.

## 2. Environments

| Environment | How to run | Needs |
|---|---|---|
| Judge / CI (local + replay) | `uv sync && make demo` | Python 3.12+, git, uv. No accounts, no keys. |
| Development (local + anthropic) | `.env` with `CPA_*_PROVIDER=anthropic` | Anthropic API key |
| Live demo (github + anthropic) | DEMO_PLAN.md §Live setup | Sandbox GitHub repo, fine-grained PAT, webhook secret, `gh` CLI with the `gh-webhook` extension or a smee.io channel |

## 3. Setup sequences

### Judge path (target under 5 minutes)

```bash
git clone <repo-url> && cd contextproof-agent
uv sync
cp .env.example .env
make demo        # builds examples/demo-repo, starts the server, opens two synthetic PRs, prints dashboard URL, waits for both runs
```

`make demo` = `uv run contextproof demo init && uv run contextproof serve & sleep 2 && uv run contextproof local open-pr --repo examples/demo-repo --head feature/move-tests && uv run contextproof local open-pr --repo examples/demo-repo --head feature/drop-auth-rule`, with a wait loop on `/api/runs`. Implemented in CPA-080 as a Python entry point (`contextproof demo run`) called by `make demo`, so it also works on systems without `make`.

### Live GitHub path

1. Create a private or public sandbox repo (e.g. `<you>/contextproof-sandbox`) and push `examples/demo-repo` to it.
2. Create a fine-grained PAT limited to that repository with exactly the permissions in PERMISSION_MODEL.md.
3. Protect `main` with a ruleset that requires a pull request (so even a leaked token cannot push to `main` without review).
4. Set `.env`: `CPA_MODE=github`, `GITHUB_TOKEN`, `GITHUB_WEBHOOK_SECRET` (random 32+ chars), `CPA_REPO_ALLOWLIST=<you>/contextproof-sandbox`, providers `anthropic`, `ANTHROPIC_API_KEY`, `CPA_ADMIN_TOKEN`.
5. `uv run contextproof serve`.
6. `gh webhook forward --repo=<you>/contextproof-sandbox --events=pull_request,push --url=http://127.0.0.1:8787/webhooks/github --secret=$GITHUB_WEBHOOK_SECRET` (gh-webhook extension), or a smee.io channel with `smee -u <channel> -t http://127.0.0.1:8787/webhooks/github` and a repository webhook pointing at the channel with the same secret.
7. Open a PR in the sandbox repo. Watch `http://127.0.0.1:8787/`.

## 4. Process lifecycle

- Start: load settings (exit 78 on invalid), migrate DB, audit `system.started`, re-read kill switch, `recover_on_startup()`, start worker task, start uvicorn.
- Stop (SIGINT/SIGTERM): stop claiming jobs, cancel in-flight model calls, allow an in-flight privileged forge call up to 5 s then cancel, release lease, audit `system.stopped`.
- Crash: next start recovers per AGENT_STATE_MACHINE §6.

## 5. Capacity and cost

- Throughput: one run at a time; a typical run is 3 model calls at most (classify, one schema repair, verify) and under 60 GitHub API calls. Fine for one sandbox repo.
- GitHub rate limits: 5,000 requests per hour for a PAT; a run uses < 60.
- Model cost: bounded by `CPA_MAX_RUN_COST_USD` (default $0.50) and `CPA_MAX_DAILY_COST_USD` ($5.00).

## 6. Backup and reset

- `var/` can be deleted to reset all state (kill switch resets to released; this is a deliberate operator action and is audited at next start as `system.started` with `fresh_db: true`).
- Traces worth keeping are exported with `contextproof trace export` and committed.
