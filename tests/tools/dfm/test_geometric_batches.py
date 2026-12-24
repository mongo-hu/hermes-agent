from dataclasses import replace

from tools.dfm.contracts import GeometricRequest, PlanFragmentRecord, PlanRecord
from tools.dfm.runtime.geometric_batches import PublicationWindow, next_geometric_batch


def test_snapshot_approvals_survive_plan_storage_without_expanding_fragment_dependencies():
    from tools.dfm.review_approvals import plan_snapshot_approvals

    own = replace(fragment("own", "G_WIDTH"), review_approvals={"forming_scope_ids": ["MAIN"]})
    frozen = replace(plan(own), snapshot_review_approvals={"s1": {
        "forming_scope_ids": ["MAIN", "SIDE"], "annotation_ids": ["APPEARANCE"],
    }})
    wire = frozen.to_dict()
    restored = PlanRecord.from_dict(wire)
    wire["snapshot_review_approvals"]["s1"]["forming_scope_ids"].clear()
    assert plan_snapshot_approvals(restored, "s1") == {
        "forming_scope_ids": ["MAIN", "SIDE"], "annotation_ids": ["APPEARANCE"],
    }
    assert restored.plan_fragments[0].review_approvals == {"forming_scope_ids": ["MAIN"]}


def test_saved_plan_without_snapshot_ledger_only_reuses_its_own_frozen_approvals():
    from tools.dfm.review_approvals import plan_snapshot_approvals

    main = replace(fragment("main", "G_A"), review_approvals={"forming_scope_ids": ["MAIN"]})
    side = replace(fragment("side", "G_B"), review_approvals={"forming_scope_ids": ["SIDE"]})
    other = replace(fragment("other", "G_C", snapshot="s2"),
                    review_approvals={"forming_scope_ids": ["UNRELATED"]})
    assert plan_snapshot_approvals(plan(main, side, other), "s1") == {
        "forming_scope_ids": ["MAIN", "SIDE"],
    }


def test_local_worker_completion_does_not_complete_the_whole_analysis(tmp_path):
    from types import SimpleNamespace
    from tools.dfm.analyzers.base import AnalyzerContext, CancellationToken
    from tools.dfm.analyzers.occt import OcctAnalyzer

    events, requests = [], []
    def call(project_id, method, params):
        requests.append(params)
        return {"job_id": "job"}
    def wait_job(*args, **kwargs):
        for stage, percent in [("geometrics.compute.group_done", 100), ("thin_steel.finalize", 100), ("completed", 100)]:
            kwargs["on_progress"]({"progress": {"stage": stage, "percent": percent}})
        return {"results": []}
    analyzer = OcctAnalyzer(None, session_pool=SimpleNamespace(call=call, wait_job=wait_job))
    context = AnalyzerContext("project", tmp_path, "step", [], event_sink=events.append)
    approvals = {"forming_scope_ids": ["MAIN", "SIDE"]}
    analyzer._compute_batch(context, CancellationToken(), "s1", [], include_scan=True,
                            review_approvals=approvals, progress_range=(14, 21))
    assert [event.percent for event in events] == [14, 14, 14, 21]
    assert events[-1].stage == "geometrics.batch.completed"
    assert requests[0]["review_approvals"] == approvals


