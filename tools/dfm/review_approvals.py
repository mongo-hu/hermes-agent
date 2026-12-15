"""Human acceptance of immutable proposals, separate from geometry revisions."""

import math


def forming_proposal_complete(scope):
    direction = scope.get("draw_direction")
    return bool(scope.get("geometry_refs")
        and scope.get("mechanism_kind") in ({"none"} if scope.get("mode") == "main" else {"slider", "lifter"})
        and isinstance(direction, list) and len(direction) == 3
        and all(not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) for value in direction)
        and 1e-12 < math.hypot(*direction) < math.inf)


def worker_review_approvals(snapshot, groups):
    scopes = {row["forming_scope_id"] for row in snapshot.forming_scopes if row.get("status") != "stale" and forming_proposal_complete(row)}
    appearance = {row["annotation_id"] for row in snapshot.annotations
                  if row.get("kind") == "appearance" and row.get("status", "active") == "active"}
    accepted_scopes, accepted_annotations = set(), set()
    for group in groups:
        if group.status != "confirmed":
            continue
        if group.kind in {"product_forming", "forming_scope"}:
            accepted_scopes.update(scopes.intersection(group.target_refs))
        elif group.kind == "surface_attribute":
            accepted_annotations.update(appearance.intersection(group.target_refs))
    return {key: sorted(ids) for key, ids in (("forming_scope_ids", accepted_scopes), ("annotation_ids", accepted_annotations)) if ids}


def reviewed_forming_scopes(snapshot, groups):
    accepted = {ref for group in groups if group.status == "confirmed" and group.kind in {"forming_scope", "product_forming"}
                for ref in group.target_refs}
    return [{**scope, "status": "confirmed", "direction_source": "user_confirmed"}
            if scope["forming_scope_id"] in accepted and forming_proposal_complete(scope) else scope for scope in snapshot.forming_scopes]


def plan_snapshot_approvals(plan, snapshot_id):
    """Whole-model work needs the frozen snapshot ledger, not one G's dependencies."""
    if snapshot_id in plan.snapshot_review_approvals:
        return plan.snapshot_review_approvals[snapshot_id]
    # Older saved plans can only reuse approvals already frozen in their own
    # fragments. Never adopt a mutable project's later approvals silently.
    collected = {}
    for fragment in plan.active_plan_fragments():
        if fragment.snapshot_id == snapshot_id:
            for kind, ids in fragment.review_approvals.items():
                collected.setdefault(kind, set()).update(ids)
    return {kind: sorted(ids) for kind, ids in collected.items()}
