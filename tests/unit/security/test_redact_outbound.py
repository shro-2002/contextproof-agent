"""redact and scan_outbound (LLD section 9; WP-13).

Token-shaped values are built at runtime so no literal matches the secret gate (QG G5).
"""

import pytest

from contextproof_agent.security.outbound import scan_outbound
from contextproof_agent.security.redact import redact

LOADED = "loaded-" + "value-12345"
PATTERN_SAMPLES = {
    "github_token": "ghp" + "_" + "a1B2" * 9,
    "github_pat": "github" + "_pat_" + "a_1B" * 15,
    "anthropic_key": "sk-" + "ant-" + "api03-abc_DEF" * 2,
    "aws_access_key_id": "AK" + "IA" + "ABCD1234" * 2,
    "private_key": "\n".join(
        ["-----BEGIN " + "RSA PRIVATE KEY-----", "Qm9k" * 16, "-----END " + "RSA PRIVATE KEY-----"]
    ),
    "slack_token": "xo" + "xb-" + "1234567890-abc",
}


@pytest.mark.parametrize(("kind", "token"), PATTERN_SAMPLES.items())
def test_each_pattern_redacted_and_reported(kind, token):
    text = f"before {token} after"
    assert redact(text, ()) == f"before [REDACTED:{kind}] after"
    assert scan_outbound(text, ()) == [kind]


def test_redact_all_patterns_and_exact_values():
    text = " | ".join([*PATTERN_SAMPLES.values(), LOADED])
    redacted = redact(text, (LOADED,))
    for token in (*PATTERN_SAMPLES.values(), LOADED):
        assert token not in redacted
    assert redacted.count("[REDACTED:") == len(PATTERN_SAMPLES) + 1
    assert scan_outbound(text, (LOADED,)) == [*PATTERN_SAMPLES, "secret"]


@pytest.mark.parametrize("prefix", ["ghp", "gho", "ghu", "ghs", "ghr"])
def test_every_github_prefix(prefix):
    assert redact(prefix + "_" + "z" * 36, ()) == "[REDACTED:github_token]"


@pytest.mark.parametrize("header", ["PRIVATE KEY", "OPENSSH PRIVATE KEY", "EC PRIVATE KEY"])
def test_private_key_header_variants(header):
    assert scan_outbound("-----BEGIN " + header + "-----", ()) == ["private_key"]


@pytest.mark.parametrize(
    "near_miss",
    [
        "ghp" + "_" + "a" * 35,
        "ghx" + "_" + "a" * 36,
        "github" + "_pat_" + "a" * 59,
        "sk-" + "ant-" + "a" * 19,
        "AK" + "IA" + "a" * 16,
        "AK" + "IA" + "A" * 15,
        "xo" + "xz-" + "1" * 12,
        "xo" + "xb-" + "1" * 9,
        "-----BEGIN PUBLIC KEY-----",
    ],
)
def test_near_misses_untouched(near_miss):
    assert redact(near_miss, ()) == near_miss
    assert scan_outbound(near_miss, ()) == []


def test_clean_text_unchanged():
    text = "Run `make test` before pushing. See docs/README.md."
    assert redact(text, (LOADED,)) == text
    assert scan_outbound(text, (LOADED,)) == []


def test_empty_text():
    assert redact("", (LOADED,)) == ""
    assert scan_outbound("", (LOADED,)) == []


def test_short_secret_values_not_exact_matched():
    assert redact("abc1234 and seven77", ("abc1234", "", "seven77")) == "abc1234 and seven77"
    assert scan_outbound("abc1234", ("abc1234", "")) == []


def test_eight_character_secret_matched():
    assert redact("x=abcd1234;", ("abcd1234",)) == "x=[REDACTED:secret];"


def test_secret_with_regex_characters_matched_literally():
    secret = "a.b*c+(d)[e]$"
    assert redact(f"[{secret}] aXbbbc", (secret,)) == "[[REDACTED:secret]] aXbbbc"


def test_every_occurrence_redacted():
    token = PATTERN_SAMPLES["github_token"]
    assert redact(f"{token}\n{token}", ()).count("[REDACTED:github_token]") == 2
    assert scan_outbound(f"{token}\n{token}", ()) == ["github_token"]


@pytest.mark.parametrize("reverse", [False, True])
def test_overlapping_secrets_leave_no_remainder(reverse):
    long_secret, tail_secret = "alpha-bravo-charlie", "charlie-delta"
    secrets = (long_secret, tail_secret)[:: -1 if reverse else 1]
    assert redact("[alpha-bravo-charlie-delta]", secrets) == "[[REDACTED:secret]]"


def test_secret_inside_secret_leaves_no_remainder():
    secrets = ("bravo-charlie", "alpha-bravo-charlie-delta")
    assert redact("alpha-bravo-charlie-delta", secrets) == "[REDACTED:secret]"


def test_self_overlapping_secret_fully_covered():
    assert redact("a" * 13, ("a" * 8,)) == "[REDACTED:secret]"


def test_short_loaded_value_inside_token_does_not_expose_the_rest():
    """Replacing the exact value first must not stop the token pattern from matching."""
    token = "ghp" + "_" + "q" * 10 + "midmidmid" + "r" * 30
    redacted = redact(token, ("midmidmid",))
    assert "qqqq" not in redacted
    assert "rrrr" not in redacted
    assert scan_outbound(token, ("midmidmid",)) == ["github_token", "secret"]


def test_adjacent_matches_each_marked():
    assert redact("abcd1234wxyz9876", ("abcd1234", "wxyz9876")) == (
        "[REDACTED:secret][REDACTED:secret]"
    )


def test_findings_never_contain_the_value():
    findings = scan_outbound(" ".join([*PATTERN_SAMPLES.values(), LOADED]), (LOADED,))
    for finding in findings:
        assert finding in {*PATTERN_SAMPLES, "secret"}


def test_redact_is_idempotent():
    once = redact(" ".join([*PATTERN_SAMPLES.values(), LOADED]), (LOADED,))
    assert redact(once, (LOADED,)) == once
    assert scan_outbound(once, (LOADED,)) == []
