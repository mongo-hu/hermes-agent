"""Desktop HTTP requests use the same DFM confirmation entry points as the Agent."""

from unittest.mock import Mock

import pytest

from tools.dfm.errors import DFMError


@pytest.fixture
def api(monkeypatch):
    from fastapi.testclient import TestClient
    import hermes_cli.web_server as server
    import tools.dfm.service as service_module

    state = {
        "ok": True,
        "project_id": "dfm_test",
        "revision": 7,
        "features": [],
        "review_groups": [
            {"kind": "forming_scope", "status": "pending_review", "target_refs": ["SIDE"]},
        ],
        "forming_scopes": [
            {
                "forming_scope_id": "SIDE",
                "kind": "undercut",
                "mode": "local", "mechanism_kind": "undetermined",
                "undercut_geometry_refs": [], "candidate_solutions": [],
                "geometry_refs": [{"kind": "face", "index": 12}],
            }
        ],
    }
    service = Mock()
    service.analysis.side_effect = lambda action, **params: state
    monkeypatch.setattr(service_module, "get_dfm_service", lambda: service)
    client = TestClient(
        server.app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {server._SESSION_TOKEN}"},
    )
    return client, service


def test_compact_confirmation_returns_receipt_without_loading_full_review_context(api):
    client, service = api
    receipt = {"ok": True, "project_id": "dfm_test", "revision": 8, "snapshot_id": "snapshot",
               "review_update": {"confirmed_review_group_ids": ["group"], "pending_count": 0}}
    service.analysis.side_effect = None
    service.analysis.return_value = receipt
    response = client.post("/api/dfm/projects/dfm_test/discovery/review/confirm", json={
        "review_group_ids": ["group"], "expected_revision": 7, "expected_snapshot_id": "snapshot", "compact": True})
    assert response.status_code == 200
    assert response.json() == receipt
    service.analysis.assert_called_once_with("confirm_discovery", project_id="dfm_test", review_group_ids=["group"],
        expected_revision=7, expected_snapshot_id="snapshot", compact=True)


def test_review_context_is_read_only_and_confirmation_keeps_revision_and_group_ids(api):
    client, service = api
    assert client.get("/api/dfm/projects/dfm_test/discovery/review").status_code == 200
    service.analysis.assert_called_once_with("review_context", project_id="dfm_test")
    result = client.post(
        "/api/dfm/projects/dfm_test/discovery/review/confirm",
        json={"review_group_ids": ["group1"], "expected_revision": 7},
    )
    assert result.status_code == 200, result.text
    assert service.analysis.call_args_list[-2].kwargs == {
        "project_id": "dfm_test",
        "review_group_ids": ["group1"],
        "expected_revision": 7,
    }


def test_confirmation_preserves_rebased_notice_when_loading_fresh_response(api):
    client, service = api
    state = service.analysis("review_context", project_id="dfm_test")
    service.analysis.side_effect = lambda action, **params: (
        {**state, "review_rebased": True} if action == "confirm_discovery" else state)
    response = client.post("/api/dfm/projects/dfm_test/discovery/review/confirm",
        json={"review_group_ids": ["unchanged-group"], "expected_revision": 6, "expected_snapshot_id": "old-review"})
    assert response.status_code == 200, response.text
    assert response.json()["review_rebased"] is True


def test_large_review_responses_bypass_event_loop_dictionary_encoding(api, monkeypatch):
    import fastapi.routing
    original = fastapi.routing.jsonable_encoder
    def reject_review_on_loop(value, *args, **kwargs):
        if isinstance(value, dict) and value.get("project_id") == "dfm_test":
            raise AssertionError("DFM responses must be encoded in the route worker thread")
        return original(value, *args, **kwargs)
    monkeypatch.setattr(fastapi.routing, "jsonable_encoder", reject_review_on_loop)
    client, _ = api
    result = client.get("/api/dfm/projects/dfm_test/discovery/review")
    assert result.status_code == 200 and result.json()["project_id"] == "dfm_test"
    result = client.post("/api/dfm/projects/dfm_test/discovery/review/confirm",
                         json={"review_group_ids": ["group1"], "expected_revision": 7})
    assert result.status_code == 200 and result.json()["revision"] == 7