def test_only_observed_completed_requests_advance_batch_progress(tmp_path):
    from types import SimpleNamespace
    from tools.dfm.analyzers.base import AnalyzerContext, CancellationToken
    from tools.dfm.analyzers.occt import OcctAnalyzer

    events = []
    def wait_job(*args, on_progress, **kwargs):
        for feature, metrics in [("A", ["G1", "G2"]), ("A", ["G1", "G2"]), ("B", ["G1", "G2"])]:
            on_progress({"progress": {"stage": "geometrics.compute.group_done", "percent": 100,
                                      "details": {"feature_id": feature, "feature_count": 1,
                                                  "geometric_ids": metrics}}})
        on_progress({"progress": {"stage": "thin_steel.sections", "percent": 10}})
        on_progress({"progress": {"stage": "completed", "percent": 100}})
        return {"results": []}

    pool = SimpleNamespace(call=lambda *args: {"job_id": "job"}, wait_job=wait_job)
    analyzer = OcctAnalyzer(None, session_pool=pool)
    context = AnalyzerContext("project", tmp_path, "step", [], event_sink=events.append)
    items = [{"feature_id": f, "geometric_ids": ["G1", "G2"]} for f in ("A", "B")]
    analyzer._compute_batch(context, CancellationToken(), "s1", items, include_scan=True, progress_range=(10, 20))
    assert [event.percent for event in events] == [10, 15, 15, 19, 19, 20]


def test_batches_do_not_mix_different_approval_versions_of_the_same_snapshot():
    one = replace(fragment("a", "G_A"), review_approvals={"forming_scope_ids": ["MAIN"]})
    two = replace(fragment("b", "G_B"), review_approvals={"forming_scope_ids": ["MAIN", "SIDE"]})
    batch = next_geometric_batch(plan(one, two), set(), max_requests=64)
    assert batch.fragment_refs == {"a"}


def test_snapshot_ledger_batches_different_dependencies_without_changing_them():
    import pytest
    from tools.dfm.errors import DFMError

    one = replace(fragment("a", "G_A", feature="BOSS_A"), review_approvals={"forming_scope_ids": ["MAIN"]})
    two = replace(fragment("b", "G_B", feature="BOSS_B"), review_approvals={"forming_scope_ids": ["SIDE"]})
    frozen = replace(plan(one, two), snapshot_review_approvals={"s1": {"forming_scope_ids": ["MAIN", "SIDE"]}})
    frozen.validate()
    for preserve in (False, True):
        batch = next_geometric_batch(frozen, set(), max_requests=64, preserve_feature_groups=preserve)
        assert batch.fragment_refs == {"a", "b"}
        assert [f.review_approvals for f in batch.fragments] == [one.review_approvals, two.review_approvals]
    incomplete = replace(frozen, snapshot_review_approvals={"s1": {"forming_scope_ids": ["MAIN"]}})
    with pytest.raises(DFMError) as failure:
        incomplete.validate()
    assert failure.value.code == "plan_review_approvals_invalid"


def test_plan_resolves_operands_by_feature_and_exact_context_without_accepting_another_target():
    import pytest
    from tools.dfm.contracts import EffectiveRule, GeometricRuleBinding
    from tools.dfm.errors import DFMError

    context = {"draw_direction": [0, 0, 1], "options": {"mode": "local"}}
    value = replace(plan(fragment("boss", "G_WIDTH", feature="BOSS", context=context),
                         fragment("rib", "G_WIDTH", feature="RIB", context={})),
                    rules={"width": EffectiveRule(1, "mm", "test")},
                    rule_bindings=[GeometricRuleBinding("width", "G_WIDTH", "width", ">=", "identity",
                                                       feature_refs=["BOSS"], context=context)])
    value.validate()
    for target, changed_context in [(["RIB"], context), (["MISSING"], context),
                                    (["BOSS", "RIB"], context), (["BOSS"], {})]:
        invalid = replace(value, rule_bindings=[replace(value.rule_bindings[0], feature_refs=target, context=changed_context)])
        with pytest.raises(DFMError) as failure:
            invalid.validate()
        assert failure.value.code == "plan_rule_binding_invalid"


def bounded_batch(*args, **kwargs):
    return next_geometric_batch(*args, max_requests=8, **kwargs)


