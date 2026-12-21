from dataclasses import replace
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_constants import reset_hermes_home_override, set_hermes_home_override
from tools.dfm.analyzers.drawing import DrawingAnalyzer
from tools.dfm.analyzers.fusion import FusionAnalyzer
from tools.dfm.analyzers.parasolid import ParasolidAnalyzer
from tools.dfm.analyzers.registry import AnalyzerRegistry
from tools.dfm.analyzers.step import StepAnalyzer
from tools.dfm.config import DFMConfig
from tools.dfm.errors import DFMError
from tools.dfm.processes.base import FactRequirement
from tools.dfm.service import DFMService
from tools.dfm.contracts import (
    ClarificationRecord,
    DiscoverySnapshotRecord,
    Capability,
    CapabilityStatus,
    EffectiveRule,
    FactRecord,
    FeatureRecord,
    GeometricFindingRecord,
    GeometricRequest,
    GeometricRuleBinding,
    GeometricRuleOperand,
    FormingScopeRecord,
    GeometryRef,
    ObservationRecord,
    PlanFragmentRecord,
    PlanRecord,
    ReviewGroupRecord,
)
from tools.dfm.processes.base import ProcessPlan
from tools.dfm.processes.occt_injection import geometry_binding_index


STEP_PAYLOAD = (
    Path(__file__).parents[3]
    / "tests"
    / "fixtures"
    / "dfm"
    / "step"
    / "injection_plate_with_hole.step"
).read_bytes()


def confirm_step_facts(dfm, project_id):
    for name, value in {
        "process": "injection",
        "material": "ABS",
        "pull_dir": [0, 0, 1],
        "model_units": "mm",
    }.items():
        dfm.project(
            "confirm_fact", project_id=project_id, fact_name=name, fact_value=value
        )


def test_resaving_equivalent_confirmed_input_preserves_project_revision(service):
    service, _temp = service
    project_id = service.project("create", name="unchanged input")["project_id"]
    first = service.project("confirm_fact", project_id=project_id, fact_name="pull_dir", fact_value=[0, 0, 1])
    before = service._store(project_id).load()
    result = service.project("confirm_fact", project_id=project_id, fact_name="pull_dir", fact_value=[0, 0, 8])
    assert result["unchanged"] is True
    assert result["fact"]["fact_id"] == first["fact"]["fact_id"]
    assert service._store(project_id).load() == before
    service.project("confirm_fact", project_id=project_id, fact_name="pull_dir", fact_value=[1, 0, 0])
    assert service._store(project_id).load().revision > before.revision


@pytest.fixture
def service(tmp_path):
    token = set_hermes_home_override(tmp_path / "home")
    registry = AnalyzerRegistry()
    registry.register(StepAnalyzer(dependency_probe=lambda: False))
    registry.register(DrawingAnalyzer())
    registry.register(FusionAnalyzer())
    registry.register(ParasolidAnalyzer())
    instance = DFMService(
        config=DFMConfig(
            geometry_backend="pythonocc_internal",
            geometry_executable=str(tmp_path / "missing-dfm-geometry.exe"),
        ),
        registry=registry,
        reconcile_jobs=False,
    )
    try:
        yield instance, tmp_path
    finally:
        instance.close()
        reset_hermes_home_override(token)


def test_project_actions_create_add_input_status_confirm_and_list(service):
    dfm, temp = service
    created = dfm.project("create", name="Bracket", idempotency_key="create-1")
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)

    added = dfm.project("add_input", project_id=created["project_id"], path=str(source))
    confirmed = dfm.project(
        "confirm_fact",
        project_id=created["project_id"],
        fact_name="material",
        fact_value="ABS",
    )
    status = dfm.project("status", project_id=created["project_id"])
    listed = dfm.project("list")

    assert added["input"]["kind"] == "step"
    assert {item["clarification_id"] for item in added["open_clarifications"]} == {
        "clarification_process",
        "clarification_model_units",
        "clarification_pull_dir",
    }
    assert confirmed["fact"]["status"] == "confirmed"
    assert status["project"]["input_mode"] == "step"
    assert (
        next(item for item in status["project"]["facts"] if item["name"] == "material")[
            "value"
        ]
        == "ABS"
    )
    assert {
        item["clarification_id"] for item in status["project"]["open_clarifications"]
    } == {
        "clarification_process",
        "clarification_model_units",
        "clarification_pull_dir",
    }
    assert status["capabilities"]["step"]["status"] == "dependency_missing"
    assert (
        status["ontology"]["snapshot_id"] == dfm.ontology_store.identity().snapshot_id
    )
    assert listed["projects"][0]["project_id"] == created["project_id"]


def test_analysis_batch_persists_real_catalog_questions_without_per_answer_project_updates(service):
    dfm, temp = service
    project_id = dfm.project("create", name="Batch catalog answers")["project_id"]
    source = temp / "batch.step"
    source.write_bytes(STEP_PAYLOAD)
    record = dfm.project("add_input", project_id=project_id, path=str(source))["input"]
    for name, value in {"process": "injection", "model_units": "mm", "pull_dir": "+Z"}.items():
        dfm.project("confirm_fact", project_id=project_id, fact_name=name, fact_value=value)
    dfm.ontology_store.configure_geometric_bindings({"G_WALL_THK_MIN": {
        "feature_kind": "main_wall", "scope_modes": ["feature"], "direction_modes": ["none"],
        "requires_complete_inventory": [], "requires_relationships": [], "context_schema": {}}})
    store = dfm._store(project_id)
    manifest = store.update(lambda current: replace(current, features=[
        FeatureRecord("wall", "main_wall", [], 1.0, input_sha256=record["sha256"])]))
    _, snapshot = dfm.discovery._freeze_snapshot(manifest, {})
    manifest = store.update(lambda current: replace(current, discovery_snapshots=[snapshot]))
    questions = dfm._open_clarifications(manifest, phase="analysis")
    assert questions
    answers = []
    for question in questions:
        name = question.clarification_id.removeprefix("clarification_")
        choices = dfm.clarification_choices("injection", name)
        if not choices:
            assert name == "material"  # Free-text material on the PythonOCC adapter.
        answers.append({"fact_name": name, "value": choices[0] if choices else "ABS"})
    result = dfm.confirm_clarification_batch(project_id, answers,
        expected_revision=manifest.revision, expected_snapshot_id=snapshot.snapshot_id)
    assert result["revision"] == manifest.revision + 1
    saved = store.load()
    assert not dfm._open_clarifications(saved, phase="analysis")
    assert all(fact["source"] == "user" and fact["status"] == "confirmed" for fact in result["facts"])


def test_same_step_can_be_registered_for_separate_analyses(service):
    dfm, temp = service
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)
    first = dfm.project("create", name="First analysis")["project_id"]
    first_input = dfm.project("add_input", project_id=first, path=str(source))["input"]
    dfm.project("confirm_fact", project_id=first, fact_name="material", fact_value="ABS")

    second = dfm.project("create", name="Repeat analysis")["project_id"]
    second_input = dfm.project("add_input", project_id=second, path=str(source))["input"]

    assert first != second
    assert first_input["sha256"] == second_input["sha256"]
    assert not dfm.project("status", project_id=second)["project"]["facts"]
    assert any(fact["name"] == "material" and fact["value"] == "ABS"
               for fact in dfm.project("status", project_id=first)["project"]["facts"])