def test_direction_uses_current_server_geometry_and_user_supplied_vector(api):
    client, service = api
    result = client.post(
        "/api/dfm/projects/dfm_test/discovery/review/direction",
        json={
            "forming_scope_id": "SIDE",
            "draw_direction": [1, 2, 0],
            "expected_revision": 7,
        },
    )
    assert result.status_code == 200, result.text
    call = service.analysis.call_args_list[-2]
    assert call.args == ("stage_forming_direction",)
    scope = call.kwargs["forming_scope"]
    assert scope["geometry_refs"] == [{"kind": "face", "index": 12}]
    assert scope["kind"] == "undercut"
    assert scope["draw_direction"] == [1, 2, 0]
    assert scope["direction_source"] == "user_confirmed"


def test_partial_plan_route_preserves_unknown_direction_and_explicit_mechanism(api):
    client, service = api
    result = client.post("/api/dfm/projects/dfm_test/discovery/review/direction", json={
        "forming_scope_id": "SIDE", "draw_direction": None, "mechanism_kind": "lifter", "expected_revision": 7})
    assert result.status_code == 200, result.text
    call = service.analysis.call_args_list[-2]
    assert call.args == ("stage_forming_direction",)
    assert call.kwargs["forming_scope"]["draw_direction"] is None
    assert call.kwargs["forming_scope"]["mechanism_kind"] == "lifter"


def test_explicit_plan_confirmation_submits_all_edits_without_staging(api):
    client, service = api
    fields = {
        "forming_scope_id": "SIDE", "draw_direction": [0, 1, 0], "mechanism_kind": "slider",
        "geometry_refs": [{"kind": "face", "index": 10}, {"kind": "face", "index": 11}],
        "undercut_geometry_refs": [{"kind": "face", "index": 11}],
    }
    result = client.post("/api/dfm/projects/dfm_test/discovery/review/direction", json={
        **fields, "action": "confirm", "expected_revision": 7, "expected_snapshot_id": "snapshot-reviewed"})
    assert result.status_code == 200, result.text
    mutations = [call for call in service.analysis.call_args_list if call.args != ("review_context",)]
    assert len(mutations) == 1 and mutations[0].args == ("revise_forming_scopes",)
    assert mutations[0].kwargs == {
        "project_id": "dfm_test", "expected_revision": 7, "expected_snapshot_id": "snapshot-reviewed",
        "forming_scopes": [{**fields, "kind": "undercut", "mode": "local", "candidate_solutions": [],
                            "coordinate_system": "model", "direction_source": "user_confirmed"}],
    }


def test_direction_rejects_unknown_action_instead_of_silently_saving_a_draft(api):
    client, service = api
    result = client.post("/api/dfm/projects/dfm_test/discovery/review/direction", json={
        "forming_scope_id": "SIDE", "draw_direction": [1, 0, 0], "action": "accept", "expected_revision": 7})
    assert result.status_code == 422
    service.analysis.assert_not_called()


def test_main_direction_route_uses_confirmation_instead_of_local_staging(api):
    client, service = api
    state = service.analysis("review_context")
    state["forming_scopes"][0].update(mode="main", kind="main_forming", mechanism_kind="none")
    service.reset_mock()
    result = client.post("/api/dfm/projects/dfm_test/discovery/review/direction", json={
        "forming_scope_id": "SIDE", "draw_direction": [0, 0, 1], "expected_revision": 7})
    assert result.status_code == 200, result.text
    call = service.analysis.call_args_list[-2]
    assert call.args == ("revise_forming_scopes",)
    assert call.kwargs["forming_scopes"][0]["mechanism_kind"] == "none"


