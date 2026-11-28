"""SEC-08 secret leakage: the redaction and outbound-scan layer (THREAT_MODEL T08).

WP-13 scope only. Model request payloads, replay fixtures, `model.request` audit events and
gateway blocking are asserted by WP-18, WP-16, WP-08 and WP-10.
"""

import json
import time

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


MARKER = "[REDACTED:private_key]"
DASHES = "-" * 5
BODY = tuple(f"KeyBody{number}" + "Qm9k" * 14 for number in range(3))
SHORT_TAIL = "KeyTail9="
LABELS = {
    "pkcs1_rsa": "RSA PRIVATE KEY",
    "pkcs8": "PRIVATE KEY",
    "pkcs8_encrypted": "ENCRYPTED PRIVATE KEY",
    "ec": "EC PRIVATE KEY",
    "dsa": "DSA PRIVATE KEY",
    "openssh": "OPENSSH PRIVATE KEY",
    "pgp": "PGP PRIVATE KEY BLOCK",
    "other_label": "ED25519 PRIVATE KEY",
}
PEM_HEADERS = ("Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-128-CBC,0F1E2D3C4B5A6978", "")


def armour(edge: str, label: str) -> str:
    return f"{DASHES}{edge} {label}{DASHES}"


def key_lines(label: str, headers: tuple[str, ...] = ()) -> list[str]:
    return [armour("BEGIN", label), *headers, *BODY, SHORT_TAIL, armour("END", label)]


def putty_lines() -> list[str]:
    return [
        "PuTTY-User-Key-File-" + "3: ssh-ed25519",
        "Encryption: none",
        "Public-Lines: 1",
        BODY[0],
        "Private-Lines: 2",
        BODY[1],
        SHORT_TAIL,
        "Private-MAC: " + "0f1e2d3c" * 8,
    ]


def prefixed(prefix: str, lines: list[str]) -> str:
    return "\n".join(prefix + line for line in lines)


LAYOUTS = {
    "lf": lambda lines: "\n".join(lines),
    "crlf": lambda lines: "\r\n".join(lines),
    "diff_added": lambda lines: prefixed("+", lines),
    "diff_removed": lambda lines: prefixed("-", lines),
    "diff_context": lambda lines: prefixed(" ", lines),
    "json_lf": lambda lines: json.dumps({"key": "\n".join(lines)}),
    "json_crlf": lambda lines: json.dumps({"key": "\r\n".join(lines)}),
    "quoted_yaml": lambda lines: "\n".join(f'  "{line}"' for line in lines),
}


def assert_no_key_material(redacted: str) -> None:
    for fragment in ("KeyBody", "KeyTail", "BEGIN", "END ", "Private-MAC", "DEK-Info", "Qm9k"):
        assert fragment not in redacted, fragment


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("name", LABELS)
@pytest.mark.parametrize("headers", [(), PEM_HEADERS], ids=["plain", "pem_headers"])
def test_private_key_block_formats_fully_redacted(name, layout, headers):
    lines = ["before the key", *key_lines(LABELS[name], headers), "after the key"]
    text = LAYOUTS[layout](lines)
    redacted = redact(text, ())
    assert_no_key_material(redacted)
    assert redacted.count(MARKER) == 1
    assert "before the key" in redacted
    assert "after the key" in redacted
    assert scan_outbound(text, ()) == ["private_key"]


@pytest.mark.parametrize("layout", LAYOUTS)
def test_private_key_block_formats_fully_redacted_putty(layout):
    text = LAYOUTS[layout](["before the key", *putty_lines(), "after the key"])
    redacted = redact(text, ())
    assert_no_key_material(redacted)
    assert redacted.count(MARKER) == 1
    assert "after the key" in redacted
    assert scan_outbound(text, ()) == ["private_key"]


@pytest.mark.parametrize("max_chars", [1, 20, 60, 150])
@pytest.mark.parametrize("lines", [key_lines("RSA PRIVATE KEY"), putty_lines()])
def test_private_key_redacted_before_truncation_and_rendering(lines, max_chars):
    text = "ab " + "\n".join(lines)
    assert code_span(text, max_chars=max_chars) in {"`a`", "`ab `"}
    assert scan_outbound(code_span(text), ()) == ["private_key"]


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("name", LABELS)
def test_incomplete_private_key_blocks_fail_closed(name, layout):
    """BEGIN without END: everything from the marker to the end of the text goes."""
    cut = ["before the key", *key_lines(LABELS[name])[:-1], "unrelated trailing text"]
    redacted = redact(LAYOUTS[layout](cut), ())
    assert_no_key_material(redacted)
    assert "trailing" not in redacted
    assert redacted.endswith(MARKER)
    assert "before the key" in redacted
    assert scan_outbound(LAYOUTS[layout](cut), ()) == ["private_key"]


