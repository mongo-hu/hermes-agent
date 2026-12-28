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
from dataclasses import dataclass, field, fields, is_dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Literal, TypeVar, overload
from uuid import uuid4

from ..contracts import (
    MANIFEST_SCHEMA_VERSION, ArtifactRecord, DiscoverySnapshotRecord, FeatureRecord,
    GeometricFindingRecord, InputRecord,
    FindingRecord, PlanRecord, ProjectManifest, RunRecord, RunStatus,
)
from ..errors import DFMError, ManifestCommitError
from .review_barrier import require_saved_review
from . import journal


_Projection = TypeVar("_Projection")
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[Path, threading.RLock] = {}
_WINDOWS_REPLACE_ATTEMPTS = 6
_MAX_CACHED_PROJECTS = 32
_CHECKPOINT_COMMITS = 32
_MAX_JOURNAL_BYTES = 4 * 1024 * 1024
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProgressLinks:
    """Immutable tool-event metadata. Never serialize this in a Run or journal."""
    count: int
    latest: ArtifactRecord | None
    viewer: ArtifactRecord | None
    html: ArtifactRecord | None
    fact_html: ArtifactRecord | None

    @classmethod
    def from_run(cls, run: RunRecord) -> ProgressLinks:
        rows = run.artifacts
        links = {a.kind: a for a in rows if a.kind in {"dfm_viewer", "report_html", "report_fact_html"}}
        return cls(len(rows), rows[-1] if rows else None, links.get("dfm_viewer"),
                   links.get("report_html"), links.get("report_fact_html"))


@dataclass(frozen=True)
class _CommittedState:
    manifest: ProjectManifest
    journal_end: int
    checkpoint_revision: int
    # Accessed under the project lock, invalidated with the committed revision.
    progress_links: dict[str, ProgressLinks] = field(default_factory=dict, compare=False)

    def __deepcopy__(self, memo):
        return replace(self, manifest=_copy_record(self.manifest, memo), progress_links={})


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
class ExecutionInputs:
    """Detached, read-only inputs pinned to one executor and plan version."""
    project_id: str
    input_mode: str | None
    inputs: list[InputRecord]
    features: list[FeatureRecord]
    plan_id: str | None
    plan: PlanRecord | None


