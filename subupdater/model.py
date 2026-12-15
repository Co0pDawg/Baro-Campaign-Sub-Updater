"""Index a sub's entities and classify each one as design or cargo.

Classification (spec "Classification", refined on real sub XML):

- every Structure, Hull, Gap and WayPoint is design;
- an Item listed in a CircuitBox item's `contained` is a box internal (design);
- an Item listed in any other container's `contained` is contained cargo;
- an uncontained wire item (a `<Wire>` component plus a pickable component) is
  design when a ConnectionPanel `<link>` names it, loose cargo otherwise;
- any other uncontained Item is loose cargo when it is pickable and not
  attached (no Holdable with `Attached="True"`), design otherwise.

"Pickable" means one of PICKABLE_COMPONENTS with `CanBePicked="True"`: the game
picks an item up only through a component whose CanBePicked is true
(Item.Pick, decompiled Item.cs). Mounted turrets carry a RepairTool with
CanBePicked="False", and docking hatches a `<Wire>` component with no pickable
component; both are design.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from typing import Final, Literal

from subupdater import subxml

# IdCard is included because real campaign XML stores ID cards with only an
# IdCard component (CanBePicked="True") inside containers.
PICKABLE_COMPONENTS = frozenset(
    {
        "Pickable",
        "Holdable",
        "Wearable",
        "Throwable",
        "MeleeWeapon",
        "RangedWeapon",
        "RepairTool",
        "Propulsion",
        "IdCard",
    }
)

Kind = Literal["design", "wire", "box", "internal", "loose", "contained"]
DESIGN: Final = "design"
WIRE: Final = "wire"
BOX: Final = "box"
INTERNAL: Final = "internal"
LOOSE: Final = "loose"
CONTAINED: Final = "contained"
DESIGN_KINDS: frozenset[Kind] = frozenset({DESIGN, WIRE, BOX, INTERNAL})
CARGO_KINDS: frozenset[Kind] = frozenset({LOOSE, CONTAINED})

Key = tuple[str, ...]


def is_pickable(item: ET.Element) -> bool:
    """Return True when a player can pick the item up."""
    return any(
        child.tag in PICKABLE_COMPONENTS and child.get("CanBePicked") == "True" for child in item
    )


def is_attached(item: ET.Element) -> bool:
    """Return True when the item has a Holdable with `Attached="True"`."""
    return any(h.get("Attached") == "True" for h in item.findall("Holdable"))


def is_attachable(item: ET.Element) -> bool:
    """Return True when a player could have placed the item (attached Holdable)."""
    return is_attached(item)


def is_wire_item(item: ET.Element) -> bool:
    """Return True for a wire item: a `<Wire>` component on a pickable item."""
    return item.find("Wire") is not None and is_pickable(item)


def is_circuit_box(item: ET.Element) -> bool:
    """Return True when the item has a `<CircuitBox>` component."""
    return item.find("CircuitBox") is not None


def entity_key(el: ET.Element, identifier: str | None = None) -> Key:
    """Return an entity's content key (never its ID).

    Args:
        el: The entity element.
        identifier: Use this identifier instead of the element's own (for
            swapped items).

    Returns:
        (tag, identifier, rect) for Items and Structures, (tag, rect) for Hulls
        and Gaps, (tag, x, y, spawn) for WayPoints.
    """
    if el.tag in ("Item", "Structure"):
        ident = identifier if identifier is not None else el.get("identifier", "")
        return (el.tag, ident, el.get("rect", ""))
    if el.tag == "WayPoint":
        return (el.tag, el.get("x", ""), el.get("y", ""), el.get("spawn", "Path"))
    return (el.tag, el.get("rect", ""))


def swap_identifiers(el: ET.Element) -> list[str]:
    """Return the pre-swap identifiers recorded in `<PreviousSwapState>` children."""
    return [
        child.get("identifier", "")
        for child in el
        if child.tag.lower() == "previousswapstate" and child.get("identifier")
    ]


def key_text(el: ET.Element) -> str:
    """Return a short human-readable label for an entity's key."""
    if el.tag in ("Item", "Structure"):
        return f"{el.tag} {el.get('identifier', '')} @{el.get('rect', '')}"
    if el.tag == "WayPoint":
        return f"WayPoint {el.get('spawn', 'Path')} @{el.get('x', '')},{el.get('y', '')}"
    return f"{el.tag} @{el.get('rect', '')}"


