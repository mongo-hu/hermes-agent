"""Build an immutable factual report in a bounded, project-owned subprocess.

This module does not write the project manifest. JobManager registers a fully
validated candidate and commits the final report in separate atomic updates.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import secrets
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from ..contracts import ArtifactRecord, RunRecord
from ..errors import DFMError
from .bounded_process import BoundedProcessCancelled, run_bounded
from .report_input import ValidatedReportInput, read_report_input, recheck_render_input
from . import report_preview


FACT_KINDS = {"html": "report_fact_html", "pdf": "report_fact_pdf", "page_plan": "dfm_report_pages"}
FALLBACK_KINDS = {status: {key: f"report_fact_{status}_{key}" for key in FACT_KINDS}
                  for status in ("failed", "timeout")}
RESOURCE_KINDS = frozenset({"report_evidence_image", "report_evidence_metadata", "report_fact_document",
                          "report_ai_content", *(kind for pair in FALLBACK_KINDS.values() for kind in pair.values())})
CANDIDATE_KINDS = frozenset({*FACT_KINDS.values(), *RESOURCE_KINDS})
SOURCE_FAILURE_CODES = frozenset({"report_input_invalid", "report_candidate_invalid", "artifact_invalid",
    "artifact_hash_mismatch", "report_evidence_invalid", "report_presentation_sources_invalid",
    "report_presentation_sources_missing", "report_projection_invalid", "report_version_unsupported"})
_MEDIA = {"html": "text/html", "pdf": "application/pdf", "page_plan": "application/json"}
_CHILD_BOOTSTRAP = """import contextlib,json,sys
r=json.load(sys.stdin)
# -I starts with the interpreter's own paths. Keep its standard library
# ahead of application dependencies, even when a launcher prepends helpers.
paths=r.pop('python_path')
site=next((i for i,p in enumerate(sys.path) if p.endswith(('site-packages','dist-packages'))),len(sys.path))
sys.path[site:site]=[p for p in paths if p not in sys.path]
# Optional geometry/PDF dependencies may print import diagnostics. Keep them
# out of the single JSON control message, without ignoring malformed output.
with contextlib.redirect_stdout(sys.stderr):
    try:
        from tools.dfm.reporting.fact_runtime import build_in_process
        result=build_in_process(r)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        result={'error': {'code': getattr(exc,'code','report_fact_failed')}}
print(json.dumps(result,ensure_ascii=True))
"""


def _renderer_paths() -> list[str]:
    """Retain explicit package roots, never the implicit launch directory."""
    root = Path(__file__).resolve().parents[3]
    cwd = Path.cwd().resolve()
    paths = [str(root)]
    for entry in sys.path:
        if entry and Path(entry).is_absolute() and Path(entry).resolve() not in (cwd, root):
            paths.append(entry)
    return paths


def input_identity(artifact: ArtifactRecord) -> str:
    return "report-input:" + artifact.sha256


def read_worker_support(configured: str, versions=()) -> tuple[set[str], set[str]] | None:
    """Read the paired public declaration without starting another geometry session."""
    from ..analyzers.occt import discover_geometry_executable
    from ..ontology.store import supported_operand_ids
    from ..runtime.process import geometry_capability_identity

    executable = discover_geometry_executable(configured)
    if not executable:
        return None
    folder = Path(executable).parent
    root = folder.parent if folder.name.lower() == "bin" else folder
    path = root / "share/dfm-geometry/schemas/geometry_capability_v1.json"
    try:
        declaration = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(declaration, dict) or declaration.get("contract_version") != "dfm.geometry/v2":
            return None
        identity = geometry_capability_identity(declaration)
        if any(version != identity for version in versions):
            return None
        kinds, items = declaration["feature_kinds"], declaration["geometrics"]
        if not isinstance(kinds, list) or not isinstance(items, list):
            return None
        measurements = supported_operand_ids({
            item["geometric_id"]: item for item in items if item["support_status"] == "supported"
        })
        if all(isinstance(value, str) and value for value in [*kinds, *measurements]):
            return set(kinds), measurements
    except (DFMError, KeyError, OSError, TypeError, ValueError):
        # No matching declaration is not evidence that the part has no structure.
        return None
    return None


def _report_support(plan, executable):
    """Use the run's sealed declaration. Only older plans need an installed companion."""
    entries = plan.report_metadata["discovery_sources"]["snapshots"]
    versions = {fragment.capability_version for fragment in plan.active_plan_fragments()}
    if not any("worker_support" in entry for entry in entries):
        legacy = read_worker_support(executable, versions) if versions else None
        return legacy if legacy and legacy[0] else None
    supports = [entry.get("worker_support") for entry in entries]
    first = supports[0]
    if not isinstance(first, dict) or any(item != first for item in supports):
        return None
    if not isinstance(first.get("identity"), str) or not first["identity"] or versions - {first["identity"]}:
        return None
    kinds, measurements = first.get("feature_kinds"), first.get("measurements")
    if (isinstance(kinds, list) and kinds and isinstance(measurements, list)
            and all(isinstance(item, str) and item for item in [*kinds, *measurements])):
        return set(kinds), set(measurements)
    return None


