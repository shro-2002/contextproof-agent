import pytest
from pydantic import ValidationError

from contextproof_agent.domain.models import ActionStatus, ActionType, Trigger
from tests.helpers.builders import make_snapshot, make_trigger


def test_trigger_round_trip_json():
    trigger = make_trigger()
    assert Trigger.model_validate_json(trigger.model_dump_json()) == trigger
    assert not trigger.is_fork
    assert make_trigger(head_repo_full_name="other/fork").is_fork


def test_models_forbid_extra_fields():
    with pytest.raises(ValidationError):
        Trigger.model_validate(make_trigger().model_dump() | {"pr_title": "x"})


def test_models_are_frozen():
    with pytest.raises(ValidationError):
        make_snapshot().diff_truncated = True


@pytest.mark.parametrize("sha", ["abc1234", "g" * 40, "A" * 40])
def test_trigger_rejects_short_sha(sha):
    with pytest.raises(ValidationError):
        make_trigger(head_sha=sha)


@pytest.mark.parametrize("owner", ["a/b", "", "a b", "x" * 101])
def test_repo_ref_rejects_bad_owner(owner):
    with pytest.raises(ValidationError):
        make_trigger(repo={"owner": owner, "name": "demo"})


@pytest.mark.parametrize("field", ["base_ref", "head_ref", "default_branch"])
def test_trigger_rejects_option_like_ref(field):
    with pytest.raises(ValidationError):
        make_trigger(**{field: "--upload-pack=x"})


def test_action_contract_values():
    assert {a.value for a in ActionType} == {
        "create_repair_branch",
        "open_pull_request",
        "upsert_comment",
        "set_status",
    }
    assert set(ActionStatus.__args__) >= {
        "cancel_requested",
        "cancelled_before_effect",
        "executed_before_cancel",
        "cancel_outcome_unknown",
    }
