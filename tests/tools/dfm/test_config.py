import pytest

from tools.dfm.config import (
    DFMConfig,
    GEOMETRY_BACKEND_OCCT_CPP_EXTERNAL,
    GEOMETRY_BACKEND_PYTHONOCC_INTERNAL,
    load_dfm_config,
)
from tools.dfm.errors import DFMError


def test_dfm_config_defaults_match_m0_contract():
    config = load_dfm_config({})

    assert config == DFMConfig(
        runtime_python="auto",
        default_process="injection",
        max_concurrent_runs=1,
        timeout_seconds=900,
        max_file_size_mb=200,
        max_pages=50,
        keep_failed_runs=True,
        max_evidence_markers_per_image=10,
        drawing_enabled=True,
        geometry_backend=GEOMETRY_BACKEND_OCCT_CPP_EXTERNAL,
    )


def test_dfm_config_reads_nested_values():
    config = load_dfm_config({
        "dfm": {
            "runtime": {
                "python": "C:/dfm/python.exe",
                "max_concurrent_runs": 2,
                "timeout_seconds": 120,
            },
            "intake": {"max_file_size_mb": 12, "max_pages": 8},
            "defaults": {"process": "injection"},
            "retention": {"keep_failed_runs": False},
            "evidence": {"max_markers_per_image": 7},
            "nx": {
                "endpoint": "https://nx.example.internal/",
                "request_timeout_seconds": 15,
                "poll_interval_seconds": 1,
            },
            "drawing": {
                "enabled": True,
            },
            "geometry": {"backend": "pythonocc_internal"},
        }
    })

    assert config.runtime_python == "C:/dfm/python.exe"
    assert config.default_process == "injection"
    assert config.max_concurrent_runs == 2
    assert config.timeout_seconds == 120
    assert config.max_file_size_mb == 12
    assert config.max_pages == 8
    assert config.keep_failed_runs is False
    assert config.max_evidence_markers_per_image == 7
    assert config.nx_endpoint == "https://nx.example.internal"
    assert config.nx_request_timeout_seconds == 15
    assert config.nx_poll_interval_seconds == 1
    assert config.geometry_backend == GEOMETRY_BACKEND_PYTHONOCC_INTERNAL
    assert config.geometry_analyzer_key == "step"


def test_dfm_config_reads_legacy_evidence_limit_as_marker_density():
    config = load_dfm_config({
        "dfm": {"evidence": {"max_rendered_findings": 6}}
    })

    assert config.max_evidence_markers_per_image == 6


@pytest.mark.parametrize("report, expected", [("{}", True), ("{enabled: false}", False)])
def test_report_default_and_opt_out_from_profile(tmp_path, monkeypatch, report, expected):
    from hermes_cli import config

    path = tmp_path / "config.yaml"
    path.write_text(f"dfm:\n  report: {report}\n", encoding="utf-8")
    monkeypatch.setattr(config, "get_config_path", lambda: path)

    assert load_dfm_config().report_enabled is expected


def test_report_policy_does_not_replace_analysis_timeout():
    config = load_dfm_config({"dfm": {
        "runtime": {"timeout_seconds": 321},
        "report": {"enabled": True, "ai_enabled": False, "ai_budget_seconds": 45},
    }})

    assert config.report_enabled is True
    assert config.report_ai_enabled is False
    assert load_dfm_config({}).report_ai_enabled is True
    assert config.report_ai_budget_seconds == 45
    assert config.timeout_seconds == 321
    assert load_dfm_config({}).report_enabled is True


@pytest.mark.parametrize("report", [
    None, [], "enabled", {"enabled": "false"}, {"enabled": 1},
    {"ai_budget_seconds": 0}, {"ai_budget_seconds": -1},
    {"ai_budget_seconds": True}, {"ai_budget_seconds": 1.5},
    {"ai_enabled": "false"}, {"ai_enabled": 0},
])
def test_report_policy_rejects_ambiguous_or_unbounded_budget(report):
    with pytest.raises(DFMError) as error:
        load_dfm_config({"dfm": {"report": report}})
    assert error.value.code == "config_invalid"