def test_interactive_dfm_fact_requires_real_response(service, monkeypatch):
    from tools.clarify_tool import clarify_tool
    from tools.dfm_tool import _call

    dfm, temp = service
    created = dfm.project("create", name="Interactive facts")
    project_id = created["project_id"]
    source = temp / "interactive.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    monkeypatch.setattr("tools.dfm.service.get_dfm_service", lambda: dfm)

    rejected = json.loads(
        _call(
            "project",
            {
                "action": "confirm_fact",
                "project_id": project_id,
                "fact_name": "process",
                "fact_value": "injection",
            },
        )
    )
    assert rejected["ok"] is False
    assert not any(
        item["name"] == "process"
        for item in dfm.project("status", project_id=project_id)["project"]["facts"]
    )

    invalid_answer = json.loads(
        clarify_tool(
            "请确认工艺",
            callback=lambda *_: "unsupported_process",
            dfm_project_id=project_id,
            dfm_fact_name="process",
        )
    )
    assert invalid_answer["ok"] is False
    assert not any(
        item["name"] == "process"
        for item in dfm.project("status", project_id=project_id)["project"]["facts"]
    )

    seen = []

    def answer(question, choices):
        seen.extend(choices)
        assert not any(
            item["name"] == "process"
            for item in dfm.project("status", project_id=project_id)["project"]["facts"]
        )
        return "注塑成型"

    result = json.loads(
        clarify_tool(
            "请确认工艺",
            callback=answer,
            dfm_project_id=project_id,
            dfm_fact_name="process",
        )
    )
    assert seen == ["压铸", "注塑成型"]
    assert result["dfm_fact"]["value"] == "injection"
    assert any(
        item["name"] == "process"
        for item in dfm.project("status", project_id=project_id)["project"]["facts"]
    )

    repeated = json.loads(
        clarify_tool(
            "请确认工艺",
            callback=lambda *_: "injection",
            dfm_project_id=project_id,
            dfm_fact_name="process",
        )
    )
    assert "error" in repeated


def test_dfm_questions_bind_the_active_project_and_startup_factors(
    service, monkeypatch
):
    from tools.clarify_tool import clarify_tool
    from tools.dfm_tool import _call

    dfm, temp = service
    project_id = dfm.project("create", name="Single process question")["project_id"]
    source = temp / "single-question.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    monkeypatch.setattr("tools.dfm.service.get_dfm_service", lambda: dfm)
    monkeypatch.setattr("tools.dfm_tool.get_dfm_service", lambda: dfm)
    _call(
        "project",
        {"action": "status", "project_id": project_id},
        session_id="dfm-single-question",
    )

    shown = []

    def answer_next(expected_name, answer=None):
        result = json.loads(
            clarify_tool(
                "Unbound Agent question",
                choices=["irrelevant"],
                callback=lambda question, options: (
                    shown.append((question, options))
                    or (answer if answer is not None else options[-1])
                ),
                session_id="dfm-single-question",
            )
        )
        assert result["dfm_fact"]["name"] == expected_name
        return result

    def answer_bound(name, answer):
        result = json.loads(
            clarify_tool(
                f"Confirm {name}",
                choices=["irrelevant"],
                callback=lambda question, options: (
                    shown.append((question, options)) or answer
                ),
                dfm_project_id=project_id,
                dfm_fact_name=name,
                session_id="dfm-single-question",
            )
        )
        assert result["dfm_fact"]["name"] == name
        return result

    process = answer_next("process")
    assert process["dfm_fact"]["value"] == "injection"
    assert process["next_action"] == "clarify"
    assert len(shown[0][1]) == 2
    for name, answer in (("model_units", "mm"), ("pull_dir", "+Z")):
        startup_answer = answer_bound(name, answer)
    assert startup_answer["next_action"] == "discover"
    assert len(shown) == 3
    assert (
        dfm.project("status", project_id=project_id)["project"]["open_clarifications"]
        == []
    )

    discovered = dfm.analysis("discover", project_id=project_id)
    assert discovered["open_clarifications"] == []


def test_requested_process_is_routing_state_until_confirmed_as_a_fact(service):
    dfm, temp = service
    created = dfm.project("create", name="Legacy caller", process="injection")
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)

    added = dfm.project(
        "add_input",
        project_id=created["project_id"],
        path=str(source),
    )
    status = dfm.project("status", project_id=created["project_id"])["project"]

    assert [item["clarification_id"] for item in added["open_clarifications"]] == [
        "clarification_process",
        "clarification_model_units",
        "clarification_pull_dir",
    ]
    assert not any(item["name"] == "process" for item in status["facts"])


def test_discovery_does_not_ask_rule_facts_without_a_worker_feature(service):
    dfm, temp = service
    adapter = dfm.process_registry.get("injection")
    original_requirements = adapter.fact_requirements
    adapter.fact_requirements = lambda: (
        *original_requirements(),
        FactRequirement(
            "screw_boss_only_factor",
            "Boss-only factor?",
            "analysis",
            check_ids=("check.boss.not_discovered",),
        ),
    )
    project_id = dfm.project("create", name="Scoped questions")["project_id"]
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))

    blocked = dfm.analysis("discover", project_id=project_id)

    assert blocked["ok"] is True
    assert [item["clarification_id"] for item in blocked["clarifications"]] == [
        "clarification_process",
        "clarification_model_units",
        "clarification_pull_dir",
    ]
    confirmed_process = dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="process",
        fact_value="injection",
    )
    assert confirmed_process["next_action"] == "clarify"
    blocked = dfm.analysis("discover", project_id=project_id)

    assert {item["clarification_id"] for item in blocked["clarifications"]} == {
        "clarification_model_units",
        "clarification_pull_dir",
    }
    for name, value in {"model_units": "mm", "pull_dir": "Z+"}.items():
        confirmed = dfm.project(
            "confirm_fact",
            project_id=project_id,
            fact_name=name,
            fact_value=value,
        )
    assert confirmed["next_action"] == "discover"

    discovered = dfm.analysis("discover", project_id=project_id)
    status = dfm.project("status", project_id=project_id)["project"]

    assert discovered["open_clarifications"] == []
    assert next(
        item["value"] for item in status["facts"] if item["name"] == "pull_dir"
    ) == [0.0, 0.0, 1.0]


