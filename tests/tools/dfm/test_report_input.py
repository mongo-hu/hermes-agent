"""A v2 report seals all facts and rejects corrupted or mismatched sources."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil

import pytest

from tools.dfm.contracts import (
    ArtifactRecord, DiscoverySnapshotRecord, EffectiveRule, FeatureRecord,
    GeometricRequest, GeometricResultRecord, GeometricRuleBinding, InputRecord,
    PlanFragmentRecord, PlanRecord, ProjectManifest, RunRecord, RunStatus,
)
from tools.dfm.errors import DFMError
from tools.dfm.reporting.report_sources import discovery_snapshot_content_hash
from tools.dfm.report_catalog import REPORT_CATALOG_VERSION, freeze_report_metadata
from tools.dfm.reporting.report_input import materialize_report_input, read_report_input
from tools.dfm.reporting.report_sources import freeze_report_discovery_sources, validate_report_discovery_sources
from tools.dfm.reporting.presentation_sources import (
    freeze_report_presentation_sources, validate_report_presentation_sources,
)


NOW = "2026-11-25T00:00:00Z"


def _raw(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _artifact(root, kind, payload, *, relative=None, run_id="run.test"):
    relative = relative or f"runs/{run_id}/artifacts/{kind}.json"
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = _raw(payload)
    path.write_bytes(raw)
    return ArtifactRecord(f"artifact.{kind}", kind, relative, "application/json", NOW,
                          run_id=run_id, size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())


def _freeze_sources(manifest, run, *, parent_plan=None):
    plan = PlanRecord.from_dict(run.plan_snapshot)
    metadata = deepcopy(plan.report_metadata)
    metadata["discovery_sources"] = freeze_report_discovery_sources(manifest, plan, parent_plan=parent_plan)
    plan = replace(plan, report_metadata=metadata)
    metadata["presentation_sources"] = freeze_report_presentation_sources(manifest, plan, parent_plan=parent_plan)
    plan = replace(plan, report_metadata=metadata)
    run = replace(run, plan_snapshot=plan.to_dict())
    return replace(manifest, plans=[plan], runs=[run]), run


@pytest.fixture
def report_case(tmp_path):
    model = tmp_path / "inputs/model.step"
    model.parent.mkdir()
    model.write_bytes(b"ISO-10303-21; test model END-ISO-10303-21;")
    digest = hashlib.sha256(model.read_bytes()).hexdigest()
    source = {"snapshot_id": "snapshot.rules", "content_sha256": "a" * 64}
    catalog = {
        "contract_version": REPORT_CATALOG_VERSION, "source": source,
        "order_version": "test/v1", "category_order": ["RISK_THK", "RISK_EMPTY"],
        "categories": [{"category_id": key, "name": name} for key, name in
                       (("RISK_THK", "壁厚类风险"), ("RISK_EMPTY", "空类别"))],
        "checks": [{"check_id": "check.thickness", "name": "厚度",
                    "risk_category_ids": ["RISK_THK"], "feature_type_ids": [],
                    "rule_version_ids": ["rule.thickness"]}],
        "feature_types": [],
        "rules": [{"rule_version_id": "rule.thickness", "name": "厚度要求", "check_id": "check.thickness"}],
    }
    metadata = freeze_report_metadata(catalog, snapshot_id=source["snapshot_id"], snapshot_sha256=source["content_sha256"])
    metadata["display_name"] = json.loads((Path(__file__).parent / "fixtures/report_display_names.json").read_text(encoding="utf-8"))["short"]
    metadata["future_extension"] = {"retain": ["</script>", "中文\n备注"]}
    features = [FeatureRecord(f"feature.{index}", "feature.main_wall", [], 1.0, input_sha256=digest)
                for index in range(4)]
    requests = [GeometricRequest(item.feature_id, ["G_WALL_THK_MIN"]) for item in features]
    bindings = [GeometricRuleBinding(f"binding.{index}", "G_WALL_THK_MIN", "rule.thickness", ">=", "minimum",
                                    feature_refs=[item.feature_id], check_id="check.thickness")
                for index, item in enumerate(features)]
    fragment = PlanFragmentRecord("fragment.fixed", "snapshot.geometry", "discovery.fixed", "worker.test", "b" * 64,
                                  [], [item.binding_id for item in bindings], requests)
    plan = PlanRecord("plan.test", "step", ["occt_cpp"], "ready", NOW,
                      process="injection", scope_id="scope.test", scope_version="1",
                      ontology_snapshot_id=source["snapshot_id"], ontology_snapshot_sha256=source["content_sha256"],
                      input_ids=["input.model"], input_hashes={"input.model": digest},
                      rules={"rule.thickness": EffectiveRule(3, "mm", "ontology", "1")},
                      rule_bindings=bindings, plan_fragments=[fragment], discovery_snapshot_refs=["discovery.fixed"],
                      coverage_gaps=[{"check_id": "check.other", "reason": "unsupported_geometric"}],
                      report_metadata=metadata)
    run = RunRecord("run.test", "occt_cpp", "worker.test", RunStatus.RUNNING, NOW, NOW,
                    plan_id=plan.plan_id, plan_snapshot=plan.to_dict())
    results = [GeometricResultRecord(f"result.{index}", fragment.snapshot_id, features[index].feature_id,
                                     "G_WALL_THK_MIN", status, value, "mm", {}, {}, None,
                                     None if status == "ok" else "missing_or_inapplicable",
                                     {"plan_fragment_ref": fragment.fragment_id}, digest).to_dict()
               for index, (status, value) in enumerate((('ok', 4), ('ok', 2), ('missing_context', None), ('not_applicable', None)))]
    geometry = _artifact(tmp_path, "geometric_results", {"run_id": run.run_id, "input_sha256": digest, "results": results})
    evaluations = {
        "run_id": run.run_id, "input_sha256": digest, "process": plan.process,
        "scope_id": plan.scope_id, "scope_version": plan.scope_version,
        "measurement_artifact": geometry.relative_path,
        "evaluations": [{"evaluation_id": f"evaluation.{index}", "check_id": "check.thickness",
                         "rule_id": "rule.thickness", "rule_version": "1", "rule_hash": "c" * 64,
                         "geometric_id": "G_WALL_THK_MIN", "measurement_ids": [f"result.{index}"],
                         "outcome": outcome, "actual": results[index]["value"], "expected": 3,
                         "actual_unit": "mm", "feature_refs": [features[index].feature_id],
                         "criterion_results": [{"outcome": outcome, "operator": ">=", "threshold": 3}]
                         } for index, outcome in enumerate(("pass", "fail", "indeterminate", "not_applicable"))],
        "provenance": {f"evaluation.{index}": {"binding_id": binding.binding_id} for index, binding in enumerate(bindings)},
    }
    evaluated = _artifact(tmp_path, "evaluations", evaluations)
    result = _artifact(tmp_path, "result_manifest", {
        "contract_version": "hermes.dfm.result-manifest/v1", "run_id": run.run_id, "plan_id": plan.plan_id,
        "result_refs": [item["result_id"] for item in results], "mesh_refs": [], "evidence_refs": [],
        "coverage_gaps": plan.coverage_gaps, "pending_inputs": [],
    })
    discovery = DiscoverySnapshotRecord("discovery.fixed", NOW, plan.input_hashes, [],
                                         [item.feature_id for item in features], [], [], {}, "d" * 64,
                                         process=plan.process, worker_snapshot_id=fragment.snapshot_id)
    discovery = replace(discovery, content_sha256=discovery_snapshot_content_hash(discovery, features=features, regions=[]))
    inputs = [InputRecord("input.model", "step", "original.step", "inputs/model.step", model.stat().st_size, digest, NOW)]
    artifacts = [geometry, evaluated, result]
    manifest = ProjectManifest("project.test", "Project", NOW, NOW, inputs=inputs, plans=[plan],
                               runs=[run], discovery_snapshots=[discovery], features=features)
    manifest, run = _freeze_sources(manifest, run)
    return tmp_path, manifest, run, artifacts


@pytest.mark.parametrize("retain", [False, True])
@pytest.mark.parametrize("has_file_digest", [False, True])
def test_verified_source_streams_complete_bytes_and_supports_older_hashlib(
    tmp_path, monkeypatch, retain, has_file_digest
):
    from types import SimpleNamespace
    from tools.dfm.reporting import report_input as module

    raw = b"A" * (1024 * 1024) + b"tail"
    path = tmp_path / "source.bin"
    path.write_bytes(raw)
    record = SimpleNamespace(relative_path=path.name, size_bytes=len(raw),
                             sha256=hashlib.sha256(raw).hexdigest())
    calls = []
    library = SimpleNamespace(sha256=hashlib.sha256)

    def file_digest(stream, algorithm):
        calls.append((stream.tell(), algorithm))
        if hasattr(hashlib, "file_digest"):
            return hashlib.file_digest(stream, algorithm)
        return hashlib.new(algorithm, stream.read())

    if has_file_digest:
        library.file_digest = file_digest
    monkeypatch.setattr(module, "hashlib", library)
    verified = module._verified_bytes(tmp_path, record, retain=retain)
    assert verified == (raw if retain else b"")
    assert calls == ([(0, "sha256")] if has_file_digest and not retain else [])

    stamp = path.stat()
    path.write_bytes(raw[:-1] + b"X")
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with pytest.raises(DFMError) as exc:
        module._verified_bytes(tmp_path, record, retain=retain)
    assert exc.value.code == "report_input_invalid"


@pytest.mark.parametrize("changed", ["handle", "path", "registered_size"])
def test_digest_only_rejects_changed_identity_even_with_matching_bytes(tmp_path, monkeypatch, changed):
    from types import SimpleNamespace
    from tools.dfm.reporting import report_input as module

    raw = b"sealed"
    path = tmp_path / "source.bin"
    path.write_bytes(raw)
    record = SimpleNamespace(relative_path=path.name, size_bytes=len(raw) + int(changed == "registered_size"),
                             sha256=hashlib.sha256(raw).hexdigest())
    original = path.stat()
    other = SimpleNamespace(st_dev=original.st_dev, st_ino=original.st_ino + 1,
                            st_size=original.st_size, st_mtime_ns=original.st_mtime_ns)
    seen = []

    def fstat(fd):
        seen.append("handle")
        return other if changed == "handle" and len(seen) == 2 else original

    def stat():
        seen.append("path")
        return other if changed == "path" else original

    # Model identity changes without relying on replacing an open file on Windows.
    resolved = SimpleNamespace(open=path.open, stat=stat)
    monkeypatch.setattr(module, "_path", lambda *args: resolved)
    monkeypatch.setattr(module, "os", SimpleNamespace(fstat=fstat))
    with pytest.raises(DFMError) as exc:
        module._verified_bytes(tmp_path, record, retain=False)
    assert exc.value.code == "report_input_invalid"
    assert seen == ["handle", "handle", "path"]


def test_complete_facts_are_frozen_without_mutating_execution_or_manifest(report_case):
    root, manifest, run, sources = report_case
    before = manifest.to_dict()
    artifact = materialize_report_input(root, manifest, run, sources)
    payload = read_report_input(root, artifact, run=run)
    assert manifest.to_dict() == before
    assert payload["schema_version"] == "dfm-html-runtime/v2"
    assert payload["plan_snapshot"] == run.plan_snapshot
    assert payload["coverage_gaps"] == run.plan_snapshot["coverage_gaps"]
    assert [row["outcome"] for row in payload["evaluations"]["evaluations"]] == ["pass", "fail", "indeterminate", "not_applicable"]
    assert payload["evaluations"]["evaluations"][-1]["actual"] is None
    assert payload["geometric_results"]["results"][-1]["value"] is None
    assert payload["discovery"]["snapshots"][0]["snapshot"]["snapshot_id"] == "discovery.fixed"
    assert len(payload["discovery"]["snapshots"][0]["geometry_features"]) == 4
    assert payload["plan_snapshot"]["report_metadata"]["future_extension"] == {"retain": ["</script>", "中文\n备注"]}
    assert not any(row["kind"] == "report_json" for row in payload["sources"])


def test_deferred_image_records_and_result_manifest_are_valid_fixed_sources(report_case):
    root, manifest, run, sources = report_case
    digest = manifest.inputs[0].sha256
    geometry = _artifact(root, "evidence_geometry", {"schema_version": 3,
        "run_id": run.run_id, "input_sha256": digest, "failed_patches": [{
            "patch_id": "patch-1", "evaluation_id": "evaluation.1",
            "measurement_ids": ["result.1"], "coverage_mode": "failed_samples",
            "sample_refs": ["sample-1"], "geometry_refs": [], "triangle_refs": [],
        }]})
    records = _artifact(root, "evidence_records", {"schema_version": 3,
        "run_id": run.run_id, "input_sha256": digest, "records": [], "coverage": {
            "required_patch_count": 1, "covered_patch_count": 0, "coverage_ratio": 0.0,
            "covered_patch_ids": [], "uncovered_patch_ids": ["patch-1"],
            "required_sample_count": 1, "covered_sample_count": 0,
            "uncovered_sample_refs": ["sample-1"],
        }})
    old_result = next(item for item in sources if item.kind == "result_manifest")
    result_doc = json.loads((root / old_result.relative_path).read_bytes())
    result_doc["evidence_refs"] = [geometry.artifact_id, records.artifact_id]
    result = _artifact(root, "result_manifest", result_doc)
    selected = [item for item in sources if item.kind != "result_manifest"] + [result, geometry, records]
    artifact = materialize_report_input(root, manifest, run, selected)
    payload = read_report_input(root, artifact, run=run)
    assert payload["result_manifest"]["evidence_refs"] == result_doc["evidence_refs"]
    assert {item["kind"] for item in payload["sources"]} >= {"evidence_geometry", "evidence_records"}
    assert not any(item["kind"] == "evidence_image" for item in payload["sources"])


def test_retry_reuses_number_and_bytes_before_and_after_registration(report_case):
    root, manifest, run, sources = report_case
    original = materialize_report_input(root, manifest, run, sources)
    path = root / original.relative_path
    before, stamp = path.read_bytes(), path.stat().st_mtime_ns
    assert materialize_report_input(root, manifest, run, list(reversed(sources))) == original
    registered_run = replace(run, artifacts=[*sources, original], status=RunStatus.REPORTING)
    registered = replace(manifest, runs=[registered_run], artifacts=[*sources, original])
    assert materialize_report_input(root, registered, registered_run) == original
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == stamp


def test_concurrent_candidates_share_one_public_number(report_case):
    root, manifest, run, sources = report_case
    with ThreadPoolExecutor(max_workers=4) as executor:
        candidates = list(executor.map(lambda _: materialize_report_input(root, manifest, run, sources), range(8)))
    assert len({item.sha256 for item in candidates}) == 1
    assert len({read_report_input(root, item)["report_id"] for item in candidates}) == 1
    assert list((root / "runs/run.test/artifacts").glob(".*.tmp")) == []


@pytest.mark.parametrize("defect", ["run", "path_run", "escape", "absolute", "hash", "size", "unsealed", "missing"])
def test_rejects_mismatched_source_descriptor_without_writing_input(report_case, defect):
    root, manifest, run, sources = report_case
    bad = sources[0]
    changes = {
        "run": {"run_id": "run.other"}, "path_run": {"relative_path": "runs/run.other/artifacts/geometric_results.json"},
        "escape": {"relative_path": "../geometric_results.json"}, "absolute": {"relative_path": "C:/fake.json"},
        "hash": {"sha256": "f" * 64}, "size": {"size_bytes": bad.size_bytes + 1},
        "unsealed": {"sha256": "", "size_bytes": 0}, "missing": {"relative_path": "runs/run.test/artifacts/missing.json"},
    }
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, [replace(bad, **changes[defect]), *sources[1:]])
    assert not (root / "runs/run.test/artifacts/report_input.json").exists()


@pytest.mark.parametrize("defect", ["run", "plan", "snapshot", "discovery", "input", "category"])
def test_rejects_foreign_fixed_identity(report_case, defect):
    root, manifest, run, sources = report_case
    if defect == "run":
        run = replace(run, run_id="run.other")
    elif defect == "plan":
        run = replace(run, plan_id="plan.other")
    elif defect == "snapshot":
        frozen = deepcopy(run.plan_snapshot)
        frozen["ontology_snapshot_sha256"] = "0" * 64
        run = replace(run, plan_snapshot=frozen)
    elif defect == "discovery":
        frozen = deepcopy(run.plan_snapshot)
        frozen["report_metadata"]["discovery_sources"]["snapshots"] = []
        run = replace(run, plan_snapshot=frozen)
    elif defect == "input":
        manifest = replace(manifest, inputs=[replace(manifest.inputs[0], sha256="0" * 64)])
    else:
        frozen = deepcopy(run.plan_snapshot)
        frozen["report_metadata"]["report_catalog"]["categories"] = []
        run = replace(run, plan_snapshot=frozen)
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, sources)


@pytest.mark.parametrize("kind,field,value", [
    ("evaluations", "run_id", "run.other"), ("evaluations", "input_sha256", "0" * 64),
    ("evaluations", "measurement_artifact", "runs/run.other/artifacts/geometric_results.json"),
    ("evaluations", "scope_version", "different"), ("result_manifest", "plan_id", "other"),
    ("result_manifest", "coverage_gaps", []), ("result_manifest", "result_refs", ["result.1"]),
    ("result_manifest", "evidence_refs", ["foreign"]),
])
def test_content_identity_is_checked_even_with_valid_hashes(report_case, kind, field, value):
    root, manifest, run, sources = report_case
    selected = next(item for item in sources if item.kind == kind)
    payload = json.loads((root / selected.relative_path).read_text(encoding="utf-8"))
    payload[field] = value
    replacement = _artifact(root, kind, payload)
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, [replacement if item.kind == kind else item for item in sources])


@pytest.mark.parametrize("defect", ["duplicate", "unresolved_result", "wrong_rule", "wrong_outcome", "missing_provenance"])
def test_evaluation_links_and_uniqueness_are_not_inferred_or_repaired(report_case, defect):
    root, manifest, run, sources = report_case
    selected = next(item for item in sources if item.kind == "evaluations")
    payload = json.loads((root / selected.relative_path).read_text(encoding="utf-8"))
    if defect == "duplicate":
        payload["evaluations"].append(deepcopy(payload["evaluations"][0]))
    elif defect == "unresolved_result":
        payload["evaluations"][0]["measurement_ids"] = ["result.missing"]
    elif defect == "wrong_rule":
        payload["evaluations"][0]["rule_id"] = "other-rule"
    elif defect == "wrong_outcome":
        payload["evaluations"][0]["outcome"] = "approved"
    else:
        payload["provenance"].pop("evaluation.0")
    replacement = _artifact(root, "evaluations", payload)
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, [replacement if item.kind == "evaluations" else item for item in sources])


def test_existing_input_is_never_replaced_when_sources_change(report_case):
    root, manifest, run, sources = report_case
    artifact = materialize_report_input(root, manifest, run, sources)
    before = (root / artifact.relative_path).read_bytes()
    selected = next(item for item in sources if item.kind == "evaluations")
    changed = json.loads((root / selected.relative_path).read_text(encoding="utf-8"))
    changed["evaluations"][0]["actual"] = 9
    replacement = _artifact(root, "evaluations", changed)
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, [replacement if item.kind == "evaluations" else item for item in sources])
    assert (root / artifact.relative_path).read_bytes() == before


@pytest.mark.parametrize("registered", [False, True])
def test_corrupt_existing_input_is_not_silently_regenerated(report_case, registered):
    root, manifest, run, sources = report_case
    artifact = materialize_report_input(root, manifest, run, sources)
    path = root / artifact.relative_path
    raw = path.read_bytes().replace(b'"pass"', b'"fail"', 1)
    path.write_bytes(raw)
    if registered:
        manifest = replace(manifest, artifacts=[artifact])
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, sources)
    assert path.read_bytes() == raw


def test_missing_registered_input_is_not_reassigned_a_number(report_case):
    root, manifest, run, sources = report_case
    artifact = materialize_report_input(root, manifest, run, sources)
    (root / artifact.relative_path).unlink()
    with pytest.raises(DFMError):
        materialize_report_input(root, replace(manifest, artifacts=[artifact]), run, sources)


def test_registered_source_is_rehashed_even_if_size_and_mtime_are_restored(report_case):
    root, manifest, run, sources = report_case
    artifact = materialize_report_input(root, manifest, run, sources)
    selected = next(item for item in sources if item.kind == "evaluations")
    path = root / selected.relative_path
    stamp = path.stat()
    path.write_bytes(path.read_bytes().replace(b'"pass"', b'"fail"', 1))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with pytest.raises(DFMError):
        read_report_input(root, artifact, run=run)


def test_legacy_plan_does_not_get_upgraded_by_input_builder(report_case):
    root, manifest, run, sources = report_case
    frozen = deepcopy(run.plan_snapshot)
    frozen.pop("report_metadata")
    legacy = replace(run, plan_snapshot=frozen)
    with pytest.raises(DFMError):
        materialize_report_input(root, replace(manifest, runs=[legacy]), legacy, sources)


def test_display_name_and_full_metadata_are_taken_from_run_not_mutable_project_plan(report_case):
    root, manifest, run, sources = report_case
    updated = replace(manifest.plans[0], report_metadata={"future": "not adopted"})
    artifact = materialize_report_input(root, replace(manifest, plans=[updated]), run, sources)
    assert read_report_input(root, artifact)["plan_snapshot"]["report_metadata"] == run.plan_snapshot["report_metadata"]


@pytest.fixture
def managed_case(report_case):
    from tools.dfm.analyzers.registry import AnalyzerRegistry
    from tools.dfm.config import DFMConfig
    from tools.dfm.project.manifest import ManifestStore
    from tools.dfm.project.workspace import DFMWorkspace
    from tools.dfm.report_catalog import require_report_support
    from tools.dfm.runtime.jobs import JobManager

    # This client exercises the real store transaction, not a fake store.
    class V2Manager(JobManager):
        @staticmethod
        def require_report_support(run):
            require_report_support(PlanRecord.from_dict(run.plan_snapshot))

    root, manifest, run, sources = report_case
    workspace = DFMWorkspace(root / "isolated-workspace")
    created = workspace.create_project("Report transaction test")
    project_dir = workspace.project_dir(created.project_id)
    for child in ("inputs", "runs"):
        shutil.copytree(root / child, project_dir / child, dirs_exist_ok=True)
    manifest = replace(manifest, project_id=created.project_id)
    store = ManifestStore(project_dir)
    store.save(manifest)
    manager = V2Manager(workspace, AnalyzerRegistry(), DFMConfig(report_ai_enabled=False), reconcile=False)
    try:
        yield manager, store, manifest, run, sources
    finally:
        manager.shutdown()


def test_complete_success_registers_input_and_reporting_in_one_manifest_commit(managed_case):
    manager, store, manifest, run, sources = managed_case
    manager._complete_success(manifest.project_id, run.run_id, sources)
    saved = store.load()
    completed = saved.runs[0]
    assert saved.revision == manifest.revision + 1
    assert completed.status is RunStatus.REPORTING
    assert completed.stage == "report_queued"
    selected = [item for item in saved.artifacts if item.kind == "dfm_report_input"]
    assert len(selected) == 1
    assert selected[0] in completed.artifacts
    payload = read_report_input(store.project_dir, selected[0], run=completed)
    assert len(payload["evaluations"]["evaluations"]) == 4


@pytest.mark.parametrize("race", ["cancel", "plan_change", "review_change"])
def test_complete_success_does_not_register_input_after_concurrent_change(managed_case, monkeypatch, race):
    import tools.dfm.runtime.jobs as jobs

    manager, store, manifest, run, sources = managed_case
    original = jobs.materialize_report_input

    def seal_then_change(*args, **kwargs):
        candidate = original(*args, **kwargs)

        def change(current):
            current_run = current.runs[0]
            if race == "cancel":
                current_run = replace(current_run, status=RunStatus.CANCELLED)
            elif race == "plan_change":
                frozen = deepcopy(current_run.plan_snapshot)
                frozen["report_metadata"]["future_extension"]["new"] = "changed"
                current_run = replace(current_run, plan_snapshot=frozen)
            else:
                return replace(current, geometry_edits=[{"status": "pending"}])
            return replace(current, runs=[current_run])

        store.update(change)
        return candidate

    monkeypatch.setattr(jobs, "materialize_report_input", seal_then_change)
    with pytest.raises(DFMError) as error:
        manager._complete_success(manifest.project_id, run.run_id, sources)
    assert error.value.code == "manifest_conflict"
    saved = store.load()
    assert not any(item.kind == "dfm_report_input" for item in saved.artifacts)
    assert not any(item.kind == "dfm_report_input" for item in saved.runs[0].artifacts)
    assert saved.runs[0].status is (RunStatus.CANCELLED if race == "cancel" else RunStatus.RUNNING)
    assert (store.project_dir / "runs/run.test/artifacts/report_input.json").is_file()


def test_manifest_commit_failure_keeps_input_and_retry_reuses_public_number(managed_case, monkeypatch):
    import tools.dfm.project.manifest as storage
    from tools.dfm.errors import ManifestCommitError

    manager, store, manifest, run, sources = managed_case
    append = storage.journal.append

    def fail_append(*args, **kwargs):
        raise OSError("temporary test storage failure")

    monkeypatch.setattr(storage.journal, "append", fail_append)
    with pytest.raises(ManifestCommitError):
        manager._complete_success(manifest.project_id, run.run_id, sources)
    candidate = store.project_dir / "runs/run.test/artifacts/report_input.json"
    before = candidate.read_bytes()
    assert store.load().to_dict() == manifest.to_dict()
    monkeypatch.setattr(storage.journal, "append", append)
    manager._complete_success(manifest.project_id, run.run_id, sources)
    saved = store.load()
    registered = next(item for item in saved.artifacts if item.kind == "dfm_report_input")
    assert candidate.read_bytes() == before
    assert read_report_input(store.project_dir, registered)["report_id"] == json.loads(before)["report_id"]


def test_c0_configuration_refuses_before_input_or_manifest_changes(managed_case, monkeypatch):
    from tools.dfm.runtime.jobs import JobManager

    manager, store, manifest, run, sources = managed_case
    # The current runtime supports v2; C0 remains the explicit rollback mode.
    monkeypatch.setattr(JobManager, "SUPPORTED_REPORT_FORMATS", ())
    manager.require_report_support = JobManager.require_report_support
    with pytest.raises(DFMError) as error:
        manager._complete_success(manifest.project_id, run.run_id, sources)
    assert error.value.code == "report_version_unsupported"
    assert store.load().to_dict() == manifest.to_dict()
    assert not (store.project_dir / "runs/run.test/artifacts/report_input.json").exists()


@pytest.mark.parametrize("defect", ["missing", "filename", "font_hash", "font_size", "tokens"])
def test_frozen_display_name_must_have_passed_the_actual_layout_validation(report_case, defect):
    root, manifest, run, sources = report_case
    frozen = deepcopy(run.plan_snapshot)
    name = frozen["report_metadata"]["display_name"]
    if defect == "missing":
        frozen["report_metadata"].pop("display_name")
    elif defect == "filename":
        name["text"] = "model.step"
    elif defect == "font_hash":
        name["font_sha256"] = "0" * 64
    elif defect == "font_size":
        name["font_size"] = 24
    else:
        name["tokens"] = ["different text"]
    run = replace(run, plan_snapshot=frozen)
    with pytest.raises(DFMError):
        materialize_report_input(root, replace(manifest, runs=[run]), run, sources)


def test_recovered_live_worker_handle_is_preserved_with_fixed_logical_plan(report_case):
    root, manifest, run, sources = report_case
    selected = next(item for item in sources if item.kind == "geometric_results")
    geometry = json.loads((root / selected.relative_path).read_text(encoding="utf-8"))
    for row in geometry["results"]:
        row["snapshot_id"] = "snapshot.live.after.restart"
    replacement = _artifact(root, "geometric_results", geometry)
    artifact = materialize_report_input(root, manifest, run,
                                        [replacement if item.kind == "geometric_results" else item for item in sources])
    payload = read_report_input(root, artifact)
    assert payload["plan_snapshot"]["plan_fragments"][0]["snapshot_id"] == "snapshot.geometry"
    assert payload["geometric_results"]["results"][0]["snapshot_id"] == "snapshot.live.after.restart"


@pytest.mark.parametrize("defect", ["fragment", "feature", "geometric", "context"])
def test_worker_recovery_does_not_allow_foreign_fragment_or_request(report_case, defect):
    root, manifest, run, sources = report_case
    selected = next(item for item in sources if item.kind == "geometric_results")
    geometry = json.loads((root / selected.relative_path).read_text(encoding="utf-8"))
    row = geometry["results"][0]
    if defect == "fragment":
        row["provenance"]["plan_fragment_ref"] = "foreign"
    elif defect == "feature":
        row["feature_id"] = "foreign"
    elif defect == "geometric":
        row["geometric_id"] = "G_FOREIGN"
    else:
        row["context"] = {"forming_scope_id": "foreign"}
    replacement = _artifact(root, "geometric_results", geometry)
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run,
                                  [replacement if item.kind == "geometric_results" else item for item in sources])


@pytest.mark.parametrize("from_discovery", [False, True, "reregistered"])
def test_shared_meshes_require_matching_pinned_manifest_and_remain_immutable(report_case, from_discovery):
    root, manifest, run, sources = report_case
    digest = manifest.inputs[0].sha256
    scene = _artifact(root, "render_scene", {
        "schema_version": 2, "input_sha256": digest, "scene_id": "scene.fixed",
        "render_mesh_snapshot": {"render_mesh_snapshot_id": "mesh.fixed", "input_sha256": digest},
    }, relative="artifacts/geometry_sessions/model/render_scene.json")
    topology = _artifact(root, "topology_map", {
        "schema_version": 2, "input_sha256": digest, "map_id": "map.fixed",
        "topology_snapshot": {"topology_snapshot_id": "topology.fixed", "input_sha256": digest},
        "render_mesh_snapshot_ref": "mesh.fixed",
    }, relative="artifacts/geometry_sessions/model/topology_map.json")
    selected = next(item for item in sources if item.kind == "result_manifest")
    result = json.loads((root / selected.relative_path).read_text(encoding="utf-8"))
    result.update(mesh_refs=[scene.artifact_id, topology.artifact_id], render_mesh_snapshot_id="mesh.fixed", topology_snapshot_id="topology.fixed")
    replacement = _artifact(root, "result_manifest", result)
    sources = [replacement if item.kind == "result_manifest" else item for item in sources]
    if from_discovery:
        registered = [replace(item, run_id="discovery.run", created_at="2026-11-24T00:00:00Z") for item in (scene, topology)]
        manifest = replace(manifest, artifacts=registered,
                           discovery_snapshots=[replace(manifest.discovery_snapshots[0], artifact_refs=[item.artifact_id for item in registered])])
        manifest, run = _freeze_sources(manifest, run)
        if from_discovery == "reregistered":
            scene = replace(scene, artifact_id="scene.mesh.fixed", logical_id="scene.mesh.fixed")
            topology = replace(topology, artifact_id="topology.map.fixed", logical_id="topology.map.fixed")
            manifest = replace(manifest, artifacts=[scene, topology])
            result["mesh_refs"] = [scene.artifact_id, topology.artifact_id]
            replacement = _artifact(root, "result_manifest", result)
            sources = [replacement if item.kind == "result_manifest" else item for item in sources]
    artifact = materialize_report_input(root, manifest, run, [*sources, scene, topology])
    payload = read_report_input(root, artifact)
    assert payload["result_manifest"]["render_mesh_snapshot_id"] == "mesh.fixed"
    assert {item["artifact_id"] for item in payload["sources"]} >= {scene.artifact_id, topology.artifact_id}
    # The published resource is never copied or rewritten by report sealing.
    assert hashlib.sha256((root / scene.relative_path).read_bytes()).hexdigest() == scene.sha256
    assert len({item["relative_path"] for item in payload["sources"]}) == len(payload["sources"])
    assert materialize_report_input(root, manifest, run, [*sources, scene, topology]) == artifact


@pytest.fixture
def shared_preflight_alias_case(report_case):
    root, manifest, run, sources = report_case
    fixed = replace(_artifact(root, "preflight", {"schema_version": 2, "input_sha256": manifest.inputs[0].sha256},
                              relative="artifacts/geometry_sessions/model/preflight.json"),
                    artifact_id="artifact.geometry.preflight", run_id="")
    manifest = replace(manifest, artifacts=[fixed], discovery_snapshots=[
        replace(manifest.discovery_snapshots[0], artifact_refs=[fixed.artifact_id])])
    manifest, run = _freeze_sources(manifest, run)
    alias = replace(fixed, artifact_id="artifact.run.preflight", logical_id="artifact.run.preflight",
                    run_id=run.run_id, created_at="2026-11-26T02:31:33Z")
    return root, replace(manifest, artifacts=[alias]), run, sources, fixed, alias


def test_shared_preflight_registration_alias_keeps_original_discovery_and_reuses_input(shared_preflight_alias_case):
    root, manifest, run, sources, fixed, alias = shared_preflight_alias_case
    before = deepcopy(run.plan_snapshot)
    artifact = materialize_report_input(root, manifest, run, [*sources, alias])
    payload = read_report_input(root, artifact, run=run)
    assert payload["discovery"]["artifacts"] == [fixed.to_dict()]
    assert next(row for row in payload["sources"] if row["kind"] == "preflight") == alias.to_dict()
    assert run.plan_snapshot == before
    assert materialize_report_input(root, manifest, run, [*sources, alias]) == artifact


@pytest.mark.parametrize("defect", ["removed", "path", "kind", "media", "size", "sha", "ambiguous", "candidate", "bytes"])
def test_shared_alias_requires_unique_registration_and_identical_verified_file(shared_preflight_alias_case, defect):
    root, manifest, run, sources, fixed, alias = shared_preflight_alias_case
    changes = {"path": {"relative_path": "runs/foreign/artifacts/preflight.json"},
               "kind": {"kind": "evidence_image"}, "media": {"media_type": "text/plain"},
               "size": {"size_bytes": alias.size_bytes + 1}, "sha": {"sha256": "0" * 64}}
    if defect in changes:
        manifest = replace(manifest, artifacts=[replace(alias, **changes[defect])])
    elif defect == "removed":
        manifest = replace(manifest, artifacts=[])
    elif defect == "ambiguous":
        manifest = replace(manifest, artifacts=[alias, replace(alias, artifact_id="second.alias")])
    elif defect == "candidate":
        alias = replace(alias, artifact_id=fixed.artifact_id, sha256="0" * 64)
    else:
        (root / fixed.relative_path).write_text("{}", encoding="utf-8")
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, [*sources, alias])


@pytest.mark.parametrize("history", ["plan", "run", "both"])
def test_new_independent_plan_reuses_verified_original_discovery_after_reregistration(shared_preflight_alias_case, history):
    root, manifest, previous_run, sources, fixed, alias = shared_preflight_alias_case
    previous_plan = PlanRecord.from_dict(previous_run.plan_snapshot)
    old_metadata = deepcopy(previous_plan.report_metadata)
    old_metadata["discovery_sources"]["artifacts"][0]["future_nested"] = {"keep": [1, "原来源"]}
    previous_plan = replace(previous_plan, report_metadata=old_metadata)
    previous_run = replace(previous_run, status=RunStatus.FAILED, plan_snapshot=previous_plan.to_dict())
    manifest = replace(manifest, plans=[previous_plan] if history != "run" else [],
                       runs=[previous_run] if history != "plan" else [])
    before = deepcopy(manifest.to_dict())
    new_metadata = deepcopy(previous_plan.report_metadata)
    new_metadata.pop("discovery_sources")
    new_metadata.pop("presentation_sources")
    plan = replace(previous_plan, plan_id="plan.new", report_metadata=new_metadata)
    new_metadata["discovery_sources"] = freeze_report_discovery_sources(manifest, plan)
    plan = replace(plan, report_metadata=new_metadata)
    new_metadata["presentation_sources"] = freeze_report_presentation_sources(manifest, plan)
    plan = replace(plan, report_metadata=new_metadata)
    assert new_metadata["discovery_sources"]["artifacts"] == old_metadata["discovery_sources"]["artifacts"]
    assert manifest.to_dict() == before
    run = replace(previous_run, run_id="run.new", plan_id=plan.plan_id, plan_snapshot=plan.to_dict(), status=RunStatus.RUNNING)
    live = replace(manifest, plans=[*manifest.plans, plan], runs=[*manifest.runs, run])
    final = []
    for source in sources:
        document = json.loads((root / source.relative_path).read_bytes())
        document["run_id"] = run.run_id
        if source.kind == "result_manifest":
            document["plan_id"] = plan.plan_id
        if source.kind == "evaluations":
            document["measurement_artifact"] = f"runs/{run.run_id}/artifacts/geometric_results.json"
        final.append(_artifact(root, source.kind, document, run_id=run.run_id))
    candidate = materialize_report_input(root, live, run, final)
    payload = read_report_input(root, candidate, run=run)
    assert payload["discovery"]["artifacts"][0]["artifact_id"] == fixed.artifact_id
    assert payload["plan_id"] == "plan.new"
    assert materialize_report_input(root, live, run, final) == candidate
    assert manifest.to_dict() == before


@pytest.mark.parametrize("defect", ["no_history", "wrong_snapshot", "wrong_digest", "conflicting_history", "removed", "changed", "wrong_path", "ambiguous"])
def test_new_plan_cannot_guess_or_relax_original_discovery_alias(shared_preflight_alias_case, defect):
    _, manifest, previous_run, _, _, alias = shared_preflight_alias_case
    previous_plan = PlanRecord.from_dict(previous_run.plan_snapshot)
    metadata = deepcopy(previous_plan.report_metadata)
    metadata.pop("discovery_sources")
    metadata.pop("presentation_sources")
    new_plan = replace(previous_plan, plan_id="plan.new", report_metadata=metadata)
    if defect == "no_history":
        manifest = replace(manifest, plans=[], runs=[])
    elif defect in {"wrong_snapshot", "wrong_digest", "conflicting_history"}:
        altered = deepcopy(previous_plan.report_metadata)
        if defect == "wrong_snapshot":
            altered["discovery_sources"]["snapshots"][0]["snapshot"]["snapshot_id"] = "discovery.other"
        elif defect == "wrong_digest":
            altered["discovery_sources"]["snapshots"][0]["snapshot"]["content_sha256"] = "0" * 64
        else:
            altered["discovery_sources"]["artifacts"][0]["sha256"] = "0" * 64
        changed = replace(previous_plan, report_metadata=altered)
        manifest = replace(manifest, plans=[changed], runs=[previous_run] if defect == "conflicting_history" else [])
    elif defect == "removed":
        manifest = replace(manifest, artifacts=[])
    elif defect == "changed":
        manifest = replace(manifest, artifacts=[replace(alias, sha256="0" * 64)])
    elif defect == "wrong_path":
        manifest = replace(manifest, artifacts=[replace(alias, relative_path="runs/other/preflight.json")])
    else:
        manifest = replace(manifest, artifacts=[alias, replace(alias, artifact_id="ambiguous.alias")])
    with pytest.raises(DFMError):
        freeze_report_discovery_sources(manifest, new_plan)


def _with_scalar_references(root, sources, fields, refs):
    previous = next(item for item in sources if item.kind == "result_manifest")
    result = json.loads((root / previous.relative_path).read_bytes())
    result["evidence_refs"] = refs
    return [item for item in sources if item.kind != "result_manifest"] + [
        _artifact(root, "result_manifest", result), *fields,
    ]


def test_sealing_keeps_only_scalar_model_identity_and_preserves_reference_order(report_case, monkeypatch):
    from tools.dfm.reporting import report_input as module

    root, manifest, run, sources = report_case
    fields = []
    expected = {}
    for key, model in (("z", {"input_sha256": manifest.inputs[0].sha256}),
                       ("y", {"input_sha256": None}), ("a", {})):
        field = _artifact(root, "scalar_field", {**model, "samples": [{"data": "many points"}]},
                          relative=f"artifacts/geometry_sessions/model/{key}.json")
        fields.append(replace(field, artifact_id=key))
        expected[key] = model
    order = [item.artifact_id for item in fields]
    selected = _with_scalar_references(root, sources, fields, order)
    original = module._check_documents
    seen = []

    class NoRescan(list):
        def __contains__(self, key):
            pytest.fail("Membership must use the already validated reference set")

    def inspect(plan, run_id, sources, documents, shared_ids):
        assert {key: documents[key] for key in order} == expected
        # The original lists stay ordered even though membership uses sets.
        docs = documents.copy()
        result_id = next(item.artifact_id for item in sources if item.kind == "result_manifest")
        docs[result_id] = dict(docs[result_id], evidence_refs=NoRescan(docs[result_id]["evidence_refs"]))
        seen.append(run_id)
        return original(plan, run_id, sources, docs, shared_ids)

    monkeypatch.setattr(module, "_check_documents", inspect)
    artifact = materialize_report_input(root, manifest, run, selected)
    frozen = (root / artifact.relative_path).read_bytes()
    payload = read_report_input(root, artifact, run=run)
    assert seen == [run.run_id, run.run_id]
    assert payload["result_manifest"]["evidence_refs"] == order
    assert [row for row in payload["sources"] if row["kind"] == "scalar_field"] == [
        item.to_dict() for item in sorted(fields, key=lambda value: value.artifact_id)
    ]
    assert (root / artifact.relative_path).read_bytes() == frozen


@pytest.mark.parametrize(("raw", "refs", "reason"), [
    (b'{"samples":[{"x":1,"x":2}]}', ["field"], "not valid finite JSON"),
    (b'{"samples":[NaN]}', ["field"], "not valid finite JSON"),
    (b'{"samples":[', ["field"], "not valid finite JSON"),
    (b'[]', ["field"], "must contain a JSON object"),
    (b'{"input_sha256":"other"}', ["field"], "different model input"),
    (b'{}', ["field", "field"], "unique string identities"),
    (b'{}', ["foreign"], "unavailable report resource"),
    (b'{}', [], "not pinned by this Run"),
])
def test_scalar_projection_preserves_strict_payload_and_reference_checks(report_case, raw, refs, reason):
    root, manifest, run, sources = report_case
    field = _artifact(root, "scalar_field", {}, relative="artifacts/geometry_sessions/model/field.json")
    (root / field.relative_path).write_bytes(raw)
    field = replace(field, artifact_id="field", size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    selected = _with_scalar_references(root, sources, [field], refs)
    with pytest.raises(DFMError) as exc:
        materialize_report_input(root, manifest, run, selected)
    assert exc.value.code == "report_input_invalid"
    assert reason in exc.value.message
    assert not (root / "runs" / run.run_id / "artifacts" / "report_input.json").exists()


def test_unpinned_shared_resource_cannot_be_smuggled_into_report(report_case):
    root, manifest, run, sources = report_case
    field = _artifact(root, "scalar_field", {"input_sha256": manifest.inputs[0].sha256},
                      relative="artifacts/geometry_sessions/model/unrelated.json")
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, [*sources, field])


def test_forged_orphan_input_cannot_drop_passing_rows_or_fixed_inputs(report_case):
    root, manifest, run, sources = report_case
    artifact = materialize_report_input(root, manifest, run, sources)
    path = root / artifact.relative_path
    payload = json.loads(path.read_bytes())
    payload["evaluations"]["evaluations"] = [item for item in payload["evaluations"]["evaluations"] if item["outcome"] == "fail"]
    payload["inputs"] = []
    payload.pop("content_sha256")
    payload["content_sha256"] = hashlib.sha256(_raw(payload)).hexdigest()
    path.write_bytes(_raw(payload))
    forged = replace(artifact, size_bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    with pytest.raises(DFMError):
        read_report_input(root, forged)


@pytest.mark.parametrize("defect", ["cross_feature", "missing_evaluations", "changed_discovery_geometry"])
def test_reviewed_source_corruption_cannot_be_accepted_with_fresh_artifact_hashes(report_case, defect):
    root, manifest, run, sources = report_case
    if defect == "changed_discovery_geometry":
        changed = replace(manifest.features[0], properties={"geometry_refs": [{"entity_id": "foreign.face"}]})
        manifest = replace(manifest, features=[changed, *manifest.features[1:]])
        with pytest.raises(DFMError):
            freeze_report_discovery_sources(manifest, manifest.plans[0])
        return
    else:
        evaluated = next(item for item in sources if item.kind == "evaluations")
        payload = json.loads((root / evaluated.relative_path).read_bytes())
        if defect == "cross_feature":
            payload["evaluations"][0]["measurement_ids"] = ["result.1"]
        else:
            payload["evaluations"], payload["provenance"] = [], {}
        replacement = _artifact(root, "evaluations", payload)
        sources = [replacement if item.kind == "evaluations" else item for item in sources]
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, sources)


def test_only_pinned_semantic_properties_and_whitelisted_facts_reach_report_input(report_case):
    from tools.dfm.contracts import FactRecord

    root, manifest, run, sources = report_case
    snapshot = replace(manifest.discovery_snapshots[0], confirmed_fact_refs=["fact.original"])
    snapshot = replace(snapshot, content_sha256=discovery_snapshot_content_hash(snapshot, features=manifest.features, regions=[]))
    fact = FactRecord("fact.original", "live-only", "do not display", "user", "confirmed")
    changed = replace(manifest.features[0], properties={"label": "mutable label", "maintenance_note": "internal only"})
    manifest = replace(manifest, features=[changed, *manifest.features[1:]], discovery_snapshots=[snapshot], facts=[fact])
    manifest, run = _freeze_sources(manifest, run)
    artifact = materialize_report_input(root, manifest, run, sources)
    payload = read_report_input(root, artifact)
    assert payload["discovery"]["snapshots"][0]["references"]["facts"] == [fact.fact_id]
    assert "do not display" not in json.dumps(payload)
    assert payload["plan_snapshot"]["report_metadata"]["presentation_sources"]["snapshots"][0]["features"][0]["label"] == "mutable label"
    assert "maintenance_note" not in json.dumps(payload)
    # Changing an unpinned live value cannot replace or affect fixed input.
    changed_manifest = replace(manifest, facts=[replace(fact, value="later edit")],
                               features=[replace(changed, properties={"label": "later label"}), *manifest.features[1:]])
    assert materialize_report_input(root, changed_manifest, run, sources) == artifact


@pytest.mark.parametrize("defect", ["foreign_measurement", "not_an_image"])
def test_evidence_measurements_belong_to_the_referenced_evaluation(report_case, defect):
    root, manifest, run, sources = report_case
    image = _artifact(root, "evidence_image", {"fixture": "image data"})
    evidence = _artifact(root, "evidence_records", {
        "run_id": run.run_id, "input_sha256": manifest.inputs[0].sha256,
        "records": [{"evidence_id": "evidence.local", "run_id": run.run_id,
                     "input_sha256": manifest.inputs[0].sha256, "evaluation_ids": ["evaluation.1"],
                     "measurement_ids": ["result.0" if defect == "foreign_measurement" else "result.1"],
                     "artifact_ref": image.artifact_id if defect != "not_an_image" else sources[0].artifact_id}],
    })
    selected = next(item for item in sources if item.kind == "result_manifest")
    result = json.loads((root / selected.relative_path).read_bytes())
    result["evidence_refs"] = [image.artifact_id, evidence.artifact_id]
    replacement = _artifact(root, "result_manifest", result)
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run,
                                  [replacement if item.kind == "result_manifest" else item for item in sources] + [image, evidence])


def test_actual_engine_multiple_instances_remain_complete_and_separate(report_case):
    from tools.dfm.evaluation.engine import EvaluationEngine

    root, manifest, run, sources = report_case
    binding = replace(manifest.plans[0].rule_bindings[0], aggregation="identity")
    fragment = replace(manifest.plans[0].plan_fragments[0], rule_binding_refs=[binding.binding_id],
                       items=[manifest.plans[0].plan_fragments[0].items[0]])
    plan = replace(manifest.plans[0], rule_bindings=[binding], plan_fragments=[fragment])
    run = replace(run, plan_snapshot=plan.to_dict())
    manifest = replace(manifest, plans=[plan], runs=[run])
    old = json.loads((root / sources[0].relative_path).read_bytes())
    one = old["results"][0]
    old["results"] = [
        {**one, "result_id": "result.A", "value": 2, "quality": {"measurement_instance_id": "instance.A"}},
        {**one, "result_id": "result.B", "value": 4, "quality": {"measurement_instance_id": "instance.B"}},
    ]
    geometry = _artifact(root, "geometric_results", old)
    evaluated = replace(EvaluationEngine().materialize(root, run.run_id, plan, [geometry]), run_id=run.run_id)
    original_manifest = next(item for item in sources if item.kind == "result_manifest")
    result = json.loads((root / original_manifest.relative_path).read_bytes())
    result["result_refs"] = ["result.A", "result.B"]
    result_manifest = _artifact(root, "result_manifest", result)
    sources = [geometry, evaluated, result_manifest]
    artifact = materialize_report_input(root, manifest, run, sources)
    payload = read_report_input(root, artifact)
    assert {row["outcome"] for row in payload["evaluations"]["evaluations"]} == {"pass", "fail"}
    assert {row["measurement_instance_id"] for row in payload["evaluations"]["provenance"].values()} == {"instance.A", "instance.B"}


def test_fixed_sources_survive_live_geometry_reconciliation(report_case):
    root, manifest, run, sources = report_case
    expected = deepcopy(run.plan_snapshot["report_metadata"]["discovery_sources"])
    changed = replace(manifest.features[0], properties={"geometry_refs": [{"entity_id": "later.face"}]})
    manifest = replace(manifest, features=[changed, *manifest.features[1:]], discovery_snapshots=[])
    artifact = materialize_report_input(root, manifest, run, sources)
    assert read_report_input(root, artifact)["discovery"] == expected


def test_incremental_plan_retains_each_snapshot_geometry_and_unknown_extensions(report_case):
    root, manifest, run, sources = report_case
    original = manifest.plans[0]
    fragments = [replace(original.plan_fragments[0], fragment_id=f"fragment.original.{index}",
                         rule_binding_refs=[original.rule_bindings[index].binding_id],
                         items=[original.plan_fragments[0].items[index]]) for index in range(4)]
    parent = replace(original, plan_fragments=fragments)
    parent_meta = deepcopy(parent.report_metadata)
    parent_meta["discovery_sources"]["future_extension"] = {"nested": ["keep", 42]}
    parent_meta["discovery_sources"]["snapshots"][0]["future_entry"] = {"keep": True}
    parent = replace(parent, report_metadata=parent_meta)
    changed = replace(manifest.features[1], properties={"geometry_refs": [{"entity_id": "new.face"}]})
    features = [manifest.features[0], changed, *manifest.features[2:]]
    latest = replace(manifest.discovery_snapshots[0], snapshot_id="discovery.new", worker_snapshot_id="geometry.new")
    latest = replace(latest, content_sha256=discovery_snapshot_content_hash(latest, features=features, regions=[]))
    replacement = replace(fragments[1], fragment_id="fragment.new", snapshot_id=latest.worker_snapshot_id,
                           source_discovery_snapshot_id=latest.snapshot_id, supersedes=fragments[1].fragment_id)
    # A retired-only source need not be available to read a valid current Run.
    retired = replace(fragments[1], fragment_id="fragment.retired", source_discovery_snapshot_id="discovery.retired",
                       status="stale")
    child = replace(parent, plan_fragments=[*fragments, replacement, retired], discovery_snapshot_refs=[latest.snapshot_id])
    live = replace(manifest, features=features, discovery_snapshots=[*manifest.discovery_snapshots, latest])
    frozen = freeze_report_discovery_sources(live, child, parent_plan=parent)
    child = replace(child, report_metadata={**deepcopy(child.report_metadata), "discovery_sources": frozen})
    presentation = freeze_report_presentation_sources(live, child, parent_plan=parent)
    child = replace(child, report_metadata={**deepcopy(child.report_metadata), "presentation_sources": presentation})
    assert validate_report_discovery_sources(child) == frozen
    assert frozen["future_extension"] == {"nested": ["keep", 42]}
    by_id = {row["snapshot"]["snapshot_id"]: row for row in frozen["snapshots"]}
    assert by_id["discovery.fixed"]["geometry_features"][1]["geometry_refs"] == []
    assert by_id["discovery.fixed"]["future_entry"] == {"keep": True}
    assert by_id["discovery.new"]["geometry_features"][1]["geometry_refs"] == [{"entity_id": "new.face"}]
    assert "discovery.retired" not in by_id
    # Rebuilding old Discovery from current feature rows fails, whereas the
    # valid inherited projection supports both old and new active fragments.
    with pytest.raises(DFMError):
        freeze_report_discovery_sources(live, child)
    run = replace(run, plan_snapshot=child.to_dict())
    live = replace(live, plans=[child], runs=[run])
    doc = json.loads((root / sources[0].relative_path).read_bytes())
    for index, row in enumerate(doc["results"]):
        selected = replacement if index == 1 else fragments[index]
        row["provenance"]["plan_fragment_ref"] = selected.fragment_id
        row["snapshot_id"] = selected.snapshot_id
    geometry = _artifact(root, "geometric_results", doc)
    artifact = materialize_report_input(root, live, run, [geometry, *sources[1:]])
    assert read_report_input(root, artifact)["discovery"] == frozen


def test_current_discovery_without_new_geometry_fragment_is_preserved(report_case):
    _, manifest, run, _ = report_case
    parent = manifest.plans[0]
    latest = replace(manifest.discovery_snapshots[0], snapshot_id="discovery.uncovered",
                     coverage=[{"feature_kind": "feature.boss", "status": "unsupported"}])
    latest = replace(latest, content_sha256=discovery_snapshot_content_hash(latest, features=manifest.features, regions=[]))
    child = replace(parent, discovery_snapshot_refs=[latest.snapshot_id])
    live = replace(manifest, discovery_snapshots=[*manifest.discovery_snapshots, latest])
    frozen = freeze_report_discovery_sources(live, child, parent_plan=parent)
    assert [row["snapshot"]["snapshot_id"] for row in frozen["snapshots"]] == [latest.snapshot_id, "discovery.fixed"]
    assert frozen["snapshots"][0]["snapshot"]["coverage"] == latest.coverage


@pytest.mark.parametrize("defect", ["geometry", "source_ref", "worker", "input", "duplicate", "missing"])
def test_fixed_source_projection_cannot_be_replaced_or_malformed(report_case, defect):
    root, manifest, run, sources = report_case
    frozen_plan = deepcopy(run.plan_snapshot)
    frozen = frozen_plan["report_metadata"]["discovery_sources"]
    entry = frozen["snapshots"][0]
    if defect == "geometry":
        entry["geometry_features"][0]["geometry_refs"] = [{"entity_id": "foreign"}]
    elif defect == "source_ref":
        entry["references"]["features"] = []
    elif defect == "worker":
        entry["snapshot"]["worker_snapshot_id"] = "different"
    elif defect == "input":
        entry["geometry_features"][0]["input_sha256"] = "0" * 64
    elif defect == "duplicate":
        frozen["snapshots"].append(deepcopy(entry))
    else:
        frozen_plan["report_metadata"].pop("discovery_sources")
    run = replace(run, plan_snapshot=frozen_plan)
    manifest = replace(manifest, runs=[run])
    with pytest.raises(DFMError):
        materialize_report_input(root, manifest, run, sources)


@pytest.mark.parametrize("condition_threshold,expected_count", [(0, 1), (100, 0)])
def test_actual_engine_selected_group_may_legitimately_emit_zero_or_one(report_case, condition_threshold, expected_count):
    from tools.dfm.evaluation.engine import EvaluationEngine

    root, manifest, run, sources = report_case
    binding = replace(manifest.plans[0].rule_bindings[0], operand_alias="G_WALL_THK_MIN", rule_selection={
        "conditions": [{"geometric_id": "G_WALL_THK_MIN", "operator": "GT", "value": condition_threshold, "unit": "mm"}],
        "priority": 1, "specificity": 1, "is_default": False,
    })
    fragment = replace(manifest.plans[0].plan_fragments[0], rule_binding_refs=[binding.binding_id],
                       items=[manifest.plans[0].plan_fragments[0].items[0]])
    plan = replace(manifest.plans[0], rule_bindings=[binding], plan_fragments=[fragment])
    run = replace(run, plan_snapshot=plan.to_dict())
    manifest = replace(manifest, plans=[plan], runs=[run])
    geometry_doc = json.loads((root / sources[0].relative_path).read_bytes())
    geometry_doc["results"] = geometry_doc["results"][:1]
    geometry = _artifact(root, "geometric_results", geometry_doc)
    evaluated = replace(EvaluationEngine().materialize(root, run.run_id, plan, [geometry]), run_id=run.run_id)
    original_manifest = next(item for item in sources if item.kind == "result_manifest")
    result_doc = json.loads((root / original_manifest.relative_path).read_bytes())
    result_doc["result_refs"] = ["result.0"]
    result_manifest = _artifact(root, "result_manifest", result_doc)
    artifact = materialize_report_input(root, manifest, run, [geometry, evaluated, result_manifest])
    payload = read_report_input(root, artifact)
    assert len(payload["evaluations"]["evaluations"]) == expected_count


def test_actual_engine_unresolved_appearance_retains_candidate_measurement_union(report_case):
    from tools.dfm.contracts import GeometricRuleOperand
    from tools.dfm.evaluation.engine import EvaluationEngine

    root, manifest, run, sources = report_case
    base = manifest.plans[0].rule_bindings[0]
    def selection(alias):
        return {"conditions": [], "priority": 1, "specificity": 1, "is_default": False,
                "appearance_conditions": [{"factor_id": "F_APPR_REGION_REQ", "operator": "EQ", "value": "外观"}],
                "appearance_operands": [alias]}
    first = replace(base, aggregation="identity", operand_alias="wall", rule_selection=selection("wall"))
    second = replace(base, binding_id="binding.extra", rule_id="rule.zextra", aggregation="identity", operand_alias="wall",
                     expression={"op": "add", "args": [{"operand": "wall"}, {"operand": "diam"}]},
                     additional_operands=[GeometricRuleOperand("diam", "G_HOLE_DIAM", "identity", feature_refs=base.feature_refs)],
                     rule_selection=selection("diam"))
    fragment = replace(manifest.plans[0].plan_fragments[0], rule_binding_refs=[first.binding_id, second.binding_id],
                       items=[replace(manifest.plans[0].plan_fragments[0].items[0], geometric_ids=["G_WALL_THK_MIN", "G_HOLE_DIAM"])])
    plan = replace(manifest.plans[0], rule_bindings=[first, second], plan_fragments=[fragment],
                   rules={**manifest.plans[0].rules, second.rule_id: manifest.plans[0].rules[first.rule_id]})
    run = replace(run, plan_snapshot=plan.to_dict())
    manifest = replace(manifest, plans=[plan], runs=[run])
    geometry_doc = json.loads((root / sources[0].relative_path).read_bytes())
    one = geometry_doc["results"][0]
    geometry_doc["results"] = [
        {**one, "quality": {"measurement_instance_id": "instance", "appearance_class": "appearance"}},
        {**one, "result_id": "result.diam", "geometric_id": "G_HOLE_DIAM",
         "quality": {"measurement_instance_id": "instance", "appearance_class": None}},
    ]
    geometry = _artifact(root, "geometric_results", geometry_doc)
    evaluated = replace(EvaluationEngine().materialize(root, run.run_id, plan, [geometry]), run_id=run.run_id)
    original_manifest = next(item for item in sources if item.kind == "result_manifest")
    result_doc = json.loads((root / original_manifest.relative_path).read_bytes())
    result_doc["result_refs"] = ["result.0", "result.diam"]
    result_manifest = _artifact(root, "result_manifest", result_doc)
    artifact = materialize_report_input(root, manifest, run, [geometry, evaluated, result_manifest])
    payload = read_report_input(root, artifact)
    row = payload["evaluations"]["evaluations"][0]
    assert row["outcome"] == "indeterminate"
    assert set(row["measurement_ids"]) == {"result.0", "result.diam"}