def test_unreviewed_undercut_direction_is_staged_instead_of_confirmed(api):
    client, service = api
    state = service.analysis("review_context")
    state["review_groups"] = []
    service.reset_mock()
    result = client.post("/api/dfm/projects/dfm_test/discovery/review/direction", json={
        "forming_scope_id": "SIDE", "draw_direction": [1, 0, 0], "expected_revision": 7})
    assert result.status_code == 200, result.text
    call = service.analysis.call_args_list[-2]
    assert call.args == ("stage_forming_direction",)
    assert call.kwargs["forming_scope"]["draw_direction"] == [1, 0, 0]


def test_edit_prepare_keeps_review_snapshot_pinned(api):
    client, service = api
    result = client.post("/api/dfm/projects/dfm_test/discovery/review/prepare", json={
        "expected_revision": 7, "expected_snapshot_id": "snapshot-reviewed"})
    assert result.status_code == 200, result.text
    service.analysis.assert_called_once_with("prepare_review", project_id="dfm_test",
        expected_revision=7, expected_snapshot_id="snapshot-reviewed")


def test_attribute_edit_preserves_identity_geometry_and_revision(api):
    client, service = api
    rows = [
        {
            "annotation_id": "a",
            "kind": "appearance",
            "value": "appearance",
            "geometry_refs": [{"kind": "face", "index": 12}],
        }
    ]
    result = client.patch(
        "/api/dfm/projects/dfm_test/discovery/annotations",
        json={
            "annotations": rows,
            "retire_annotation_ids": ["old"],
            "expected_revision": 7,
        },
    )
    assert result.status_code == 200, result.text
    service.analysis.assert_called_once_with(
        "revise_annotations",
        project_id="dfm_test",
        annotations=rows,
        retire_annotation_ids=["old"],
        expected_revision=7,
    )
    service.analysis.side_effect = DFMError("geometry_edit_conflict", "stale")
    result = client.patch(
        "/api/dfm/projects/dfm_test/discovery/annotations",
        json={"annotations": rows, "expected_revision": 7},
    )
    assert result.status_code == 409


def test_empty_selection_does_not_implicitly_confirm_everything(api):
    client, service = api
    result = client.post(
        "/api/dfm/projects/dfm_test/discovery/review/confirm",
        json={"review_group_ids": [], "expected_revision": 7},
    )
    assert result.status_code == 400
    service.analysis.assert_not_called()


def test_review_snapshot_condition_is_forwarded_to_all_mutation_routes(api):
    client, service = api
    requests = [
        ("POST", "review/confirm", {"review_group_ids": ["group1"]}),
        ("POST", "review/remove", {"review_group_id": "group1"}),
        (
            "POST",
            "review/direction",
            {"forming_scope_id": "SIDE", "draw_direction": [1, 0, 0]},
        ),
        ("PATCH", "annotations", {"annotations": [{"annotation_id": "a"}]}),
        ("PATCH", "features/BOSS", {"geometry_refs": [{"kind": "face", "index": 12}]}),
        ("PATCH", "scopes/SIDE", {"geometry_refs": [{"kind": "face", "index": 12}]}),
    ]
    for method, suffix, fields in requests:
        service.analysis.reset_mock()
        response = client.request(
            method,
            f"/api/dfm/projects/dfm_test/discovery/{suffix}",
            json={
                **fields,
                "expected_revision": 7,
                "expected_snapshot_id": "discovery.snapshot.test",
            },
        )
        assert response.status_code == 200, response.text
        assert any(
            call.kwargs.get("expected_snapshot_id") == "discovery.snapshot.test"
            for call in service.analysis.call_args_list
        )


