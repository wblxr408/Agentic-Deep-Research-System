"""Memory ceiling of the read-only harness paths during a wide run."""
import json
import tracemalloc
from uuid import uuid4

from app.governance.harness import HarnessSupervisor


def test_finalizing_a_wide_run_does_not_materialize_archived_pages(tmp_path):
    harness = HarnessSupervisor(str(tmp_path))
    key = str(uuid4())
    old = {"id": key, "runtime_status": "running", "checkpoint": {"pages": ["x"*4096]*2048}}
    with harness.tasks_path.open("w", encoding="utf-8") as stream:
        json.dump({"version": 2, "session_count": 8, "tasks": [old]}, stream)
    harness.sessions_path.mkdir()
    session = harness.sessions_path / f"{key}.json"
    session.write_text(json.dumps({"version": 2, "tasks": [
        {"id": key, "runtime_status": "completed"}]}), encoding="utf-8")
    harness.ensure_active()
    tracemalloc.start()
    try:
        harness.clear_active_if_idle()
        summary = harness.get_status_summary()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert not harness.active_marker.exists()
    assert summary["completed"] == 1 and summary["running"] == 0
    assert summary["session_count"] == 8
    assert peak < 4*1024*1024, f"peak {peak} bytes to read status of one archived task"
    session.write_text(json.dumps({"version": 2, "tasks": [
        {"id": key, "runtime_status": "running"}]}), encoding="utf-8")
    harness.ensure_active()
    harness.clear_active_if_idle()
    assert harness.get_status_summary()["running"] == 1 and harness.active_marker.exists()