@pytest.mark.parametrize(
    "layout", ["lf", "crlf", "diff_added", "diff_removed", "diff_context", "json_lf"]
)
@pytest.mark.parametrize("name", LABELS)
def test_incomplete_private_key_blocks_fail_closed_without_begin(name, layout):
    """END without BEGIN: the END line and the key-material lines above it go."""
    cut = ["Rotate this key before Friday.", *BODY, armour("END", LABELS[name]), "after the key"]
    redacted = redact(LAYOUTS[layout](cut), ())
    assert_no_key_material(redacted)
    assert redacted.count(MARKER) == 1
    assert "Rotate this key before Friday." in redacted
    assert "after the key" in redacted
    assert scan_outbound(LAYOUTS[layout](cut), ()) == ["private_key"]


def test_incomplete_private_key_blocks_fail_closed_stops_at_ordinary_line():
    text = "\n".join([BODY[0], "an ordinary line", BODY[1], armour("END", "PRIVATE KEY")])
    assert redact(text, ()) == f"{BODY[0]}\nan ordinary line\n{MARKER}"


def test_incomplete_private_key_blocks_fail_closed_with_pem_headers_adjacent():
    text = "\n".join(["Some prose.", *PEM_HEADERS[:2], *BODY, armour("END", "RSA PRIVATE KEY")])
    assert redact(text, ()) == f"Some prose.\n{MARKER}"


def test_incomplete_private_key_blocks_fail_closed_with_lone_end_marker():
    text = f"Never commit a line like {armour('END', 'PRIVATE KEY')} to git."
    assert redact(text, ()) == f"{MARKER} to git."


def test_incomplete_private_key_blocks_fail_closed_putty_without_mac():
    text = "\n".join(["before", *putty_lines()[:-1], "trailing"])
    assert redact(text, ()) == f"before\n{MARKER}"


def test_incomplete_private_key_blocks_fail_closed_on_mismatched_end():
    lines = [armour("BEGIN", "RSA PRIVATE KEY"), *BODY, armour("END", "EC PRIVATE KEY"), "x" * 5]
    assert redact("\n".join(lines), ()) == MARKER


@pytest.mark.parametrize("layout", LAYOUTS)
def test_multiple_private_keys_redacted_separately(layout):
    lines = [
        "first text",
        *key_lines("RSA PRIVATE KEY"),
        "between one",
        *putty_lines(),
        "between two",
        *key_lines("OPENSSH PRIVATE KEY"),
        "last text",
    ]
    redacted = redact(LAYOUTS[layout](lines), ())
    assert_no_key_material(redacted)
    assert redacted.count(MARKER) == 3
    for survivor in ("first text", "between one", "between two", "last text"):
        assert survivor in redacted


def test_multiple_private_keys_redacted_separately_when_one_is_cut():
    lines = [*key_lines("PRIVATE KEY"), "between the keys", *BODY, armour("END", "PRIVATE KEY")]
    assert redact("\n".join(lines), ()) == f"{MARKER}\nbetween the keys\n{MARKER}"


def test_private_key_block_formats_fully_redacted_with_irregular_label_spacing():
    label = " RSA  PRIVATE KEY"
    text = "\n".join(["a", *key_lines(label), "b"])
    assert redact(text, ()) == f"a\n{MARKER}\nb"


@pytest.mark.parametrize(
    "flood",
    [
        "\\" * 100_000,
        "-----BEGIN " + "A " * 50_000,
        ("-----END " + "PRIVATE KEY-----\n") * 5_000,
        ("-----BEGIN " + "PRIVATE KEY-----\n") * 20_000,
        ("PuTTY-User-Key-File-" + "3: x\n") * 20_000,
    ],
    ids=["backslashes", "label", "end_markers", "begin_markers", "putty_headers"],
)
def test_incomplete_private_key_blocks_fail_closed_in_bounded_time(flood):
    """Untrusted text must not stall the scanner."""
    text = flood + armour("END", "PRIVATE KEY")
    started = time.perf_counter()
    assert scan_outbound(text, ()) == ["private_key"]
    assert time.perf_counter() - started < 2


PGP_END = armour("END", "PGP PRIVATE KEY BLOCK")
RSA_END = armour("END", "RSA PRIVATE KEY")


