"""Large analysis question batches reuse one committed project revision."""
from types import SimpleNamespace
from unittest.mock import Mock

from tools.clarify_tool import _dfm_analysis_batch_context
from tools.dfm.contracts import FeatureRecord, ProjectManifest
from tools.dfm.service import DFMService


def test_empty_question_batch_does_not_read_the_project():
    service = object.__new__(DFMService)
    service._store = Mock(side_effect=AssertionError("empty batch must not read project"))
    assert service.clarification_metadata_batch("project", []) == {}


def test_feature_questions_share_one_manifest_and_keep_all_scopes_and_defaults():
    service = object.__new__(DFMService)
    manifest = ProjectManifest("project", "part", "now", "now", features=[
        FeatureRecord(f"rib-{i}", "rib", [], 1.0) for i in range(1000)])
    store = SimpleNamespace(load=Mock(return_value=manifest))
    service._store = Mock(return_value=store)
    service.config = SimpleNamespace(default_process="injection")
    service.ontology_store = SimpleNamespace(factor_definitions=Mock(return_value=[
        {"runtime_key": "surface_finish", "impact_scope": "feature", "has_default": True, "default_value": "smooth"}]))
    names = [f"surface_finish@CHECK_RIB#rib-{i}" for i in range(1000)]
    result = service.clarification_metadata_batch("project", names)
    store.load.assert_called_once()
    service.ontology_store.factor_definitions.assert_called_once_with("injection")
    assert set(result) == set(names)
    for i, name in enumerate(names):
        assert result[name] == {"runtime_key": "surface_finish", "check_id": "CHECK_RIB",
            "feature_id": f"rib-{i}", "feature_kind": "rib", "feature_refs": [f"rib-{i}"],
            "impact_scope": "feature", "has_default": True, "default_value": "smooth"}


def test_global_question_reuses_the_same_manifest_for_its_feature_refs():
    service = object.__new__(DFMService)
    manifest = ProjectManifest("project", "part", "now", "now")
    store = SimpleNamespace(load=Mock(return_value=manifest))
    service._store = Mock(return_value=store)
    service.config = SimpleNamespace(default_process="injection")
    service.ontology_store = SimpleNamespace(factor_definitions=Mock(return_value=[]))
    service.clarification_feature_refs = Mock(return_value=("wall",))
    result = service.clarification_metadata_batch("project", ["material"])
    service.clarification_feature_refs.assert_called_once_with("project", "material", manifest=manifest)
    store.load.assert_called_once()
    assert result["material"]["feature_refs"] == ["wall"]


def test_clarify_ui_uses_one_batch_lookup_instead_of_per_question_reads():
    names = [f"finish#rib-{i}" for i in range(1000)]
    metadata = {name: {"runtime_key": "finish", "check_id": None,
        "feature_id": f"rib-{i}", "feature_kind": "rib", "feature_refs": [f"rib-{i}"],
        "impact_scope": "feature", "has_default": False, "default_value": None}
        for i, name in enumerate(names)}
    service = SimpleNamespace(config=SimpleNamespace(default_process="injection"),
        clarification_metadata_batch=Mock(return_value=metadata),
        clarification_metadata=Mock(side_effect=AssertionError("per-question project read")),
        clarification_choices=lambda *args: ("smooth", "texture"),
        review_state=lambda project_id: {"snapshot_id": "snapshot", "revision": 7})
    result = _dfm_analysis_batch_context(service, "project", {"process": "injection", "open_clarifications": [
        {"clarification_id": "clarification_" + name, "question": "finish?"} for name in names]})
    service.clarification_metadata_batch.assert_called_once_with("project", names)
    assert len(result["items"]) == len(names)
    assert result["items"][-1]["feature_id"] == "rib-999"
    assert result["revision"] == 7