def test_conflict_is_reported_as_conflict_and_geometry_refs_are_not_dropped(api):
    client, service = api
    service.analysis.side_effect = DFMError("manifest_conflict", "changed")
    result = client.post(
        "/api/dfm/projects/dfm_test/discovery/review/confirm",
        json={"review_group_ids": ["group1"], "expected_revision": 7},
    )
    assert result.status_code == 409
    service.analysis.side_effect = lambda action, **params: {
        "revision": 8,
        "geometry_refs": params["geometry_refs"],
    }
    refs = [
        {
            "kind": "face",
            "index": 12,
            "input_sha256": "a" * 64,
            "topology_snapshot_id": "topo",
            "entity_id": "face12",
        }
    ]
    result = client.patch(
        "/api/dfm/projects/dfm_test/discovery/features/feature1",
        json={"geometry_refs": refs, "expected_revision": 7},
    )
    assert result.status_code == 200, result.text
    assert service.analysis.call_args.kwargs["geometry_refs"] == refs
    assert "face_indices" not in service.analysis.call_args.kwargs


def test_scope_geometry_edit_preserves_full_refs_and_returns_updated_review_context(
    api,
):
    client, service = api
    state = service.analysis("review_context")
    service.reset_mock()
    service.analysis.side_effect = lambda action, **params: (
        {"revision": 8, "viewer_manifest": "/project/current-viewer.json", "unchanged": False}
        if action == "update_forming_scope_geometry" else {**state, "revision": 8}
    )
    refs = [
        {
            "kind": "face",
            "index": 12,
            "input_sha256": "a" * 64,
            "topology_snapshot_id": "topo",
            "entity_id": "face12",
        }
    ]
    result = client.patch(
        "/api/dfm/projects/dfm_test/discovery/scopes/SIDE",
        json={"geometry_refs": refs, "expected_revision": 7},
    )
    assert result.status_code == 200, result.text
    assert result.json()["viewer_manifest"] == "/project/current-viewer.json"
    assert result.json()["revision"] == 8
    assert result.json()["unchanged"] is False
    call = service.analysis.call_args_list[-2]
    assert call.args == ("update_forming_scope_geometry",)
    assert call.kwargs == {
        "project_id": "dfm_test",
        "forming_scope_id": "SIDE",
        "geometry_refs": refs,
        "face_role": "forming",
        "expected_revision": 7,
    }
    service.analysis.side_effect = lambda action, **params: {**state, "unchanged": True}
    unchanged = client.patch("/api/dfm/projects/dfm_test/discovery/scopes/SIDE",
        json={"geometry_refs": refs, "expected_revision": 7})
    assert unchanged.json()["unchanged"] is True
    service.analysis.side_effect = DFMError(
        "geometry_edit_conflict", "another edit committed"
    )
    assert (
        client.patch(
            "/api/dfm/projects/dfm_test/discovery/scopes/SIDE",
            json={"geometry_refs": refs, "expected_revision": 7},
        ).status_code
        == 409
    )


def test_remove_one_review_item_returns_context_and_viewer_without_dropping_identity(api):
    client, service = api
    state = {"revision": 8, "features": [], "review_groups": [], "viewer_manifest": "/project/review.json"}
    service.analysis.side_effect = lambda action, **params: state
    payload = {"review_group_id": "group1", "expected_revision": 7, "expected_snapshot_id": "snapshot1"}
    response = client.post("/api/dfm/projects/dfm_test/discovery/review/remove", json=payload)
    assert response.status_code == 200
    assert response.json() == state
    service.analysis.assert_called_once_with("remove_review_group", project_id="dfm_test", **payload)
    for code in ("manifest_conflict", "review_group_stale", "geometry_edit_conflict"):
        service.analysis.side_effect = DFMError(code, "refresh required")
        assert client.post("/api/dfm/projects/dfm_test/discovery/review/remove", json=payload).status_code == 409


@pytest.mark.parametrize("change", [
    {"review_group_id": ""}, {"review_group_id": ["one", "two"]},
    {"expected_snapshot_id": ""}, {"expected_snapshot_id": None}, {"expected_revision": True},
])
def test_remove_requires_one_item_and_explicit_current_snapshot(api, change):
    client, service = api
    payload = {"review_group_id": "group1", "expected_revision": 7, "expected_snapshot_id": "snapshot1", **change}
    assert client.post("/api/dfm/projects/dfm_test/discovery/review/remove", json=payload).status_code == 422
    service.analysis.assert_not_called()
