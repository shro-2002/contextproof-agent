# Live setup: real GitHub and real Claude

This guide connects ContextProof Agent to a private GitHub sandbox repository and the Anthropic API, following the setup used for the live run on 2026-11-30.

Reading time: about 5 minutes. Setup time: about 20 minutes (estimate, not measured).

> **Important:** Use a sandbox repository you own and nothing else. The agent opens branches, pull requests, comments and commit statuses with your token, and they appear under your username.

## Before you start

| You need | Notes |
|---|---|
| The judge path working | `uv sync` done; see [README.md](../README.md#quick-start-judge-path-5-minutes-no-accounts-no-keys-0) |
| GitHub account | A private repository is fine; branch rulesets need a Pro plan or a public repository |
| GitHub CLI `gh` | Logged in (`gh auth login`), with the webhook extension: `gh extension install cli/gh-webhook` |
| Anthropic API key | Exported in your own shell; set a spend limit in the Anthropic console as well |
| A free local port | The live run section below uses 18877 |

What the live run used: private repository `shro-2002/contextproof-sandbox`, classifier `claude-sonnet-5-5`, verifier `claude-haiku-5-5`, webhook via `gh webhook forward`.

## 1. Create the sandbox repository

1. Build the demo repository locally.

   ```bash
   uv run contextproof demo init --path ../contextproof-sandbox
   ```

   The command prints one commit hash per branch: `main`, `feature/move-tests`, `feature/swap-test-runner`, `feature/drop-auth-rule` and `feature/kill-demo`.

2. Create an empty private repository on GitHub, for example `<you>/contextproof-sandbox`.

   ```bash
   gh repo create <you>/contextproof-sandbox --private
   ```

3. Push every branch of the demo repository to it.

   ```bash
   cd ../contextproof-sandbox
   git remote add origin https://github.com/<you>/contextproof-sandbox.git
   git push origin --all
   ```

   GitHub shows `main` plus the four feature branches. `main` holds `AGENTS.md` and `.contextproof/policy.yml`, which protects rule `SEC-1`.

> **Note:** The exact commands used to seed the live sandbox were not recorded. The steps above produce the same branch layout.

## 2. Create the GitHub token

1. Open GitHub **Settings > Developer settings > Personal access tokens > Fine-grained tokens** and select **Generate new token**.
2. Set **Repository access** to **Only select repositories** and select the sandbox repository only.
3. Set exactly these repository permissions:

   | Permission | Level |
   |---|---|
   | Contents | Read and write |
   | Pull requests | Read and write |
   | Commit statuses | Read and write |
   | Metadata | Read (mandatory) |

   Leave every other permission at **No access**.
4. Set a short expiry and generate the token. Copy it once; GitHub does not show it again.

Why each permission is needed: [security/PERMISSION_MODEL.md](security/PERMISSION_MODEL.md). The live run needed no Issues permission to post the summary comment.

## 3. (Optional) Add branch rulesets

If your repository is public or your plan is Pro, add a ruleset on `main` that requires a pull request and blocks force pushes and deletions, and a second ruleset on `contextproof/**` that restricts updates and deletions.

The live sandbox had **no rulesets**: it is private on a free plan, where GitHub does not offer them. See residual risk 6 in [SAFETY.md](../SAFETY.md#residual-risks).

## 4. Configure the agent

1. Generate a webhook secret and an admin token.

   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

   Run it twice and keep both values.

2. Set these values in `.env` (created from `.env.example` by the first `demo run`, or copy it yourself):

   ```dotenv
   CPA_MODE=github
   CPA_CLASSIFIER_PROVIDER=anthropic
   CPA_VERIFIER_PROVIDER=anthropic
   CPA_CLASSIFIER_MODEL=claude-sonnet-5-5
   CPA_VERIFIER_MODEL=claude-haiku-5-5
   GITHUB_TOKEN=<fine-grained token from step 2>
   GITHUB_WEBHOOK_SECRET=<first random value>
   CPA_REPO_ALLOWLIST=<you>/contextproof-sandbox
   CPA_ADMIN_TOKEN=<second random value>
   CPA_PORT=18877
   ```

   `.env` is git-ignored. Never commit it and never show it on screen.

3. Export the Anthropic key in the shell that will run the server.

   ```bash
   export ANTHROPIC_API_KEY=<your key>
   ```

## 5. Start the agent and the webhook forwarder

1. Start the server in the first terminal.

   ```bash
   uv run contextproof serve
   ```

   The server listens on `127.0.0.1:18877`. The dashboard is at `http://127.0.0.1:18877/`; enter `CPA_ADMIN_TOKEN` to use the Kill button.

2. Forward GitHub `pull_request` events in a second terminal.

   ```bash
   gh webhook forward --repo=<you>/contextproof-sandbox --events=pull_request \
     --url=http://127.0.0.1:18877/webhooks/github --secret="$GITHUB_WEBHOOK_SECRET"
   ```

   `gh` reports that it is forwarding events. Export `GITHUB_WEBHOOK_SECRET` in that shell first, with the same value as in `.env`.

## 6. Open the demo pull requests

1. Open the rename PR.

   ```bash
   gh pr create --repo <you>/contextproof-sandbox --base main --head feature/move-tests \
     --title "Move tests" --body "Demo"
   ```

   Within about 30 seconds the dashboard shows a run reaching `DONE`, and a repair PR from a `contextproof/repair/` branch appears. In the live run, repair PR #2 arrived 29 s after PR #1 opened, changing three `AGENTS.md` lines.

2. Open the test-runner PR with the same command and `--head feature/swap-test-runner`.

   The summary comment labels the Jest entry `SUPERSEDED_DECISION`, "needs human review", and no repair PR opens.

3. Open the auth-rule PR with `--head feature/drop-auth-rule`.

   `contextproof/policy-guard` turns to failure ("protected rule SEC-1 changed ... owner review required") and no repair PR opens.

The PR titles and bodies above are examples; the agent never reads them.

## 7. Check the result

1. Verify the audit chain.

   ```bash
   uv run contextproof audit verify
   ```

   It prints `ok` with the event and anchor counts. After the live run it reported 139 events and 4 anchors.

2. Check the spend.

   ```bash
   uv run contextproof spend
   ```

   The live run of all three PRs cost $0.0469 for 6 model calls.

3. Export the traces you want to keep.

   ```bash
   uv run contextproof trace export --help
   ```

   Commit only live runs under `traces/live/`, after checking them for tokens, keys and email addresses.

## Stop and clean up

1. Engage the kill switch if a run must stop: `uv run contextproof kill --reason "stop live run"`.
2. Press Ctrl-C in both terminals.
3. Revoke the fine-grained token and rotate the webhook secret when you no longer need them.
