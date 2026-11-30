"""Policy loading, entry matching and dangling rules (API_CONTRACTS section 6, LLD section 3.1).

Pure functions. The caller passes the policy text of the default-branch tip (ADR-008).
"""

import re
from collections.abc import Mapping, Sequence
from functools import lru_cache

import yaml

from contextproof_agent.analysis.instructions import TYPOGRAPHIC_QUOTES
from contextproof_agent.domain.models import Entry, PolicyLoadResult, PolicyRule

MAX_POLICY_BYTES = 64 * 1024
MAX_RULES = 100
MIN_MATCH_CHARS = 3
MAX_MATCH_CHARS = 200
POLICY_VERSION = 1
SHOWN_CHARS = 120
RULE_ID = re.compile(r"[A-Z]{2,8}-[0-9]{1,4}")
SURROGATE = re.compile("[\ud800-\udfff]")
TOP_KEYS = frozenset({"version", "owners", "block_on_stale", "rules"})
RULE_KEYS = frozenset({"id", "file", "match", "anchor", "description"})
# PyYAML's own errors, and what its value constructors raise on a malformed tagged scalar.
YAML_FAILURES = (
    yaml.YAMLError,
    ArithmeticError,
    AttributeError,
    LookupError,
    RecursionError,
    TypeError,
    ValueError,
)


def _invalid(errors: Sequence[str]) -> PolicyLoadResult:
    """An invalid file protects nothing; REPORTING sets `policy-guard=error`."""
    return PolicyLoadResult(
        rules=(), valid=False, errors=tuple(errors), owners=(), block_on_stale=False, source_ref=""
    )


def _is_text(value: object) -> bool:
    """A string that can be serialised: YAML escapes can produce lone surrogates."""
    return isinstance(value, str) and not SURROGATE.search(value)


def _is_relative_path(value: object) -> bool:
    if not _is_text(value) or not value or value.startswith("/"):
        return False
    return ".." not in value.split("/")


def _unknown_keys(mapping: Mapping, allowed: frozenset[str], where: str) -> list[str]:
    # A non-string key is named by type: printing a huge integer raises.
    unknown = (key for key in mapping if key not in allowed)
    names = (key if isinstance(key, str) else type(key).__name__ for key in unknown)
    return [f"{where}: unknown key {name[:SHOWN_CHARS]!r}" for name in names]


def _matcher_errors(item: Mapping, where: str) -> list[str]:
    if ("match" in item) == ("anchor" in item):
        return [f"{where}: needs exactly one of match / anchor"]
    if "anchor" in item:
        is_valid = _is_text(item["anchor"]) and bool(item["anchor"])
        problem = "anchor must be a non-empty string"
    else:
        match = item["match"]
        # The minimum counts what is matched: a near-blank phrase would match almost anything.
        is_valid = (
            _is_text(match)
            and len(match) <= MAX_MATCH_CHARS
            and len(normalise(match)) >= MIN_MATCH_CHARS
        )
        limits = f"{MIN_MATCH_CHARS} to {MAX_MATCH_CHARS}"
        problem = f"match must be a string of {limits} characters, not counting extra whitespace"
    return [] if is_valid else [f"{where}: {problem}"]


def _rule_errors(item: object, where: str) -> list[str]:
    if not isinstance(item, dict):
        return [f"{where}: must be a mapping"]
    errors = _unknown_keys(item, RULE_KEYS, where)
    rule_id = item.get("id")
    if not (_is_text(rule_id) and RULE_ID.fullmatch(rule_id)):
        errors.append(f"{where}: id must match ^{RULE_ID.pattern}$")
    if not _is_relative_path(item.get("file")):
        errors.append(f"{where}: file must be a relative path without '..'")
    if not _is_text(item.get("description", "")):
        errors.append(f"{where}: description must be a string")
    return errors + _matcher_errors(item, where)


def _setting_errors(document: Mapping) -> list[str]:
    errors = _unknown_keys(document, TOP_KEYS, "policy file")
    version = document.get("version", POLICY_VERSION)
    if type(version) is not int or version != POLICY_VERSION:
        errors.append(f"version must be {POLICY_VERSION}")
    owners = document.get("owners", [])
    if not (isinstance(owners, list) and all(map(_is_text, owners))):
        errors.append("owners must be a list of strings")
    if not isinstance(document.get("block_on_stale", False), bool):
        errors.append("block_on_stale must be true or false")
    return errors


