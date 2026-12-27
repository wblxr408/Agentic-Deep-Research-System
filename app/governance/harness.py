from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID

import ijson

from app.config import get_settings
from app.core.time import utc_now_naive
from app.security.dlp import redact_payload

MAX_LEASE_RENEWALS = 20
DEFAULT_TASK_DEADLINE_HOURS = 24


class HarnessSupervisor:
    """File-backed supervisor state for long-running research tasks."""

    STATE_VERSION = 2
    ACTIVE_RUNTIME_STATUSES: ClassVar[set[str]] = {"running", "awaiting_approval", "retryable_failed"}
    TERMINAL_RUNTIME_STATUSES: ClassVar[set[str]] = {"completed", "terminal_failed", "failed", "canceled"}

    def __init__(self, state_root: str | None = None):
        settings = get_settings()
        root = state_root or getattr(settings, "harness_state_root", None) or "./data/harness"
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.tasks_path = self.root / "harness-tasks.json"
        self.backup_path = self.root / "harness-tasks.json.bak"
        self.sessions_path = self.root / "sessions"
        self.progress_path = self.root / "harness-progress.txt"
        self.active_marker = self.root / ".harness-active"
        self.lock_path = self.root / ".harness-state.lock"
        self._lock_depth = 0
        if not self.tasks_path.exists():
            self._save(self._default_state())

    def _now(self) -> str:
        return utc_now_naive().isoformat()

    def _default_state(self) -> dict[str, Any]:
        return {
            "version": self.STATE_VERSION,
            "created": self._now(),
            "session_config": {
                "concurrency_mode": "exclusive",
                "max_tasks_per_session": 20,
                "max_sessions": 50,
            },
            "tasks": [],
            "session_count": 0,
            "last_session": None,
        }

    def _migrate_state(self, data: dict[str, Any]) -> dict[str, Any]:
        if int(data.get("version", 1) or 1) >= self.STATE_VERSION:
            data.setdefault("session_config", self._default_state()["session_config"])
            data.setdefault("tasks", [])
            data.setdefault("session_count", 0)
            data.setdefault("last_session", None)
            return data

        migrated = self._default_state()
        migrated["created"] = data.get("created") or migrated["created"]
        migrated["tasks"] = data.get("tasks") or []
        migrated["last_session"] = data.get("last_session")
        return migrated

    def _task_path(self, session_id: str, *, runtime: bool = False) -> Path:
        """New database checkpoints own a file. Existing supervisor tasks stay in place."""
        try:
            if str(UUID(session_id)) != session_id:
                return self.tasks_path
        except (ValueError, TypeError, AttributeError):
            return self.tasks_path
        path = self.sessions_path / f"{session_id}.json"
        return path if runtime or path.is_file() else self.tasks_path

    def _load(self, path: Path | None = None) -> dict[str, Any]:
        path = path or self.tasks_path
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = self._recover_from_backup(path)
        migrated = self._migrate_state(data)
        if migrated.get("version") != data.get("version"):
            self._save(migrated, path)
        return migrated

    def _recover_from_backup(self, path: Path) -> dict[str, Any]:
        backup = path.with_suffix(".json.bak")
        if backup.exists():
            try:
                recovered = json.loads(backup.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                recovered = None
            if isinstance(recovered, dict):
                self._append_progress(
                    "SESSION-0",
                    "RECOVERY",
                    category="ENV_SETUP",
                    message=f"restored {path.name} from backup",
                )
                migrated = self._migrate_state(recovered)
                self._save(migrated, path, recovering=True)
                return migrated

        self._append_progress(
            "SESSION-0",
            "ERROR",
            category="ENV_SETUP",
            message=f"{path.name} corrupted and unrecoverable",
        )
        raise RuntimeError(f"{path.name} corrupted and unrecoverable")

    def _save(self, data: dict[str, Any], path: Path | None = None, *, recovering: bool = False) -> None:
        path = path or self.tasks_path
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and not recovering:
            backup = path.with_suffix(".json.bak")
            backup_tmp = backup.with_suffix(".bak.tmp")
            shutil.copyfile(path, backup_tmp)
            os.replace(backup_tmp, backup)
        data["version"] = self.STATE_VERSION
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2 if path == self.tasks_path else None), encoding="utf-8")
        os.replace(temp, path)

    def _status_projection(self, path: Path) -> dict[str, Any]:
        """Read counters and task state without accumulating historical evidence or reports."""
        result = {"tasks": []}
        task = None
        try:
            with path.open("rb") as stream:
                for prefix, event, value in ijson.parse(stream):
                    if prefix in ("session_count", "last_session") and event in ("number", "string"):
                        result[prefix] = value
                    elif prefix == "tasks.item" and event == "start_map":
                        task = {}
                    elif prefix == "tasks.item" and event == "end_map":
                        result["tasks"].append(task)
                        task = None
                    elif task is not None and event in ("string", "number"):
                        if prefix == "tasks.item.depends_on.item":
                            task.setdefault("depends_on", []).append(value)
                        elif prefix == "tasks.item.lease.lease_expires_at":
                            task["lease"] = {"lease_expires_at": value}
                        elif prefix in ("tasks.item.id", "tasks.item.status", "tasks.item.runtime_status",
                                        "tasks.item.attempts", "tasks.item.max_attempts"):
                            task[prefix.rsplit(".", 1)[1]] = value
        except ijson.JSONError:
            # Preserve the existing backup recovery path for a corrupt store.
            return self._load(path)
        return result

    def _task_catalog(self, *, status_only: bool = False):
        """Overlay current per-session records without copying them into the legacy archive."""
        read = self._status_projection if status_only else self._load
        stores = {self.tasks_path: read(self.tasks_path)}
        indexed = {task["id"]:(task, self.tasks_path) for task in stores[self.tasks_path]["tasks"]}
        for path in self.sessions_path.glob("*.json"):
            if self._task_path(path.stem) != path:
                continue
            data = stores[path] = read(path)
            for task in data["tasks"]:
                if task["id"] == path.stem:
                    indexed[path.stem] = (task, path)
        return stores, indexed

    @contextmanager
    def _state_lock(self, *, timeout_seconds: float = 5.0, stale_seconds: float = 300.0) -> Iterator[None]:
        if self._lock_depth > 0:
            self._lock_depth += 1
            try:
                yield
            finally:
                self._lock_depth -= 1
            return

        deadline = time.monotonic() + timeout_seconds
        acquired = False
        while not acquired:
            try:
                os.mkdir(self.lock_path)
                owner = {
                    "pid": os.getpid(),
                    "created_at": self._now(),
                }
                (self.lock_path / "owner.json").write_text(json.dumps(owner), encoding="utf-8")
                acquired = True
            except FileExistsError:
                self._clear_stale_lock(stale_seconds=stale_seconds)
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"harness state lock contention: {self.lock_path}")
                time.sleep(0.05)

        self._lock_depth = 1
        try:
            yield
        finally:
            self._lock_depth = 0
            try:
                owner_path = self.lock_path / "owner.json"
                if owner_path.exists():
                    owner_path.unlink()
                self.lock_path.rmdir()
            except FileNotFoundError:
                pass
            except OSError:
                pass

    def _clear_stale_lock(self, *, stale_seconds: float) -> None:
        owner_path = self.lock_path / "owner.json"
        try:
            raw_owner = owner_path.read_text(encoding="utf-8")
            owner = json.loads(raw_owner)
            created_at = datetime.fromisoformat(str(owner.get("created_at")))
        except FileNotFoundError:
            # Lock may have just been created or released concurrently; check directory mtime safely.
            try:
                mtime = datetime.fromtimestamp(self.lock_path.stat().st_mtime)
                if (datetime.now() - mtime).total_seconds() < stale_seconds:
                    return
                created_at = utc_now_naive() - timedelta(seconds=stale_seconds + 1)
            except FileNotFoundError:
                return
        except (json.JSONDecodeError, TypeError, ValueError):
            created_at = utc_now_naive() - timedelta(seconds=stale_seconds + 1)
        if utc_now_naive() - created_at < timedelta(seconds=stale_seconds):
            return
        try:
            if owner_path.exists():
                owner_path.unlink()
            self.lock_path.rmdir()
            self._append_progress(
                "SESSION-0",
                "WARN",
                category="LOCK",
                message="removed stale harness state lock",
            )
        except OSError:
            return

    def _append_progress(
        self,
        session_label: str,
        event_type: str,
        *,
        task_id: str | None = None,
        category: str | None = None,
        message: str = "",
    ) -> None:
        timestamp = self._now()
        parts = [f"[{timestamp}]", f"[{session_label}]", event_type]
        if task_id:
            parts.append(f"[{task_id}]")
        if category:
            parts.append(f"[{category}]")
        if message:
            parts.append(message)
        with self.progress_path.open("a", encoding="utf-8") as fh:
            fh.write(" ".join(parts) + "\n")

    def ensure_active(self) -> None:
        self.active_marker.touch(exist_ok=True)

    def clear_active_if_idle(self) -> None:
        with self._state_lock():
            if not self.active_marker.exists():
                return
            _, indexed = self._task_catalog(status_only=True)
            if not any(task.get("runtime_status") in self.ACTIVE_RUNTIME_STATUSES for task, _ in indexed.values()):
                self.active_marker.unlink()

    def is_lease_expired(self, task: dict[str, Any], *, now: datetime | None = None) -> bool:
        lease = task.get("lease") or {}
        raw_expires_at = lease.get("lease_expires_at")
        if not raw_expires_at:
            return True
        try:
            expires_at = datetime.fromisoformat(str(raw_expires_at))
        except ValueError:
            return True
        return (now or utc_now_naive()) >= expires_at

    def renew_lease(
        self,
        session_id: str,
        *,
        worker_id: str = "worker-1",
        ttl_minutes: int = 10,
        max_renewals: int = MAX_LEASE_RENEWALS,
    ) -> dict[str, Any] | None:
        with self._state_lock():
            path = self._task_path(session_id)
            data = self._load(path)
            task = next((item for item in data.get("tasks", []) if item.get("id") == session_id), None)
            if task is None:
                return None
            existing_lease = task.get("lease") or {}
            renewal_count = int(existing_lease.get("renewal_count") or 0) + 1
            if renewal_count > max_renewals:
                raise RuntimeError("harness_lease_renewal_limit_exceeded")
            raw_deadline = existing_lease.get("task_deadline") or task.get("task_deadline")
            now = utc_now_naive()
            if raw_deadline:
                try:
                    deadline = datetime.fromisoformat(str(raw_deadline))
                except ValueError:
                    deadline = now + timedelta(hours=DEFAULT_TASK_DEADLINE_HOURS)
            else:
                deadline = now + timedelta(hours=DEFAULT_TASK_DEADLINE_HOURS)
            if now >= deadline:
                raise RuntimeError("harness_task_deadline_exceeded")
            next_lease = self._build_lease(
                worker_id=worker_id,
                ttl_minutes=ttl_minutes,
                task_deadline=deadline,
                renewal_count=renewal_count,
            )
            task["task_deadline"] = deadline.isoformat()
            task["lease"] = next_lease
            data["last_session"] = self._now()
            self._save(data, path)
            self._append_progress(
                "SESSION-0",
                "CHECKPOINT",
                task_id=session_id,
                message=f"lease renewed by {worker_id} ({renewal_count}/{max_renewals})",
            )
            return task

    def _build_lease(
        self,
        *,
        worker_id: str,
        ttl_minutes: int = 10,
        task_deadline: datetime | None = None,
        renewal_count: int = 0,
    ) -> dict[str, Any]:
        now = utc_now_naive()
        deadline = task_deadline or (now + timedelta(hours=DEFAULT_TASK_DEADLINE_HOURS))
        lease_expiry = min(now + timedelta(minutes=ttl_minutes), deadline)
        return {
            "claimed_by": worker_id,
            "lease_expires_at": lease_expiry.isoformat(),
            "task_deadline": deadline.isoformat(),
            "renewal_count": renewal_count,
            "last_heartbeat_at": self._now(),
        }

    def upsert_task(
        self,
        *,
        session_id: str,
        public_status: str,
        runtime_status: str,
        budget: dict[str, Any],
        current_batch: list[str] | None = None,
        checkpoint_seq: int = 0,
        pending_approval_id: str | None = None,
        used_total_tokens: int = 0,
        used_cost_usd: float = 0.0,
        last_error: dict[str, Any] | None = None,
        worker_id: str = "worker-1",
        state_snapshot: dict[str, Any] | None = None,
    ) -> None:
        with self._state_lock():
            if runtime_status in self.ACTIVE_RUNTIME_STATUSES:
                self.ensure_active()
            path = self._task_path(session_id, runtime=(state_snapshot or {}).get("task_id") == session_id)
            data = self._load(path) if path.exists() else self._default_state()
            if not data.get("last_session"):
                data["session_count"] = int(data.get("session_count", 0) or 0) + 1
            tasks = data.setdefault("tasks", [])
            task = next((item for item in tasks if item.get("id") == session_id), None)
            if task is None:
                task = {
                    "id": session_id,
                    "title": f"Research session {session_id}",
                    "status": "pending",
                    "priority": "P1",
                    "depends_on": [],
                    "attempts": 0,
                    "max_attempts": 3,
                    "created_at": (state_snapshot or {}).get("created_at") or self._now(),
                }
                tasks.append(task)
            task["public_status"] = public_status
            task["runtime_status"] = runtime_status
            task["status"] = self._task_status_from_runtime(runtime_status)
            task["budget"] = budget
            safe_snapshot = redact_payload(state_snapshot, redact_pii=True) if state_snapshot is not None else None
            task["checkpoint"] = {
                "checkpoint_seq": checkpoint_seq,
                "thread_id": session_id,
                "current_batch": current_batch or [],
                "pending_approval_id": pending_approval_id,
                "used_total_tokens": used_total_tokens,
                "used_cost_usd": used_cost_usd,
                "state_snapshot": safe_snapshot,
            }
            task["last_error"] = redact_payload(last_error, redact_pii=True) if last_error is not None else None
            prior_deadline_raw = task.get("task_deadline") or (task.get("lease") or {}).get("task_deadline")
            prior_deadline = None
            if prior_deadline_raw:
                try:
                    prior_deadline = datetime.fromisoformat(str(prior_deadline_raw))
                except ValueError:
                    prior_deadline = None
            task["lease"] = self._build_lease(worker_id=worker_id, task_deadline=prior_deadline)
            task["task_deadline"] = task["lease"]["task_deadline"]
            task["updated_at"] = self._now()
            if runtime_status in self.TERMINAL_RUNTIME_STATUSES:
                task["completed_at"] = task.get("completed_at") or self._now()
            data["last_session"] = self._now()
            self._save(data, path)
            self._append_progress(
                self._session_label(data),
                "CHECKPOINT",
                task_id=session_id,
                message=f"runtime={runtime_status} public={public_status} batch={current_batch or []}",
            )

    def get_task(self, session_id: str) -> dict[str, Any] | None:
        data = self._load(self._task_path(session_id))
        return next((item for item in data.get("tasks", []) if item.get("id") == session_id), None)

    def validate_dependencies(self) -> dict[str, int]:
        with self._state_lock():
            stores, indexed = self._task_catalog()
            tasks_by_id = {key:task for key, (task, _) in indexed.items()}
            tasks = list(tasks_by_id.values())
            dirty = set()
            changed = False
            cycle_count = 0
            blocked_count = 0

            for task in tasks:
                task_id = task.get("id")
                if not task_id or task.get("runtime_status") == "completed":
                    continue
                cycle_path = self._dependency_cycle_path(task_id, tasks_by_id)
                if cycle_path:
                    cycle_count += 1
                    if self._mark_dependency_failed(
                        task,
                        f"[DEPENDENCY] Circular dependency detected: {' -> '.join(cycle_path)}",
                    ):
                        dirty.add(indexed[task_id][1])
                        changed = True

            terminal_failed_ids = self._terminal_failed_ids(tasks)
            while True:
                round_changed = False
                for task in tasks:
                    task_id = task.get("id")
                    if not task_id or task.get("runtime_status") in {"completed", "terminal_failed", "failed"}:
                        continue
                    blocking_deps = sorted(dep for dep in task.get("depends_on", []) if dep in terminal_failed_ids)
                    if not blocking_deps:
                        continue
                    blocked_count += 1
                    if self._mark_dependency_failed(
                        task,
                        f"[DEPENDENCY] Blocked by failed {blocking_deps[0]}",
                    ):
                        dirty.add(indexed[task_id][1])
                        round_changed = True
                if not round_changed:
                    break
                changed = True
                terminal_failed_ids = self._terminal_failed_ids(tasks)

            for path in dirty:
                stores[path]["last_session"] = self._now()
                self._save(stores[path], path)
            return {"cycles": cycle_count, "blocked": blocked_count, "changed": int(changed)}

    def _dependency_cycle_path(self, task_id: str, tasks_by_id: dict[str, dict[str, Any]]) -> list[str]:
        stack: list[str] = []
        visited: set[str] = set()

        def visit(current_id: str) -> list[str]:
            if current_id in stack:
                return stack[stack.index(current_id):] + [current_id]
            if current_id in visited:
                return []
            visited.add(current_id)
            stack.append(current_id)
            current = tasks_by_id.get(current_id) or {}
            for dep in current.get("depends_on", []):
                if dep in tasks_by_id:
                    cycle = visit(dep)
                    if cycle:
                        return cycle
                elif dep == task_id:
                    return [task_id, dep]
            stack.pop()
            return []

        return visit(task_id)

    def _mark_dependency_failed(self, task: dict[str, Any], message: str) -> bool:
        error_log = task.setdefault("error_log", [])
        already_marked = message in error_log and task.get("runtime_status") == "terminal_failed"
        if already_marked:
            return False
        if message not in error_log:
            error_log.append(message)
        task["runtime_status"] = "terminal_failed"
        task["public_status"] = "failed"
        task["status"] = "failed"
        task["last_error"] = {"category": "dependency", "message": message}
        task["completed_at"] = task.get("completed_at") or self._now()
        self._append_progress(
            "SESSION-0",
            "ERROR",
            task_id=str(task.get("id")),
            category="DEPENDENCY",
            message=message,
        )
        return True

    def _terminal_failed_ids(self, tasks: list[dict[str, Any]]) -> set[str]:
        return {
            str(task.get("id"))
            for task in tasks
            if task.get("id")
            and (
                task.get("runtime_status") in {"terminal_failed", "failed"}
                or (task.get("attempts", 0) >= task.get("max_attempts", 3) and task.get("runtime_status") == "retryable_failed")
            )
        }

    def get_status_summary(self) -> dict[str, Any]:
        stores, indexed = self._task_catalog(status_only=True)
        tasks = [task for task, _ in indexed.values()]
        counts = {
            "tasks_total": len(tasks),
            "completed": 0,
            "running": 0,
            "awaiting_approval": 0,
            "retryable_failed": 0,
            "terminal_failed": 0,
            "canceled": 0,
            "paused": 0,
            "pending": 0,
            "blocked": 0,
            "lease_expired": 0,
        }
        terminal_failed_ids = {
            task.get("id")
            for task in tasks
            if task.get("runtime_status") in {"terminal_failed", "failed"}
            or (task.get("attempts", 0) >= task.get("max_attempts", 3) and task.get("runtime_status") == "retryable_failed")
        }
        for task in tasks:
            runtime_status = task.get("runtime_status") or task.get("status") or "pending"
            if runtime_status == "completed":
                counts["completed"] += 1
            elif runtime_status == "running":
                counts["running"] += 1
            elif runtime_status == "awaiting_approval":
                counts["awaiting_approval"] += 1
            elif runtime_status == "retryable_failed":
                counts["retryable_failed"] += 1
            elif runtime_status in {"terminal_failed", "failed"}:
                counts["terminal_failed"] += 1
            elif runtime_status == 'canceled':
                counts['canceled'] += 1
            elif runtime_status in {'budget_exhausted','analysis_paused','report_paused','paused'}:
                counts['paused'] += 1
            else:
                counts["pending"] += 1
            if any(dep in terminal_failed_ids for dep in task.get("depends_on", [])):
                counts["blocked"] += 1
            if task.get("runtime_status") in self.ACTIVE_RUNTIME_STATUSES and self.is_lease_expired(task):
                counts["lease_expired"] += 1
        counts["session_count"] = max(int(data.get("session_count") or 0) for data in stores.values())
        counts["last_session"] = max((data["last_session"] for data in stores.values() if data.get("last_session")), default=None)
        return counts

    def log_stats(self) -> None:
        summary = self.get_status_summary()
        message = " ".join(f"{key}={value}" for key, value in summary.items())
        self._append_progress("SESSION-0", "STATS", message=message)

    def _task_status_from_runtime(self, runtime_status: str) -> str:
        if runtime_status=='canceled':return 'canceled'
        if runtime_status in {'budget_exhausted','analysis_paused','report_paused','paused'}:return 'paused'
        if runtime_status == "completed":
            return "completed"
        if runtime_status in {"terminal_failed", "failed"}:
            return "failed"
        if runtime_status in self.ACTIVE_RUNTIME_STATUSES:
            return "in_progress"
        return "pending"

    def _session_label(self, data: dict[str, Any]) -> str:
        session_count = int(data.get("session_count", 0) or 0)
        return f"SESSION-{max(session_count, 1)}"
