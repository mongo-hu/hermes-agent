"""Bounded transport batches; dependency fragments keep their own identities."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Collection

from ..contracts import PlanFragmentRecord, PlanRecord
from ..geometry.automatic_results import CORE_KINDS, THIN_STEEL_GEOMETRICS


MAX_BATCH_REQUESTS = 8
DEFAULT_COMPUTE_BATCH_REQUESTS = 64
_FINAL_SCAN_IDS = frozenset(identity for kind, identities in THIN_STEEL_GEOMETRICS.items()
                            if kind not in CORE_KINDS for identity in identities)


def request_key(
    feature_id: str, geometric_id: str, context: dict
) -> tuple[str, str, str]:
    canonical = dict(context)
    direction = canonical.get("draw_direction")
    if (isinstance(direction, list) and len(direction) == 3
        and all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in direction)):
        magnitude = math.hypot(*direction)
        if 1e-12 < magnitude < math.inf:
            scale = 1.0 if abs(magnitude - 1.0) <= 1e-12 else magnitude
            canonical["draw_direction"] = [float(value) / scale for value in direction]
    return (
        feature_id,
        geometric_id,
        json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False),
    )


def _keys(fragment: PlanFragmentRecord) -> set[tuple[str, str, str]]:
    return {
        request_key(item.feature_id, geometric_id, item.context)
        for item in fragment.items
        for geometric_id in item.geometric_ids
    }


def _review_context(plan: PlanRecord, fragment: PlanFragmentRecord) -> dict:
    # Execution sees the snapshot's accepted state. Dependency/invalidation
    # records stay narrow on each fragment and need not split transport jobs.
    return plan.snapshot_review_approvals.get(fragment.snapshot_id, fragment.review_approvals)


@dataclass(frozen=True)
class GeometricBatch:
    snapshot_id: str
    fragments: tuple[PlanFragmentRecord, ...]

    @property
    def fragment_refs(self) -> frozenset[str]:
        return frozenset(fragment.fragment_id for fragment in self.fragments)

    def owners(self) -> dict[tuple[str, str, str], list[PlanFragmentRecord]]:
        result: dict[tuple[str, str, str], list[PlanFragmentRecord]] = {}
        for fragment in self.fragments:
            for key in sorted(_keys(fragment)):
                result.setdefault(key, []).append(fragment)
        return result

    def completes_snapshot_phase(self, plan: PlanRecord, completed: Collection[str]) -> bool:
        """Only the last ordinary batch for this snapshot triggers automatic work.

        Pending review/input fragments do not indefinitely block independent
        postprocessing; the Worker still validates the recognition inventory.
        """
        finished = set(completed) | self.fragment_refs
        return not any(
            fragment.snapshot_id == self.snapshot_id and fragment.status == "ready"
            and fragment.fragment_id not in finished
            for fragment in plan.active_plan_fragments()
        )

    def items(self) -> list[dict]:
        groups: dict[tuple[str, str], dict] = {}
        for fragment in self.fragments:
            for item in fragment.items:
                _, _, context = request_key(item.feature_id, "", item.context)
                group = groups.setdefault(
                    (item.feature_id, context),
                    {
                        "feature_id": item.feature_id,
                        "geometric_ids": [],
                        "context": json.loads(context),
                    },
                )
                for geometric_id in item.geometric_ids:
                    if geometric_id not in group["geometric_ids"]:
                        group["geometric_ids"].append(geometric_id)
        return list(groups.values())


class PublicationWindow:
    """Coalesce fast repeated work for the Viewer, never enlarge a Worker RPC."""

    def __init__(self, transport_limit: int):
        self.limit = transport_limit
        self.previous = None
        self.batch_count = 1

    @staticmethod
    def _signature(plan, batch):
        return (plan.plan_id, batch.snapshot_id, frozenset(key[1] for key in batch.owners()))

    def next(self, plan: PlanRecord, completed: Collection[str]) -> GeometricBatch | None:
        # Group whole native batches only. Packing to N times the RPC budget
        # can leave a tiny extra RPC when a feature group does not divide it.
        done = set(completed)
        first = next_geometric_batch(plan, done, max_requests=self.limit, preserve_feature_groups=True)
        if not first or self.batch_count == 1 or self._signature(plan, first) != self.previous:
            return first
        fragments = list(first.fragments)
        done.update(first.fragment_refs)
        seed = first.fragments[0]
        for _ in range(1, self.batch_count):
            candidate = next_geometric_batch(plan, done, max_requests=self.limit, preserve_feature_groups=True)
            if not candidate or self._signature(plan, candidate) != self.previous:
                break
            other = candidate.fragments[0]
            if (other.capability_version != seed.capability_version
                    or _review_context(plan, other) != _review_context(plan, seed)):
                break
            fragments.extend(candidate.fragments)
            done.update(candidate.fragment_refs)
        return GeometricBatch(first.snapshot_id, tuple(fragments))

    def record(self, plan: PlanRecord, batch: GeometricBatch, elapsed: float) -> None:
        self.previous = self._signature(plan, batch)
        # Target ~45 s of work between partial publications. Start small,
        # preserve feature cohorts and return to one batch for slow/new work.
        requests = len(batch.owners())
        multiplier = int(45 * requests / (max(elapsed, 0.1) * self.limit))
        self.batch_count = max(1, min(4, multiplier))


def next_geometric_batch(
    plan: PlanRecord,
    completed: Collection[str],
    *,
    selected: Collection[str] | None = None,
    max_requests: int | None = None,
    preserve_feature_groups: bool = False,
) -> GeometricBatch | None:
    """Select transport work without splitting a Feature/context calculation group.

    Explicit legacy budgets remain available to individual bounded consumers.
    Production groups use a soft budget: an indivisible group may exceed it.
    """
    if max_requests is not None and max_requests < 1:
        raise ValueError("A Geometric batch requires a positive request budget")
    active = plan.active_plan_fragments()
    ready = [
        fragment
        for fragment in active
        if fragment.status == "ready"
        and fragment.fragment_id not in completed
        and (selected is None or fragment.fragment_id in selected)
    ]
    if not ready:
        return None
    if max_requests is None:
        max_requests = DEFAULT_COMPUTE_BATCH_REQUESTS
        preserve_feature_groups = True
    if preserve_feature_groups:
        seed = ready[0]
        candidates = [fragment for fragment in ready
            if fragment.snapshot_id == seed.snapshot_id
            and fragment.capability_version == seed.capability_version
            and _review_context(plan, fragment) == _review_context(plan, seed)
        ]
        parent = list(range(len(candidates)))
        def root(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index
        owners = {}
        for index, fragment in enumerate(candidates):
            for feature_id, geometric_id, context in _keys(fragment):
                # Thin-steel scan consumers are deferred as a distinct phase;
                # other Gs of the same Feature/context share one physical batch.
                cohort = (feature_id, context, geometric_id in _FINAL_SCAN_IDS)
                previous = owners.setdefault(cohort, index)
                parent[root(index)] = root(previous)
        groups = {}
        for index, fragment in enumerate(candidates):
            groups.setdefault(root(index), []).append(fragment)
        # Classify complete connected groups, including multi-G fragments. A
        # mixed fragment must not split shared consumers across ordinary/final
        # phases or submit their same physical request twice.
        ordinary = [group for group in groups.values() if not any(
            key[1] in _FINAL_SCAN_IDS for fragment in group for key in _keys(fragment))]
        eligible = ordinary or list(groups.values())
        chosen, keys = [], set()
        for group in eligible:
            added = set().union(*(_keys(fragment) for fragment in group))
            if chosen and len(keys | added) > max_requests:
                break
            chosen.extend(group)
            keys.update(added)
        return GeometricBatch(seed.snapshot_id, tuple(chosen))
    blocked_bindings = {
        identity
        for fragment in active
        if fragment.status in {"pending_review", "waiting_input", "needs_attention"}
        for identity in fragment.rule_binding_refs
    }
    seed = next(
        (
            fragment
            for fragment in ready
            if any(
                identity not in blocked_bindings
                for identity in fragment.rule_binding_refs
            )
        ),
        ready[0],
    )
    bindings = [
        identity
        for identity in seed.rule_binding_refs
        if identity not in blocked_bindings
    ]

    def cohort_size(identity):
        return len(
            set().union(
                *(
                    _keys(fragment)
                    for fragment in ready
                    if identity in fragment.rule_binding_refs
                )
            )
        )

    bounded = [
        identity for identity in bindings if cohort_size(identity) <= max_requests
    ]
    binding = (
        (max(bounded, key=cohort_size) if bounded else min(bindings, key=cohort_size))
        if bindings
        else None
    )
    features = {item.feature_id for item in seed.items}
    candidates = [
        fragment
        for fragment in ready
        if fragment.snapshot_id == seed.snapshot_id
        and fragment.capability_version == seed.capability_version
        and _review_context(plan, fragment) == _review_context(plan, seed)
    ]
    candidates.sort(
        key=lambda fragment: (
            fragment.fragment_id != seed.fragment_id,
            not bool(
                set(fragment.rule_binding_refs).intersection(seed.rule_binding_refs)
            ),
            not any(item.feature_id in features for item in fragment.items),
        )
    )
    first_response = not completed
    chosen, keys = [], set()
    for fragment in candidates:
        added = _keys(fragment)
        if first_response and fragment != seed and not added.issubset(keys):
            if binding is not None and binding not in fragment.rule_binding_refs:
                continue
            if binding is None and not any(
                item.feature_id in features for item in fragment.items
            ):
                continue
        if chosen and len(keys | added) > max_requests:
            continue
        chosen.append(fragment)
        keys.update(added)
    return GeometricBatch(seed.snapshot_id, tuple(chosen))