def test_only_last_batch_for_a_snapshot_completes_its_metric_phase():
    first = fragment("first", "G_A")
    second = fragment("second", "G_B")
    waiting = fragment("waiting", "G_C", status="waiting_input")
    other_snapshot = fragment("other", "G_D", snapshot="s2")
    current_plan = plan(first, second, waiting, other_snapshot)
    batch = next_geometric_batch(current_plan, set(), max_requests=1)
    assert batch is not None
    assert not batch.completes_snapshot_phase(current_plan, set())
    completed = set(batch.fragment_refs)
    last = next_geometric_batch(current_plan, completed, max_requests=1)
    assert last is not None
    assert last.snapshot_id == first.snapshot_id
    assert last.completes_snapshot_phase(current_plan, completed)


def fragment(
    identity,
    g,
    *,
    feature="BOSS",
    snapshot="s1",
    bindings=("ratio",),
    status="ready",
    context=None,
):
    return PlanFragmentRecord(
        identity,
        snapshot,
        "discovery",
        "worker:v2",
        "a" * 64,
        [],
        list(bindings),
        [GeometricRequest(feature, [g], context or {})],
        status=status,
    )


def plan(*fragments):
    return PlanRecord(
        "plan", "step", ["occt_cpp"], "ready", "now", plan_fragments=list(fragments)
    )


def test_first_batch_completes_shared_check_instead_of_sending_one_operand():
    own = fragment("own", "G_OWN", bindings=("own", "ratio"))
    ref = fragment("ref", "G_REF")
    other = fragment("other", "G_OTHER", feature="OTHER", bindings=("other",))
    batch = bounded_batch(plan(own, other, ref), set())
    assert batch.fragment_refs == {"own", "ref"}
    assert batch.items() == [
        {"feature_id": "BOSS", "geometric_ids": ["G_OWN", "G_REF"], "context": {}}
    ]


def test_unrelated_ready_check_is_preferred_over_an_operand_still_waiting_for_review():
    own = fragment("own", "G_OWN")
    ref = fragment("ref", "G_REF", status="pending_review")
    standalone = fragment("other", "G_OTHER", feature="OTHER", bindings=("other",))
    batch = bounded_batch(plan(own, ref, standalone), set())
    assert batch.fragment_refs == {"other"}


def test_later_batches_are_bounded_and_preserve_all_remaining_fragments():
    pending = [
        fragment(str(index), f"G_{index}", feature=f"FEATURE_{index}", bindings=())
        for index in range(19)
    ]
    value = plan(*pending)
    done = {"earlier"}
    sizes = []
    while batch := bounded_batch(value, done):
        sizes.append(sum(len(item["geometric_ids"]) for item in batch.items()))
        assert not batch.fragment_refs.intersection(done)
        done.update(batch.fragment_refs)
    assert sizes == [8, 8, 3]
    assert {row.fragment_id for row in pending} < done


def test_same_g_is_sent_once_but_keeps_every_consumer_fragment():
    a, b = fragment("a", "G_OWN"), fragment("b", "G_OWN", bindings=("other",))
    batch = bounded_batch(plan(a, b), set())
    assert len(batch.items()[0]["geometric_ids"]) == 1
    assert {
        owner.fragment_id for owners in batch.owners().values() for owner in owners
    } == {"a", "b"}


def test_publication_window_adapts_only_for_repeated_work():
    frozen = plan(*(fragment(f"f{i}", "G_RIB_WIDTH", feature=f"rib-{i}", bindings=()) for i in range(80)))
    window = PublicationWindow(8)
    first = window.next(frozen, set())
    assert len(first.owners()) == 8
    window.record(frozen, first, 5)
    assert len(window.next(replace(frozen, plan_id="revised"), first.fragment_refs).owners()) == 8
    combined = window.next(frozen, first.fragment_refs)
    assert len(combined.owners()) == 32
    completed = set(first.fragment_refs)
    while native := next_geometric_batch(frozen, completed, selected=combined.fragment_refs,
                                         max_requests=8, preserve_feature_groups=True):
        assert len(native.owners()) == 8
        completed.update(native.fragment_refs)
    assert len(completed) == 40
    window.record(frozen, combined, 120)
    assert len(window.next(frozen, completed).owners()) == 8
    window.record(frozen, first, 5)
    changed = plan(*(fragment(f"f{i}", "G_WALL_STEP_COUNT", feature=f"wall-{i}", bindings=()) for i in range(80)))
    assert len(window.next(changed, set()).owners()) == 8