def test_published_factor_choices_are_validated_without_fabricated_feature(service):
    dfm, _temp = service
    package_path = (
        Path(__file__).parents[3]
        / "tools/dfm/scopes/injection/ontology_snapshot_v2.json"
    )
    package = json.loads(package_path.read_text(encoding="utf-8"))
    material = next(
        item for item in package["concepts"] if item["concept_id"] == "factor.material"
    )
    material["data_schema"]["enum"] = ["ABS", "PC"]
    package["factor_options"].append({
        "factor_id": "factor.material",
        "option_code": "PC",
        "name_zh": "PC",
        "value": "PC",
        "sort_order": 20,
        "status": "active",
    })
    unhashed = {key: value for key, value in package.items() if key != "content_sha256"}
    package["content_sha256"] = hashlib.sha256(
        json.dumps(
            unhashed, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    dfm.ontology_store.install_package(package)

    project_id = dfm.project("create", name="Published factor choices")["project_id"]
    assert dfm.clarification_choices("injection", "material") == ("ABS", "PC")

    with pytest.raises(DFMError) as exc_info:
        dfm.project(
            "confirm_fact",
            project_id=project_id,
            fact_name="material",
            fact_value="glass_fiber",
        )
    assert exc_info.value.code == "fact_invalid"
    assert exc_info.value.details["allowed_values"] == ["ABS", "PC"]

    dfm.project(
        "confirm_fact", project_id=project_id, fact_name="material", fact_value="PC"
    )
    material_facts = [
        item
        for item in dfm.project("status", project_id=project_id)["project"]["facts"]
        if item["name"] == "material" and item["status"] == "confirmed"
    ]
    assert material_facts[-1]["value"] == "PC"


def test_ontology_status_reads_installed_workspace_store(service):
    dfm, _temp = service

    result = dfm.project("ontology_status")

    assert result == {
        "ok": True,
        "source": "installed_workspace",
        "ontology_database": str(dfm.ontology_store.path),
        "ontology": dfm.ontology_store.identity().to_dict(),
    }


def test_sync_ontology_uses_configured_synchronizer_and_returns_installed_identity(
    service,
):
    dfm, _temp = service
    expected_identity = dfm.ontology_store.identity().to_dict()

    class Synchronizer:
        def sync_once(self):
            return {"changed": False, "snapshot_id": expected_identity["snapshot_id"]}

    dfm.ontology_synchronizer = Synchronizer()
    result = dfm.project("sync_ontology")

    assert result == {
        "ok": True,
        "source": "remote_publication",
        "sync": {"changed": False, "snapshot_id": expected_identity["snapshot_id"]},
        "ontology_database": str(dfm.ontology_store.path),
        "ontology": expected_identity,
    }


def test_sync_ontology_requires_configured_endpoint(service):
    dfm, _temp = service

    with pytest.raises(DFMError) as exc_info:
        dfm.project("sync_ontology")

    assert exc_info.value.code == "ontology_sync_unavailable"


def test_analysis_context_exposes_bounded_ontology_to_the_agent(service):
    dfm, _temp = service
    project_id = dfm.project("create", name="Ontology context")["project_id"]
    dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="material",
        fact_value="ABS",
    )

    result = dfm.analysis(
        "context",
        project_id=project_id,
        check_id="check.main_wall_minimum_thickness",
    )

    assert result["confirmed_facts"]["material"]["value"] == "ABS"
    assert len(result["checks"]) == 1
    context = result["checks"][0]
    assert context["check"]["concept_id"] == "check.main_wall_minimum_thickness"
    assert context["rules"][0]["rule_id"] == "R_INJ_MAIN_WALL_MIN_ABS"
    assert any(item["predicate"] == "USES_OPERAND" for item in context["relations"])


def test_factor_source_policy_auto_accepts_project_metadata_observation(service):
    dfm, _temp = service
    project_id = dfm.project("create", name="Factor resolver")["project_id"]
    dfm._store(project_id).update(
        lambda current: replace(
            current,
            observations=[
                ObservationRecord(
                    observation_id="observation.material.metadata",
                    input_id="project-metadata",
                    kind="material",
                    value="ABS",
                    source_refs=["project-metadata:material@1"],
                    confidence=1.0,
                    provenance={"source": "project_metadata"},
                )
            ],
        )
    )

    dfm.analysis("discover", project_id=project_id)
    project = dfm.project("status", project_id=project_id)["project"]

    fact = next(item for item in project["facts"] if item["name"] == "material")
    observation = project["observations"][0]
    assert fact["status"] == "confirmed"
    assert fact["source"] == "project_metadata"
    assert fact["evidence_refs"] == ["project-metadata:material@1"]
    assert observation["status"] == "accepted"


def test_factor_source_policy_keeps_recognition_as_pending_observation(service):
    dfm, _temp = service
    project_id = dfm.project("create", name="Factor confirmation")["project_id"]
    dfm._store(project_id).update(
        lambda current: replace(
            current,
            observations=[
                ObservationRecord(
                    observation_id="observation.material.drawing",
                    input_id="drawing-1",
                    kind="material",
                    value="ABS",
                    source_refs=["drawing:drawing-1/annotation/7@1"],
                    confidence=0.95,
                    provenance={"source": "drawing_recognition"},
                )
            ],
        )
    )

    dfm.analysis("discover", project_id=project_id)
    project = dfm.project("status", project_id=project_id)["project"]

    assert not any(item["name"] == "material" for item in project["facts"])
    assert project["observations"][0]["status"] == "needs_confirmation"
    clarification = next(
        item
        for item in project["clarifications"]
        if item["clarification_id"] == "clarification_material"
    )
    assert clarification["status"] == "open"


def test_analysis_context_requires_one_check_id(service):
    dfm, _temp = service
    project_id = dfm.project("create", name="Bounded ontology context")["project_id"]

    with pytest.raises(DFMError) as exc_info:
        dfm.analysis("context", project_id=project_id)

    assert exc_info.value.code == "ontology_check_required"
    assert exc_info.value.details["available_check_ids"]


def test_fact_alias_units_closes_model_units_clarification(service):
    dfm, temp = service
    project_id = dfm.project("create", name="Bracket")["project_id"]
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="process",
        fact_value="injection",
    )
    dfm.analysis("discover", project_id=project_id)

    confirmed = dfm.project(
        "confirm_fact", project_id=project_id, fact_name="units", fact_value="mm"
    )
    status = dfm.project("status", project_id=project_id)

    assert confirmed["fact"]["name"] == "model_units"
    assert confirmed["fact"]["value"] == "mm"
    assert "clarification_model_units" not in {
        item["clarification_id"] for item in status["project"]["open_clarifications"]
    }
    row = next(
        item
        for item in status["project"]["clarifications"]
        if item["clarification_id"] == "clarification_model_units"
    )
    assert row["status"] == "answered"


def test_desktop_choice_labels_are_normalized_as_confirmed_facts(service):
    dfm, _temp = service
    project_id = dfm.project("create", name="Desktop choices")["project_id"]

    process = dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="process",
        fact_value="注塑成型 (Injection Molding)",
    )
    units = dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="model_units",
        fact_value="毫米 (mm)",
    )

    assert process["fact"]["value"] == "injection"
    assert units["fact"]["value"] == "mm"


def test_legacy_model_length_unit_clarification_is_reconciled(service):
    dfm, temp = service
    project_id = dfm.project("create", name="Legacy unit clarification")["project_id"]
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="process",
        fact_value="injection",
    )
    dfm.analysis("discover", project_id=project_id)
    dfm._store(project_id).update(
        lambda current: replace(
            current,
            clarifications=[
                replace(
                    item,
                    clarification_id="clarification_model_length_unit",
                )
                if item.clarification_id == "clarification_model_units"
                else item
                for item in current.clarifications
            ],
        )
    )

    dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="model_units",
        fact_value="mm",
    )
    project = dfm.project("status", project_id=project_id)["project"]

    row = next(
        item
        for item in project["clarifications"]
        if item["clarification_id"] == "clarification_model_length_unit"
    )
    assert row["status"] == "answered"
    assert row["answer"] == "mm"
    assert "clarification_model_length_unit" not in {
        item["clarification_id"] for item in project["open_clarifications"]
    }


def test_legacy_tool_main_draw_dir_clarification_uses_pull_dir(service):
    dfm, temp = service
    project_id = dfm.project("create", name="Legacy pull direction")["project_id"]
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    dfm._store(project_id).update(
        lambda current: replace(
            current,
            clarifications=[
                *current.clarifications,
                ClarificationRecord(
                    "clarification_tool_main_draw_dir",
                    "Confirm the main mold draw direction.",
                    "open",
                ),
            ],
        )
    )

    confirmed = dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="pull_dir",
        fact_value=[0, 0, 1],
    )
    project = dfm.project("status", project_id=project_id)["project"]

    assert confirmed["fact"]["name"] == "pull_dir"
    row = next(
        item
        for item in project["clarifications"]
        if item["clarification_id"] == "clarification_tool_main_draw_dir"
    )
    assert row["status"] == "answered"
    assert row["answer"] == [0, 0, 1]


