"""Real private Chromium rendering plus the existing Agent tool exchange."""
import json
import re
import time

from tests.tools.dfm.test_report_input import report_case, managed_case
from tests.tools.dfm.test_fact_interpretation import _running, _service, content
from tests.tools.dfm.test_fact_renderer import assert_pdf
from tools.dfm.contracts import RunStatus
from tools.dfm.reporting.fact_interpretation import STATUS_TEXT, PROVENANCE
from tools.dfm.reporting.fact_runtime import generate_fact_candidate


def test_real_fact_ai_fallback_rendering_and_service_commit(managed_case, monkeypatch):
    started = time.monotonic()
    failures = []
    def observed_builder(*args, **kwargs):
        try:
            return generate_fact_candidate(*args, **kwargs)
        except Exception as exc:
            failures.append({"code": getattr(exc, "code", type(exc).__name__), "message": str(exc),
                             "ai": kwargs.get("interpretation") is not None})
            raise
    manager, store, project, run_id, worker, token = _running(managed_case, monkeypatch,
        budget=180, builder=observed_builder, wait_ready=240)
    fact_seconds = time.monotonic() - started
    service = _service(manager)
    response = service._report_context(project, run_id)
    assert response["ready"] and response["remaining_seconds"] > 150
    assert service._render_html(project, run_id, content(response["interpretation_context"]))["accepted"]
    worker.join(180)
    assert not worker.is_alive()
    run = manager.status(project, run_id)
    assert run.status is RunStatus.SUCCEEDED, run.error
    final = next(row for row in run.artifacts if row.kind == "report_html")
    source = (store.project_dir / final.relative_path).read_text(encoding="utf-8")
    document = json.loads(re.search(r'<script[^>]*id="reportDocument"[^>]*>(.*?)</script>', source, re.S)[1])
    assert document["summary"]["ai"]["provenance"] == PROVENANCE, failures
    assert "请结合本类未通过问题复核壁厚" in document["categories"][0]["interpretation"]["text"]
    facts = next(row for row in run.artifacts if row.kind == "report_fact_html")
    original = (store.project_dir / facts.relative_path).read_text(encoding="utf-8")
    fact_doc = json.loads(re.search(r'<script[^>]*id="reportDocument"[^>]*>(.*?)</script>', original, re.S)[1])
    assert fact_doc["summary"]["ai"]["status"] == "not_enabled"
    pages = json.loads((store.project_dir / next(row for row in run.artifacts
        if row.kind == "dfm_report_pages" and row.relative_path.startswith(str(final.relative_path.rsplit('/',1)[0]))).relative_path).read_bytes())
    final_pdf = next(row for row in run.artifacts if row.kind == "report_pdf")
    assert PROVENANCE.replace(" ", "") in assert_pdf(store.project_dir / final_pdf.relative_path, len(pages["pages"])).replace(" ", "")
    # Lazy fallback optimization: unused failed/timeout PDFs are NOT pre-rendered when AI succeeds.
    assert not any(row.kind in ("report_fact_failed_pdf", "report_fact_timeout_pdf") for row in run.artifacts)
    (store.project_dir.parent / "ai-render-measurement.json").write_text(json.dumps({
        "fact_seconds": fact_seconds, "total_seconds": time.monotonic()-started,
        "ai_remaining_at_context": response["remaining_seconds"], "registered_status": run.status.value,
        "final_html": str(store.project_dir / final.relative_path),
        "fact_html": str(store.project_dir / facts.relative_path),
        "model_boundary": "deterministic test response via existing report_context/render_html; no network model call",
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def test_real_fact_ai_lazy_fallback_renders_truthful_failed_status(managed_case, monkeypatch):
    manager, store, project, run_id, worker, token = _running(
        managed_case, monkeypatch, budget=180, builder=generate_fact_candidate, wait_ready=240
    )
    response = manager.report_interpretation_context(project, run_id)
    assert response is not None
    assert manager.submit_report_interpretation(
        project, run_id, {"schema_version": "dfm-html-llm/v2", "status": "failed"}
    )
    worker.join(180)
    assert not worker.is_alive()
    run = manager.status(project, run_id)
    assert run.status is RunStatus.SUCCEEDED, run.error
    final_pdf = next(row for row in run.artifacts if row.kind == "report_pdf")
    final_html = next(row for row in run.artifacts if row.kind == "report_html")
    fallback_plan = next(
        row for row in run.artifacts
        if row.kind == "dfm_report_pages" and row.relative_path.startswith(final_html.relative_path.rsplit("/", 1)[0])
    )
    page_count = len(json.loads((store.project_dir / fallback_plan.relative_path).read_bytes())["pages"])
    assert_pdf(store.project_dir / final_pdf.relative_path, page_count)
    import fitz
    with fitz.open(store.project_dir / final_pdf.relative_path) as document:
        text = "".join(page.get_text() for page in document)
        assert STATUS_TEXT["failed"] in text.replace("\n", "").replace(" ", "")
        assert STATUS_TEXT["not_enabled"] not in text
        assert not any("/Subtype /Type3" in document.xref_object(index) for index in range(1, document.xref_length()))