def test_publication_window_never_creates_a_short_extra_rpc():
    frozen = plan(*(fragment(f"f{i}-{j}", f"G_{j}", feature=f"rib-{i}", bindings=())
                    for i in range(50) for j in range(5)))
    window = PublicationWindow(8)
    first = window.next(frozen, set())
    window.record(frozen, first, 3)
    grouped = window.next(frozen, first.fragment_refs)
    assert len(grouped.owners()) == 4 * 5


def test_large_publication_cohort_still_uses_small_native_calls_and_finalizes_once():
    fragments = [fragment(f'f{feature:03d}-{quantity}', f'G_{quantity}',
        feature=f'RIB_{feature:03d}', bindings=())
        for feature in range(60) for quantity in range(5)]
    current = plan(*fragments)
    completed = set()
    native_keys = set()
    finalize_count = 0
    publications = []
    while publication := next_geometric_batch(current, completed, max_requests=256, preserve_feature_groups=True):
        before = set(completed)
        while batch := next_geometric_batch(current, completed, selected=publication.fragment_refs,
                                             max_requests=64, preserve_feature_groups=True):
            keys = set(batch.owners())
            assert len(keys) <= 64 and not keys.intersection(native_keys)
            native_keys.update(keys)
            finalize_count += batch.completes_snapshot_phase(current, completed)
            completed.update(batch.fragment_refs)
        assert completed - before == publication.fragment_refs
        publications.append(len(publication.owners()))
    assert publications == [255, 45]
    assert completed == {fragment.fragment_id for fragment in fragments}
    assert len(native_keys) == 300 and finalize_count == 1


def test_contexts_and_snapshots_are_never_conflated():
    main = fragment("main", "G_DRAFT", context={"forming_scope_id": "MAIN"})
    side = fragment("side", "G_DRAFT", context={"forming_scope_id": "SIDE"})
    other = fragment("other", "G_DRAFT", snapshot="s2")
    batch = bounded_batch(plan(main, side, other), set())
    assert batch.fragment_refs == {"main", "side"}
    assert len(batch.items()) == 2
    assert (
        bounded_batch(plan(main, side, other), batch.fragment_refs).snapshot_id
        == "s2"
    )


def test_replaced_completed_unselected_and_different_build_fragments_are_excluded():
    old = fragment("old", "G_OWN")
    new = replace(fragment("new", "G_OWN"), supersedes="old")
    other = replace(fragment("other", "G_REF"), capability_version="other-build")
    value = plan(old, new, other)
    batch = bounded_batch(value, set(), selected={"new", "other"})
    assert batch.fragment_refs == {"new"}
    assert bounded_batch(value, {"new", "other"}) is None


def test_oversized_existing_fragment_runs_alone_not_partially_completed():
    large = replace(
        fragment("large", "G_FIRST"),
        items=[GeometricRequest("BOSS", [f"G_{index}" for index in range(10)])],
    )
    small = fragment("small", "G_LAST")
    batch = bounded_batch(plan(large, small), set())
    assert batch.fragment_refs == {"large"}
    assert len(batch.items()[0]["geometric_ids"]) == 10

