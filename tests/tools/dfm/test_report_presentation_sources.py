"""Only Plan-pinned semantic names and confirmed report context reach reports."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import json

import pytest

from tests.tools.dfm.test_report_input import report_case, _freeze_sources
from tools.dfm.contracts import FactRecord, PlanRecord, RegionRecord
from tools.dfm.reporting.report_sources import discovery_snapshot_content_hash
from tools.dfm.errors import DFMError
from tools.dfm.reporting.presentation_sources import (
    freeze_report_presentation_sources, validate_report_presentation_sources,
)
from tools.dfm.reporting.report_input import materialize_report_input, read_report_input
from tools.dfm.reporting.report_sources import freeze_report_discovery_sources


def _seal(payload):
    payload = deepcopy(payload)
    payload.pop("content_sha256", None)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False).encode("utf-8")
    return {**payload, "content_sha256": hashlib.sha256(raw).hexdigest()}


def _plan_with(plan, payload):
    return replace(plan, report_metadata={**deepcopy(plan.report_metadata), "presentation_sources": deepcopy(payload)})


def _semantic_case(report_case):
    root, manifest, run, artifacts = report_case
    digest = manifest.inputs[0].sha256
    region = RegionRecord("region.outer", digest, "model", "whole_model", "外壳整体",
                           [], "1", "e" * 64, role="review", feature_refs=["feature.0"])
    feature = replace(manifest.features[0], region_refs=[region.region_id],
                      properties={"label": "外壳主壁", "description": "主壁部位", "maintenance_note": "do not publish"})
    features = [feature, *manifest.features[1:]]
    facts = [
        FactRecord("fact.material.old", "material", "ABS", "user", "confirmed"),
        FactRecord("fact.material", "material", "PC+ABS", "user", "confirmed"),
        FactRecord("fact.process", "process", "injection", "user", "confirmed"),
        FactRecord("fact.maintenance", "maintenance", {"debug": "private"}, "user", "confirmed"),
        FactRecord("fact.local", "material", "local value", "user", "confirmed", feature_id="feature.0"),
        FactRecord("fact.pending", "material", "unconfirmed", "user", "candidate"),
        FactRecord("fact.unreferenced", "material", "check-scoped value", "user", "confirmed", check_id="check.other"),
    ]
    snapshot = replace(manifest.discovery_snapshots[0], region_refs=[region.region_id],
                       confirmed_fact_refs=[row.fact_id for row in facts[:-1]])
    snapshot = replace(snapshot, content_sha256=discovery_snapshot_content_hash(snapshot, features=features, regions=[region]))
    manifest = replace(manifest, features=features, regions=[region], facts=facts, discovery_snapshots=[snapshot])
    manifest, run = _freeze_sources(manifest, run)
    return root, manifest, run, artifacts


def test_semantic_whitelist_freezes_referenced_global_facts_without_live_properties(report_case):
    root, manifest, run, artifacts = _semantic_case(report_case)
    plan = manifest.plans[0]
    before = manifest.to_dict()
    saved = validate_report_presentation_sources(plan)
    entry = saved["snapshots"][0]
    assert entry["features"][0] == {
        "feature_id": "feature.0", "input_sha256": manifest.inputs[0].sha256,
        "viewer_number": 1,
        "kind": "feature.main_wall", "label": "外壳主壁", "description": "主壁部位", "region_refs": ["region.outer"],
    }
    assert entry["regions"][0]["semantic_label"] == "外壳整体"
    assert [(row["name"], row["value"]) for row in entry["report_facts"]] == [("material", "PC+ABS"), ("process", "injection")]
    assert "maintenance" not in json.dumps(saved)
    artifact = materialize_report_input(root, manifest, run, artifacts)
    payload = read_report_input(root, artifact, run=run)
    assert "presentation_sources" not in {key: value for key, value in payload.items() if key != "plan_snapshot"}
    assert payload["plan_snapshot"]["report_metadata"]["presentation_sources"] == saved
    assert manifest.to_dict() == before


def test_new_plan_report_context_does_not_depend_on_successful_rule_references(report_case):
    _, manifest, run, _ = report_case
    material = FactRecord("unreferenced", "mat_family", "PA", "user", "confirmed")
    manifest = replace(manifest, facts=[material])
    plan = replace(manifest.plans[0], coverage_gaps=[{
        "check_id": "check.other", "reason": "factor_combination_uncovered",
        "details": {"required_fact_names": ["mat_family"]},
    }])
    before = plan.to_dict()
    assert all(material.fact_id not in snapshot.confirmed_fact_refs for snapshot in manifest.discovery_snapshots)
    assert all(material.fact_id not in fragment.confirmed_fact_refs for fragment in plan.plan_fragments)
    assert all("mat_family" not in binding.required_fact_names for binding in plan.rule_bindings)
    frozen = freeze_report_presentation_sources(manifest, plan)
    assert frozen["snapshots"][0]["report_facts"] == [
        {"fact_id": material.fact_id, "name": "mat_family", "value": "PA", "unit": None},
    ]
    assert frozen["snapshots"][0]["plan_report_fact_refs"] == [material.fact_id]
    assert plan.to_dict() == before


@pytest.mark.parametrize("status", ["candidate", "needs_confirmation", "conflict", "rejected", "revoked"])
def test_new_plan_excludes_unconfirmed_conflicting_or_revoked_context(report_case, status):
    _, manifest, _, _ = report_case
    fact = FactRecord("material", "mat_family", "PA", "user", status)
    frozen = freeze_report_presentation_sources(replace(manifest, facts=[fact]), manifest.plans[0])
    assert frozen["snapshots"][0]["report_facts"] == []
    assert frozen["snapshots"][0]["plan_report_fact_refs"] == []


def test_reconfirmation_uses_latest_confirmed_global_context_only(report_case):
    _, manifest, _, _ = report_case
    facts = [
        FactRecord("old", "mat_family", "ABS", "user", "conflict"),
        FactRecord("confirmed", "mat_family", "PA", "user", "confirmed"),
        FactRecord("pending", "mat_family", "PC", "user", "needs_confirmation"),
        FactRecord("check", "mat_family", "POM", "user", "confirmed", check_id="check.other"),
        FactRecord("feature", "mat_family", "PE", "user", "confirmed", feature_id="feature.0"),
    ]
    frozen = freeze_report_presentation_sources(replace(manifest, facts=facts), manifest.plans[0])
    assert frozen["snapshots"][0]["report_facts"] == [
        {"fact_id": "confirmed", "name": "mat_family", "value": "PA", "unit": None},
    ]


def test_unbound_material_survives_fixed_input_and_later_live_fact_changes(report_case):
    root, manifest, run, artifacts = report_case
    manifest = replace(manifest, facts=[FactRecord("material", "mat_family", "PA", "user", "confirmed")])
    manifest, run = _freeze_sources(manifest, run)
    artifact = materialize_report_input(root, manifest, run, artifacts)
    saved = read_report_input(root, artifact, run=run)
    assert saved["plan_snapshot"]["report_metadata"]["presentation_sources"]["snapshots"][0]["report_facts"][0]["value"] == "PA"
    changed = replace(manifest, facts=[replace(manifest.facts[0], value="ABS", status="revoked")])
    assert materialize_report_input(root, changed, run, artifacts) == artifact
    assert read_report_input(root, artifact, run=run) == saved


def test_legacy_projection_is_inherited_without_refill_or_contract_upgrade(report_case):
    _, manifest, _, _ = _semantic_case(report_case)
    plan = manifest.plans[0]
    legacy = deepcopy(plan.report_metadata["presentation_sources"])
    legacy["snapshots"][0].pop("plan_report_fact_refs")
    legacy["snapshots"][0]["future"] = {"unknown": ["keep"]}
    legacy = _seal(legacy)
    plan = _plan_with(plan, legacy)
    changed = replace(manifest, facts=[replace(row, value="PA") for row in manifest.facts])
    assert freeze_report_presentation_sources(changed, plan, parent_plan=plan) == legacy
    assert validate_report_presentation_sources(PlanRecord.from_dict(plan.to_dict())) == legacy
    invalid = deepcopy(legacy)
    invalid["snapshots"][0]["report_facts"][0]["fact_id"] = "unreferenced.global"
    with pytest.raises(DFMError, match="not referenced"):
        validate_report_presentation_sources(_plan_with(plan, _seal(invalid)))


def test_viewer_numbers_follow_manifest_order_and_remain_fixed_after_live_reordering(report_case):
    _, manifest, _, _ = report_case
    plan = manifest.plans[0]
    reordered = replace(manifest, features=list(reversed(manifest.features)))
    fixed = freeze_report_presentation_sources(reordered, plan)
    expected = {row.feature_id:index + 1 for index, row in enumerate(reordered.features)}
    assert {row["feature_id"]:row["viewer_number"] for row in fixed["snapshots"][0]["features"]} == expected
    fixed["snapshots"][0]["features"][0]["future"] = {"nested": ["unchanged"]}
    plan = _plan_with(plan, _seal(fixed))
    restored = PlanRecord.from_dict(plan.to_dict())
    assert validate_report_presentation_sources(restored) == plan.report_metadata["presentation_sources"]
    assert restored.report_metadata["presentation_sources"]["snapshots"][0]["features"][0]["future"] == {"nested":["unchanged"]}


def test_mat_family_is_frozen_not_inferred_from_published_rule_conditions(report_case):
    _, manifest, _, _ = report_case
    material = FactRecord("fixed.mat_family", "mat_family", "ABS", "user", "confirmed")
    plan = manifest.plans[0]
    plan = replace(plan, plan_fragments=[replace(plan.plan_fragments[0], confirmed_fact_refs=[material.fact_id]), *plan.plan_fragments[1:]])
    frozen = freeze_report_presentation_sources(replace(manifest, facts=[material]), plan)
    plan = _plan_with(plan, frozen)
    later = replace(manifest, facts=[replace(material, value="PA")])
    inherited = freeze_report_presentation_sources(later, plan, parent_plan=plan)
    assert inherited == frozen
    assert inherited["snapshots"][0]["report_facts"][0]["value"] == "ABS"


@pytest.mark.parametrize("fact_name", ["material", "mat_family"])
def test_same_source_fragment_global_fact_can_be_fixed_without_new_discovery_fact(report_case, fact_name):
    _, manifest, run, _ = report_case
    material = FactRecord("fragment.material", fact_name, "PC", "user", "confirmed")
    plan = manifest.plans[0]
    fragment = replace(plan.plan_fragments[0], confirmed_fact_refs=[material.fact_id])
    plan = replace(plan, plan_fragments=[fragment])
    manifest = replace(manifest, facts=[material])
    frozen = freeze_report_presentation_sources(manifest, plan)
    assert frozen["snapshots"][0]["report_facts"] == [{"fact_id": material.fact_id, "name": fact_name, "value": "PC", "unit": None}]


def test_live_labels_material_and_regions_do_not_replace_saved_sources(report_case):
    root, manifest, run, artifacts = _semantic_case(report_case)
    artifact = materialize_report_input(root, manifest, run, artifacts)
    before = read_report_input(root, artifact)
    changed = replace(manifest,
                      features=[replace(row, properties={"label": "后来修改"}) for row in manifest.features],
                      facts=[replace(row, value="later value") for row in manifest.facts],
                      regions=[replace(row, semantic_label="后来区域") for row in manifest.regions])
    assert materialize_report_input(root, changed, run, artifacts) == artifact
    assert read_report_input(root, artifact) == before


@pytest.mark.parametrize("defect", ["missing", "digest", "foreign_snapshot", "foreign_feature", "foreign_region", "foreign_input", "text", "unreferenced_fact", "report_refs_missing", "report_refs_duplicate", "report_refs_shape", "process"])
def test_bad_presentation_source_is_rejected_before_input_publish(report_case, defect):
    root, manifest, run, artifacts = _semantic_case(report_case)
    plan = manifest.plans[0]
    payload = deepcopy(plan.report_metadata["presentation_sources"])
    entry = payload["snapshots"][0]
    if defect == "missing":
        metadata = deepcopy(plan.report_metadata)
        metadata.pop("presentation_sources")
        plan = replace(plan, report_metadata=metadata)
    else:
        if defect == "digest":
            entry["features"][0]["label"] = "tampered"
        elif defect == "foreign_snapshot":
            entry["snapshot_id"] = "foreign"
        elif defect == "foreign_feature":
            entry["features"][0]["feature_id"] = "foreign"
        elif defect == "foreign_region":
            entry["features"][0]["region_refs"] = ["foreign"]
        elif defect == "foreign_input":
            entry["regions"][0]["input_sha256"] = "0" * 64
        elif defect == "text":
            entry["features"][0]["label"] = {"not": "text"}
        elif defect == "unreferenced_fact":
            entry["report_facts"][0]["fact_id"] = "fact.unreferenced"
        elif defect == "report_refs_missing":
            entry["plan_report_fact_refs"] = []
        elif defect == "report_refs_duplicate":
            entry["plan_report_fact_refs"].append(entry["plan_report_fact_refs"][0])
        elif defect == "report_refs_shape":
            entry["plan_report_fact_refs"] = "not a list"
        else:
            entry["report_facts"][1]["value"] = "different process"
        plan = _plan_with(plan, payload if defect == "digest" else _seal(payload))
    run = replace(run, plan_snapshot=plan.to_dict())
    manifest = replace(manifest, plans=[plan], runs=[run])
    with pytest.raises(DFMError) as error:
        materialize_report_input(root, manifest, run, artifacts)
    assert error.value.code in {"report_presentation_sources_invalid", "report_presentation_sources_missing"}
    assert not (root / "runs/run.test/artifacts/report_input.json").exists()


@pytest.mark.parametrize("defect", ["geometry", "region_identity", "fact_reference", "fact_shape"])
def test_freezing_rejects_sources_not_matching_the_fixed_plan(report_case, defect):
    _, manifest, _, _ = _semantic_case(report_case)
    plan = manifest.plans[0]
    if defect == "geometry":
        manifest = replace(manifest, features=[replace(manifest.features[0], properties={"geometry_refs": [{"foreign": True}]}), *manifest.features[1:]])
    elif defect == "region_identity":
        manifest = replace(manifest, regions=[replace(manifest.regions[0], content_sha256="0" * 64)])
    elif defect == "fact_reference":
        manifest = replace(manifest, facts=manifest.facts[1:])
    else:
        manifest = replace(manifest, facts=[replace(row, value={"not": "display text"}) if row.fact_id == "fact.material" else row for row in manifest.facts])
    with pytest.raises(DFMError):
        freeze_report_presentation_sources(manifest, plan)


def test_incremental_same_feature_ids_keep_old_names_and_nested_extensions(report_case):
    _, manifest, _, _ = _semantic_case(report_case)
    parent = manifest.plans[0]
    original = deepcopy(parent.report_metadata["presentation_sources"])
    original["future"] = {"nested": ["keep", {"unknown": True}]}
    original["snapshots"][0]["future_entry"] = {"keep": True}
    original["snapshots"][0]["features"][0]["future_name"] = {"values": [1, 2]}
    original = _seal(original)
    parent = _plan_with(parent, original)
    features = [replace(manifest.features[0], properties={"label": "新名称"}), *manifest.features[1:]]
    latest = replace(manifest.discovery_snapshots[0], snapshot_id="discovery.latest", worker_snapshot_id="geometry.latest")
    latest = replace(latest, content_sha256=discovery_snapshot_content_hash(latest, features=features, regions=manifest.regions))
    child = replace(parent, plan_id="plan.child", parent_plan_id=parent.plan_id, discovery_snapshot_refs=[latest.snapshot_id])
    live = replace(manifest, features=features, discovery_snapshots=[*manifest.discovery_snapshots, latest])
    frozen = freeze_report_discovery_sources(live, child, parent_plan=parent)
    child = replace(child, report_metadata={**deepcopy(child.report_metadata), "discovery_sources": frozen})
    presentation = freeze_report_presentation_sources(live, child, parent_plan=parent)
    entries = {row["snapshot_id"]: row for row in presentation["snapshots"]}
    assert entries[latest.snapshot_id]["features"][0]["label"] == "新名称"
    assert entries["discovery.fixed"]["features"][0]["label"] == "外壳主壁"
    assert entries["discovery.fixed"] == original["snapshots"][0]
    assert presentation["future"] == original["future"]
    assert parent.report_metadata["presentation_sources"] == original
    child = _plan_with(child, presentation)
    assert validate_report_presentation_sources(PlanRecord.from_dict(child.to_dict())) == presentation
    presentation["future"]["nested"].clear()
    assert child.report_metadata["presentation_sources"]["future"] == original["future"]


def test_stage_two_plan_without_names_is_preserved_but_cannot_be_silently_upgraded(report_case):
    _, manifest, _, _ = report_case
    plan = manifest.plans[0]
    metadata = deepcopy(plan.report_metadata)
    metadata.pop("presentation_sources")
    legacy = replace(plan, report_metadata=metadata)
    assert PlanRecord.from_dict(legacy.to_dict()).to_dict() == legacy.to_dict()
    with pytest.raises(DFMError, match="independent new analysis"):
        validate_report_presentation_sources(legacy)
    with pytest.raises(DFMError, match="independent new analysis"):
        freeze_report_presentation_sources(manifest, plan, parent_plan=legacy)


def test_report_uses_discovery_handshake_after_worker_replacement(report_case, monkeypatch):
    """A fresh analysis pins the session's capabilities across a report-input round trip."""
    from types import SimpleNamespace

    from tools.dfm.discovery import DiscoveryEngine
    from tools.dfm.feature_recognition.base import FeatureRecognitionResult
    from tools.dfm.feature_recognition.occt_cpp import OCCTCppFeatureRecognitionProvider
    from tools.dfm.reporting import fact_runtime
    from tools.dfm.runtime.process import geometry_capability_identity

    root, manifest, run, artifacts = report_case
    plan = manifest.plans[0]
    fragment = plan.plan_fragments[0]
    capability = {
        "contract_version": "dfm.geometry/v2", "engine_version": "3.4.2",
        "schema_bundle_version": "2.14.0", "dependency_fingerprint": fragment.dependency_fingerprint,
        "feature_kinds": ["main_wall", "rib"],
        "geometrics": [
            {"geometric_id": "G_WALL_THK_MIN", "support_status": "supported"},
            {"geometric_id": "G_RIB_THK_MIN", "support_status": "unsupported"},
        ],
    }

    def acquire(project_id):
        assert project_id == manifest.project_id
        return SimpleNamespace(session=SimpleNamespace(capability=capability))

    provider = OCCTCppFeatureRecognitionProvider(
        executable="unused", session_pool=SimpleNamespace(acquire=acquire),
    )
    result = FeatureRecognitionResult(manifest.features, {}, worker_snapshot_id=fragment.snapshot_id)
    monkeypatch.setattr(provider, "recognize", lambda *args, **kwargs: result)
    refreshed = DiscoveryEngine(geometry_provider=provider).refresh_candidates(manifest, project_dir=root)
    fragment = replace(fragment, capability_version=geometry_capability_identity(capability))
    plan = replace(plan, plan_fragments=[fragment])
    refreshed, run = _freeze_sources(refreshed, replace(run, plan_snapshot=plan.to_dict()))
    artifact = materialize_report_input(root, refreshed, run, artifacts)
    payload = read_report_input(root, artifact, run=run)
    sealed = PlanRecord.from_dict(payload["plan_snapshot"])

    def forbid_installed_declaration(*args, **kwargs):
        pytest.fail("A sealed analysis must not read a replacement Worker's declaration")

    monkeypatch.setattr(fact_runtime, "read_worker_support", forbid_installed_declaration)
    assert fact_runtime._report_support(sealed, "replacement") == ({"main_wall", "rib"}, {"G_WALL_THK_MIN"})
    entry = sealed.report_metadata["discovery_sources"]["snapshots"][0]
    other = deepcopy(entry)
    other["worker_support"]["feature_kinds"] = ["main_wall"]
    sealed.report_metadata["discovery_sources"]["snapshots"].append(other)
    assert fact_runtime._report_support(sealed, "replacement") is None
    sealed.report_metadata["discovery_sources"]["snapshots"].pop()
    entry["worker_support"]["identity"] = "different-build"
    assert fact_runtime._report_support(sealed, "replacement") is None
