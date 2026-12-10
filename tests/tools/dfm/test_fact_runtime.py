"""The renderer child cannot register mutable, foreign, or incomplete files."""
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from tests.tools.dfm.test_report_input import report_case, managed_case
from tools.dfm.analyzers.base import CancellationToken
from tools.dfm.errors import DFMError
from tools.dfm.reporting import fact_runtime
from tools.dfm.reporting.bounded_process import BoundedProcessCancelled


def test_real_child_keeps_dependency_diagnostics_out_of_json_control_message(tmp_path):
    package = tmp_path / "tools" / "dfm" / "reporting"
    package.mkdir(parents=True)
    for directory in (package, package.parent, package.parent.parent):
        (directory / "__init__.py").write_text("print('dependency import diagnostic')\n")
    (package / "fact_runtime.py").write_text(
        "print('optional PDF import diagnostic')\n"
        "def build_in_process(request):\n"
        "    print('render progress diagnostic')\n"
        "    return {'unchanged_fact': request['fact']}\n"
    )
    result = fact_runtime.run_bounded([sys.executable, "-c", fact_runtime._CHILD_BOOTSTRAP],
        input=json.dumps({"python_path": [str(tmp_path)], "fact": 0}), timeout=15)
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"unchanged_fact": 0}
    assert "optional PDF import diagnostic" in result.stderr
    assert "render progress diagnostic" in result.stderr


def ready(case):
    manager, store, manifest, run, sources = case
    manager._complete_success(manifest.project_id, run.run_id, sources)
    run = manager.status(manifest.project_id, run.run_id)
    return manager.workspace.project_dir(manifest.project_id), run, manager._fixed_report_input(run)


def child_result(argv, *, input, timeout, cancelled, damage=None):
    assert timeout > 0 and not cancelled()
    request = json.loads(input)
    output = Path(request["output_dir"])
    output.mkdir(parents=True)
    files = {}
    for key, name, content in [("html","report.html",b"<html>fact</html>"),
                               ("pdf","report.pdf",b"%PDF-1.7\n"),
                               ("page_plan","pages.json",b'{"pages":[]}')]:
        path = output/name
        path.write_bytes(content)
        files[key] = str(path)
    evidence = output/"evidence.json"
    evidence.write_text('{"sources":[]}')
    files["resources"] = [{"path": str(evidence), "kind": "report_evidence_metadata", "media": "application/json"}]
    if damage == "foreign_path":
        path = output.parent.parent/"foreign.html"
        path.write_text("foreign")
        files["html"] = str(path)
    if damage == "duplicate": files["pdf"] = files["html"]
    if damage == "bad_pdf": Path(files["pdf"]).write_text("not a PDF")
    if damage == "missing": del files["page_plan"]
    if damage == "foreign_kind": files["resources"][0]["kind"] = "result_manifest"
    return subprocess.CompletedProcess(argv, 0, json.dumps(files), "")


def test_build_seals_derived_files_to_one_fixed_input_without_manifest_mutation(managed_case, monkeypatch):
    project, run, source = ready(managed_case)
    before = managed_case[1].load().to_dict()
    monkeypatch.setattr(fact_runtime, "run_bounded", child_result)
    artifacts = fact_runtime.generate_fact_candidate(project,run,source,deadline=time.monotonic()+20,cancellation=CancellationToken())
    assert len(artifacts) == 4
    assert all(row.sha256 and row.size_bytes > 0 and row.run_id == run.run_id
               and row.logical_id == fact_runtime.input_identity(source) for row in artifacts)
    assert managed_case[1].load().to_dict() == before


@pytest.mark.parametrize("damage", ["foreign_path", "duplicate", "bad_pdf", "missing", "foreign_kind"])
def test_invalid_child_output_is_rejected(managed_case, monkeypatch, damage):
    project,run,source = ready(managed_case)
    monkeypatch.setattr(fact_runtime,"run_bounded", lambda *a,**k: child_result(*a,**k,damage=damage))
    with pytest.raises(DFMError,match="不完整或来源不符"):
        fact_runtime.generate_fact_candidate(project,run,source,deadline=time.monotonic()+20,cancellation=CancellationToken())


@pytest.mark.parametrize("condition,code", [("timeout","report_fact_timeout"),("cancel","run_cancelled"),("startup","report_renderer_unavailable")])
def test_bounded_child_failures_keep_distinct_meanings(managed_case, monkeypatch, condition, code):
    project,run,source = ready(managed_case)
    def fail(*a,**k):
        if condition == "timeout": raise subprocess.TimeoutExpired(a[0],1)
        if condition == "cancel": raise BoundedProcessCancelled()
        raise OSError("test launch failure")
    monkeypatch.setattr(fact_runtime,"run_bounded",fail)
    with pytest.raises(DFMError) as error:
        fact_runtime.generate_fact_candidate(project,run,source,deadline=time.monotonic()+20,cancellation=CancellationToken())
    assert error.value.code == code


@pytest.mark.parametrize("code,expected", [("report_input_invalid", "report_input_invalid"),
    ("report_candidate_invalid", "report_candidate_invalid"), ("layout_invalid", "report_fact_failed")])
def test_child_source_errors_keep_integrity_distinct_from_optional_render_failure(managed_case, monkeypatch, code, expected):
    project, run, source = ready(managed_case)
    monkeypatch.setattr(fact_runtime, "run_bounded", lambda argv, **kwargs:
        subprocess.CompletedProcess(argv, 0, json.dumps({"error":{"code":code}}), "private diagnostic"))
    with pytest.raises(DFMError) as error:
        fact_runtime.generate_fact_candidate(project, run, source,
            deadline=time.monotonic()+20, cancellation=CancellationToken())
    assert error.value.code == expected
