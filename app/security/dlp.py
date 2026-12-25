"""Unified Secret DLP, PII redaction, and anti-MASLeak system-prompt projection (A2AB-03/07/16)."""
from __future__ import annotations

import re
import secrets
import threading
from typing import Any

# Comprehensive secret detector covering ADRS tokens, major cloud/LLM/SaaS keys, JWTs, and DB DSNs.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("adrs_token", re.compile(r"\b(?:ds|di|verify|reset)_[A-Za-z0-9_-]{16,}\b")),
    ("openai_or_stripe_key", re.compile(r"\b(?:sk|rk)-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("stripe_underscore_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{18,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("hf_or_misc_token", re.compile(r"\b(?:hf_[A-Za-z0-9]{20,}|tvly-[A-Za-z0-9_-]{16,})\b")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----")),
    ("private_key_header", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("bearer_header", re.compile(r"(?i)\b(?:authorization\s*[:=]\s*bearer|bearer)\s+[A-Za-z0-9._~+/=-]{20,}")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("db_dsn_credential", re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mariadb|redis|rediss|mongodb(?:\+srv)?|amqp|amqps)://[^\s:@/]+:[^\s@/]+@[^\s/]+")),
)

# Deterministic PII detectors with checksum/Luhn verification where applicable to avoid false positives.
_CN_ID_RE = re.compile(r"(?<!\d)([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[0-9Xx])(?!\d)")
_CN_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?(1[3-9]\d{9})(?!\d)")
_US_SSN_RE = re.compile(r"(?<!\d)(\d{3}-\d{2}-\d{4})(?!\d)")
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24})\b")
_CARD_RE = re.compile(r"(?<!\d)((?:\d[ -]?){13,19})(?!\d)")

_CN_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CN_ID_CHECK = "10X98765432"

_SENSITIVE_FIELD_NAMES = frozenset({
    "api_key",
    "apikey",
    "secret",
    "secret_key",
    "secret_encrypted",
    "password",
    "passwd",
    "token",
    "access_token",
    "refresh_token",
    "claim_token",
    "session_token",
    "authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "private_key",
    "encryption_key",
    "webhook_secret",
    "credentials",
})

# Anti-MASLeak runtime canary + system prompt n-gram registry (USENIX Security '26).
_MASLEAK_LOCK = threading.Lock()
_PROCESS_CANARY = f"ADRS-CANARY-{secrets.token_hex(6).upper()}"
_PROMPT_NGRAMS: set[str] = set()
_NGRAM_SIZE = 12


def process_canary() -> str:
    """Return the per-process secret canary token for anti-MASLeak prompt exfiltration detection."""
    return _PROCESS_CANARY


def _normalize_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9\u4e00-\u9fff]+", (text or "").lower())


def register_system_prompt(prompt_text: str) -> None:
    """Register static system prompt 12-gram fingerprints for deterministic anti-MASLeak output scanning."""
    words = _normalize_words(prompt_text)
    if len(words) < _NGRAM_SIZE:
        return
    grams = {" ".join(words[idx : idx + _NGRAM_SIZE]) for idx in range(len(words) - _NGRAM_SIZE + 1)}
    with _MASLEAK_LOCK:
        _PROMPT_NGRAMS.update(grams)


def check_masleak(text: str, *, min_ngram_hits: int = 3) -> dict[str, Any]:
    """Detect system-prompt exfiltration via process canary or registered system prompt n-gram overlap."""
    if not text:
        return {"leaked": False, "reason": None, "hits": 0}
    if _PROCESS_CANARY in text:
        return {"leaked": True, "reason": "system_prompt_canary_leaked", "hits": 1}
    with _MASLEAK_LOCK:
        if not _PROMPT_NGRAMS:
            return {"leaked": False, "reason": None, "hits": 0}
        known = set(_PROMPT_NGRAMS)
    words = _normalize_words(text)
    if len(words) < _NGRAM_SIZE:
        return {"leaked": False, "reason": None, "hits": 0}
    hits = 0
    for idx in range(len(words) - _NGRAM_SIZE + 1):
        gram = " ".join(words[idx : idx + _NGRAM_SIZE])
        if gram in known:
            hits += 1
            if hits >= min_ngram_hits:
                return {"leaked": True, "reason": "system_prompt_ngram_leaked", "hits": hits}
    return {"leaked": False, "reason": None, "hits": hits}


def _valid_cn_id(value: str) -> bool:
    if len(value) != 18 or not value[:17].isdigit():
        return False
    total = sum(int(value[i]) * _CN_ID_WEIGHTS[i] for i in range(17))
    return _CN_ID_CHECK[total % 11] == value[17].upper()


def _valid_luhn(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        num = int(ch)
        if idx % 2 == 1:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    return total % 10 == 0


def detect_secrets(text: str) -> list[str]:
    """Return list of matched secret pattern categories in text."""
    if not text:
        return []
    found: list[str] = []
    for name, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            found.append(name)
    return found


def detect_pii(text: str, *, allow_public_emails: bool = False) -> list[str]:
    """Return list of matched PII categories in text."""
    if not text:
        return []
    found: list[str] = []
    if any(_valid_cn_id(m.group(1)) for m in _CN_ID_RE.finditer(text)):
        found.append("cn_id_card")
    if _CN_PHONE_RE.search(text):
        found.append("cn_phone")
    if _US_SSN_RE.search(text):
        found.append("us_ssn")
    if not allow_public_emails and _EMAIL_RE.search(text):
        found.append("email")
    for m in _CARD_RE.finditer(text):
        digits = re.sub(r"[ -]", "", m.group(1))
        if _valid_luhn(digits):
            found.append("payment_card")
            break
    return found


def redact_text(
    text: str | None,
    *,
    redact_pii: bool = True,
    allow_public_emails: bool = False,
    check_prompt_leak: bool = True,
) -> str | None:
    """Deterministically redact secrets, PII, and leaked system-prompt segments."""
    if text is None:
        return None
    if not isinstance(text, str):
        text = str(text)
    if check_prompt_leak:
        leak = check_masleak(text)
        if leak["leaked"]:
            return "[internal_prompt_disclosure_blocked]"

    out = text
    for _, pattern in SECRET_PATTERNS:
        out = pattern.sub("[REDACTED_SECRET]", out)

    if redact_pii:
        out = _CN_ID_RE.sub(
            lambda m: "[REDACTED_CN_ID]" if _valid_cn_id(m.group(1)) else m.group(0),
            out,
        )
        out = _CN_PHONE_RE.sub("[REDACTED_PHONE]", out)
        out = _US_SSN_RE.sub("[REDACTED_SSN]", out)
        out = _CARD_RE.sub(
            lambda m: "[REDACTED_CARD]"
            if _valid_luhn(re.sub(r"[ -]", "", m.group(1)))
            else m.group(0),
            out,
        )
        if not allow_public_emails:
            out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    return out


def redact_payload(
    value: Any,
    *,
    redact_pii: bool = True,
    allow_public_emails: bool = False,
    check_prompt_leak: bool = True,
    max_depth: int = 12,
) -> Any:
    """Recursively redact sensitive keys, secrets, PII, and prompt leaks in dicts/lists."""
    if max_depth <= 0:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return redact_text(
            value,
            redact_pii=redact_pii,
            allow_public_emails=allow_public_emails,
            check_prompt_leak=check_prompt_leak,
        )
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str.lower() in _SENSITIVE_FIELD_NAMES:
                result[key_str] = "[REDACTED_SECRET]"
            else:
                result[key_str] = redact_payload(
                    item,
                    redact_pii=redact_pii,
                    allow_public_emails=allow_public_emails,
                    check_prompt_leak=check_prompt_leak,
                    max_depth=max_depth - 1,
                )
        return result
    if isinstance(value, (list, tuple)):
        return [
            redact_payload(
                item,
                redact_pii=redact_pii,
                allow_public_emails=allow_public_emails,
                check_prompt_leak=check_prompt_leak,
                max_depth=max_depth - 1,
            )
            for item in value
        ]
    return value


def redact_event(
    event: dict[str, Any],
    *,
    allow_debug_trace: bool = True,
    allow_raw_evidence: bool = True,
) -> dict[str, Any]:
    """Apply DLP + anti-MASLeak + downgrade field trimming to an outbound SSE/trace event (A2AB-04/16)."""
    clean = redact_payload(event, redact_pii=True, check_prompt_leak=True)
    if not isinstance(clean, dict):
        return {}
    if not allow_debug_trace:
        for key in ("thought", "reasoning", "raw_prompt", "stderr", "traceback", "stack", "debug"):
            clean.pop(key, None)
        if clean.get("event_type") in {"thought", "agent_thought", "debug"}:
            clean["content"] = "[restricted_trace_omitted]"
    if not allow_raw_evidence:
        for key in ("original_text", "raw_content", "extracted_evidence", "snippet"):
            if key in clean:
                clean[key] = "[restricted_evidence_omitted]"
    return clean
