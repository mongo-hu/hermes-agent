"""Explain why an incremental plan has parked without treating failures as input."""

from ..contracts import PlanRecord


def plan_wait_details(plan: PlanRecord) -> dict:
    waiting = plan.active_plan_fragments(statuses={"pending_review", "waiting_input", "needs_attention"})
    reasons = []
    for fragment in waiting:
        for reason in fragment.blocking_reasons:
            if reason not in reasons:
                reasons.append(dict(reason))
    if any(item.status == "pending_review" for item in waiting):
        stage = "waiting_review"
    elif any(item.status == "needs_attention" for item in waiting) or any(
        reason.get("code") == "incomplete_inventory" for reason in reasons
    ):
        stage = "needs_attention"
    else:
        stage = "waiting_input"
    return {
        "stage": stage,
        "blocked_fragment_count": len(waiting),
        "blocking_reasons": reasons,
        "pending_inputs": list(plan.pending_inputs),
        "requires_user_response": stage != "needs_attention" or bool(plan.pending_inputs),
        "retry_by_waiting": False,
    }
