"""Committed in-memory project state, durable deltas and atomic checkpoints."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator
from uuid import uuid4

from ..contracts import MANIFEST_SCHEMA_VERSION, ProjectManifest, RunRecord, FeatureRecord, InputRecord
from ..errors import DFMError, ManifestCommitError
from . import journal


_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[Path, threading.RLock] = {}
_WINDOWS_REPLACE_ATTEMPTS = 6
_MAX_CACHED_PROJECTS = 32
_CHECKPOINT_COMMITS = 32
_MAX_JOURNAL_BYTES = 4 * 1024 * 1024
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class _CommittedState:
    manifest: ProjectManifest
    journal_end: int
    checkpoint_revision: int

    def __deepcopy__(self, memo):
        return replace(self, manifest=_copy_record(self.manifest, memo))


_SCALARS = frozenset((str, int, float, bool, type(None)))


def _copy_record(value, memo):
    """Detach cached DFM records without dispatching deepcopy for every JSON scalar."""
    identity = id(value)
    if identity in memo:
        return memo[identity]
    kind = type(value)
    # Only exact builtins take the fast path. Preserve aliases, types and
    # extension values (including fields unknown to this version of Hermes).
    if kind is dict:
        result = memo[identity] = {}
        for key, item in value.items():
            if type(key) not in _SCALARS:
                key = deepcopy(key, memo)
            result[key] = item if type(item) in _SCALARS else _copy_record(item, memo)
        return result
    if kind is list:
        result = memo[identity] = []
        for item in value:
            result.append(item if type(item) in _SCALARS else _copy_record(item, memo))
        return result
    if kind.__module__ == ProjectManifest.__module__ and is_dataclass(kind) and not hasattr(kind, "__slots__"):
        # Frozen records still contain mutable collections. Copy their
        # instance state without invoking constructors or wire projections.
        result = memo[identity] = object.__new__(kind)
        object.__setattr__(result, "__dict__", _copy_record(vars(value), memo))
        return result
    return deepcopy(value, memo)


@dataclass(frozen=True)
class ExecutionProjectView:
    """Detached execution inputs, not a complete or writable project manifest."""
    project_id: str
    revision: int
    input_mode: str
    inputs: list[InputRecord]
    features: list[FeatureRecord]
    runs: list[RunRecord]
    capabilities: dict
    geometry_edits: list[dict]


@dataclass(frozen=True)
class ReviewSaveState:
    """Detached predicates for save barriers, without historical CAD payloads."""
    review_groups: list
    geometry_edits: list[dict]
    capabilities: dict


_FileSignature = tuple[int, int, int, int]
_StateSignature = tuple[_FileSignature, _FileSignature | None]
# All ManifestStore instances in this process share the same committed state.
# The disk signature also detects atomic writes from another Hermes process.
_STATES: OrderedDict[Path, tuple[_StateSignature, _CommittedState]] = OrderedDict()


def _signature(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat()
    return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)


def _cached_owned(path: Path, signature: _StateSignature) -> _CommittedState | None:
    """Borrow internal state only while holding the project transaction lock."""
    with _LOCKS_GUARD:
        entry = _STATES.get(path)
        if entry is None or entry[0] != signature:
            return None
        _STATES.move_to_end(path)
        state = entry[1]
    return state


def _cached(path: Path, signature: _StateSignature) -> _CommittedState | None:
    state = _cached_owned(path, signature)
    # Copy outside the global cache lock so large projects do not serialize
    # unrelated project reads. Callers still cannot mutate committed memory.
    return deepcopy(state) if state is not None else None


def _remember(path: Path, signature: _StateSignature, state: _CommittedState) -> None:
    _remember_owned(path, signature, deepcopy(state))


def _remember_owned(path: Path, signature: _StateSignature, state: _CommittedState) -> None:
    """Publish owned records; unchanged internal records may remain shared."""
    with _LOCKS_GUARD:
        _STATES[path] = (signature, state)
        _STATES.move_to_end(path)
        while len(_STATES) > _MAX_CACHED_PROJECTS:
            _STATES.popitem(last=False)


def _lock_for(path: Path) -> threading.RLock:
    resolved = path.resolve()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(resolved, threading.RLock())


def _replace_manifest(source: Path, target: Path) -> None:
    """Tolerate short-lived Windows reader/AV locks without hiding real failures."""
    for attempt in range(_WINDOWS_REPLACE_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if os.name != "nt" or attempt == _WINDOWS_REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.01 * (2**attempt))


class ManifestStore:
    def __init__(self, project_dir: Path) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.path = self.project_dir / "project_manifest.json"
        self.journal_path = self.project_dir / "recovery" / "manifest.events.jsonl"
        self.lock_path = (
            self.project_dir.parent / ".locks" / f"{self.project_dir.name}.lock"
        )
        self._lock = _lock_for(self.path)

    @contextmanager
    def _process_lock(self) -> Iterator[None]:
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def save(self, manifest: ProjectManifest) -> None:
        self.project_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            with self._process_lock():
                self._save_unlocked(manifest)

    def _save_unlocked(self, manifest: ProjectManifest) -> None:
        state = self._checkpoint_unlocked(_CommittedState(manifest, 0, manifest.revision))
        _remember(self.path, self._state_signature(), state)

    @staticmethod
    def _write_atomic(path: Path, payload: bytes) -> None:
        temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            _replace_manifest(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _checkpoint_unlocked(self, state: _CommittedState) -> _CommittedState:
        # Keep the C encoder path for large CAD snapshots. Pretty-printing
        # expands both serialization work and checkpoint size substantially.
        payload = json.dumps(state.manifest.to_dict(), ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
        self._write_atomic(self.path, payload.encode("utf-8"))
        # Checkpoint first: a crash before log rotation can safely skip old events.
        if self.journal_path.exists():
            self._write_atomic(self.journal_path, b"")
        return _CommittedState(state.manifest, 0, state.manifest.revision)

    def _state_signature(self) -> _StateSignature:
        return (_signature(self.path), _signature(self.journal_path) if self.journal_path.exists() else None)

    def cached_state_token(self) -> tuple[_StateSignature, int] | None:
        """Identify a current committed state without copying its CAD payload.

        A cache miss must use load() and normal replay/validation. The token
        exposes no mutable references to the shared project state.
        """
        with self._lock:
            try:
                signature = self._state_signature()
            except OSError:
                return None
            with _LOCKS_GUARD:
                entry = _STATES.get(self.path)
                if entry is not None and entry[0] == signature:
                    return signature, entry[1].manifest.revision
        return None

    def checkpoint(self) -> ProjectManifest:
        """Seal a workflow boundary without creating another logical revision."""
        with self._lock:
            with self._process_lock():
                state = self._checkpoint_unlocked(self._load_state_unlocked())
                _remember(self.path, self._state_signature(), state)
                return state.manifest

    def load(self) -> ProjectManifest:
        with self._lock:
            try:
                cached = _cached(self.path, self._state_signature())
            except OSError as exc:
                raise DFMError("manifest_invalid", "The DFM project checkpoint is missing.", {"path": str(self.path)}) from exc
            if cached is not None:
                return cached.manifest
            with self._process_lock():
                return self._load_state_unlocked().manifest

    def _read_projection(self, project: Callable[[ProjectManifest], dict], *, blocking=True) -> dict | None:
        """Run a trusted, pure internal projection; detach every returned value.

        The callback borrows committed state under the project lock and must
        never mutate it. Public load()/update() callers still receive copies.
        """
        # A desktop poll can defer a read while a large project is being committed.
        if not self._lock.acquire(blocking=blocking):
            return None
        try:
            state = self._projection_state_unlocked()
            return deepcopy(project(state.manifest))
        finally:
            self._lock.release()

    def load_review_save_state(self) -> ReviewSaveState:
        with self._lock:
            current = self._projection_state_unlocked().manifest
            failure = current.capabilities.get("review_save_failure")
            return deepcopy(ReviewSaveState(current.review_groups,
                [{"edit_id": row.get("edit_id"), "status": row.get("status")} for row in current.geometry_edits],
                {"review_save_failure": failure} if failure else {}))

    def load_run(self, run_id: str, *, include_plan: bool = True) -> RunRecord:
        """Copy just one committed run; progress never needs the CAD snapshot."""
        with self._lock:
            state = self._projection_state_unlocked()
            run = next((item for item in state.manifest.runs if item.run_id == run_id), None)
            if run is None:
                raise DFMError("run_not_found", "The DFM run was not found.", {"run_id": run_id})
            selected = run if include_plan else replace(run, plan_snapshot=None)
        return deepcopy(selected)

    def _projection_state_unlocked(self) -> _CommittedState:
        try:
            state = _cached_owned(self.path, self._state_signature())
        except OSError as exc:
            raise DFMError("manifest_invalid", "The DFM project checkpoint is missing.") from exc
        if state is None:
            with self._process_lock():
                state = self._load_state_unlocked()
        return state

    def load_execution_context(self, run_id: str) -> ExecutionProjectView:
        """Copy current execution inputs without historical discovery snapshots.

        Preserve the complete save-barrier predicates while excluding diagnostic
        geometry payloads. Final reporting still loads the complete manifest.
        """
        with self._lock:
            current = self._projection_state_unlocked().manifest
            run = next((item for item in current.runs if item.run_id == run_id), None)
            if run is None:
                raise DFMError("run_not_found", "The DFM run was not found.", {"run_id": run_id})
            failure = current.capabilities.get("review_save_failure")
            view = ExecutionProjectView(current.project_id, current.revision, current.input_mode,
                current.inputs, current.features, [run],
                {"review_save_failure": failure} if failure else {},
                [{"edit_id": row.get("edit_id"), "status": row.get("status")} for row in current.geometry_edits])
        return deepcopy(view)

    def _load_unlocked(self) -> ProjectManifest:
        return self._load_state_unlocked().manifest

    def _load_state_unlocked(self) -> _CommittedState:
        try:
            signature = self._state_signature()
            cached = _cached(self.path, signature)
            if cached is not None:
                return cached
            checkpoint = json.loads(self.path.read_text(encoding="utf-8"))
            payload, journal_end = journal.replay(self.journal_path, checkpoint)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise DFMError(
                "manifest_invalid",
                "The DFM project manifest could not be read.",
                {"path": str(self.path)},
            ) from exc

        if payload.get("schema_version") != MANIFEST_SCHEMA_VERSION:
            raise DFMError(
                "manifest_version_unsupported",
                "The DFM project manifest uses an unsupported schema version.",
                {
                    "found": payload.get("schema_version"),
                    "supported": MANIFEST_SCHEMA_VERSION,
                },
            )
        try:
            manifest = ProjectManifest.from_dict(payload)
            state = _CommittedState(manifest, journal_end, int(checkpoint["revision"]))
            _remember(self.path, signature, state)
            return state
        except (KeyError, TypeError, ValueError) as exc:
            raise DFMError(
                "manifest_invalid",
                "The DFM project manifest has an invalid structure.",
                {"path": str(self.path)},
            ) from exc

    def update(
        self,
        transform: Callable[[ProjectManifest], ProjectManifest],
        expected_revision: int | None = None,
    ) -> ProjectManifest:
        with self._lock:
            with self._process_lock():
                try:
                    state = _cached_owned(self.path, self._state_signature())
                except OSError as exc:
                    raise DFMError("manifest_invalid", "The DFM project checkpoint is missing.") from exc
                if state is None:
                    state = self._load_state_unlocked()
                current = state.manifest
                if (
                    expected_revision is not None
                    and current.revision != expected_revision
                ):
                    raise DFMError(
                        "manifest_conflict",
                        "The DFM project changed since it was read.",
                        {"expected": expected_revision, "actual": current.revision},
                    )
                # Transform a detached input; even in-place edits cannot change
                # the committed baseline needed by delta/recovery validation.
                updated = transform(deepcopy(current))
                if updated.project_id != current.project_id:
                    raise DFMError(
                        "manifest_invalid", "Project id cannot change during update."
                    )
                updated = replace(updated, revision=current.revision + 1)
                changed = {item.name for item in fields(current)
                           if getattr(current, item.name) != getattr(updated, item.name)}
                selected = changed | {"project_id", "revision", "updated_at"}
                event = journal.encode(current.to_dict(fields=selected), updated.to_dict(fields=selected))
                # Only changed fields require a new owned copy. Historical
                # snapshots and unchanged geometry remain private and shared.
                owned = replace(current, **{name: deepcopy(getattr(updated, name)) for name in changed})
                self._commit_unlocked(state, owned, event, owned=True)
                return updated

    def confirm_review_groups(self, approvals: dict[str, str], confirmed_at: str, snapshot_id: str,
                              *, expected_revision: int | None = None, guard=None) -> ProjectManifest:
        """Commit status fields without serializing or copying CAD collections.

        Partial record maps use the existing journal format. Recovery patches
        only status/confirmed_at and preserves geometry, ordering and history.
        """
        with self._lock:
            with self._process_lock():
                state = _cached_owned(self.path, self._state_signature())
                if state is None:
                    state = self._load_state_unlocked()
                current = state.manifest
                if expected_revision is not None and expected_revision != current.revision:
                    raise DFMError("manifest_conflict", "The project changed before confirmation.")
                if guard is not None:
                    guard(current)
                indexed = {group.review_group_id: group for group in current.review_groups}
                if any(identity not in indexed or indexed[identity].status != "pending_review"
                       or indexed[identity].content_sha256 != digest for identity, digest in approvals.items()):
                    raise DFMError("review_group_stale", "A selected review group changed before confirmation.")
                groups = [replace(group, status="confirmed", confirmed_at=confirmed_at)
                          if group.review_group_id in approvals else group for group in current.review_groups]
                targets = {ref for identity in approvals if indexed[identity].kind == "ordinary_structure"
                           for ref in indexed[identity].target_refs}
                features = [replace(feature, status="confirmed") if feature.feature_id in targets else feature
                            for feature in current.features]
                pending = any(group.kind == "ordinary_structure" and group.status == "pending_review" for group in groups)
                review = {**current.capabilities.get("discovery_review", {}), "snapshot_id": snapshot_id,
                          "status": "pending" if pending else "confirmed", "confirmed_at": None if pending else confirmed_at}
                updated = replace(current, review_groups=groups, features=features,
                    capabilities={**current.capabilities, "discovery_review": review},
                    revision=current.revision + 1, updated_at=confirmed_at)
                def projection(manifest):
                    return {"project_id": manifest.project_id, "revision": manifest.revision, "updated_at": manifest.updated_at,
                        "review_groups": [{"review_group_id": group.review_group_id, "status": group.status,
                                           "confirmed_at": group.confirmed_at}
                                          for group in manifest.review_groups if group.review_group_id in approvals],
                        "features": [{"feature_id": feature.feature_id, "status": feature.status}
                                     for feature in manifest.features if feature.feature_id in targets],
                        "capabilities": {"discovery_review": manifest.capabilities["discovery_review"]}
                                        if "discovery_review" in manifest.capabilities else {}}
                self._commit_unlocked(state, updated, journal.encode(projection(current), projection(updated)), owned=True)
                return deepcopy(updated)

    def update_run(
        self, run_id: str, transform: Callable[[RunRecord], RunRecord],
        expected_revision: int | None = None,
    ) -> RunRecord:
        """Commit one detached Run without copying CAD or snapshot collections.

        Uses the same v1 journal operations and revision/locking rules as update.
        The transform sees only a copied Run; no borrowed CAD data escapes.
        """
        with self._lock:
            with self._process_lock():
                try:
                    signature = self._state_signature()
                except OSError as exc:
                    raise DFMError("manifest_invalid", "The DFM project checkpoint is missing.",
                        {"path": str(self.path)}) from exc
                state = _cached_owned(self.path, signature)
                if state is None:
                    state = self._load_state_unlocked()
                current = state.manifest
                if expected_revision is not None and current.revision != expected_revision:
                    raise DFMError("manifest_conflict", "The DFM project changed since it was read.",
                        {"expected": expected_revision, "actual": current.revision})
                matches = [item for item in current.runs if item.run_id == run_id]
                if not matches:
                    raise DFMError("run_not_found", "The DFM run was not found.", {"run_id": run_id})
                if len(matches) != 1:
                    raise DFMError("manifest_invalid", "Run identities must be unique.")
                run = matches[0]
                selected = transform(deepcopy(run))
                if not isinstance(selected, RunRecord) or selected.run_id != run_id:
                    raise DFMError("manifest_invalid", "A Run update cannot change its identity.")
                owned = deepcopy(selected)
                updated = replace(current,
                    runs=[owned if item.run_id == run_id else item for item in current.runs],
                    revision=current.revision + 1, updated_at=datetime.now(timezone.utc).isoformat())
                # A one-record delta has no order/remove operation, so replay
                # against the full collection preserves all other Runs/data.
                before = {"project_id": current.project_id, "revision": current.revision,
                    "updated_at": current.updated_at, "runs": [run.to_dict()]}
                after = {"project_id": current.project_id, "revision": updated.revision,
                    "updated_at": updated.updated_at, "runs": [owned.to_dict()]}
                self._commit_unlocked(state, updated, journal.encode(before, after), owned=True)
                return selected

    def _commit_unlocked(self, state: _CommittedState, updated: ProjectManifest,
                         event: bytes, *, owned: bool = False) -> None:
        try:
            journal_end = journal.append(self.journal_path, event, state.journal_end)
        except OSError as exc:
            raise ManifestCommitError(
                "manifest_commit_failed", "The project update could not be committed.",
                {"failure_category": "save_failed", "revision": updated.revision},
            ) from exc
        committed = _CommittedState(updated, journal_end, state.checkpoint_revision)
        if (updated.revision - state.checkpoint_revision >= _CHECKPOINT_COMMITS
            or journal_end >= _MAX_JOURNAL_BYTES):
            try:
                committed = self._checkpoint_unlocked(committed)
            except OSError:
                # The event is already durable. Failed maintenance is not
                # a failed user action; replay remains authoritative.
                _LOG.warning("DFM checkpoint compaction deferred for %s", self.project_dir, exc_info=True)
                committed = self._read_committed_unlocked()
        remember = _remember_owned if owned else _remember
        remember(self.path, self._state_signature(), committed)

    def _read_committed_unlocked(self) -> _CommittedState:
        with _LOCKS_GUARD:
            _STATES.pop(self.path, None)
        return self._load_state_unlocked()