@dataclass(frozen=True)
class ReportState:
    """Detached input to report sealing and output registration only."""
    project_id: str
    revision: int
    updated_at: str
    inputs: list[InputRecord]
    runs: list[RunRecord]
    artifacts: list[ArtifactRecord]
    findings: list[FindingRecord | GeometricFindingRecord]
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
        """Seal a workflow boundary and return a detached snapshot."""
        with self._lock, self._process_lock():
            return _copy_record(self._checkpoint_current(), {})

    def flush_checkpoint(self) -> None:
        """Seal a workflow boundary when no caller needs a copy of the CAD tree."""
        with self._lock, self._process_lock():
            self._checkpoint_current()

    def _checkpoint_current(self) -> ProjectManifest:
        try:
            state = _cached_owned(self.path, self._state_signature())
        except OSError as exc:
            raise DFMError("manifest_invalid", "The DFM project checkpoint is missing.") from exc
        if state is None:
            state = self._load_state_unlocked()
        committed = self._checkpoint_unlocked(state)
        _remember_owned(self.path, self._state_signature(), committed)
        return committed.manifest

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

    def _load_clarification_input(self) -> ProjectManifest:
        """Detached input for form reads and pre-commit validation. Never save this view."""
        with self._lock:
            try:
                cached = _cached_owned(self.path, self._state_signature())
            except OSError as exc:
                raise DFMError("manifest_invalid", "The DFM project checkpoint is missing.",
                               {"path": str(self.path)}) from exc
            if cached is None:
                # The replay result is already detached. Do not copy it again.
                with self._process_lock():
                    return self._load_state_unlocked().manifest
            current = cached.manifest
            if (type(current) is not ProjectManifest or type(current.capabilities) is not dict
                    or type(current.features) is not list or type(current.discovery_snapshots) is not list
                    or any(type(f) is not FeatureRecord or type(f.properties) is not dict
                           for f in current.features)
                    or any(type(s) is not DiscoverySnapshotRecord for s in current.discovery_snapshots)):
                return _copy_record(current, {})
            # DiscoveryEngine.current_snapshot recomputes identity using live input
            # metadata, not the duplicate geometry in each historical snapshot.
            # Preserve every snapshot in order: the matching one need not be last.
            snapshots = [replace(row, coverage=[], annotations=[], relationships=[], forming_scopes=[])
                         for row in current.discovery_snapshots]
            features = [replace(row, relationships=[], properties={
                key: row.properties[key] for key in ("region_review", "geometry_refs", "parts")
                if key in row.properties
            }) for row in current.features]
            view = replace(current, features=features, discovery_snapshots=snapshots,
                           capabilities={key: current.capabilities[key]
                                         for key in ("geometry_discovery", "feature_exclusions", "review_save_failure")
                                         if key in current.capabilities},
                           forming_scopes=[], review_groups=[],
                           geometry_edits=[{"status": row.get("status")} for row in current.geometry_edits],
                           plans=[], runs=[], findings=[], artifacts=[])
            # Even frozen records hold mutable facts and capability data. Detach
            # them before any discovery, process or ontology code runs.
            return _copy_record(view, {})

    @overload
    def _read_projection(self, project: Callable[[ProjectManifest], _Projection], *,
                         blocking: Literal[True] = True) -> _Projection: ...

    @overload
    def _read_projection(self, project: Callable[[ProjectManifest], _Projection], *,
                         blocking: bool) -> _Projection | None: ...

    def _read_projection(self, project: Callable[[ProjectManifest], _Projection], *,
                         blocking: bool = True) -> _Projection | None:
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

    def load_review_save_state(self, *, include_groups: bool = True) -> ReviewSaveState:
        with self._lock:
            current = self._projection_state_unlocked().manifest
            failure = current.capabilities.get("review_save_failure")
            # Save retries and legacy recovery must see the complete group set.
            # Healthy read-only requests need only pending edits and the barrier.
            groups = current.review_groups if include_groups or failure else []
            return deepcopy(ReviewSaveState(groups,
                [{"edit_id": row.get("edit_id"), "status": row.get("status")} for row in current.geometry_edits],
                {"review_save_failure": failure} if failure else {}))

    def load_run(self, run_id: str, *, include_plan: bool = True) -> RunRecord:
        """Copy just one committed run; progress never needs the CAD snapshot."""
        with self._lock:
            state = self._projection_state_unlocked()
            run = self._select_run(state.manifest, run_id)
            selected = run if include_plan else replace(run, plan_snapshot=None)
        return deepcopy(selected)

    def tool_progress(self, run_id: str) -> tuple[RunRecord, ProgressLinks]:
        """Read counts and latest links from the same revision as the progress scalars."""
        with self._lock:
            state = self._projection_state_unlocked()
            run = self._select_run(state.manifest, run_id)
            if run_id not in state.progress_links:
                state.progress_links[run_id] = ProgressLinks.from_run(run)
            summary = deepcopy(replace(run, plan_snapshot=None, artifacts=[], completed_fragment_refs=[]))
            return summary, state.progress_links[run_id]

    def progress_run(self, run_id: str, *, notify: bool = False) -> RunRecord:
        """Polling needs only scalars. Listener events also carry the last viewer."""
        with self._lock:
            current = self._projection_state_unlocked().manifest
            run = self._select_run(current, run_id)
            summary = deepcopy(replace(run, plan_snapshot=None, artifacts=[], completed_fragment_refs=[]))
            # ArtifactRecord is frozen and contains only scalars. A detached
            # list keeps counts and viewer links without cloning every record.
            if notify:
                return replace(summary, artifacts=list(run.artifacts),
                               completed_fragment_refs=list(run.completed_fragment_refs))
            return summary

    @staticmethod
    def _select_run(current, run_id):
        run = next((item for item in current.runs if item.run_id == run_id), None)
        if run is None:
            raise DFMError("run_not_found", "The DFM run was not found.", {"run_id": run_id})
        return run

    def execution_reader(self, run_id: str, validate: Callable[[PlanRecord], None]):
        """Private to a run. Recheck the save barrier on every read.

        Committed state is copy-on-write. Only keep references to compare input
        identities, never hand a borrowed feature/snapshot to the analyzer.
        """
        previous = None
        inputs = features = snapshot = None

        def read() -> ExecutionInputs:
            nonlocal previous, inputs, features, snapshot
            with self._lock:
                current = self._projection_state_unlocked().manifest
                run = self._select_run(current, run_id)
            require_saved_review(current)
            same_plan = (previous is not None and previous.plan_id == run.plan_id
                         and snapshot is run.plan_snapshot)
            if (same_plan and current.inputs is inputs and current.features is features
                    and previous.input_mode == current.input_mode):
                return previous
            if same_plan:
                plan = previous.plan
            else:
                plan = PlanRecord.from_dict(_copy_record(run.plan_snapshot, {})) if run.plan_snapshot else None
                if plan is not None:
                    validate(plan)
            previous = ExecutionInputs(current.project_id, current.input_mode,
                previous.inputs if current.inputs is inputs else _copy_record(current.inputs, {}),
                previous.features if current.features is features else _copy_record(current.features, {}),
                run.plan_id, plan)
            inputs, features, snapshot = current.inputs, current.features, run.plan_snapshot
            return previous

        return read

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
        geometry payloads. Reporting uses a separate projection.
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

    def _write_state_unlocked(self, expected_revision: int | None) -> _CommittedState:
        """Both locks must be held. Only internal writers may borrow this state."""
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
        return state

    def append_execution(self, row: PlanRecord | RunRecord, *, updated_at: str,
                         expected_revision: int | None = None) -> None:
        """Append one detached row without copying or serializing prior CAD."""
        name, key = ("plans", "plan_id") if isinstance(row, PlanRecord) else ("runs", "run_id")
        with self._lock, self._process_lock():
            state = self._write_state_unlocked(expected_revision)
            current = state.manifest
            new = _copy_record(row, {})
            rows = [*getattr(current, name), new]
            updated = replace(current, **{name: rows}, updated_at=updated_at, revision=current.revision + 1)
            selected = {"project_id", "revision", "updated_at", name}
            # With unique string ids, records([] -> [row]) is the exact v1
            # append delta. Older duplicate ids require the full list fallback.
            ids = [getattr(item, key) for item in rows]
            if all(type(value) is str for value in ids) and len(set(ids)) == len(ids):
                before, after = replace(current, **{name: []}), replace(updated, **{name: [new]})
            else:
                before, after = current, updated
            event = journal.encode(before.to_dict(fields=selected), after.to_dict(fields=selected))
            self._commit_unlocked(state, updated, event, owned=True)

    @staticmethod
    def _report_readonly(current: ProjectManifest) -> dict:
        """Borrow under the project lock. Only the detached view may leave it."""
        failure = current.capabilities.get("review_save_failure")
        return dict(
            project_id=current.project_id, revision=current.revision, inputs=current.inputs,
            capabilities={"review_save_failure": failure} if failure else {},
            geometry_edits=[{"status": row.get("status")} for row in current.geometry_edits],
        )

    @staticmethod
    def _report_view(current: ProjectManifest, *, findings: bool, readonly: dict) -> ReportState:
        # _basis validates uniqueness across ALL runs, inputs and artifacts.
        return ReportState(**_copy_record(dict(
            **readonly, updated_at=current.updated_at, runs=current.runs, artifacts=current.artifacts,
            findings=current.findings if findings else [],
        ), {}))

    def load_report_state(self) -> ReportState:
        """Pin a detached revision for sealing outside the project locks."""
        with self._lock:
            current = self._projection_state_unlocked().manifest
            return self._report_view(current, findings=False, readonly=self._report_readonly(current))

    def update_report_state(self, transform: Callable[[ReportState], ReportState], *,
                            findings: bool = False, expected_revision: int | None = None) -> ReportState:
        """Commit only report outputs. No transform or fact guard sees owned data."""
        with self._lock, self._process_lock():
            state = self._write_state_unlocked(expected_revision)
            current = state.manifest
            readonly = self._report_readonly(current)
            draft = transform(self._report_view(current, findings=findings, readonly=readonly))
            # Compare with the original values, not the view a callback can edit
            # in place. Never acknowledge an edit the journal would discard.
            if (
                type(draft) is not ReportState
                or any(getattr(draft, name) != value for name, value in readonly.items())
                or (not findings and draft.findings != [])
            ):
                raise DFMError("manifest_invalid", "Invalid report update.")
            updated = replace(draft, revision=current.revision + 1)
            names = {"runs", "artifacts", "updated_at", "revision"}
            if findings:
                names.add("findings")
            changes = {key: getattr(updated, key) for key in names
                       if getattr(updated, key) != getattr(current, key)}
            owned = replace(current, **_copy_record(changes, {}))
            selected = set(changes) | {"project_id", "revision", "updated_at"}
            event = journal.encode(current.to_dict(fields=selected), owned.to_dict(fields=selected))
            self._commit_unlocked(state, owned, event, owned=True)
            return updated

    def update(
        self,
        transform: Callable[[ProjectManifest], ProjectManifest],
        expected_revision: int | None = None,
    ) -> ProjectManifest:
        with self._lock:
            with self._process_lock():
                state = self._write_state_unlocked(expected_revision)
                current = state.manifest
                # Transform a detached input; even in-place edits cannot change
                # the committed baseline needed by delta/recovery validation.
                updated = transform(_copy_record(current, {}))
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
                owned = replace(current, **{name: _copy_record(getattr(updated, name), {}) for name in changed})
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
                return _copy_record(updated, {})

    def update_run(
        self, run_id: str, transform: Callable[[RunRecord], RunRecord],
        expected_revision: int | None = None,
        *, progress_only: bool = False,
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
                # For stage-only updates both journal projections omit the same
                # immutable data. A listener receives detached artifact/reference
                # lists just as it does on the lightweight measurement path.
                before_run = (replace(run, plan_snapshot=None, artifacts=[], completed_fragment_refs=[])
                              if progress_only else run)
                selected = transform(deepcopy(before_run))
                if not isinstance(selected, RunRecord) or selected.run_id != run_id:
                    raise DFMError("manifest_invalid", "A Run update cannot change its identity.")
                after_run = deepcopy(selected)
                owned = after_run
                if progress_only:
                    if selected.plan_snapshot is not None or selected.artifacts or selected.completed_fragment_refs:
                        raise ValueError("A progress update cannot change execution inputs or outputs")
                    owned = replace(after_run, plan_snapshot=run.plan_snapshot, artifacts=run.artifacts,
                                    completed_fragment_refs=run.completed_fragment_refs)
                    selected = replace(selected, artifacts=list(run.artifacts),
                                       completed_fragment_refs=list(run.completed_fragment_refs))
                updated = replace(current,
                    runs=[owned if item.run_id == run_id else item for item in current.runs],
                    revision=current.revision + 1, updated_at=datetime.now(timezone.utc).isoformat())
                # A one-record delta has no order/remove operation, so replay
                # against the full collection preserves all other Runs/data.
                before = {"project_id": current.project_id, "revision": current.revision,
                    "updated_at": current.updated_at, "runs": [before_run.to_dict()]}
                after = {"project_id": current.project_id, "revision": updated.revision,
                    "updated_at": updated.updated_at, "runs": [after_run.to_dict()]}
                self._commit_unlocked(state, updated, journal.encode(before, after), owned=True)
                return selected

    def commit_measurement(self, run_id, *, now, delta=None, job_id=None, plan_id=None,
                           artifacts=(), completed_refs=(), findings=None, retired_ids=()):
        """Journal one transport delta or one publication, without copying the CAD tree.

        Later deltas can arrive while a previous publication is rendering.
        Merge them under the same lock as the plan check and keep the existing
        snapshot owned by the store. Only serialized changes enter the journal.
        """
        with self._lock, self._process_lock():
            state = _cached_owned(self.path, self._state_signature()) or self._load_state_unlocked()
            current = state.manifest
            require_saved_review(current)
            run = self._select_run(current, run_id)
            if run.status not in {RunStatus.QUEUED, RunStatus.RUNNING}:
                raise DFMError("run_cancelled", "An inactive Run cannot publish measurements.")
            if delta is None and run.plan_id != plan_id:
                return False
            changes = {}
            if delta is not None:
                previous = next((a for a in run.artifacts if a.relative_path == delta.relative_path
                                 or a.artifact_id == delta.artifact_id), None)
                if previous is not None:
                    if (previous.relative_path != delta.relative_path or previous.sha256 != delta.sha256
                            or previous.size_bytes != delta.size_bytes):
                        raise DFMError("artifact_identity_conflict", "A measurement delta changed after registration.")
                    return True
                # Do not change the progress base during a later RPC.
                selected = replace(run, artifacts=[*run.artifacts, deepcopy(delta)],
                                   heartbeat_at=now, external_job_id=job_id or run.external_job_id)
            else:
                # ArtifactRecord is frozen and contains only scalar fields.
                owned = list(artifacts)
                paths = {row.relative_path for row in owned}
                pending = [row for row in run.artifacts if row.kind == "geometric_batch"
                           and row.relative_path not in paths]
                selected = replace(run, artifacts=owned + pending,
                                   completed_fragment_refs=sorted(completed_refs), heartbeat_at=now)
                if findings is not None:
                    combined = {row.relative_path: row for row in current.artifacts}
                    combined.update((row.relative_path, row) for row in owned)
                    changes["artifacts"] = list(combined.values())
                    ids = {item.finding_id for item in findings}
                    changes["findings"] = [
                        replace(item, status="stale", validity_status="stale", stale_reason="plan_replaced")
                        if isinstance(item, GeometricFindingRecord) and item.finding_id in retired_ids else item
                        for item in current.findings if item.finding_id not in ids
                    ] + _copy_record(findings, {})
            updated = replace(current, **changes, updated_at=now, revision=current.revision + 1,
                              runs=[selected if item.run_id == run_id else item for item in current.runs])

            def projection(document, item):
                part = document.to_dict(fields={"revision", "project_id", "updated_at", *changes})
                # A registered transport batch only appends one new identity.
                # The v1 records operation applies to the full checkpoint list.
                # Project neither the prior files nor unchanged fragment refs.
                if delta is not None:
                    item = replace(item, artifacts=[] if item is run else [delta], completed_fragment_refs=[])
                part["runs"] = [replace(item, plan_snapshot=None).to_dict()]
                return part

            event = journal.encode(projection(current, run), projection(updated, selected))
            committed = self._commit_unlocked(state, updated, event, owned=True)
            previous_links = state.progress_links.get(run_id)
            if delta is not None and delta.kind == "geometric_batch" and previous_links is not None:
                committed.progress_links[run_id] = replace(previous_links, count=len(selected.artifacts), latest=delta)
            return True

    def _commit_unlocked(self, state: _CommittedState, updated: ProjectManifest,
                         event: bytes, *, owned: bool = False) -> _CommittedState:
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
        return committed

    def _read_committed_unlocked(self) -> _CommittedState:
        with _LOCKS_GUARD:
            _STATES.pop(self.path, None)
        return self._load_state_unlocked()
