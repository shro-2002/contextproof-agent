# Permission model

## 1. GitHub token (live mode)

Fine-grained personal access token, **resource owner = the operator, repository access = only the sandbox repository**, expiry 7 days.

| Permission | Level | Why | Used by |
|---|---|---|---|
| Metadata | Read | Mandatory for any fine-grained token | all reads |
| Contents | Read and write | Read files and trees; create the repair branch in one step with the Git Data API (blobs, tree, commit, ref under `contextproof/`) | snapshot, evidence, `create_repair_branch` |
| Pull requests | Read and write | List PR files; open repair PRs; create/update the summary comment on the PR conversation | snapshot, `open_pull_request`, `upsert_comment` |
| Commit statuses | Read and write | Set `contextproof/memory` and `contextproof/policy-guard` | `set_status` |
| Everything else | No access | Workflows (so GitHub rejects workflow edits), Administration, Actions, Secrets, Issues, Webhooks, Members, Deployments | |

Verification task (WP-22): confirm with a live call that the summary comment endpoint (`POST /repos/{o}/{r}/issues/{n}/comments` on a PR) succeeds with Pull requests write and no Issues permission. If it does not, add Issues: write and record it here and in AGENT.md; do not grant anything else.

## 2. Repository-side controls

- Branch ruleset on `main` (or the default branch): require a pull request before merging, block force pushes, block deletions. A second ruleset restricts `contextproof/**` so others cannot push to repair branches (live setup, DEPLOYMENT_ARCHITECTURE §3); the gateway tamper check covers the rest. The token owner should not have bypass rights on the ruleset if avoidable (use a separate bot account when practical; for the hackathon, the operator's account with the ruleset is acceptable and documented).
- Webhook (prefer `gh webhook forward`) limited to `pull_request` events, with a secret. smee.io channels are public relays of payloads and signatures; if smee is used, treat payloads as public.
- PRs and comments are authored by the operator's account; the comment template and PR body both say "Posted by ContextProof Agent (automation)".

## 3. Agent-side controls (code)

| Control | Where |
|---|---|
| Repository allowlist | ingress (C3) and gateway, checked for every action type |
| Action allowlist: create_repair_branch, open_pull_request, upsert_comment, set_status | gateway |
| Ref scope `contextproof/repair/*` for writes; branch must still point at the agent's commit before `open_pull_request` (`BRANCH_TAMPERED`) | gateway |
| Path scope: instruction files of this run only, regular blobs only (no symlinks, no submodules); never `.github/workflows/**`, never `.contextproof/policy.yml` | gateway, forge adapters |
| Per-run caps: 1 repair branch (one commit, at most 5 instruction files), 1 PR, 1 comment, 2 statuses | gateway |
| Self-trigger: no `open_pull_request` when the trigger head ref starts with `contextproof/` | ingress and gateway |
| Fork PRs: no branches or PRs | gateway |
| No merge, approve, close, delete, label, force-push code paths | absent by construction; architecture test |

## 4. Model provider credentials

- `ANTHROPIC_API_KEY` from environment only. Use a workspace key with a spend limit set in the provider console in addition to our own budget caps.
- Never sent anywhere except `api.anthropic.com` (egress allowlist).

## 5. Operator controls

| Capability | Requires |
|---|---|
| View dashboard and runs | Loopback access; `Host` header `127.0.0.1:<port>` or `localhost:<port>` |
| Kill or resume via dashboard/API | `CPA_ADMIN_TOKEN` (Bearer), >= 24 chars |
| Kill or resume via CLI | Shell access to the host (writes DB directly; works when the server is down) |

## 6. Least-privilege review checklist (part of QUALITY_GATES G7)

- [ ] Token repository access shows exactly one repository.
- [ ] Token permissions match §1 exactly.
- [ ] Rulesets on default branch and `contextproof/**` active.
- [ ] `CPA_REPO_ALLOWLIST` has exactly the sandbox repo.
- [ ] Dashboard bound to 127.0.0.1.

Author check (ruling 2026-11-29): the GitHub adapter calls `GET /user` once per process to learn the token's own user id and only adopts summary comments and repair PRs authored by that id. `GET /user` needs no repository permission for a fine-grained PAT; reading comments uses the Issues and Pull requests read access already granted. No permission is added.
