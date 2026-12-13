"""Pair design entities across two subs by content key, never by ID."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from subupdater import model as m

WireKey = tuple[str, frozenset[tuple[int, str]]]


@dataclass
class Matching:
    """A pairing of entities in sub `a` with entities in sub `b`."""

    a_to_b: dict[int, int] = field(default_factory=dict)
    b_to_a: dict[int, int] = field(default_factory=dict)
    count_diffs: list[tuple[str, int, int]] = field(default_factory=list)
    swapped: list[int] = field(default_factory=list)

    def pair(self, a_id: int, b_id: int) -> None:
        """Record that a_id in `a` and b_id in `b` are the same entity."""
        self.a_to_b[a_id] = b_id
        self.b_to_a[b_id] = a_id


def match(a: m.SubModel, b: m.SubModel) -> Matching:
    """Match the design entities of two subs.

    Non-wire entities pair by content key (duplicates in document order; an
    item swapped in one sub also tries its pre-swap identifiers). Wires pair by
    (identifier, their end items and pins). Box internals pair with their box
    when both boxes list the same identifiers in the same order.

    Args:
        a: One sub.
        b: The other sub.

    Returns:
        The matching.
    """
    result = match_keyed(a, b)
    match_wires(a, b, result)
    match_internals(a, b, result)
    return result


def match_keyed(a: m.SubModel, b: m.SubModel) -> Matching:
    """Pair the non-wire design entities (not box internals) of two subs by key.

    Args:
        a: One sub.
        b: The other sub.

    Returns:
        A matching holding only those pairs.
    """
    result = Matching()
    _match_keyed(a, b, result)
    return result


def _match_keyed(a: m.SubModel, b: m.SubModel, result: Matching) -> None:
    a_groups: dict[m.Key, list[int]] = defaultdict(list)
    b_groups: dict[m.Key, list[int]] = defaultdict(list)
    for eid in a.ids_of(m.DESIGN, m.BOX):
        a_groups[m.entity_key(a.by_id[eid])].append(eid)
    for eid in b.ids_of(m.DESIGN, m.BOX):
        b_groups[m.entity_key(b.by_id[eid])].append(eid)
    for key, a_ids in a_groups.items():
        b_ids = b_groups.get(key, [])
        # Duplicates pair in document order; a surplus on either side stays unpaired.
        for a_id, b_id in zip(a_ids, b_ids, strict=False):
            result.pair(a_id, b_id)
        if len(a_ids) != len(b_ids) and (len(a_ids) > 1 or len(b_ids) > 1):
            result.count_diffs.append((" ".join(key), len(a_ids), len(b_ids)))
    for key, b_ids in b_groups.items():
        if key not in a_groups and len(b_ids) > 1:
            result.count_diffs.append((" ".join(key), 0, len(b_ids)))
    _match_swaps(a, a_groups, b_groups, result, a_side=True)
    _match_swaps(b, b_groups, a_groups, result, a_side=False)


def _match_swaps(
    src: m.SubModel,
    src_groups: dict[m.Key, list[int]],
    dst_groups: dict[m.Key, list[int]],
    result: Matching,
    a_side: bool,
) -> None:
    src_done = result.a_to_b if a_side else result.b_to_a
    dst_done = result.b_to_a if a_side else result.a_to_b
    for ids in src_groups.values():
        for sid in ids:
            if sid in src_done:
                continue
            el = src.by_id[sid]
            for ident in m.swap_identifiers(el):
                key = m.entity_key(el, ident)
                free = [d for d in dst_groups.get(key, []) if d not in dst_done]
                if free:
                    if a_side:
                        result.pair(sid, free[0])
                        result.swapped.append(sid)
                    else:
                        result.pair(free[0], sid)
                    break


def wire_key(model: m.SubModel, wire_id: int, item_map: dict[int, int] | None) -> WireKey | None:
    """Return a wire's key, or None when an end item is unmatched.

    Args:
        model: The sub holding the wire.
        wire_id: The wire item's ID.
        item_map: Maps this sub's item IDs into the other sub's ID space; None
            means the IDs are already in the shared space.

    Returns:
        (identifier, frozenset of (end item, pin name)), or None.
    """
    ends: set[tuple[int, str]] = set()
    for item_id, pin in model.wire_ends.get(wire_id, []):
        if item_map is None:
            ends.add((item_id, pin))
        elif item_id in item_map:
            ends.add((item_map[item_id], pin))
        else:
            return None
    return (model.by_id[wire_id].get("identifier", ""), frozenset(ends))


def match_wires(a: m.SubModel, b: m.SubModel, result: Matching) -> None:
    """Pair wires whose identifier and end items (as already paired) agree."""
    item_map = dict(result.a_to_b)
    b_items = set(result.b_to_a)
    b_groups: dict[WireKey, list[int]] = defaultdict(list)
    for wid in b.ids_of(m.WIRE):
        if all(item in b_items for item, _ in b.wire_ends.get(wid, [])):
            key = wire_key(b, wid, None)
            if key is not None:
                b_groups[key].append(wid)
    for wid in a.ids_of(m.WIRE):
        key = wire_key(a, wid, item_map)
        if key is None:
            continue
        free = b_groups.get(key)
        if free:
            result.pair(wid, free.pop(0))


def match_internals(a: m.SubModel, b: m.SubModel, result: Matching) -> None:
    """Pair the internals of paired circuit boxes that list the same identifiers."""
    for a_box in a.ids_of(m.BOX):
        b_box = result.a_to_b.get(a_box)
        if b_box is None or b.kind.get(b_box) != m.BOX:
            continue
        a_ids = a.flat_internals(a_box)
        b_ids = b.flat_internals(b_box)
        a_idents = [a.by_id[i].get("identifier") if i in a.by_id else None for i in a_ids]
        b_idents = [b.by_id[i].get("identifier") if i in b.by_id else None for i in b_ids]
        if a_idents == b_idents:
            for a_id, b_id in zip(a_ids, b_ids, strict=True):
                if a_id in a.by_id and b_id in b.by_id:
                    result.pair(a_id, b_id)