def _read_submission(output_dir, key, max_wait):
    """The bounded parent keeps draining both pipes while we wait for one response."""
    path = output_dir / ".interpretation"
    end = time.monotonic() + max_wait
    while time.monotonic() < end:
        if path.is_file():
            if path.resolve() != path:
                raise DFMError("report_candidate_invalid", "AI 解读文件位置无效。")
            with path.open("rb") as stream:
                # The signed length comes from the already validated submission,
                # not an independent size limit on existing AI content.
                length, seal = stream.read(8), stream.read(32)
                secret = bytes.fromhex(key)
                if len(length) != 8 or not hmac.compare_digest(
                        seal, hmac.digest(secret, length, "sha256")):
                    raise DFMError("report_candidate_invalid", "AI 解读长度无效。")
                size = int.from_bytes(length, "big")
                expected, data = stream.read(32), stream.read(size + 1)
            if len(data) != size or not hmac.compare_digest(expected, hmac.digest(secret, data, "sha256")):
                raise DFMError("report_candidate_invalid", "AI 解读来源不符。")
            return json.loads(data)
        time.sleep(0.05)
    raise DFMError("report_fact_timeout", "AI 解读等待时间已结束。")


def build_in_process(request: dict) -> dict:
    """Private worker entry; the parent supplies stdin only after Job assignment."""
    from .fact_document import project_fact_document
    from .fact_evidence import populate_fact_evidence
    from .fact_renderer import render_fact_document
    from .fact_interpretation import apply_interpretation

    project_dir = Path(request["project_dir"]).resolve()
    output_dir = Path(request["output_dir"]).resolve()
    artifact = ArtifactRecord.from_dict(request["input"])
    allowed = project_dir / "runs" / artifact.run_id / "artifacts" / "report_candidates"
    if not output_dir.is_relative_to(allowed.resolve()):
        raise DFMError("report_candidate_invalid", "Report candidates must belong to this Run.")
    progress_file_raw = request.get("progress_file")
    progress_file = Path(progress_file_raw).resolve() if progress_file_raw else None
    if progress_file is not None and not progress_file.is_relative_to(allowed.resolve()):
        progress_file = None

    def report_progress(stage: str, percent: int, detail: str = "") -> None:
        if progress_file is None:
            return
        try:
            progress_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = progress_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"stage": stage, "percent": int(percent), "detail": detail}), encoding="utf-8")
            tmp.replace(progress_file)
        except OSError:
            pass

    def _load_base_document(*, decode=True) -> dict:
        source = ArtifactRecord.from_dict(request["base_document"])
        path = (project_dir / source.relative_path).resolve()
        if (source.run_id != artifact.run_id or source.logical_id != input_identity(artifact)
                or source.kind != "report_fact_document" or not path.is_relative_to(allowed.resolve())):
            raise DFMError("report_candidate_invalid", "AI解读的事实来源不符。")
        raw = path.read_bytes()
        if len(raw) != source.size_bytes or hashlib.sha256(raw).hexdigest() != source.sha256:
            raise DFMError("report_candidate_invalid", "AI解读的事实来源已损坏。")
        return json.loads(raw) if decode else {}

    if request.get("validated_input") == artifact.sha256 and artifact.sha256:
        payload = recheck_render_input(
            project_dir, artifact,
            need_payload=not request.get("prepare_ai") and request.get("interpretation") is None and request.get("fallback_status") not in FALLBACK_KINDS,
        )
    else:
        payload = read_report_input(project_dir, artifact)
    output_dir.mkdir(parents=True, exist_ok=False)
    include_black_pdf = bool(request.get("include_black_pdf", False))
    fallback_status = request.get("fallback_status")
    def checked_preview(html_bytes, plan_path):
        try:
            report_preview.emit(project_dir, output_dir, artifact,
                "ai" if request.get("interpretation") is not None else "fact",
                request["preview_key"], html_bytes, plan_path, evidence_files, RESOURCE_KINDS)
        except (DFMError, OSError, ValueError, TypeError, KeyError):
            # Optional handoff failure never bypasses or invalidates final checks.
            return

    options = {"preview_callback": checked_preview} if request.get("preview_key") else {}
    if request.get("prepare_ai") or request.get("interpretation") is not None:
        from contextlib import nullcontext
        from .fact_renderer import prepare_interpretation

        base = _load_base_document()
        scope = prepare_interpretation(base, output_dir) if request.get("prepare_ai") else nullcontext()
        with scope as prepared:
            if prepared is not None:
                (output_dir / ".prepared").touch(exist_ok=False)
                request["interpretation"] = _read_submission(
                    output_dir, request["submission_key"], request["max_wait"])
                # Recheck both sealed sources after waiting. Only decoding and
                # initialization can move before the wait, never final ownership.
                recheck_render_input(project_dir, artifact, need_payload=False)
                _load_base_document(decode=False)
                options["prepared"] = prepared
            report_progress("report_finalizing", 99)
            document = apply_interpretation(base, status="generated", content=request["interpretation"])
            content_path = output_dir / "interpretation.json"
            content_path.write_text(json.dumps(request["interpretation"], ensure_ascii=False), encoding="utf-8")
            evidence_files = [{"path": str(content_path), "kind": "report_ai_content", "media": "application/json"}]
            rendered = render_fact_document(document, output_dir, include_black_pdf=include_black_pdf, **options)
    elif fallback_status in FALLBACK_KINDS:
        report_progress("report_finalizing", 99)
        document = apply_interpretation(_load_base_document(), status=fallback_status)
        evidence_files = []
        rendered = render_fact_document(document, output_dir, include_black_pdf=include_black_pdf)
    else:
        report_progress("report_projecting", 91)
        from ..contracts import PlanRecord
        plan = PlanRecord.from_dict(payload["plan_snapshot"])
        support = _report_support(plan, request.get("geometry_executable", ""))
        projection = project_fact_document(payload, worker_support=support)
        document, evidence_files = populate_fact_evidence(
            project_dir, payload, projection, output_dir, include_viewer=True,
            progress_callback=report_progress,
            on_detail=lambda pct, message: report_progress("report_evidence", pct, message),
        )
        document_path = output_dir / "report_document.json"
        document_path.write_text(json.dumps(document, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        evidence_files.append({"path": str(document_path), "kind": "report_fact_document", "media": "application/json"})
        rendered = render_fact_document(
            document, output_dir, include_black_pdf=include_black_pdf,
            progress_callback=report_progress, **options,
        )
        if request.get("pre_render_fallbacks"):
            for status, kinds in FALLBACK_KINDS.items():
                fallback = render_fact_document(
                    apply_interpretation(document, status=status),
                    output_dir / status,
                    include_black_pdf=include_black_pdf,
                )
                evidence_files.extend({"path": str(fallback[key]), "kind": kind, "media": _MEDIA[key]}
                                      for key, kind in kinds.items())
    return {**{key: str(rendered[key]) for key in FACT_KINDS}, "resources": evidence_files}


def _clear_handoff_files(output: Path, *, prepared: bool, preview: bool) -> None:
    """Only discard this private generation's transient messages."""
    names = (".interpretation", ".interpretation.tmp", ".prepared") if prepared else ()
    if preview:
        names += (report_preview.MARKER, report_preview.MARKER + ".tmp")
    for name in names:
        try:
            if output.resolve() != output.absolute():
                return
            (output / name).unlink(missing_ok=True)
        except (OSError, RuntimeError) as exc:
            # An occupied marker must not leave the interpretation behind.
            logging.getLogger(__name__).warning(
                "DFM temporary report message cleanup deferred (%s, %s)", name, type(exc).__name__)


def generate_fact_candidate(project_dir: Path, run: RunRecord, input_artifact: ArtifactRecord,
                            *, deadline: float, cancellation, ai_enabled: bool = False, geometry_executable: str = "",
                            interpretation: dict | None = None,
                            base_document: ArtifactRecord | None = None,
                            fallback_status: str | None = None,
                            validated: ValidatedReportInput | None = None,
                            on_progress=None, on_evidence_detail=None, on_preview=None, pending_ai=None) -> list[ArtifactRecord]:
    """Validate fixed inputs and build facts; no AI or mutable report state file."""
    if validated is None:
        read_report_input(project_dir, input_artifact, run=run)
    else:
        validated.recheck(project_dir, input_artifact, run)
    cancellation.raise_if_cancelled()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DFMError("report_fact_timeout", "事实报告构建超出运行时限。")
    output_dir = project_dir / "runs" / run.run_id / "artifacts" / "report_candidates" / uuid4().hex
    request = {"project_dir": str(project_dir.resolve()), "output_dir": str(output_dir.resolve()),
               "input": input_artifact.to_dict(), "python_path": _renderer_paths(), "ai_enabled": ai_enabled}
    request["validated_input"] = input_artifact.sha256
    # Private renderer process option only. Do not persist it in the report input or run.
    if geometry_executable:
        request["geometry_executable"] = geometry_executable
    if pending_ai is not None:
        if (not validated or not base_document or interpretation is not None
                or fallback_status is not None):
            raise ValueError("Only registered AI input can be prepared")
        request.update(prepare_ai=True, base_document=base_document.to_dict(),
                       submission_key=secrets.token_hex(32), max_wait=remaining)
    elif interpretation is not None:
        if base_document is None:
            raise DFMError("report_candidate_invalid", "AI解读缺少已登记的事实文档。")
        request.update(interpretation=interpretation, base_document=base_document.to_dict())
    elif fallback_status is not None:
        if fallback_status not in FALLBACK_KINDS or base_document is None:
            raise DFMError("report_candidate_invalid", "AI回退渲染缺少已登记的事实文档。")
        request.update(fallback_status=fallback_status, base_document=base_document.to_dict())
    progress_file = None
    run_kwargs = {}
    if on_progress is not None:
        progress_file = output_dir.parent / f".progress-{output_dir.name}.json"
        request["progress_file"] = str(progress_file.resolve())
        last_sent = [None]

        def _poll_progress() -> None:
            try:
                if not progress_file.is_file():
                    return
                data = json.loads(progress_file.read_text(encoding="utf-8"))
                stage = data.get("stage")
                percent = data.get("percent")
                detail = data.get("detail")
                if not isinstance(detail, str) or stage != "report_evidence" or on_evidence_detail is None:
                    detail = ""
                if isinstance(stage, str) and isinstance(percent, int) and (stage, percent, detail) != last_sent[0]:
                    last_sent[0] = (stage, percent, detail)
                    if detail:
                        on_evidence_detail(stage, percent, detail)
                    else:
                        on_progress(stage, percent)
            except (OSError, ValueError, TypeError):
                pass

        run_kwargs["on_tick"] = _poll_progress
    preview = None
    marker = output_dir / report_preview.MARKER
    if on_preview is not None and fallback_status is None:
        request["preview_key"] = secrets.token_hex(32)
        poll = run_kwargs.get("on_tick")
        attempted = False

        def poll_preview():
            nonlocal preview, attempted
            if poll is not None:
                poll()
            if attempted or not marker.is_file():
                return
            attempted = True
            try:
                row = report_preview.receive(project_dir, output_dir, input_artifact,
                    "ai" if interpretation is not None or pending_ai is not None else "fact", request["preview_key"])
                if on_preview(row):
                    preview = row
            except (DFMError, OSError, TypeError, ValueError, KeyError, AttributeError):
                pass  # The final candidate still requires independent validation.

        run_kwargs["on_tick"] = poll_preview

    def export_error():
        return DFMError("report_export_failed", "报告已可查看，PDF 生成失败，可重试。",
                        {"preview": vars(preview).copy()})

    preparation_error = None
    if pending_ai is not None:
        previous_tick = run_kwargs.get("on_tick")
        submitted = False

        def transfer():
            nonlocal submitted, preparation_error
            if previous_tick is not None:
                previous_tick()
            if submitted or preparation_error is not None:
                return
            try:
                ready = (output_dir / ".prepared").is_file()
                value = pending_ai(ready, None)
                if value is None:
                    return
                validated.recheck(project_dir, input_artifact, run)
                cancellation.raise_if_cancelled()
                if time.monotonic() >= deadline:
                    raise DFMError("report_fact_timeout", "AI 解读时间已结束。")
                if output_dir.resolve() != output_dir.absolute():
                    raise DFMError("report_candidate_invalid", "AI 解读目标无效。")
                data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
                secret = bytes.fromhex(request["submission_key"])
                length = len(data).to_bytes(8, "big")
                seal = hmac.digest(secret, length, "sha256") + hmac.digest(secret, data, "sha256")
                staged = output_dir / ".interpretation.tmp"
                with staged.open("xb") as stream:
                    stream.write(length + seal + data)

                def publish():
                    cancellation.raise_if_cancelled()
                    staged.replace(output_dir / ".interpretation")

                if pending_ai(True, publish) is not value:
                    raise DFMError("run_cancelled", "AI 解读提交已过期。")
                submitted = True
            except Exception as exc:
                preparation_error = exc

        # The initial sealed-source verification can be long. Recheck
        # ownership before spawning if a measurement started in the meantime.
        pending_ai(False, None)
        run_kwargs["on_tick"] = transfer

    # Waiting for stdin is deliberate: Windows Job membership is installed
    # before this worker can start font tools or any browser descendants.
    try:
        result = run_bounded([sys.executable, "-I", "-c", _CHILD_BOOTSTRAP],
                             input=json.dumps(request, ensure_ascii=True), timeout=remaining,
                             cancelled=lambda: cancellation.is_cancelled or preparation_error is not None,
                             **run_kwargs)
        if preparation_error is not None:
            raise preparation_error
    except subprocess.TimeoutExpired as exc:
        details = {"preview": vars(preview).copy()} if preview is not None else None
        raise DFMError("report_fact_timeout", "事实报告构建超出运行时限。", details) from exc
    except BoundedProcessCancelled as exc:
        if preparation_error is not None:
            raise preparation_error
        raise DFMError("run_cancelled", "事实报告构建已停止。") from exc
    except OSError as exc:
        raise DFMError("report_renderer_unavailable", "无法启动受控报告渲染进程。") from exc
    finally:
        _clear_handoff_files(output_dir, prepared=pending_ai is not None, preview=on_preview is not None)
        if progress_file is not None:
            try:
                progress_file.unlink(missing_ok=True)
            except OSError:
                pass
    if result.stderr or result.returncode:
        # Diagnostics stay in the engineering directory, never in the HTML.
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "render.stderr.log").write_text(result.stderr, encoding="utf-8")
    if result.returncode:
        if preview is not None:
            raise export_error()
        raise DFMError("report_fact_failed", "事实报告生成失败，工程诊断已保留。")
    try:
        files = json.loads(result.stdout)
        if isinstance(files, dict) and set(files) == {"error"}:
            code = files["error"].get("code")
            if code in SOURCE_FAILURE_CODES:
                raise DFMError(code, "报告固定来源校验失败；诊断保留在工程目录。")
            if preview is not None and code == "report_generation_failed":
                raise export_error()
            raise DFMError("report_fact_failed", "报告生成失败；工程诊断已保留。")
        if not isinstance(files, dict) or set(files) != {*FACT_KINDS, "resources"}:
            raise ValueError("Incomplete candidate")
        artifacts = []
        records = [{"path": files[key], "kind": kind, "media": _MEDIA[key], "role": key}
                   for key, kind in FACT_KINDS.items()]
        for resource in files["resources"]:
            if resource["kind"] not in RESOURCE_KINDS:
                raise ValueError("Unknown derived resource")
            records.append(resource)
        seen = set()
        for record in records:
            path = Path(record["path"]).resolve()
            kind, key = record["kind"], record.get("role")
            if (key == "pdf" and preview is not None and path == output_dir.resolve() / "report.pdf"
                    and not path.is_file()):
                raise export_error()
            if not path.is_relative_to(output_dir.resolve()) or not path.is_file():
                raise ValueError("Foreign candidate file")
            if path in seen:
                raise ValueError("Duplicate candidate path")
            seen.add(path)
            raw = path.read_bytes()
            if key == "pdf" and preview is not None and not raw.startswith(b"%PDF-"):
                raise export_error()
            if not raw:
                raise ValueError("Empty candidate file")
            if (key == "pdf" or kind.endswith("_pdf")) and not raw.startswith(b"%PDF-"):
                raise ValueError("Invalid PDF")
            if (key == "page_plan" or kind.endswith("_page_plan")) and not isinstance(json.loads(raw), dict):
                raise ValueError("Invalid page plan")
            artifacts.append(ArtifactRecord(
                "artifact_" + uuid4().hex, kind, path.relative_to(project_dir.resolve()).as_posix(), record["media"],
                datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                run_id=run.run_id, logical_id=input_identity(input_artifact),
                size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
            ))
        if preview is not None:
            expected = {"html": ("report.html", preview.html_sha256),
                        "page_plan": ("page_plan.json", preview.plan_sha256)}
            for role, (name, digest) in expected.items():
                artifact, = [item for item in artifacts if item.kind == FACT_KINDS[role]]
                if artifact.sha256 != digest or project_dir.resolve() / artifact.relative_path != output_dir.resolve() / name:
                    raise ValueError("Final report differs from checked preview")
        return artifacts
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise DFMError("report_candidate_invalid", "报告候选文件不完整或来源不符。") from exc


def choose_fact_fallback(candidates: list[ArtifactRecord], status: str) -> list[ArtifactRecord]:
    """Select a validated immutable HTML/PDF/page-plan triple, without rendering."""
    kinds = FALLBACK_KINDS.get(status)
    if kinds is None:
        return [row for row in candidates if row.kind in FACT_KINDS.values()]
    selected = []
    for key, kind in kinds.items():
        matching = [row for row in candidates if row.kind == kind]
        if len(matching) != 1:
            raise DFMError("report_candidate_invalid", "AI回退候选缺失或重复。")
        from dataclasses import replace
        selected.append(replace(matching[0], kind=FACT_KINDS[key]))
    return selected
