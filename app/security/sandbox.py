"""Hub-and-Spoke subprocess environment isolation, CLI argument sanitization, and process-tree termination (A2AB-16)."""
from __future__ import annotations

import os
import re
import signal
import subprocess
from typing import Literal, Mapping

from app.security.dlp import redact_text

SandboxProfile = Literal["parser", "renderer", "channel", "worker"]

_BASE_SAFE_ENV_KEYS: frozenset[str] = frozenset({
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "PYTHONPATH",
    "VIRTUAL_ENV",
    "TZ",
    "TEXMFHOME",
    "TEXMFVAR",
    "TEXMFCACHE",
    "FONTCONFIG_PATH",
    "TESSDATA_PREFIX",
    "MPLCONFIGDIR",
    "PLAYWRIGHT_BROWSERS_PATH",
})

# Explicit secret prefixes/substrings stripped from ALL non-worker subprocesses and restricted for workers.
_SECRET_KEY_SUBSTRINGS: tuple[str, ...] = (
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "TOKEN",
    "API_KEY",
    "APIKEY",
    "ENCRYPTION_KEY",
    "PRIVATE_KEY",
    "CREDENTIAL",
    "COOKIE",
    "SMTP_",
    "DATABASE_URL",
    "REDIS_URL",
    "TWITTER_",
    "GITHUB_",
    "OPENAI_",
    "ANTHROPIC_",
    "DEEPSEEK_",
    "GEMINI_",
    "GOOGLE_API",
    "AWS_",
    "AZURE_",
)

# Worker subprocesses need database/redis/runtime config to run LangGraph jobs,
# but must NEVER inherit admin recovery/SMTP/host social-channel secrets.
_WORKER_BLOCKED_PREFIXES: tuple[str, ...] = (
    "SMTP_",
    "RECOVERY_",
    "ADMIN_",
    "TWITTER_",
    "XHS_",
    "BOSS_",
    "WEIBO_",
    "BILI_",
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_ABS_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s'\";]+")
_POSIX_ABS_PATH_RE = re.compile(r"/(?:home|Users|var|etc|opt|srv|root|tmp)/[^\s'\";]+")


def build_sanitized_env(
    profile: SandboxProfile = "parser",
    *,
    extra: Mapping[str, str] | None = None,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a minimal, secret-stripped environment dictionary for child processes (A2AB-16-T1)."""
    source = os.environ if base_env is None else base_env
    sanitized: dict[str, str] = {}

    if profile == "worker":
        for key, value in source.items():
            upper = key.upper()
            if any(upper.startswith(prefix) for prefix in _WORKER_BLOCKED_PREFIXES):
                continue
            sanitized[key] = value
    else:
        for key, value in source.items():
            upper = key.upper()
            if upper in _BASE_SAFE_ENV_KEYS and not any(bad in upper for bad in _SECRET_KEY_SUBSTRINGS):
                sanitized[key] = value

    sanitized.setdefault("PYTHONUTF8", "1")
    sanitized.setdefault("PYTHONIOENCODING", "utf-8")
    if extra:
        for key, value in extra.items():
            sanitized[str(key)] = str(value)
    return sanitized


def sanitize_cli_arg(
    value: str,
    *,
    max_length: int = 512,
    forbid_leading_dash: bool = True,
) -> str:
    """Sanitize untrusted text before passing as a subprocess argv element (blocks option injection)."""
    text = _CONTROL_CHAR_RE.sub(" ", str(value or "")).strip()
    if len(text) > max_length:
        text = text[:max_length].strip()
    if not text:
        raise ValueError("cli_arg_empty")
    if forbid_leading_dash and text.startswith("-"):
        raise ValueError("cli_option_injection_blocked")
    return text


def popen_isolation_kwargs() -> dict[str, object]:
    """Return platform-appropriate subprocess kwargs so child processes live in an isolated process group."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
    return {"start_new_session": True}


def kill_process_tree(pid: int) -> None:
    """Deterministically terminate a subprocess and all of its descendants without leaving orphans."""
    if not pid or pid <= 0:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            return
        except Exception:
            pass
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
            return
        except OSError:
            pass
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def sanitize_stderr_summary(stderr: str | None, *, max_chars: int = 300) -> str:
    """Strip host filesystem paths, tracebacks, and secrets from subprocess stderr before persisting."""
    if not stderr:
        return ""
    lines = [line.strip() for line in str(stderr).splitlines() if line.strip()]
    tail = lines[-1] if lines else ""
    tail = _WINDOWS_ABS_PATH_RE.sub("<path>", tail)
    tail = _POSIX_ABS_PATH_RE.sub("<path>", tail)
    redacted = redact_text(tail, redact_pii=True, check_prompt_leak=True) or ""
    return redacted[:max_chars]
