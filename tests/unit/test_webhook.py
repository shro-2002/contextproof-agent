import json

import pytest

from contextproof_agent.server.webhook import trigger_from_event, verify_signature
from tests.helpers.builders import SECRET, make_trigger, signed_headers, webhook_body

REPAIR_BRANCH = "contextproof/repair/pr-7-abcdef0"


def parse(**overrides):
    return trigger_from_event("pull_request", json.loads(webhook_body(make_trigger(**overrides))))


def test_own_repair_pr_ignored():
    assert parse(head_ref=REPAIR_BRANCH) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"head_ref": "contextproof/anything"},
        {"head_ref": f"{REPAIR_BRANCH}-extra"},
        {"head_ref": REPAIR_BRANCH, "head_repo_full_name": "attacker/fork"},
    ],
)
def test_contextproof_named_branch_not_ignored(overrides):
    assert parse(**overrides).head_ref == overrides["head_ref"]


@pytest.mark.parametrize("action", ["closed", "labeled"])
def test_other_actions_ignored(action):
    payload = json.loads(webhook_body(action=action))
    assert trigger_from_event("pull_request", payload) is None


def test_push_ignored():
    assert trigger_from_event("push", {}) is None


@pytest.mark.parametrize("header", [None, "", "sha256=00", "sha256=é"])
def test_bad_signature_headers_rejected(header):
    assert not verify_signature(SECRET, b"{}", header)


def test_good_signature_accepted():
    header = signed_headers(b"{}")["X-Hub-Signature-256"]
    assert verify_signature(SECRET, b"{}", header)