def test_geometry_rpc_and_job_budgets_are_independent_and_explicit_values_win():
    config = load_dfm_config({"dfm": {"geometry": {"timeout_seconds": 900,
        "request_timeout_seconds": 120, "job_timeout_seconds": 3600, "batch_max_requests": 32}}})
    assert config.geometry_request_timeout_seconds == 120
    assert config.geometry_job_timeout_seconds == 3600
    assert config.geometry_batch_max_requests == 32
    assert load_dfm_config({"dfm": {"geometry": {"timeout_seconds": 1800}}}).geometry_job_timeout_seconds == 1800


@pytest.mark.parametrize("field", ["request_timeout_seconds", "job_timeout_seconds", "batch_max_requests"])
@pytest.mark.parametrize("value", [0, -1, True, "slow"])
def test_geometry_execution_settings_require_positive_integers(field, value):
    with pytest.raises(DFMError) as error:
        load_dfm_config({"dfm": {"geometry": {field: value}}})
    assert error.value.details["path"] == "dfm.geometry." + field


@pytest.mark.parametrize(
    ("legacy", "canonical", "analyzer_key"),
    [
        ("occt_cpp", GEOMETRY_BACKEND_OCCT_CPP_EXTERNAL, "occt_cpp"),
        ("step", GEOMETRY_BACKEND_PYTHONOCC_INTERNAL, "step"),
    ],
)
def test_dfm_config_normalizes_legacy_geometry_backend_names(
    legacy, canonical, analyzer_key
):
    config = load_dfm_config({"dfm": {"geometry": {"backend": legacy}}})

    assert config.geometry_backend == canonical
    assert config.geometry_analyzer_key == analyzer_key


def test_dfm_config_reads_ontology_sync_contract():
    config = load_dfm_config(
        {
            "dfm": {
                "ontology": {
                    "endpoint": "https://dfm.example/",
                    "process": "injection",
                    "organization_id": "org-1",
                    "sync_interval_seconds": 60,
                    "request_timeout_seconds": 10,
                    "pinned_snapshot_id": "ontology.injection@2",
                }
            }
        }
    )

    assert config.ontology_endpoint == "https://dfm.example"
    assert config.ontology_organization_id == "org-1"
    assert config.ontology_sync_interval_seconds == 60
    assert config.ontology_pinned_snapshot_id == "ontology.injection@2"


def test_dfm_endpoint_enables_ontology_sync_without_an_extra_switch():
    config = load_dfm_config(
        {"dfm": {"ontology": {"endpoint": "http://127.0.0.1:8000"}}}
    )

    assert config.ontology_endpoint == "http://127.0.0.1:8000"


def test_dfm_config_normalizes_the_m0_process_name():
    config = load_dfm_config({"dfm": {"defaults": {"process": "injection_molding"}}})

    assert config.default_process == "injection"


@pytest.mark.parametrize(
    "mapping",
    [
        {"dfm": {"runtime": {"max_concurrent_runs": 0}}},
        {"dfm": {"runtime": {"timeout_seconds": "slow"}}},
        {"dfm": {"intake": {"max_file_size_mb": -1}}},
        {"dfm": {"retention": {"keep_failed_runs": "yes"}}},
        {"dfm": {"evidence": {"max_markers_per_image": 0}}},
        {"dfm": {"drawing": {"enabled": "yes"}}},
        {"dfm": {"geometry": {"backend": ""}}},
    ],
)
def test_dfm_config_rejects_invalid_values(mapping):
    with pytest.raises(DFMError) as exc_info:
        load_dfm_config(mapping)

    assert exc_info.value.code == "config_invalid"


@pytest.mark.parametrize("backend", ["geometry_service", "occt_cpp_typo"])
def test_dfm_config_rejects_unregistered_geometry_backends(backend):
    with pytest.raises(DFMError) as error:
        load_dfm_config({"dfm": {"geometry": {"backend": backend}}})
    assert error.value.code == "config_invalid"
    assert error.value.details["path"] == "dfm.geometry.backend"
    assert error.value.details["value"] == backend
    assert GEOMETRY_BACKEND_OCCT_CPP_EXTERNAL in error.value.details["supported_values"]