def test_missing_run_id_is_recovered_only_when_unambiguous():
    one = SimpleNamespace(run_id="run_only", status="running")
    manifest = SimpleNamespace(runs=[one])
    assert DFMService._resolve_run_id(manifest, None, "status") == "run_only"

    many = SimpleNamespace(
        runs=[
            SimpleNamespace(run_id="run_a", status="succeeded"),
            SimpleNamespace(run_id="run_b", status="running"),
        ]
    )
    assert DFMService._resolve_run_id(many, None, "status") == "run_b"

    ambiguous = SimpleNamespace(
        runs=[
            SimpleNamespace(run_id="run_a", status="running"),
            SimpleNamespace(run_id="run_b", status="running"),
        ]
    )
    with pytest.raises(DFMError) as exc_info:
        DFMService._resolve_run_id(ambiguous, None, "status")
    assert exc_info.value.code == "run_id_required"


def test_injection_plan_rejects_non_v2_backend_explicitly(service):
    dfm, temp = service
    project_id = dfm.project("create", name="Bracket")["project_id"]
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))

    blocked = dfm.analysis("plan", project_id=project_id)
    assert blocked["ok"] is True
    assert blocked["status"] == "clarification_required"
    assert blocked["next_action"] == "clarify"
    assert [item["clarification_id"] for item in blocked["clarifications"]] == [
        "clarification_process",
        "clarification_model_units",
        "clarification_pull_dir",
    ]
    confirm_step_facts(dfm, project_id)
    awaiting_discovery = dfm.analysis("plan", project_id=project_id)
    assert awaiting_discovery["ok"] is True
    assert awaiting_discovery["status"] == "discovery_required"
    dfm.analysis("discover", project_id=project_id)
    with pytest.raises(DFMError) as exc_info:
        dfm.analysis("plan", project_id=project_id)
    assert exc_info.value.code == "geometry_contract_unsupported"
    assert exc_info.value.details == {
        "analyzer_key": "step",
        "required_contract": "dfm.geometry/v2",
    }


def test_occt_plan_stops_when_no_supported_rule_is_applicable(service, monkeypatch):
    dfm, temp = service
    capability = {
        "contract_version": "dfm.geometry/v2",
        "geometrics": [
            {
                "geometric_id": "G_WALL_THK_MIN",
                "feature_kind": "main_wall",
                "support_status": "supported",
                "scope_modes": ["feature"],
                "direction_modes": ["none"],
                "requires_complete_inventory": [],
                "requires_relationships": [],
                "context_schema": {},
            }
        ],
    }

    class AvailableOcctAnalyzer:
        key = "occt_cpp"
        version = "test"
        supported_inputs = ("step",)

        @staticmethod
        def capability(_context):
            return Capability(
                "occt_cpp", CapabilityStatus.AVAILABLE, "available for test"
            )

        @staticmethod
        def run(_context, _cancellation):
            raise AssertionError("a no-applicable-checks plan must not start")

    project_id = dfm.project("create", name="Unsupported OCCT rule set")["project_id"]
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    dfm.registry.register(AvailableOcctAnalyzer())
    dfm.occt_geometry_capability = capability
    dfm.ontology_store.configure_geometric_bindings(
        geometry_binding_index(capability)
    )
    monkeypatch.setattr(
        dfm,
        "_ensure_occt_geometry_capability",
        lambda _project_id: capability,
    )
    monkeypatch.setattr(
        "tools.dfm.service.compile_occt_injection_plan",
        lambda adapter, context, raw_parameters, capability: replace(
            adapter.compile(context, raw_parameters),
            rules={},
            operations=[],
            rule_bindings=[],
            binding_selectors={},
        ),
    )
    confirm_step_facts(dfm, project_id)
    dfm.analysis("discover", project_id=project_id)

    result = dfm.analysis("plan", project_id=project_id, analyzer_key="occt_cpp")

    assert result["status"] == "no_applicable_checks"
    assert result["next_action"] == "complete"
    assert result["reason_code"] == "no_applicable_supported_rules"
    assert result["supported_geometric_ids"] == sorted(
        geometry_binding_index(dfm.occt_geometry_capability or {})
    )
    assert result["ontology"]["rule_set_version"]
    assert result["published_check_ids"]
    assert "plan" not in result
    manifest = dfm.project("status", project_id=project_id)["project"]
    assert all(item["phase"] == "discovery" for item in manifest["plans"])


