"""SEC-08 secret leakage: the redaction and outbound-scan layer (THREAT_MODEL T08).

WP-13 scope only. Model request payloads, replay fixtures, `model.request` audit events and
gateway blocking are asserted by WP-18, WP-16, WP-08 and WP-10.
"""

import pytest

from contextproof_agent.config import Settings, load_settings
from contextproof_agent.security.outbound import code_span, scan_outbound
from contextproof_agent.security.redact import redact

FAKE = {
    "ANTHROPIC_API_KEY": "fake-model-key-0123456789",
    "GITHUB_TOKEN": "fake-forge-token-0123456789",
    "GITHUB_WEBHOOK_SECRET": "fake-webhook-secret-0123456789",
    "CPA_ADMIN_TOKEN": "fake-admin-token-0123456789abcdef",
}
SHAPED = "ghp" + "_" + "S" * 36


@pytest.fixture
def settings() -> Settings:
    return load_settings(env=dict(FAKE))


@pytest.mark.parametrize("variable", FAKE)
def test_sec_08_loaded_secret_removed_from_model_bound_text(settings, variable):
    entry = f"- Use {FAKE[variable]} to deploy."
    diff = f"-OLD=1\n+KEY={FAKE[variable]}\n+TOKEN={SHAPED}\n"
    for text in (entry, diff):
        redacted = redact(text, settings.secret_values())
        assert "[REDACTED" in redacted
        assert FAKE[variable] not in redacted
        assert SHAPED not in redacted


@pytest.mark.parametrize("variable", FAKE)
def test_sec_08_outbound_body_containing_a_secret_is_reported(settings, variable):
    body = f"| {code_span(FAKE[variable])} | {code_span('docs/a.md')} |"
    assert scan_outbound(body, settings.secret_values()) == ["secret"]


def test_sec_08_secret_with_pipe_still_reported_after_table_escaping():
    """`code_span` writes `|` as `\\|`; GitHub shows the original value in a table cell."""
    value = "fake-admin|token|0123456789abcdef"
    settings = load_settings(env=FAKE | {"CPA_ADMIN_TOKEN": value})
    body = f"| {code_span(value)} |"
    assert value not in body
    assert scan_outbound(body, settings.secret_values()) == ["secret"]


def test_sec_08_shaped_token_reported_without_being_loaded(settings):
    assert scan_outbound(code_span(SHAPED), settings.secret_values()) == ["github_token"]


def test_sec_08_clean_body_has_no_findings(settings):
    assert (
        scan_outbound("Posted by ContextProof Agent (automation)", settings.secret_values()) == []
    )


def test_sec_08_errors_and_findings_do_not_echo_secrets(settings):
    findings = scan_outbound(" ".join(FAKE.values()), settings.secret_values())
    assert findings == ["secret"]
