"""Synthetic repository data shared by tests."""

import hashlib
import hmac
import json

from contextproof_agent.domain.models import ChangedFile, RepoRef, Snapshot, Trigger

BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40
MERGE_BASE_SHA = "c" * 40
DEFAULT_SHA = "d" * 40
REPO = RepoRef(owner="local", name="demo-repo")
SECRET = "test-webhook-secret-0123456789"
INSTRUCTIONS = "Run tests with `scripts/test.sh`.\n"


def make_trigger(**overrides: object) -> Trigger:
    fields: dict = {
        "repo": REPO,
        "delivery_id": "local-1",
        "pr_number": 7,
        "base_sha": BASE_SHA,
        "head_sha": HEAD_SHA,
        "base_ref": "main",
        "head_ref": "feature/rename-script",
        "head_repo_full_name": REPO.full_name,
        "default_branch": "main",
    }
    return Trigger(**(fields | overrides))


def make_snapshot(trigger: Trigger | None = None) -> Snapshot:
    renamed = ChangedFile(path="tools/test.sh", status="renamed", previous_path="scripts/test.sh")
    return Snapshot(
        trigger=trigger or make_trigger(),
        merge_base_sha=MERGE_BASE_SHA,
        default_branch_sha=DEFAULT_SHA,
        changed_files=(renamed,),
        changeset_too_large=False,
        diff_excerpt="rename scripts/test.sh => tools/test.sh\n",
        diff_truncated=False,
        instruction_files_base={"AGENTS.md": INSTRUCTIONS},
        instruction_files_head={"AGENTS.md": INSTRUCTIONS},
        policy_file=None,
        policy_target_files={},
        skipped_non_regular=0,
    )


def webhook_body(trigger: Trigger | None = None, action: str = "opened") -> bytes:
    t = trigger or make_trigger()
    repo = {"full_name": t.repo.full_name}
    payload = {
        "action": action,
        "number": t.pr_number,
        "pull_request": {
            "base": {"sha": t.base_sha, "ref": t.base_ref, "repo": repo},
            "head": {
                "sha": t.head_sha,
                "ref": t.head_ref,
                "repo": {"full_name": t.head_repo_full_name},
            },
            "changed_files": 1,
        },
        "repository": {"full_name": t.repo.full_name, "default_branch": t.default_branch},
    }
    return json.dumps(payload).encode()


def signed_headers(body: bytes, secret: str = SECRET) -> dict[str, str]:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "local-delivery-1",
        "X-Hub-Signature-256": f"sha256={digest}",
    }
