"""Feature scope of a public Worker G; absent wildcard limits stay compatible."""

from collections.abc import Mapping

from ..errors import DFMError


def geometric_feature_kinds(capability: Mapping) -> frozenset[str] | None:
    """Return supported kinds, or None for an unrestricted legacy wildcard."""
    kind = capability.get("feature_kind")
    if "applicable_feature_kinds" not in capability:
        return None if kind == "*" else frozenset([kind])
    kinds = capability["applicable_feature_kinds"]
    if (not isinstance(kinds, list) or not kinds
        or any(not isinstance(value, str) or not value.strip() or value == "*" for value in kinds)
        or len(set(kinds)) != len(kinds)
        or (kind != "*" and kinds != [kind])):
        raise DFMError("process_scope_invalid", "A supported Geometric ID has an invalid public declaration.",
                       {"geometric_id": capability.get("geometric_id"), "field": "applicable_feature_kinds"})
    return frozenset(kinds)