@pytest.mark.parametrize("tail", ["Q", "AB==", "xyz", "Ab3+/Ab3+/Ab3+=", "+x", "="[:0] + "Zg=="])
def test_end_without_begin_short_last_line_redacted(tail):
    text = "\n".join(["Some prose.", *BODY, tail, RSA_END, "after the key"])
    assert redact(text, ()) == f"Some prose.\n{MARKER}\nafter the key"
    assert scan_outbound(text, ()) == ["private_key"]


def test_end_without_begin_pgp_crc_and_headers_redacted():
    block = ["Version: GnuPG v2", "Comment: backup key", "", *BODY, "AB==", "=Ab3d", PGP_END]
    text = "\n".join(["Some prose.", *block])
    assert redact(text, ()) == f"Some prose.\n{MARKER}"


@pytest.mark.parametrize(
    "separator",
    ["\\n", "\\r\\n", "\\\\n", "\\\\r\\\\n", "\\\\\\\\r\\\\\\\\n"],
    ids=["lf", "crlf", "twice_lf", "twice_crlf", "four_times_crlf"],
)
def test_end_without_begin_crlf_json_and_diff_prefixes(separator):
    quoted = separator.join([*BODY, "xyz", RSA_END])
    redacted = redact(f'{{"key": "{quoted}"}}', ())
    assert_no_key_material(redacted)
    assert redacted == f'{{"key": "{MARKER}"}}'

    crlf = "\r\n".join(["Some prose.", *BODY, "xyz", RSA_END, "after"])
    assert redact(crlf, ()) == f"Some prose.\r\n{MARKER}\r\nafter"
    bare_cr = "\r".join(["Some prose.", *BODY, "xyz", RSA_END])
    assert redact(bare_cr, ()) == f"Some prose.\r{MARKER}"

    for prefix in ("+", " ", "-"):
        diff = prefixed(prefix, [*BODY, "xyz", RSA_END])
        assert redact(f"@@ -1,5 +1,5 @@\n{diff}", ()) == f"@@ -1,5 +1,5 @@\n{MARKER}"


def test_end_without_begin_crlf_json_and_diff_prefixes_quoted_lines():
    lines = [f'  "{line}",' for line in (*BODY, "xyz")] + [f"'{RSA_END}'"]
    assert redact("\n".join(["keys = [", *lines]), ()) == f"keys = [\n{MARKER}'"


def test_end_without_begin_stops_at_prose_keeps_blank_layout():
    text = "\n".join(["See the key below:", "", "", *BODY, "", "xyz", RSA_END])
    assert redact(text, ()) == f"See the key below:\n\n\n{MARKER}"
    assert redact(f"two words\n\n{RSA_END}", ()) == f"two words\n\n{MARKER}"


@pytest.mark.parametrize(("lines", "kept"), [(450, 50), (401, 1), (400, 0), (399, 0)])
def test_end_without_begin_walk_cap_400(lines, kept):
    body = [f"Line{number:04}" for number in range(lines)]
    redacted = redact("\n".join([*body, RSA_END]), ())
    assert redacted == "".join(f"{line}\n" for line in body[:kept]) + MARKER


def one_line_per(lines: list[str]) -> str:
    return "\n".join(lines)


QUADRATIC_FLOODS = {
    # every END marker against every block
    "blocks_then_end_markers": lambda: one_line_per(
        key_lines("PRIVATE KEY") * 6_000 + [RSA_END] * 40_000
    ),
    # many markers on one line, each walking the same lines above
    "end_markers_on_one_line": lambda: one_line_per([*["Qm9k"] * 400, RSA_END * 30_000]),
    # markers on lines that themselves continue the walk
    "end_markers_in_headers": lambda: one_line_per([f"Note: {RSA_END}"] * 20_000),
    # nested markers all closed by one far marker
    "nested_begin_markers": lambda: one_line_per(
        [armour("BEGIN", "RSA PRIVATE KEY")] * 40_000 + [RSA_END]
    ),
    "nested_putty_headers": lambda: one_line_per(
        ["PuTTY-User-Key-File-" + "3: x"] * 40_000 + ["Private-MAC: 0f"]
    ),
}


@pytest.mark.parametrize("name", QUADRATIC_FLOODS)
def test_incomplete_private_key_blocks_fail_closed_scales_linearly(name):
    text = QUADRATIC_FLOODS[name]()
    started = time.perf_counter()
    assert scan_outbound(text, ()) == ["private_key"]
    assert time.perf_counter() - started < 3
