"""Bounded YAML skill parser with anti-alias-bomb, anti-ReDoS, and prompt-injection static admission checks (A2AB-01/14)."""
from __future__ import annotations

import re
from typing import Any

import yaml

from app.security.prompt_security import _CONTAGION_PATTERNS
from app.skills.models import SkillMetadata

FRONTMATTER_PATTERN = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)
SECTION_PATTERN = re.compile(r"^#\s+(?P<title>.+?)\s*$", re.MULTILINE)
TOKEN_PATTERN = re.compile(r"[a-z0-9_\-\u4e00-\u9fff]{2,}", re.IGNORECASE)

MAX_YAML_NODES = 2000
MAX_YAML_ALIASES = 10
MAX_TRIGGER_PATTERN_LEN = 128

# Detects catastrophic backtracking constructs (nested quantifiers, backreferences, excessive repetition).
_NESTED_QUANTIFIER_RE = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*{]")
_REPEATED_GROUP_QUANTIFIER_RE = re.compile(r"\((?:[^()\\]|\\.)*\{\d+,\d*\}(?:[^()\\]|\\.)*\)[+*{]")
_BACKREFERENCE_RE = re.compile(r"\\[1-9]")
_LARGE_QUANTIFIER_RE = re.compile(r"\{(\d+)(?:,(\d*))?\}")


class SkillParseError(ValueError):
    pass


class BoundedSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader enforcing strict node and alias expansion caps (blocks Billion Laughs DoS; SEC-14)."""

    def __init__(self, stream: Any) -> None:
        super().__init__(stream)
        self._node_count = 0
        self._alias_count = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        self._node_count += 1
        if self._node_count > MAX_YAML_NODES:
            raise yaml.YAMLError("yaml_node_limit_exceeded")
        if self.check_event(yaml.AliasEvent):
            self._alias_count += 1
            if self._alias_count > MAX_YAML_ALIASES:
                raise yaml.YAMLError("yaml_alias_limit_exceeded")
        return super().compose_node(parent, index)


def safe_load_yaml_bounded(text: str) -> Any:
    """Parse YAML safely with bounded node and alias counts."""
    loader = BoundedSafeLoader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def safe_compose_yaml_bounded(text: str) -> Any:
    """Compose a YAML node tree safely with bounded node and alias counts (replaces unsafe yaml.compose)."""
    loader = BoundedSafeLoader(text)
    try:
        return loader.get_single_node()
    finally:
        loader.dispose()


def validate_trigger_pattern(pattern: str) -> None:
    """Reject ReDoS-prone trigger regexes before compilation or execution on the event loop (SEC-14)."""
    if not isinstance(pattern, str):
        raise SkillParseError("trigger_pattern_must_be_string")
    if len(pattern) > MAX_TRIGGER_PATTERN_LEN:
        raise SkillParseError("trigger_pattern_too_long")
    if _BACKREFERENCE_RE.search(pattern):
        raise SkillParseError("trigger_pattern_backreference_forbidden")
    if _NESTED_QUANTIFIER_RE.search(pattern) or _REPEATED_GROUP_QUANTIFIER_RE.search(pattern):
        raise SkillParseError("trigger_pattern_redos_nested_quantifier_blocked")
    if "(?=" in pattern or "(?!" in pattern or "(?<=" in pattern or "(?<!" in pattern:
        raise SkillParseError("trigger_pattern_lookaround_forbidden")
    for match in _LARGE_QUANTIFIER_RE.finditer(pattern):
        low = int(match.group(1))
        high = int(match.group(2)) if match.group(2) else low
        if low > 50 or high > 50:
            raise SkillParseError("trigger_pattern_quantifier_bound_exceeded")
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise SkillParseError(f"invalid_trigger_pattern:{exc}") from exc


def scan_skill_for_injection(markdown_content: str) -> list[str]:
    """Static admission check rejecting embedded prompt-injection or guardrail-override directives (A2AB-01/14)."""
    hits: list[str] = []
    for idx, pattern in enumerate(_CONTAGION_PATTERNS):
        if pattern.search(markdown_content):
            hits.append(f"injection_rule_{idx}")
    return hits


def parse_skill_markdown(markdown_content: str) -> tuple[SkillMetadata, str, dict[str, str]]:
    if len(markdown_content) > 65536:
        raise SkillParseError("Skill markdown exceeds the 65536-character limit")
    text = markdown_content.strip()
    match = FRONTMATTER_PATTERN.match(text)
    if not match:
        raise SkillParseError("Skill markdown must start with YAML frontmatter delimited by ---")

    frontmatter_text, body = match.groups()
    try:
        frontmatter = safe_load_yaml_bounded(frontmatter_text) or {}
    except yaml.YAMLError as exc:
        raise SkillParseError(f"Invalid YAML frontmatter: {exc}") from exc

    if not isinstance(frontmatter, dict):
        raise SkillParseError("YAML frontmatter must be a mapping object")

    metadata = SkillMetadata.model_validate(frontmatter)
    for pattern in metadata.trigger_patterns:
        validate_trigger_pattern(pattern)
    injection_hits = scan_skill_for_injection(body)
    if injection_hits:
        raise SkillParseError(f"skill_prompt_injection_rejected:{','.join(injection_hits)}")

    sections = _parse_sections(body)
    return metadata, body.strip(), sections


def _parse_sections(body: str) -> dict[str, str]:
    matches = list(SECTION_PATTERN.finditer(body))
    if not matches:
        return {"overview": body.strip()}

    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        title = match.group("title").strip().lower()
        kind, separator, name = title.partition(":")
        if separator and kind.strip() in {"stage", "reference"}:
            title = kind.strip() + ":" + name.strip()
        if title in sections and (title in {"prompt", "constraints"} or title.startswith(("stage:", "reference:"))):
            raise SkillParseError("Duplicate instruction or inline reference section")
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        sections[title] = body[start:end].strip()
    return sections


def build_skill_markdown(
    *,
    metadata: dict[str, Any],
    body: str,
) -> str:
    frontmatter = yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True).strip()
    normalized_body = body.strip()
    return f"---\n{frontmatter}\n---\n\n{normalized_body}\n"


def derive_coarse_terms(metadata: SkillMetadata) -> list[str]:
    terms: list[str] = []

    for item in metadata.tags + metadata.keywords:
        _append_term(terms, item)
    if metadata.domain:
        _append_term(terms, metadata.domain)

    for pattern in metadata.trigger_patterns:
        literal_candidate = re.sub(r"[\^\$\.\*\+\?\(\)\[\]\{\}\|\\]", " ", pattern)
        for token in TOKEN_PATTERN.findall(literal_candidate.lower()):
            _append_term(terms, token)

    return terms


def tokenize_query(query: str) -> list[str]:
    seen: list[str] = []
    for token in TOKEN_PATTERN.findall(query.lower()):
        _append_term(seen, token)
    return seen


def _append_term(container: list[str], value: str) -> None:
    cleaned = value.strip().lower()
    if len(cleaned) < 2:
        return
    if cleaned not in container:
        container.append(cleaned)