@dataclass
class SubModel:
    """A parsed sub with its entities indexed and classified."""

    root: ET.Element
    by_id: dict[int, ET.Element] = field(default_factory=dict)
    order: list[int] = field(default_factory=list)
    kind: dict[int, Kind] = field(default_factory=dict)
    box_of: dict[int, int] = field(default_factory=dict)
    container_of: dict[int, int] = field(default_factory=dict)
    wire_ends: dict[int, list[tuple[int, str]]] = field(default_factory=dict)

    @classmethod
    def build(cls, root: ET.Element) -> SubModel:
        """Index and classify a sub.

        Args:
            root: The `<Submarine>` element.

        Returns:
            The model.
        """
        model = cls(root=root)
        for el in subxml.entities(root):
            eid = subxml.entity_id(el)
            if eid not in model.by_id:
                model.order.append(eid)
            model.by_id[eid] = el
        model._classify()
        return model

    def _classify(self) -> None:
        for eid in self.order:
            el = self.by_id[eid]
            if el.tag != "Item":
                continue
            box = is_circuit_box(el)
            for container in el.findall("ItemContainer"):
                for slot in subxml.parse_contained(container.get("contained")):
                    for cid in slot:
                        if box:
                            self.box_of[cid] = eid
                        else:
                            self.container_of.setdefault(cid, eid)
            for pin in subxml.pins(el):
                for link in pin.findall("link"):
                    wid = subxml.to_int(link.get("w"))
                    if wid > 0:
                        self.wire_ends.setdefault(wid, []).append((eid, pin.get("name", "")))
        for eid in self.order:
            el = self.by_id[eid]
            if el.tag != "Item":
                self.kind[eid] = DESIGN
            elif eid in self.box_of:
                self.kind[eid] = INTERNAL
            elif eid in self.container_of:
                self.kind[eid] = CONTAINED
            elif is_wire_item(el):
                self.kind[eid] = WIRE if eid in self.wire_ends else LOOSE
            elif is_pickable(el) and not is_attached(el):
                self.kind[eid] = LOOSE
            elif is_circuit_box(el):
                self.kind[eid] = BOX
            else:
                self.kind[eid] = DESIGN

    def is_design(self, eid: int) -> bool:
        """Return True when the entity is part of the design."""
        return self.kind.get(eid) in DESIGN_KINDS

    def is_cargo(self, eid: int) -> bool:
        """Return True when the entity is cargo."""
        return self.kind.get(eid) in CARGO_KINDS

    def ids_of(self, *kinds: Kind) -> list[int]:
        """Return the IDs of entities of the given kinds, in document order."""
        wanted = set(kinds)
        return [eid for eid in self.order if self.kind[eid] in wanted]

    def internals(self, box_id: int) -> list[list[list[int]]]:
        """Return a box's internals: per ItemContainer, slots of stacked IDs."""
        el = self.by_id[box_id]
        return [subxml.parse_contained(c.get("contained")) for c in el.findall("ItemContainer")]

    def flat_internals(self, box_id: int) -> list[int]:
        """Return a box's internal item IDs in container, slot and stack order."""
        return [i for container in self.internals(box_id) for slot in container for i in slot]

    def cargo_identifiers(self, exclude: frozenset[int] = frozenset()) -> Counter[str]:
        """Count cargo items by identifier.

        Args:
            exclude: IDs to leave out (for example leftover crates).

        Returns:
            identifier -> count.
        """
        return Counter(
            self.by_id[eid].get("identifier", "")
            for eid in self.order
            if self.is_cargo(eid) and eid not in exclude
        )

    def has_linked_submarine(self) -> bool:
        """Return True when the sub embeds a `<LinkedSubmarine>`."""
        return any(el.tag == "LinkedSubmarine" for el in self.root)

    def max_id(self) -> int:
        """Return the largest entity ID."""
        return max(self.order, default=0)