@pytest.mark.parametrize("published_kind", ["main_wall", "hollow_boss"])
@pytest.mark.parametrize("capability_kind", ["*", "specialized"])
@pytest.mark.parametrize("impact_scope", ["整件级", "特征实例级"])
def test_geometric_scopes_keep_catalog_types_and_analysis_questions(
    service, published_kind, capability_kind, impact_scope
):
    dfm, _temp = service
    package_path = (
        Path(__file__).parents[3]
        / "tools/dfm/scopes/injection/ontology_snapshot_v2.json"
    )
    package = json.loads(package_path.read_text(encoding="utf-8"))
    for concept in package["concepts"]:
        if concept["concept_type"] == "feature_type":
            concept["properties"]["feature_kind"] = published_kind
        elif concept["concept_id"] == "factor.material":
            concept["properties"]["impact_scope"] = impact_scope
    unhashed = {key: value for key, value in package.items() if key != "content_sha256"}
    package["content_sha256"] = hashlib.sha256(
        json.dumps(
            unhashed, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    dfm.ontology_store.install_package(package)
    dfm.ontology_store.configure_geometric_bindings({
        "G_WALL_THK_MIN": {
            "feature_kind": "*" if capability_kind == "*" else published_kind,
            "scope_modes": ["feature"],
            "direction_modes": ["none"],
            "requires_complete_inventory": [],
            "requires_relationships": [],
            "context_schema": {},
        }
    })
    other_kind = "hollow_boss" if published_kind == "main_wall" else "main_wall"
    features = [
        FeatureRecord("accepted", published_kind, [], 1.0, status="confirmed"),
        FeatureRecord("detected", published_kind, [], 1.0),
        FeatureRecord("rejected", published_kind, [], 1.0, status="rejected"),
        FeatureRecord("old", published_kind, [], 1.0, status="confirmed"),
        FeatureRecord("unrelated", other_kind, [], 1.0, status="confirmed"),
    ]
    snapshot = DiscoverySnapshotRecord(
        snapshot_id="discovery-current",
        created_at="2026-11-06T00:00:00Z",
        input_hashes={},
        observation_refs=[],
        feature_refs=[item.feature_id for item in features if item.feature_id != "old"],
        region_refs=[],
        fusion_link_refs=[],
        provider_versions={},
        content_sha256="a" * 64,
    )
    project_id = dfm.project("create", name="Catalog-scoped G")["project_id"]
    manifest = dfm._store(project_id).update(
        lambda current: replace(
            current, input_mode="step", features=features,
            discovery_snapshots=[snapshot],
        )
    )
    check_id = "check.main_wall_minimum_thickness"

    scopes = dfm._geometric_analysis_scopes(manifest, snapshot)
    assert {(item["check_id"], item["feature"].feature_id) for item in scopes} == {
        (check_id, "accepted"), (check_id, "detected")
    }
    assert dfm._applicable_analysis_check_ids(manifest, snapshot) == {check_id}
    assert dfm.clarification_feature_refs(project_id, "material") == (
        "accepted", "detected"
    )
    expected_questions = (
        {"clarification_material"}
        if impact_scope == "整件级"
        else {"clarification_material#accepted", "clarification_material#detected"}
    )
    assert {
        item.clarification_id
        for item in dfm._open_clarifications(manifest, phase="analysis")
    } == expected_questions

    # A generic capability must not invent applicability when only unrelated,
    # rejected, or out-of-snapshot features remain.
    snapshot = replace(snapshot, feature_refs=["rejected", "unrelated"])
    manifest = dfm._store(project_id).update(
        lambda current: replace(current, discovery_snapshots=[snapshot])
    )
    assert dfm._applicable_analysis_check_ids(manifest, snapshot) == set()
    assert dfm.clarification_feature_refs(project_id, "material") == ()
    assert dfm._open_clarifications(manifest, phase="analysis") == []


def test_clarification_form_metadata_uses_one_detached_project_for_all_fields(
    service, monkeypatch
):
    from tools.dfm.project.manifest import ManifestStore

    dfm, _temp = service
    project_id = dfm.project("create", name="Many pending conditions")["project_id"]
    features = [
        FeatureRecord(f"wall-{index}", "main_wall", [], 1.0, status="confirmed")
        for index in range(64)
    ]
    snapshot = DiscoverySnapshotRecord(
        snapshot_id="discovery-current", created_at="2026-12-03T00:00:00Z",
        input_hashes={}, observation_refs=[], feature_refs=[row.feature_id for row in features],
        region_refs=[], fusion_link_refs=[], provider_versions={}, content_sha256="a" * 64,
    )
    dfm._store(project_id).update(lambda current: replace(
        current, input_mode="step", features=features, discovery_snapshots=[snapshot],
    ))
    names = ["material", "material@check.main_wall_minimum_thickness", "unknown"] + [
        f"material#wall-{index}" for index in range(len(features))
    ]
    expected = {name: dfm.clarification_metadata(project_id, name) for name in names}
    original_load = ManifestStore.load
    original_definitions = dfm.ontology_store.factor_definitions
    loads, definitions = [], []

    def load(store):
        loads.append(store.project_dir)
        return original_load(store)

    def factor_definitions(process):
        definitions.append(process)
        return original_definitions(process)

    monkeypatch.setattr(ManifestStore, "load", load)
    monkeypatch.setattr(dfm.ontology_store, "factor_definitions", factor_definitions)
    actual = dfm.clarification_metadata_batch(project_id, names)
    assert actual == expected
    assert len(loads) == 1
    assert definitions == ["injection"]
    assert actual["material#wall-63"]["feature_refs"] == ["wall-63"]
    assert actual["material#wall-63"]["feature_kind"] == "main_wall"
    assert actual["material@check.main_wall_minimum_thickness"]["check_id"] == "check.main_wall_minimum_thickness"
    assert actual["unknown"]["feature_refs"] == []
    assert dfm.clarification_metadata_batch(project_id, []) == {}
    assert len(loads) == 1


@pytest.fixture
def analysis_answer_batch(service, monkeypatch):
    """A fixed, already-reviewed snapshot with ten feature-scoped conditions."""
    from tools.dfm.contracts import InputRecord
    dfm, _temp = service
    project_id = dfm.project("create", name="Atomic analysis answers")["project_id"]
    features = [FeatureRecord(f"wall-{index}", "main_wall", [], 1.0, input_sha256="a" * 64, status="confirmed")
                for index in range(10)]
    snapshot = DiscoverySnapshotRecord(
        "batch-snapshot", "2026-12-08T00:00:00Z", {}, [], [row.feature_id for row in features],
        [], [], {}, "a" * 64,
    )
    adapter = dfm.process_registry.get("injection")
    monkeypatch.setattr(adapter, "fact_requirements", lambda: (FactRequirement(
        "material", "Material?", "analysis", check_ids=("check.main_wall_minimum_thickness",),
        impact_scope="特征实例级"),))
    monkeypatch.setattr(dfm, "_geometric_analysis_scopes", lambda manifest, snapshot, **kwargs: [
        {"check_id": "check.main_wall_minimum_thickness", "feature": feature}
        for feature in manifest.features if feature.feature_id in snapshot.feature_refs])
    monkeypatch.setattr(dfm, "clarification_choices", lambda process, name: ("ABS", "PC"))
    plan = PlanRecord("batch-plan", "step", [], "ready", "2026-12-08T00:00:00Z",
                      report_metadata={"format_version": "v2", "future": {"keep": [1, {"value": "unchanged"}]}})
    store = dfm._store(project_id)
    current = store.update(lambda row: replace(
        row, process="injection", input_mode="step", features=features,
        inputs=[InputRecord("fixed-input", "step", "fixture.step", "inputs/fixture.step", 1,
                            "a" * 64, "2026-12-08T00:00:00Z")],
        discovery_snapshots=[snapshot], plans=[plan], capabilities={"future": {"keep": ["yes"]}},
        facts=[FactRecord(f"startup-{name}", name, value, "user", "confirmed")
               for name, value in [("process", "injection"), ("model_units", "mm"), ("pull_dir", [0, 0, 1])]],
        clarifications=[ClarificationRecord(f"clarification_material#{feature.feature_id}", "Material?", "open")
                        for feature in features],
    ))
    def freeze(current):
        frozen, snapshot = dfm.discovery._freeze_snapshot(current, {})
        return replace(frozen, discovery_snapshots=[replace(snapshot, snapshot_id="batch-snapshot")])
    current = store.update(freeze)
    return dfm, store, current, [{"fact_name": f"material#{feature.feature_id}", "fact_value": "ABS"}
                                for feature in features]


def test_analysis_batch_commits_once_preserves_metadata_and_replays(analysis_answer_batch, monkeypatch):
    from tools.dfm.contracts import ProjectManifest
    from tools.dfm.project import journal
    from tools.dfm.project.manifest import ManifestStore

    dfm, store, before, answers = analysis_answer_batch
    counts = {"to_dict": 0, "encode": 0, "append": 0, "workflow": 0}
    to_dict, encode, append = ProjectManifest.to_dict, journal.encode, journal.append
    def serialize(row, **kwargs):
        counts["to_dict"] += 1
        return to_dict(row, **kwargs)
    def encode_event(previous, current):
        counts["encode"] += 1
        return encode(previous, current)
    def append_event(*args):
        counts["append"] += 1
        return append(*args)
    def workflow(project_id, response):
        assert project_id == before.project_id
        counts["workflow"] += 1
        return response
    monkeypatch.setattr(ProjectManifest, "to_dict", serialize)
    monkeypatch.setattr(journal, "encode", encode_event)
    monkeypatch.setattr(journal, "append", append_event)
    monkeypatch.setattr(dfm, "_after_workflow_update", workflow)
    for answer in answers:
        dfm.project("confirm_fact", project_id=before.project_id, **answer)
    sequential = store.load()
    assert counts == {"to_dict": 20, "encode": 10, "append": 10, "workflow": 10}
    # Only this disposable fixture is reset, to compare identical fixed inputs.
    store.save(before)
    counts.update({key: 0 for key in counts})
    result = dfm.confirm_analysis_facts(before.project_id, answers,
        expected_snapshot_id="batch-snapshot", expected_revision=before.revision)
    # The shared team batch writer commits once. With no active Run there is
    # nothing to resume, so it deliberately skips workflow re-planning.
    assert counts == {"to_dict": 2, "encode": 1, "append": 1, "workflow": 0}
    assert len(result["facts"]) == len(answers) == 10
    assert result["next_action"] == "plan"
    assert result["revision"] == before.revision + 1
    after = store.load()
    public_fact = lambda fact: {key: value for key, value in fact.to_dict().items() if key != "fact_id"}
    assert [public_fact(row) for row in after.facts] == [public_fact(row) for row in sequential.facts]
    assert [fact.feature_id for fact in after.facts[3:]] == [f"wall-{i}" for i in range(10)]
    assert all(row.status == "answered" and row.answer == "ABS" for row in after.clarifications)
    assert after.plans[0].report_metadata == before.plans[0].report_metadata
    assert after.capabilities == before.capabilities
    assert after.discovery_snapshots == before.discovery_snapshots
    with pytest.raises(DFMError):
        dfm.confirm_analysis_facts(before.project_id, answers,
            expected_snapshot_id="batch-snapshot", expected_revision=before.revision)
    assert store.load() == after
    checkpoint = json.loads(store.path.read_text(encoding="utf-8"))
    replayed, _ = journal.replay(store.journal_path, checkpoint)
    assert ProjectManifest.from_dict(replayed) == after
    assert ManifestStore(store.project_dir).load() == after


@pytest.mark.parametrize("invalid", ["duplicate", "missing", "extra", "invalid_value", "stale_revision", "stale_snapshot", "feature_mismatch"])
def test_analysis_batch_invalid_answer_never_partially_commits(analysis_answer_batch, monkeypatch, invalid):
    dfm, store, before, answers = analysis_answer_batch
    revision, snapshot_id = before.revision, "batch-snapshot"
    if invalid == "duplicate":
        answers.append(dict(answers[0]))
    elif invalid == "missing":
        answers.pop()
    elif invalid == "extra":
        answers.append({"fact_name": "material#not-in-snapshot", "fact_value": "ABS"})
    elif invalid == "invalid_value":
        answers[-1]["fact_value"] = "not-a-published-material"
    elif invalid == "stale_revision":
        revision -= 1
    elif invalid == "stale_snapshot":
        snapshot_id = "old-snapshot"
    else:
        answers[-1]["feature_id"] = "other-feature"
    checkpoint, journal_before = store.path.read_bytes(), store.journal_path.read_bytes()
    monkeypatch.setattr(dfm, "_after_workflow_update", lambda *args: pytest.fail("Invalid batch resumed the workflow"))
    with pytest.raises(DFMError):
        dfm.confirm_analysis_facts(before.project_id, answers,
            expected_snapshot_id=snapshot_id, expected_revision=revision)
    assert store.load() == before
    assert store.path.read_bytes() == checkpoint
    assert store.journal_path.read_bytes() == journal_before


def test_analysis_batch_concurrent_edit_is_rechecked_under_commit_lock(analysis_answer_batch, monkeypatch):
    dfm, store, before, answers = analysis_answer_batch
    original = dfm._prepare_confirmed_fact
    newer = []
    def prepare(*args, **kwargs):
        fact = original(*args, **kwargs)
        if not newer:
            newer.append(store.update(lambda current: replace(current, name="Concurrent user edit")))
        return fact
    monkeypatch.setattr(dfm, "_prepare_confirmed_fact", prepare)
    monkeypatch.setattr(dfm, "_after_workflow_update", lambda *args: pytest.fail("Stale batch resumed the workflow"))
    with pytest.raises(DFMError) as failure:
        dfm.confirm_analysis_facts(before.project_id, answers,
            expected_snapshot_id="batch-snapshot", expected_revision=before.revision)
    assert failure.value.code == "manifest_conflict"
    assert store.load() == newer[0]
    assert store.load().facts == before.facts


def test_analysis_batch_failed_durable_write_does_not_resume(analysis_answer_batch, monkeypatch):
    from tools.dfm.project import journal
    dfm, store, before, answers = analysis_answer_batch
    def fail_write(*args):
        raise OSError("injected batch write failure")
    original = journal.append
    monkeypatch.setattr(journal, "append", fail_write)
    monkeypatch.setattr(dfm, "_after_workflow_update", lambda *args: pytest.fail("Failed batch resumed the workflow"))
    with pytest.raises(DFMError, match="could not be committed"):
        dfm.confirm_analysis_facts(before.project_id, answers,
            expected_snapshot_id="batch-snapshot", expected_revision=before.revision)
    assert store.load() == before
    monkeypatch.setattr(journal, "append", original)
    monkeypatch.setattr(dfm, "_after_workflow_update", lambda project_id, response: response)
    result = dfm.confirm_analysis_facts(before.project_id, answers,
        expected_snapshot_id="batch-snapshot", expected_revision=before.revision)
    assert len(result["facts"]) == 10


@pytest.mark.parametrize("barrier", ["failed", "pending"])
def test_analysis_batch_preserves_review_save_barrier(analysis_answer_batch, monkeypatch, barrier):
    dfm, store, before, answers = analysis_answer_batch
    before = store.update(lambda current: replace(current,
        capabilities={**current.capabilities, "review_save_failure": {"reason": "save_failed"}}
        if barrier == "failed" else current.capabilities,
        geometry_edits=[{"status": "pending"}] if barrier == "pending" else current.geometry_edits))
    monkeypatch.setattr(dfm, "_after_workflow_update", lambda *args: pytest.fail("Blocked batch resumed"))
    with pytest.raises(DFMError):
        dfm.confirm_analysis_facts(before.project_id, answers,
            expected_snapshot_id="batch-snapshot", expected_revision=before.revision)
    assert store.load() == before


def test_analysis_batch_rejects_pending_review_without_touching_durable_state(analysis_answer_batch, monkeypatch):
    dfm, store, before, answers = analysis_answer_batch
    before = store.update(lambda current: replace(current, review_groups=[ReviewGroupRecord(
        "pending-wall-review", "ordinary_structure", ["wall-0"], "b" * 64,
        "user", "pending_review", "2026-12-08T00:00:00Z", snapshot_id="batch-snapshot")]))
    checkpoint, journal_before = store.path.read_bytes(), store.journal_path.read_bytes()
    monkeypatch.setattr(dfm, "confirm_clarification_batch", lambda *args, **kwargs:
        pytest.fail("A pending review reached the batch writer"))
    with pytest.raises(DFMError) as failure:
        dfm.confirm_analysis_facts(before.project_id, answers,
            expected_snapshot_id="batch-snapshot", expected_revision=before.revision)
    assert failure.value.code == "review_group_stale"
    assert store.load() == before
    assert store.path.read_bytes() == checkpoint
    assert store.journal_path.read_bytes() == journal_before


def test_analysis_batch_unions_plan_operations_and_preserves_single_fact_semantics(analysis_answer_batch, monkeypatch):
    dfm, _store, before, _answers = analysis_answer_batch
    monkeypatch.setattr(dfm, "_affected_operations_for_fact", lambda plan, name: [f"operation-{name}"])
    facts = [FactRecord("first", "material", "ABS", "user", "confirmed"),
             FactRecord("second", "surface_finish", "smooth", "user", "confirmed")]
    after = dfm._apply_confirmed_facts(before, facts)
    assert after.plans[0].affected_operation_ids == ["operation-material", "operation-surface_finish"]
    assert after.plans[0].invalidated_by == "fact:surface_finish"
    assert after.plans[0].report_metadata == before.plans[0].report_metadata
    one = dfm._apply_confirmed_facts(before, facts[:1])
    assert one.plans[0].affected_operation_ids == ["operation-material"]
    assert one.plans[0].invalidated_by == "fact:material"


def test_plan_reads_relationships_only_for_extra_operands_and_keeps_ambiguity(service):
    dfm, _ = service
    dfm.occt_geometry_capability = {"contract_version": "dfm.geometry/v2", "geometrics": [
        {"geometric_id": gid, "feature_kind": kind, "support_status": "supported",
         "scope_modes": ["feature"], "direction_modes": ["local"], "requires_complete_inventory": [],
         "requires_relationships": [], "context_schema": {"required": []}}
        for gid, kind in (("G_RIB", "rib"), ("G_WALL", "main_wall"))
    ]}
    reads = []

    class Relationships(list):
        def __iter__(self):
            reads.append(True)
            return super().__iter__()

    links = Relationships([{"nested": [{"target": "second"}, {"target": "outside"}]}])
    features = [FeatureRecord("rib", "rib", [], 1.0, relationships=links)]
    features.extend(FeatureRecord(key, "main_wall", [], 1.0) for key in ("first", "second", "outside"))
    manifest = SimpleNamespace(features=features, capabilities={}, review_groups=[])
    snapshot = SimpleNamespace(worker_snapshot_id="w", feature_refs=["rib", "first", "second"], forming_scopes=[])
    primary = GeometricRuleBinding("b", "G_RIB", "rule", ">=", "identity")
    plan = ProcessPlan(
        process="injection", adapter_version="test", scope_id="test", scope_version="test",
        rules={}, operations=[], accepted_inputs={"step"}, rule_bindings=[primary],
        binding_selectors={"b": {"actual": {"feature_kind": "rib"}, "base": {"feature_kind": "main_wall"}}},
    )
    single = dfm._bind_geometric_scope(plan, manifest, snapshot)
    assert single.rule_bindings[0].feature_refs == ["rib"]
    assert not reads
    pair = replace(primary, additional_operands=[GeometricRuleOperand("base", "G_WALL")])
    plan = replace(plan, rule_bindings=[pair])
    bound = dfm._bind_geometric_scope(plan, manifest, snapshot)
    assert bound.rule_bindings[0].additional_operands[0].feature_refs == ["second"]
    links.append({"target": "first"})
    with pytest.raises(DFMError) as exc:
        dfm._bind_geometric_scope(plan, manifest, snapshot)
    assert exc.value.code == "analysis_operand_ambiguous"
    assert exc.value.details["feature_ids"] == ["first", "second"]


def test_geometric_binding_keeps_one_local_scope_waiting_while_another_is_ready(
    service,
):
    dfm, _temp = service
    input_sha256 = "a" * 64
    geometry_ref = GeometryRef("face", 7, input_sha256)
    feature = FeatureRecord(
        "feature-wall",
        "main_wall",
        [],
        1.0,
        input_sha256=input_sha256,
        properties={"geometry_refs": [geometry_ref.to_dict()]},
        status="confirmed",
    )
    scopes = [
        FormingScopeRecord(
            "SIDE_01",
            "snapshot_model_2",
            "local",
            None,
            "model",
            None,
            "candidate",
            [geometry_ref],
            kind="undercut",
        ),
        FormingScopeRecord(
            "SIDE_02",
            "snapshot_model_3",
            "local",
            [0.0, 1.0, 0.0],
            "model",
            "user_confirmed",
            "confirmed",
            [geometry_ref],
            kind="undercut", mechanism_kind="slider",
        ),
    ]
    review_groups = [
        ReviewGroupRecord(
            f"review.plan.{scope_id}",
            "forming_scope",
            [scope_id],
            character * 64,
            "user",
            "confirmed",
            "2026-10-21T00:00:00Z",
        )
        for scope_id, character in (("SIDE_01", "b"), ("SIDE_02", "c"))
    ]
    process_plan = ProcessPlan(
        process="injection",
        adapter_version="test",
        scope_id="injection.geometry-core",
        scope_version="test",
        rules={"rule-draft": EffectiveRule(1.0, "deg", "test")},
        operations=[],
        accepted_inputs={"step"},
        rule_bindings=[
            GeometricRuleBinding(
                "binding-draft",
                "G_WALL_IN_DRAFT",
                "rule-draft",
                ">=",
                "identity",
            )
        ],
        binding_selectors={
            "binding-draft": {"actual": {"feature_kind": "main_wall"}}
        },
    )
    dfm.occt_geometry_capability = {
        "contract_version": "dfm.geometry/v2",
        "geometrics": [
            {
                "geometric_id": "G_WALL_IN_DRAFT",
                "feature_kind": "main_wall",
                "support_status": "supported",
                "scope_modes": ["feature"],
                "direction_modes": ["local"],
                "requires_complete_inventory": [],
                "requires_relationships": [],
                "context_schema": {
                    "required": [
                        "forming_scope_id",
                        "draw_direction",
                        "coordinate_system",
                        "direction_source",
                    ]
                },
            }
        ]
    }

    bound = dfm._bind_geometric_scope(
        process_plan,
        SimpleNamespace(
            features=[feature],
            forming_scopes=scopes,
            review_groups=review_groups,
            capabilities={},
        ),
        SimpleNamespace(
            worker_snapshot_id="snapshot_model_4",
            feature_refs=[feature.feature_id],
            forming_scopes=[item.to_dict() for item in scopes],
        ),
    )

    contexts = {
        item.context["forming_scope_id"]: item.context
        for item in bound.rule_bindings
    }
    assert contexts == {
        "SIDE_01": {"forming_scope_id": "SIDE_01"},
        "SIDE_02": {
            "forming_scope_id": "SIDE_02",
            "draw_direction": [0.0, 1.0, 0.0],
            "coordinate_system": "model",
            "direction_source": "user_confirmed",
        },
    }


def test_local_direction_change_stales_direct_and_main_ownership_dependents():
    side_01 = PlanFragmentRecord(
        "fragment-side-01",
        "snapshot-model-1",
        "discovery-1",
        "v2:test",
        "a" * 64,
        [],
        ["binding-side-01"],
        [
            GeometricRequest(
                "feature-wall",
                ["G_WALL_IN_DRAFT"],
                {"forming_scope_id": "SIDE_01"},
            )
        ],
    )
    side_02 = replace(
        side_01,
        fragment_id="fragment-side-02",
        rule_binding_refs=["binding-side-02"],
        dependency_fingerprint="b" * 64,
        items=[
            GeometricRequest(
                "feature-wall",
                ["G_WALL_IN_DRAFT"],
                {"forming_scope_id": "SIDE_02"},
            )
        ],
    )
    ordinary = replace(
        side_01,
        fragment_id="fragment-ordinary",
        rule_binding_refs=["binding-thickness"],
        dependency_fingerprint="c" * 64,
        items=[GeometricRequest("feature-wall", ["G_WALL_THK_MIN"], {})],
    )
    main = replace(
        side_01,
        fragment_id="fragment-main",
        items=[GeometricRequest("feature-wall", ["G_SCOPE_DRAFT_MIN"], {"forming_scope_id": "MAIN"})],
        review_group_refs=["review-side-01-old"],
    )
    plan = PlanRecord(
        "plan-scoped-findings",
        "step",
        ["occt_cpp"],
        "ready",
        "2026-10-21T00:00:00Z",
        plan_fragments=[ordinary, side_01, side_02, main],
    )
    # Scope edits replace the review identity; old dependent fragments still
    # point at the historical group and must be invalidated through it.
    groups = [ReviewGroupRecord("review-side-01-old", "forming_scope", ["SIDE_01"],
                                "d" * 64, "user", "stale", "2026-11-06T00:00:00Z")]

    def finding(finding_id, geometric_id, forming_scope_id=None):
        return GeometricFindingRecord(
            finding_id=finding_id,
            title=finding_id,
            severity="unclassified",
            status="open",
            evaluation_ids=[f"evaluation-{finding_id}"],
            measurement_ids=[f"result-{finding_id}"],
            geometric_ids=[geometric_id],
            evidence_refs=[],
            rule_refs=[f"rule-{finding_id}"],
            recommendation="review",
            feature_refs=["feature-wall"],
            check_ids=[f"check-{finding_id}"],
            contexts=(
                [{"forming_scope_id": forming_scope_id}]
                if forming_scope_id is not None
                else [{}]
            ),
        )

    updated = DFMService._invalidate_findings_for_semantics(
        SimpleNamespace(
            plans=[plan],
            review_groups=groups,
            findings=[
                finding("side-01", "G_WALL_IN_DRAFT", "SIDE_01"),
                finding("side-02", "G_WALL_IN_DRAFT", "SIDE_02"),
                finding("ordinary", "G_WALL_THK_MIN"),
                replace(finding("main", "G_SCOPE_DRAFT_MIN", "MAIN"),
                        plan_fragment_refs=[main.fragment_id]),
            ],
        ),
        "forming_scope:SIDE_01",
    )

    by_id = {item.finding_id: item for item in updated}
    assert by_id["side-01"].validity_status == "stale"
    assert by_id["side-01"].stale_reason == "forming_scope:SIDE_01"
    assert by_id["side-02"].validity_status == "current"
    assert by_id["ordinary"].validity_status == "current"
    assert by_id["main"].validity_status == "stale"
    plans = DFMService._invalidate_plans_for_semantics(
        SimpleNamespace(review_groups=groups, plans=[
            replace(plan, plan_id="main-only", phase="analysis", plan_fragments=[main]),
            replace(plan, plan_id="unrelated", phase="analysis", plan_fragments=[ordinary, side_02]),
        ]),
        "forming_scope:SIDE_01",
    )
    assert plans[0].status == "invalidated"
    assert plans[1].status == "ready"


def test_input_or_confirmed_fact_invalidates_prior_plan(service):
    dfm, temp = service
    project_id = dfm.project("create", name="Bracket")["project_id"]
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    confirm_step_facts(dfm, project_id)
    fragment = PlanFragmentRecord(
        "fragment-ready",
        "snapshot-worker",
        "snapshot-discovery",
        "dfm.geometry/v2:test",
        "a" * 64,
        [],
        [],
        [GeometricRequest("feature-main-wall", ["G_WALL_THK_MIN"], {})],
    )
    plan = PlanRecord(
        "plan-ready",
        "step",
        ["occt_cpp"],
        "ready",
        "2026-10-21T00:00:00Z",
        process="injection",
        plan_fragments=[fragment],
    )
    dfm._store(project_id).update(
        lambda current: replace(current, plans=[*current.plans, plan])
    )

    dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="model_units",
        fact_value="inch",
    )

    with pytest.raises(DFMError) as exc_info:
        dfm.analysis("start", project_id=project_id, plan_id=plan.plan_id)
    assert exc_info.value.code == "plan_not_ready"
    assert exc_info.value.details["status"] == "invalidated"


def test_start_requires_explicit_plan_id(service):
    dfm, _temp = service
    project_id = dfm.project("create", name="Missing plan id")["project_id"]

    with pytest.raises(DFMError) as exc_info:
        dfm.analysis("start", project_id=project_id)

    assert exc_info.value.code == "plan_id_required"
    assert exc_info.value.details == {"action": "start"}


def test_analysis_only_fact_change_reuses_discovery_snapshot(service):
    dfm, temp = service
    project_id = dfm.project("create", name="Bracket")["project_id"]
    source = temp / "part.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    confirm_step_facts(dfm, project_id)
    first = dfm.analysis("discover", project_id=project_id)["snapshot"]

    dfm.project(
        "confirm_fact", project_id=project_id, fact_name="material", fact_value="PC"
    )
    second = dfm.analysis("discover", project_id=project_id)["snapshot"]

    assert second["snapshot_id"] == first["snapshot_id"]
    facts = dfm.project("status", project_id=project_id)["project"]["facts"]
    assert set(second["confirmed_fact_refs"]) == {
        item["fact_id"] for item in facts if item["name"] in {"process", "model_units"}
    }


def test_desktop_file_reference_prefix_is_accepted(service):
    dfm, temp = service
    project_id = dfm.project("create", name="Bracket")["project_id"]
    source = Path(temp / "part.step")
    source.write_bytes(STEP_PAYLOAD)

    result = dfm.project("add_input", project_id=project_id, path=f"@file:{source}")

    assert result["input"]["source_name"] == "part.step"


def test_die_casting_plan_uses_its_own_facts_scope_and_operations(service):
    dfm, temp = service
    project_id = dfm.project("create", name="Die-cast housing")["project_id"]
    source = temp / "housing.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))

    blocked = dfm.analysis("discover", project_id=project_id)

    assert [item["clarification_id"] for item in blocked["clarifications"]] == [
        "clarification_process",
        "clarification_model_units",
        "clarification_pull_dir",
    ]
    dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="process",
        fact_value="压铸",
    )
    blocked = dfm.analysis("discover", project_id=project_id)

    assert [item["clarification_id"] for item in blocked["clarifications"]] == [
        "clarification_model_units",
        "clarification_pull_dir",
    ]
    dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="model_units",
        fact_value="mm",
    )
    dfm.project(
        "confirm_fact",
        project_id=project_id,
        fact_name="pull_dir",
        fact_value="+Z",
    )
    discovery = dfm.analysis("discover", project_id=project_id)
    result = dfm.analysis("plan", project_id=project_id)
    status = dfm.project("status", project_id=project_id)

    assert result["plan"]["process"] == "die_casting"
    assert "report_metadata" not in result["plan"]
    assert result["plan"]["discovery_snapshot_refs"] == [
        discovery["snapshot"]["snapshot_id"]
    ]
    assert result["plan"]["scope_id"] == "die_casting.topology-baseline"
    assert [item["calculator_id"] for item in result["plan"]["operations"]] == [
        "load_geometry",
        "inspect_topology",
    ]
    assert status["project"]["process"] == "die_casting"
    assert status["project"]["process_source"] == "user_confirmed"


