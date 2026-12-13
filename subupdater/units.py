"""Compare circuit box units (a CircuitBox item plus its component items)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from subupdater import model as m
from subupdater import subxml
from subupdater.state import STATE_ATTRIBUTES, is_state_child

Canon = tuple[object, ...]

# Attributes that never describe the design of a box or its components.
_IGNORED = frozenset({"ID", "rect", "linked"}) | STATE_ATTRIBUTES


def _attr_value(name: str, value: str) -> str:
    if name in ("Tags", "items"):
        # The game re-orders tags when it saves; the set is what matters.
        return ",".join(sorted(t for t in value.split(",") if t))
    return value


def canonical(el: ET.Element) -> Canon:
    """Return an ID-free, state-free form of an element subtree.

    Args:
        el: The element.

    Returns:
        A nested tuple that is equal for two elements with the same design.
    """
    attrs = tuple(
        sorted(
            (k, _attr_value(k, v))
            for k, v in el.attrib.items()
            if k not in _IGNORED and not subxml.is_ref_attribute(el, k)
        )
    )
    children = tuple(
        canonical(child) for child in el if not is_state_child(child.tag) and child.tag != "link"
    )
    return (el.tag, attrs, children)


def unit_signature(model: m.SubModel, box_id: int) -> Canon:
    """Return a box unit's design signature: the box subtree plus its internals.

    Args:
        model: The sub holding the box.
        box_id: The box item's ID.

    Returns:
        A value equal for two units with the same design.
    """
    containers: list[Canon] = []
    for container in model.internals(box_id):
        slots: list[Canon] = []
        for slot in container:
            slots.append(
                tuple(canonical(model.by_id[i]) if i in model.by_id else ("missing",) for i in slot)
            )
        containers.append(tuple(slots))
    return (canonical(model.by_id[box_id]), tuple(containers))
