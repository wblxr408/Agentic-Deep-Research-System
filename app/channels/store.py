"""Owner-scoped, bounded maintenance records with cross-process serialization and stat-validated read cache."""
from __future__ import annotations

from copy import deepcopy
import json
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.channels.models import ChannelError
from app.core.atomic_io import atomic_write_json

_locks: dict[str, threading.RLock] = {}
_guard = threading.Lock()
_read_cache: dict[str, tuple[tuple[int, int] | None, dict]] = {}
_cache_lock = threading.Lock()


class ChannelStore:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root or os.environ.get("CHANNELS_STATE_ROOT", "./data/channels"))

    def _path(self, owner: str) -> Path:
        return self.root / (str(uuid.UUID(owner)) + ".json")

    def _invalidate(self, path: Path) -> None:
        key = str(path.absolute())
        with _cache_lock:
            _read_cache.pop(key, None)

    @contextmanager
    def _locked(self, owner):
        path = self._path(owner)
        path.parent.mkdir(parents=True, exist_ok=True)
        key = str(path.absolute())
        with _guard:
            lock = _locks.setdefault(key, threading.RLock())
        with lock, path.with_suffix(".lock").open("a+b") as handle:
            handle.seek(0)
            handle.write(b"\0")
            handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield path
            finally:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def _read(self, path: Path) -> dict:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(value, dict) or not isinstance(value.get("configs"), dict) or not isinstance(value.get("history"), list):
                raise ValueError
            return value
        except FileNotFoundError:
            return {"configs": {}, "history": []}
        except (OSError, ValueError):
            raise ChannelError("state_unavailable") from None

    def read(self, owner: str | None) -> dict:
        """Lock-free stat-validated read cache avoids OS file-lock stalls across parallel Send nodes (PRF-07)."""
        if owner is None:
            return {"configs": {}, "history": []}
        path = self._path(owner)
        key = str(path.absolute())
        try:
            st = path.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            sig = None
        with _cache_lock:
            cached = _read_cache.get(key)
            if cached is not None and cached[0] == sig:
                return deepcopy(cached[1])
        # Atomic writes guarantee readers observe a complete file; fall back to locked read on race.
        try:
            data = self._read(path)
        except ChannelError:
            with self._locked(owner) as locked_path:
                data = self._read(locked_path)
                try:
                    st = locked_path.stat()
                    sig = (st.st_mtime_ns, st.st_size)
                except FileNotFoundError:
                    sig = None
        with _cache_lock:
            if len(_read_cache) > 128:
                _read_cache.clear()
            _read_cache[key] = (sig, deepcopy(data))
        return data

    def configure(self, owner: str, channel: str, config: dict):
        with self._locked(owner) as path:
            state = self._read(path)
            state["configs"][channel] = config
            atomic_write_json(path, state)
            self._invalidate(path)

    def record(self, owner: str | None, attempts: list[dict], timestamp: str):
        if owner is None:
            return
        with self._locked(owner) as path:
            state = self._read(path)
            state["history"] = [*state["history"], *({**a, "timestamp": timestamp} for a in attempts)][-100:]
            atomic_write_json(path, state)
            self._invalidate(path)

    def github_status(self, owner: str) -> dict:
        value = self.read(owner).get("personal_connections", {}).get("github") or {}
        return {
            "configured": bool(value.get("credential")),
            "enabled": bool(value.get("credential") and value.get("enabled")),
            "updated_at": value.get("updated_at"),
        }

    def save_github(self, owner: str, token: str, enabled: bool) -> dict:
        from app.security.crypto import encrypt_secret

        if token.startswith("enc:"):
            raise ChannelError("invalid_personal_credential")
        encrypted = encrypt_secret(token)
        with self._locked(owner) as path:
            state = self._read(path)
            state.setdefault("personal_connections", {})["github"] = {
                "credential": encrypted,
                "enabled": enabled,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            atomic_write_json(path, state)
            self._invalidate(path)
        return {"configured": True, "enabled": enabled}

    def enable_github(self, owner: str, enabled: bool) -> dict:
        with self._locked(owner) as path:
            state = self._read(path)
            value = state.get("personal_connections", {}).get("github")
            if not value or not value.get("credential"):
                raise ChannelError("personal_connection_not_configured")
            value["enabled"] = enabled
            value["updated_at"] = datetime.now(timezone.utc).isoformat()
            atomic_write_json(path, state)
            self._invalidate(path)
        return {"configured": True, "enabled": enabled}

    def revoke_github(self, owner: str) -> dict:
        with self._locked(owner) as path:
            state = self._read(path)
            state.get("personal_connections", {}).pop("github", None)
            atomic_write_json(path, state)
            self._invalidate(path)
        return {"configured": False, "enabled": False}

    def github_credential(self, owner: str | None, expected_updated_at: str | None = None) -> str | None:
        if owner is None:
            return None
        from app.security.crypto import decrypt_secret

        with self._locked(owner) as path:
            value = self._read(path).get("personal_connections", {}).get("github") or {}
            if not value.get("enabled"):
                return None
            if expected_updated_at is not None and value.get("updated_at") != expected_updated_at:
                raise ChannelError("personal_connection_changed")
            encrypted = value.get("credential")
            if not isinstance(encrypted, str) or not encrypted.startswith("enc:"):
                raise ChannelError("personal_connection_unavailable")
            try:
                return decrypt_secret(encrypted)
            except RuntimeError:
                raise ChannelError("personal_connection_unavailable") from None