def test_parasolid_capability_is_local_and_does_not_disable_step(service):
    dfm, temp = service
    project_id = dfm.project("create", name="NX backend capability")["project_id"]
    source = temp / "part.x_t"
    source.write_text("Parasolid transmit text file\nbody data\n", encoding="ascii")
    dfm.project("add_input", project_id=project_id, path=str(source))

    status = dfm.project("status", project_id=project_id)

    assert status["project"]["inputs"][0]["format_id"] == "parasolid_xt"
    assert status["capabilities"]["parasolid"]["status"] == "dependency_missing"
    assert status["capabilities"]["step"]["status"] == "dependency_missing"


def test_invalid_injected_backend_cannot_freeze_an_empty_discovery(service, tmp_path):
    dfm, _home = service
    project_id = dfm.project("create", name="invalid backend")["project_id"]
    source = tmp_path / "model.step"
    source.write_bytes(STEP_PAYLOAD)
    dfm.project("add_input", project_id=project_id, path=str(source))
    confirm_step_facts(dfm, project_id)
    dfm.config = replace(dfm.config, geometry_backend="geometry_service")
    with pytest.raises(DFMError) as error:
        dfm.analysis("discover", project_id=project_id)
    assert error.value.code == "analyzer_not_found"
    assert not dfm._store(project_id).load().discovery_snapshots


@pytest.mark.parametrize("pending,next_action", [
    ([{"clarification_id": "material-family", "fact_name": "mat_family", "status": "open"}], "clarify"),
    ([], "confirm_discovery"),
])
def test_waiting_plan_start_points_to_the_actual_missing_input(service, pending, next_action):
    dfm, _temp = service
    project_id = dfm.project("create", name="waiting plan")["project_id"]
    plan = PlanRecord("plan-waiting", "step", ["occt_cpp"], "waiting_input", "now",
                      process="injection", phase="analysis", pending_inputs=pending)
    dfm._store(project_id).update(lambda current: replace(current, plans=[plan]))
    with pytest.raises(DFMError) as error:
        dfm.analysis("start", project_id=project_id, plan_id=plan.plan_id)
    assert error.value.code == "plan_not_ready"
    assert error.value.details["next_action"] == next_action
    assert error.value.details["pending_inputs"] == pending
