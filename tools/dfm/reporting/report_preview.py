"""Local pre-PDF handoff. Neither markers nor previews are registered artifacts."""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import hmac
import json
import os
from pathlib import Path
import re

from ..contracts import ArtifactRecord
from ..errors import DFMError

MARKER = ".checked-preview.json"


def _invalid():
    return DFMError("report_preview_invalid", "预览与本次分析不符，请重新打开工作台。")


def _bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False).encode("ascii")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def html_sha256(stream) -> str:
    """Read the whole HTML from a freshly opened binary stream."""
    file_digest = getattr(hashlib, "file_digest", None)
    if file_digest is not None:
        return file_digest(stream, "sha256").hexdigest()
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(256 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _root(project, run_id, generation):
    if (not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", run_id)
            or not isinstance(generation, str) or not re.fullmatch("[0-9a-f]{32}", generation)):
        raise _invalid()
    directory = project.resolve() / "runs" / run_id / "artifacts" / "report_candidates" / generation
    if directory.resolve() != directory:
        raise _invalid()
    return directory


def _file(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_size <= 0:
        raise _invalid()
    return path


@dataclass(frozen=True)
class Preview:
    run_id: str
    generation: str
    kind: str
    input_sha256: str
    html_sha256: str
    plan_sha256: str

    def check(self, project: Path, source: ArtifactRecord, *, verify: bool) -> Path:
        if (self.kind not in ("fact", "ai") or source.run_id != self.run_id
                or source.sha256 != self.input_sha256
                or not all(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)
                           for value in (self.input_sha256, self.html_sha256, self.plan_sha256))):
            raise _invalid()
        directory = _root(project, self.run_id, self.generation)
        html = _file(directory / "report.html")
        plan = _file(directory / "page_plan.json")
        if verify:
            with html.open("rb") as stream:
                if html_sha256(stream) != self.html_sha256:
                    raise _invalid()
            raw = plan.read_bytes()
            if _digest(raw) != self.plan_sha256 or not json.loads(raw).get("pages"):
                raise _invalid()
        return html

    def response(self, project, source, state, *, verify):
        path = self.check(project, source, verify=verify)
        return dict(run_id=self.run_id, generation=self.generation, kind=self.kind,
                    state=state, html_path=str(path), html_sha256=self.html_sha256,
                    retryable=state == "failed")


def emit(project, output, source, kind, key, html, plan, resources, resource_kinds):
    # The key exists only on the private stdin channel. A file in the project
    # cannot grant preview capability merely by claiming a new HTML digest.
    if not html or output != _root(project, source.run_id, output.name):
        raise _invalid()
    seen = {output / "report.html", output / "report.pdf", output / "page_plan.json"}
    for row in resources:
        path = _file(Path(row["path"]))
        if (row["kind"] not in resource_kinds or not isinstance(row["media"], str)
                or path in seen or not path.is_relative_to(output)):
            raise _invalid()
        seen.add(path)
    preview = Preview(source.run_id, output.name, kind, source.sha256,
                      _digest(html), _digest(_file(plan).read_bytes()))
    record = vars(preview)
    seal = hmac.digest(bytes.fromhex(key), _bytes(record), "sha256").hex()
    tmp = output / (MARKER + ".tmp")
    with tmp.open("xb") as handle:
        handle.write(_bytes([record, seal]))
    os.replace(tmp, output / MARKER)


def receive(project, output, source, kind, key):
    marker = _file(_root(project, source.run_id, output.name) / MARKER)
    with marker.open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise _invalid()
    record, seal = json.loads(raw)
    if not hmac.compare_digest(hmac.digest(bytes.fromhex(key), _bytes(record), "sha256").hex(), seal):
        raise _invalid()
    row = Preview(**record)
    if row.kind != kind or row.generation != output.name:
        raise _invalid()
    row.check(project, source, verify=True)
    return row


def failed_preview(run):
    if (run.error or {}).get("code") not in ("report_export_failed", "report_fact_timeout"):
        return None
    try:
        preview = Preview(**run.error["details"]["preview"])
        return preview if preview.kind == "fact" and preview.run_id == run.run_id else None
    except (KeyError, TypeError):
        return None

# Only an explicit retry of an already audited fact preview needs a durable
# receipt. The open-ended capability map is readable by previous clients.
_RECOVERY = "report_preview_recovery_v1"


def unique_run(manifest, run_id):
    rows = [row for row in manifest.runs if row.run_id == run_id]
    if len(rows) != 1:
        raise _invalid()
    return rows[0]


def prior_preview(manifest, run, source):
    from ..contracts import RunStatus
    if run.status is RunStatus.FAILED:
        failed = failed_preview(run)
        if failed is not None:
            return failed if failed.input_sha256 == source.sha256 else None
        if (run.error or {}).get("code") not in {
            "runtime_submit_failed", "report_fact_failed", "report_fact_timeout",
            "report_generation_failed", "report_renderer_unavailable", "report_export_failed",
        }:
            return None
    elif run.status is not RunStatus.REPORTING:
        return None
    try:
        stored = manifest.capabilities[_RECOVERY][run.run_id]
        receipt = Preview(**stored["preview"])
        if (stored["project_id"] == manifest.project_id and stored["plan_id"] == run.plan_id
                and stored["source"] == source.to_dict() and receipt.kind == "fact"
                and receipt.run_id == run.run_id == source.run_id and receipt.input_sha256 == source.sha256):
            return receipt
    except (KeyError, TypeError, AttributeError):
        pass
    return None


def claim_with_receipt(manifest, project_id, run_id, source, preview, claim):
    from ..contracts import RunStatus, ensure_run_transition
    run = unique_run(manifest, run_id)
    if (manifest.project_id != project_id or run.status is not RunStatus.FAILED
            or prior_preview(manifest, run, source) != preview):
        raise _invalid()
    queued = replace(claim(run), progress_detail=None)
    ensure_run_transition(run.status, queued.status)
    saved = manifest.capabilities.get(_RECOVERY, {})
    if not isinstance(saved, dict):
        raise _invalid()
    binding = {"project_id": project_id, "source": source.to_dict(),
               "plan_id": run.plan_id, "preview": vars(preview).copy()}
    return replace(manifest, updated_at=queued.updated_at,
                   runs=[queued if item.run_id == run_id else item for item in manifest.runs],
                   capabilities={**manifest.capabilities, _RECOVERY: {**saved, run_id: binding}})


def clear_receipt(manifest, run_id):
    from ..contracts import RunStatus
    if unique_run(manifest, run_id).status not in (RunStatus.SUCCEEDED, RunStatus.CANCELLED):
        raise _invalid()
    capabilities = dict(manifest.capabilities)
    saved = dict(capabilities.pop(_RECOVERY, {}))
    if run_id not in saved:
        raise _invalid()
    del saved[run_id]
    if saved:
        capabilities[_RECOVERY] = saved
    return replace(manifest, capabilities=capabilities)
