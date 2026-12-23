"""Shared analyzer protocol and cooperative cancellation primitive."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, FrozenSet, Protocol, Sequence, runtime_checkable

from ..contracts import ArtifactRecord, Capability, InputRecord, PlanRecord, WorkerEvent
from ..errors import DFMError

if TYPE_CHECKING:
    from ..runtime.process import MeasurementJob
    from .occt import GeometryRunBuffer


@dataclass(frozen=True)
class AnalyzerContext:
    project_id: str
    project_dir: Path
    input_mode: str | None
    inputs: Sequence[InputRecord]
    run_id: str = ""
    plan: PlanRecord | None = None
    event_sink: Callable[[WorkerEvent], None] | None = None
    completed_plan_fragment_refs: FrozenSet[str] = frozenset()
    # Internal transport selection only; never sent as a Worker task/Check ID.
    selected_plan_fragment_refs: FrozenSet[str] | None = None
    geometry_buffer: GeometryRunBuffer | None = None


class CancellationToken:
    def __init__(self, *, measurement_timeout_seconds: int | None = None) -> None:
        self._event = threading.Event()
        # A run keeps its token across batches and human review pauses.
        self.measurement_timeout_seconds = measurement_timeout_seconds
        self.measurement_elapsed_seconds = 0.0
        self._measurement_lock = threading.Lock()
        self._measuring = False
        self.measurement_cancelled = False
        self.measurement_job: MeasurementJob | None = None

    def begin_measurement(self, job: MeasurementJob) -> None:
        # Claim submission atomically with respect to an inter-batch stop.
        with self._measurement_lock:
            self.raise_if_cancelled()
            self._measuring = True
            self.measurement_job = job

    def end_batch(self) -> None:
        with self._measurement_lock:
            job = self.measurement_job
            if not self.measurement_cancelled:
                self.measurement_job = None
                return
        if job is not None:
            # Even on a broken pipe the executor owns the slot until confirmed.
            job.stopped.wait()
            with self._measurement_lock:
                self.measurement_job = None

    def finish_measurement(self) -> bool:
        with self._measurement_lock:
            self._measuring = False
            return self.measurement_cancelled

    def measurement_status(self, *, cancel: bool = False) -> str:
        with self._measurement_lock:
            job = self.measurement_job
            if self.measurement_cancelled:
                return "unconfirmed" if job and job.unconfirmed.is_set() else "cancelling"
            if not self._measuring or self.is_cancelled:
                return "inactive"
            if not cancel:
                return "measuring"
            self.measurement_cancelled = True
            self.cancel()
            if job is not None:
                job.watch_stop()
            return "cancelling"

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.is_cancelled:
            raise DFMError("run_cancelled", "The DFM run was cancelled.")


@runtime_checkable
class Analyzer(Protocol):
    key: str
    version: str
    supported_inputs: tuple[str, ...]

    def capability(self, context: AnalyzerContext) -> Capability: ...

    def run(
        self,
        context: AnalyzerContext,
        cancellation: CancellationToken,
    ) -> list[ArtifactRecord]: ...