def _rules_errors(rules: object) -> list[str]:
    if not isinstance(rules, list):
        return ["rules must be a list"]
    if len(rules) > MAX_RULES:
        return [f"more than {MAX_RULES} rules"]
    return [error for n, item in enumerate(rules) for error in _rule_errors(item, f"rules[{n}]")]


def _rule(item: Mapping) -> PolicyRule:
    return PolicyRule(
        id=item["id"],
        file=item["file"],
        match=item.get("match"),
        anchor=item.get("anchor"),
        description=item.get("description", ""),
    )


def load_policy(text: str | None) -> PolicyLoadResult:
    """Validate `.contextproof/policy.yml`. `source_ref` is filled in by the extract stage."""
    if text is None:
        return PolicyLoadResult(
            rules=(), valid=True, errors=(), owners=(), block_on_stale=False, source_ref=""
        )
    if len(text.encode(errors="replace")) > MAX_POLICY_BYTES:
        return _invalid([f"policy file is larger than {MAX_POLICY_BYTES // 1024} KB"])
    try:
        document = yaml.safe_load(text)
    except YAML_FAILURES as err:
        problem = getattr(err, "problem", None) or type(err).__name__
        return _invalid([f"invalid YAML: {str(problem)[:SHOWN_CHARS]}"])
    if not isinstance(document, dict):
        return _invalid(["policy file must be a mapping"])
    rules = document.get("rules", [])
    if errors := _setting_errors(document) + _rules_errors(rules):
        return _invalid(errors)
    return PolicyLoadResult(
        rules=tuple(map(_rule, rules)),
        valid=True,
        errors=(),
        owners=tuple(document.get("owners", [])),
        block_on_stale=document.get("block_on_stale", False),
        source_ref="",
    )


def normalise(text: str) -> str:
    """As for normative detection (LLD section 3.1), so wrapped and curly phrases match."""
    return " ".join(text.translate(TYPOGRAPHIC_QUOTES).split()).lower()


# One rule is compared with thousands of texts: normalise its phrase once.
_phrase = lru_cache(maxsize=MAX_RULES)(normalise)


def text_matches(rule: PolicyRule, text: str, normalised: str) -> bool:
    """Whether `text` carries the rule's phrase or anchor. `normalised` is `normalise(text)`."""
    if rule.match is None:
        return f"<!-- {rule.anchor} -->" in text
    phrase = _phrase(rule.match)
    # A blank phrase would be inside every text: it matches nothing, so the rule dangles.
    return bool(phrase) and phrase in normalised


def first_matching_rule(rules: Sequence[PolicyRule], entry: Entry) -> PolicyRule | None:
    candidates = [rule for rule in rules if rule.file == entry.file]
    if not candidates:
        return None
    normalised = normalise(entry.text)
    return next((r for r in candidates if text_matches(r, entry.text, normalised)), None)


def _marked(entry: Entry, rule: PolicyRule | None) -> Entry:
    if rule is None:
        return entry
    return entry.model_copy(update={"protected": True, "policy_rule_id": rule.id})


def mark_entries(entries: Sequence[Entry], rules: Sequence[PolicyRule]) -> list[Entry]:
    """Protect the entries a rule matches; `policy_rule_id` is the first by rule order."""
    return [_marked(entry, first_matching_rule(rules, entry)) for entry in entries]


def dangling_rules(
    rules: Sequence[PolicyRule],
    default_tip_entries: Sequence[Entry],
    *,
    incomplete_files: frozenset[str] = frozenset(),
) -> list[str]:
    """Rules matching nothing at the default-branch tip, unless their file was not read in full."""
    tip = [(entry, normalise(entry.text)) for entry in default_tip_entries]
    return [
        rule.id
        for rule in rules
        if rule.file not in incomplete_files
        and not any(e.file == rule.file and text_matches(rule, e.text, norm) for e, norm in tip)
    ]


def incomplete_rules(rules: Sequence[PolicyRule], incomplete_files: frozenset[str]) -> list[str]:
    """Rules whose file could not be read in full (LLD section 2.2)."""
    return [rule.id for rule in rules if rule.file in incomplete_files]
