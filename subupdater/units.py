"""Compare circuit box units (a CircuitBox item plus its component items).

A box's components are listed by `<Component backingitemid="slot,stack">`,
an index into the box's first ItemContainer; its inner wire items sit in the
second (CircuitBox.ComponentContainer / WireContainer, decompiled CircuitBox.cs).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from subupdater import model as m
from subupdater import subxml
from subupdater.errors import MergeError
from subupdater.state import is_state_attribute, is_state_child

Canon = tuple[object, ...]

# Attributes that never describe the design of an element.
_IGNORED = frozenset({"ID", "rect", "linked"})


def attr_value(name: str, value: str) -> str:
    """Return an attribute value in comparable form (`Tags` and `items` as a sorted set)."""
    if name in ("Tags", "items"):
        # The game re-orders tags when it saves; the set is what matters.
        return ",".join(sorted(t for t in value.split(",") if t))
    return value


def canonical(el: ET.Element, skip_children: frozenset[str] = frozenset()) -> Canon:
    """Return an ID-free, state-free form of an element subtree.

    Args:
        el: The element.
        skip_children: Child tags to leave out at this level.

    Returns:
        A nested tuple that is equal for two elements with the same design.
    """
    attrs = tuple(
        sorted(
            (k, attr_value(k, v))
            for k, v in el.attrib.items()
            if k not in _IGNORED
            and not is_state_attribute(el.tag, k)
            and not subxml.is_ref_attribute(el, k)
        )
    )
    children = tuple(
        canonical(child)
        for child in el
        if not is_state_child(child.tag) and child.tag != "link" and child.tag not in skip_children
    )
    return (el.tag, attrs, children)


def component_items(model: m.SubModel, box_id: int) -> list[int | None]:
    """Return the item ID behind each `<Component>` of a box, in Component order.

    Args:
        model: The sub holding the box.
        box_id: The box item's ID.

    Returns:
        One entry per Component; None when its backing item is missing.

    Raises:
        MergeError: A Component's `backingitemid` is not two integers.
    """
    box = model.by_id[box_id].find("CircuitBox")
    containers = model.internals(box_id)
    slots = containers[0] if containers else []
    result: list[int | None] = []
    for comp in box.findall("Component") if box is not None else []:
        slot, stack = backing_slot(model.by_id[box_id], comp)
        if 0 <= slot < len(slots) and 0 <= stack < len(slots[slot]):
            result.append(slots[slot][stack])
        else:
            result.append(None)
    return result


def component_ids(model: m.SubModel, box_id: int) -> list[str] | None:
    """Return each `<Component>`'s `id`, in Component order, when every one has a unique id.

    Args:
        model: The sub holding the box.
        box_id: The box item's ID.

    Returns:
        The ids, or None when a Component lacks one or two share one.
    """
    box = model.by_id[box_id].find("CircuitBox")
    ids = [comp.get("id") for comp in box.findall("Component")] if box is not None else []
    found = [i for i in ids if i]
    return found if len(found) == len(ids) == len(set(found)) else None


def backing_slot(box_item: ET.Element, comp: ET.Element) -> tuple[int, int]:
    """Return a `<Component>`'s `backingitemid` as (slot, stack).

    Args:
        box_item: The circuit box Item (named in the error).
        comp: The `<Component>` element.

    Raises:
        MergeError: The value is not two integers.
    """
    value = comp.get("backingitemid", "")
    try:
        slot, stack = (int(part) for part in value.split(","))
    except ValueError as err:
        raise MergeError(
            f"circuit box {m.key_text(box_item)}: component {comp.get('id')!r} "
            f"has a malformed backingitemid {value!r} (expected 'slot,stack')"
        ) from err
    return slot, stack


def layout_signature(model: m.SubModel, box_id: int) -> Canon:
    """Return a box unit's layout, ignoring play state.

    The layout is the component items' identifiers with each `<Component>`'s id,
    `usedresource` and `position`; the box wires (`prefab` and endpoints); the
    input and output labels; and the box item's own design attributes.

    Args:
        model: The sub holding the box.
        box_id: The box item's ID.

    Returns:
        A value equal for two units with the same layout.
    """
    el = model.by_id[box_id]
    box = el.find("CircuitBox")
    components: list[Canon] = []
    wires: list[Canon] = []
    labels: list[Canon] = []
    if box is not None:
        comps = box.findall("Component")
        for comp, item_id in zip(comps, component_items(model, box_id), strict=True):
            item = model.by_id.get(item_id) if item_id is not None else None
            components.append(
                (
                    comp.get("id"),
                    comp.get("usedresource"),
                    comp.get("position"),
                    item.get("identifier") if item is not None else None,
                )
            )
        for wire in box.findall("Wire"):
            ends = tuple(
                (end.tag, end.get("name"), end.get("target"))
                for end in wire
                if end.tag in ("From", "To")
            )
            wires.append((wire.get("prefab"), ends))
        for node in box:
            for label in node.findall("ConnectionLabelOverride"):
                labels.append((node.tag, label.get("name"), label.get("value")))
    own = canonical(el, skip_children=frozenset({"CircuitBox"}))
    return (own, tuple(components), tuple(sorted(wires, key=repr)), tuple(sorted(labels, key=repr)))