def test_equivalent_direction_vectors_share_one_canonical_request_and_all_consumers():
    first = fragment("first", "G_DRAFT", context={"forming_scope_id": "SIDE", "draw_direction": [0, 0, 2]})
    second = fragment("second", "G_DRAFT", context={"forming_scope_id": "SIDE", "draw_direction": [0.0, 0.0, 1.0]})
    batch = bounded_batch(plan(first, second), set())
    assert len(batch.items()) == 1
    assert batch.items()[0]["context"]["draw_direction"] == [0.0, 0.0, 1.0]
    assert batch.fragment_refs == {"first", "second"}
    assert len(next(iter(batch.owners().values()))) == 2
    assert first.items[0].context["draw_direction"] == [0, 0, 2]


def test_confirmation_submits_all_ready_consumers_before_worker_executes():
    fragments = [fragment(str(i), "G_VALUE", feature=f"BOSS_{i}", bindings=()) for i in range(25)]
    batch = next_geometric_batch(plan(*fragments), set())
    assert batch.fragment_refs == {row.fragment_id for row in fragments}
    assert len(batch.items()) == 25


def test_production_batches_keep_feature_context_consumers_together_and_cover_every_request():
    fragments = [fragment(f"{i}-{g}", f"G_{g}", feature=f"RIB_{i}", bindings=())
                 for i in range(100) for g in range(3)]
    current = plan(*fragments)
    completed = set()
    counts = []
    while batch := next_geometric_batch(current, completed):
        requests = batch.items()
        assert all(set(item["geometric_ids"]) == {"G_0", "G_1", "G_2"} for item in requests)
        counts.append(sum(len(item["geometric_ids"]) for item in requests))
        assert counts[-1] <= 64
        assert not completed.intersection(batch.fragment_refs)
        completed.update(batch.fragment_refs)
    assert completed == {item.fragment_id for item in fragments}
    assert sum(counts) == 300
    assert len(counts) > 1


def test_indivisible_feature_group_can_exceed_soft_budget_without_losing_consumers():
    fragments = [fragment(str(i), f"G_{i}", bindings=()) for i in range(70)]
    extra = fragment("extra", "G_OTHER", feature="OTHER", bindings=())
    batch = next_geometric_batch(plan(*fragments, extra), set())
    assert len(batch.items()) == 1
    assert len(batch.items()[0]["geometric_ids"]) == 70
    assert batch.fragment_refs == {item.fragment_id for item in fragments}


def test_explicit_thin_steel_consumers_follow_ordinary_work_and_only_last_batch_finalizes():
    scan = [fragment(f"scan-{i}", "G_RIB_SPACING_WID", feature=f"RIB_{i}") for i in range(70)]
    ordinary = fragment("ordinary", "G_RIB_HEIGHT", feature="RIB_0")
    current = plan(*scan, ordinary)
    first = next_geometric_batch(current, set())
    assert first.fragment_refs == {"ordinary"}
    done = set(first.fragment_refs)
    assert not first.completes_snapshot_phase(current, set())
    finalizations = 0
    while batch := next_geometric_batch(current, done):
        finalizations += int(batch.completes_snapshot_phase(current, done))
        done.update(batch.fragment_refs)
    assert finalizations == 1
    assert done == {item.fragment_id for item in current.plan_fragments}


def test_mixed_fragment_defers_its_entire_shared_group_without_duplicate_requests():
    shared = fragment("height", "G_RIB_HEIGHT", feature="RIB_A")
    mixed = replace(fragment("coupled", "G_RIB_HEIGHT", feature="RIB_A"), items=[
        GeometricRequest("RIB_A", ["G_RIB_HEIGHT", "G_RIB_SPACING_WID"])])
    unrelated = fragment("independent", "G_RIB_HEIGHT", feature="RIB_B")
    current = plan(shared, mixed, unrelated)
    first = next_geometric_batch(current, set())
    assert first.fragment_refs == {"independent"}
    last = next_geometric_batch(current, first.fragment_refs)
    assert last.fragment_refs == {"height", "coupled"}
    assert last.items() == [{"feature_id": "RIB_A",
                            "geometric_ids": ["G_RIB_HEIGHT", "G_RIB_SPACING_WID"], "context": {}}]
