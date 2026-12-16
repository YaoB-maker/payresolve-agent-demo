from __future__ import annotations

from contextlib import contextmanager
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid
from typing import Iterator


DEFAULT_STATE_PATH = Path(__file__).resolve().parents[2] / "data" / "agent" / "agent_state.json"
_LOCKS_GUARD = threading.Lock()
_STORE_LOCKS: dict[str, threading.RLock] = {}


def _lock_for_path(path: Path) -> threading.RLock:
    key = str(path.resolve()).casefold()
    with _LOCKS_GUARD:
        lock = _STORE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STORE_LOCKS[key] = lock
        return lock


def _lock_file_for_path(path: Path) -> Path:
    digest = hashlib.sha256(str(path.resolve()).casefold().encode("utf-8")).hexdigest()[:24]
    directory = Path(tempfile.gettempdir()) / "payresolve_agent_locks"
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{digest}.lock"


def _default_state() -> dict:
    return {
        "prompts": [],
        "prompt_activations": {},
        "prompt_comparisons": [],
        "policy_versions": [],
        "policy_releases": [],
        "artifact_versions": [],
        "version_comparisons": [],
        "version_experiments": [],
        "prompt_optimizations": [],
        "workflow_checkpoints": {},
        "traces": {},
        "alerts": [],
        "eval_runs": [],
        "memories": {},
        "mcp_audit": [],
        "tool_calls": [],
        "counters": {},
        "audit": [],
    }


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class AgentStore:
    """Small thread-safe JSON store for the self-contained agent workbench."""

    def __init__(self, path: str | Path | None = None):
        candidate = path or os.getenv("AGENT_STATE_FILE") or DEFAULT_STATE_PATH
        self.path = Path(candidate)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = _lock_for_path(self.path)
        self._lock_path = _lock_file_for_path(self.path)
        self._ensure_file()

    @contextmanager
    def _cross_process_lock(self) -> Iterator[None]:
        handle = open(self._lock_path, "a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            started = time.monotonic()
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() - started > 30:
                        raise TimeoutError("Timed out waiting for the agent state file lock")
                    time.sleep(0.015)
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def _ensure_file(self) -> None:
        with self._lock:
            with self._cross_process_lock():
                if not self.path.exists():
                    self._atomic_write(_default_state())
                    return
                try:
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    self._atomic_write(_default_state())
                    return
                if isinstance(data, dict) and set(_default_state()).issubset(data):
                    return
                merged = _default_state()
                if isinstance(data, dict):
                    merged.update(data)
                self._atomic_write(merged)

    def _atomic_write(self, state: dict) -> None:
        payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        fd, temp_name = tempfile.mkstemp(
            prefix="agent_state_", suffix=".tmp", dir=str(self.path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(12):
                try:
                    os.replace(temp_name, self.path)
                    break
                except PermissionError:
                    if attempt == 11:
                        raise
                    time.sleep(min(0.25, 0.02 * (attempt + 1)))
        finally:
            if os.path.exists(temp_name):
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass

    def _read_unlocked(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = _default_state()
        merged = _default_state()
        merged.update(data)
        return merged

    def read(self) -> dict:
        with self._lock:
            with self._cross_process_lock():
                return self._read_unlocked()

    def write(self, state: dict) -> None:
        with self._lock:
            with self._cross_process_lock():
                self._atomic_write(state)

    @contextmanager
    def locked(self) -> Iterator[dict]:
        with self._lock:
            with self._cross_process_lock():
                state = self._read_unlocked()
                yield state
                self._atomic_write(state)

    def reset(self) -> None:
        with self._lock:
            with self._cross_process_lock():
                self._atomic_write(_default_state())

    def save_workflow_checkpoint(self, snapshot: dict) -> dict:
        run_id = str(snapshot.get("run_id") or "")
        checkpoint_id = str(snapshot.get("checkpoint_id") or "")
        if not run_id or not checkpoint_id:
            raise ValueError("Workflow checkpoint requires run_id and checkpoint_id")
        stored = copy.deepcopy(snapshot)
        stored.pop("checkpoints", None)
        with self._lock:
            with self._cross_process_lock():
                state = self._read_unlocked()
                checkpoints = state.setdefault("workflow_checkpoints", {})
                previous = checkpoints.get(run_id)
                previous = previous if isinstance(previous, dict) else {}
                history = copy.deepcopy(previous.get("checkpoints") or {})
                archived = copy.deepcopy(previous.get("archived_checkpoints") or {})
                previous_checkpoint_id = str(previous.get("checkpoint_id") or "")
                if (
                    previous_checkpoint_id
                    and previous_checkpoint_id != checkpoint_id
                    and previous.get("output") is not None
                ):
                    archived_snapshot = copy.deepcopy(previous)
                    archived_snapshot.pop("archived_checkpoints", None)
                    archived[previous_checkpoint_id] = archived_snapshot
                history[checkpoint_id] = {
                    "checkpoint_id": checkpoint_id,
                    "stage": stored.get("stage"),
                    "status": stored.get("status"),
                    "next_stage": stored.get("next_stage"),
                    "branch": stored.get("branch"),
                    "created_at": stored.get("updated_at") or stored.get("created_at"),
                }
                checkpoint_ids = list(previous.get("checkpoint_ids") or [])
                if checkpoint_id not in checkpoint_ids:
                    checkpoint_ids.append(checkpoint_id)
                checkpoint_ids = checkpoint_ids[-50:]
                stored["checkpoint_ids"] = checkpoint_ids
                stored["checkpoints"] = {
                    item_id: history[item_id]
                    for item_id in checkpoint_ids
                    if item_id in history
                }
                stored["archived_checkpoints"] = archived
                if previous.get("created_at"):
                    stored["created_at"] = previous["created_at"]
                checkpoints[run_id] = stored
                self._atomic_write(state)
        return copy.deepcopy(stored)

    def get_workflow_checkpoint(self, identifier: str) -> dict:
        key = str(identifier or "")
        state = self.read()
        checkpoints = state.get("workflow_checkpoints") or {}
        if key in checkpoints:
            record = copy.deepcopy(checkpoints[key])
            record.pop("archived_checkpoints", None)
            return record
        for run_id, record in checkpoints.items():
            if not isinstance(record, dict):
                continue
            archived = (record.get("archived_checkpoints") or {}).get(key)
            if isinstance(archived, dict):
                matched = copy.deepcopy(archived)
                matched["run_id"] = run_id
                matched["resolved_checkpoint_id"] = key
                return matched
            if key in (record.get("checkpoint_ids") or []) or key in (record.get("checkpoints") or {}):
                matched = copy.deepcopy(record)
                matched.pop("archived_checkpoints", None)
                matched["run_id"] = run_id
                matched["resolved_checkpoint_id"] = key
                matched["checkpoint_meta"] = copy.deepcopy((record.get("checkpoints") or {}).get(key) or {})
                return matched
        raise KeyError(f"Workflow checkpoint not found: {key}")

    def list_workflow_checkpoints(self, *, case_id: str | None = None, limit: int = 50) -> list[dict]:
        checkpoints = (self.read().get("workflow_checkpoints") or {}).values()
        records = [
            copy.deepcopy(
                {
                    key: value
                    for key, value in record.items()
                    if key not in {"archived_checkpoints", "state", "request", "output", "trace"}
                }
            )
            for record in checkpoints
            if isinstance(record, dict) and (case_id is None or record.get("case_id") == case_id)
        ]
        records.sort(key=lambda item: item.get("updated_at") or item.get("created_at") or "", reverse=True)
        return records[: max(1, min(int(limit), 200))]

    def next_sequence(self, state: dict, key: str) -> int:
        counters = state.setdefault("counters", {})
        value = int(counters.get(key, 0)) + 1
        counters[key] = value
        return value

    def append_audit(
        self,
        state: dict,
        *,
        action: str,
        actor: str,
        detail: dict,
    ) -> dict:
        from datetime import datetime, timezone

        record = {
            "id": new_id("aud"),
            "action": action,
            "actor": actor,
            "detail": detail,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        state.setdefault("audit", []).append(record)
        return record


def utc_now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()
