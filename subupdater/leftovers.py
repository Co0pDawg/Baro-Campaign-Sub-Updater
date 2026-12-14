"""Put campaign cargo that lost its place into crates at the cargo spawn.

Cargo whose container is gone, loose cargo that was inside a campaign hull but
is inside no output hull, and loose cargo whose position can't be read go into
`metalcrate` items (the vanilla crate: 20 slots, stacks of up to 32) at the
output's `spawn="Cargo"` WayPoint (new owns waypoints), else the campaign's,
else the first output hull's centre, else (0, 0) with a report warning.
Without game data v1 cannot tell which items fit a crate, so every leftover
goes in one.
"""

from __future__ import annotations

import copy
import xml.etree.ElementTree as ET
from collections.abc import Callable

from subupdater import model as m
from subupdater import subxml
from subupdater.report import Report
from subupdater.state import is_state_child

CRATE_IDENTIFIER = "metalcrate"
CRATE_SLOTS = 20
CRATE_STACK = 32

# Used only when neither sub holds a real metalcrate to copy. The attribute set
# and the 76x44 rect follow a real metalcrate element from a campaign sub; the
# game fills every other property from the item prefab when it loads.
CRATE_TEMPLATE = (
    '<Item name="" identifier="metalcrate" ID="0" rect="0,0,76,44" '
    'conditionpercentage="100">'
    '<Holdable CanBePicked="True" />'
    '<ItemContainer contained="" />'
    "</Item>"
)


def place(
    out: ET.Element,
    campaign: m.SubModel,
    new: m.SubModel,
    report: Report,
    next_id: Callable[[], int],
) -> list[int]:
    """Move orphaned campaign cargo into new crates appended to `out`.

    Args:
        out: The merged root, changed in place.
        campaign: The campaign model.
        new: The new design model (a source of a crate element to copy).
        report: Receives the leftovers by identifier.
        next_id: Returns the next free entity ID.

    Returns:
        The IDs of the crates created.
    """
    by_id = {subxml.entity_id(el): el for el in subxml.entities(out)}
    orphans = _orphans(out, by_id, campaign)
    if not orphans:
        return []
    stacks: list[list[int]] = []
    open_stack: dict[str, list[int]] = {}
    for oid in orphans:
        ident = by_id[oid].get("identifier", "")
        report.leftovers[ident] += 1
        stack = open_stack.get(ident)
        if stack is None or len(stack) >= CRATE_STACK:
            stack = []
            stacks.append(stack)
            open_stack[ident] = stack
        stack.append(oid)
    template = _template(campaign, new)
    pos = _cargo_position(campaign, out)
    if pos is None:
        pos = (0.0, 0.0)
        report.warnings.append(
            "no cargo spawn waypoint or readable hull: leftover crates placed at (0, 0)"
        )
    crate_ids: list[int] = []
    for start in range(0, len(stacks), CRATE_SLOTS):
        slots = stacks[start : start + CRATE_SLOTS]
        crate = copy.deepcopy(template)
        crate_id = next_id()
        crate.set("ID", str(crate_id))
        rect = subxml.rect_of(crate) or (0, 0, 76, 44)
        w, h = rect[2], rect[3]
        cx, cy = pos
        crate.set("rect", f"{round(cx - w / 2)},{round(cy + h / 2)},{w},{h}")
        container = crate.find("ItemContainer")
        if container is None:
            container = ET.SubElement(crate, "ItemContainer")
        padded = slots + [[] for _ in range(CRATE_SLOTS - len(slots))]
        container.set("contained", subxml.format_contained(padded))
        for slot in slots:
            for oid in slot:
                _move_to(by_id[oid], cx, cy, (w, h))
        out.append(crate)
        crate_ids.append(crate_id)
    report.crates = len(crate_ids)
    return crate_ids


def _orphans(out: ET.Element, by_id: dict[int, ET.Element], campaign: m.SubModel) -> list[int]:
    listed: set[int] = set()
    for el in by_id.values():
        for container in el.findall("ItemContainer"):
            for slot in subxml.parse_contained(container.get("contained")):
                listed.update(slot)
    out_hulls = [r for r in (subxml.rect_of(h) for h in out if h.tag == "Hull") if r]
    camp_hulls = [
        r
        for r in (
            subxml.rect_of(campaign.by_id[i])
            for i in campaign.order
            if campaign.by_id[i].tag == "Hull"
        )
        if r
    ]
    orphans: list[int] = []
    for cid in campaign.order:
        if cid not in by_id:
            continue
        kind = campaign.kind[cid]
        if kind == m.CONTAINED and cid not in listed:
            orphans.append(cid)
        elif kind == m.LOOSE:
            pos = subxml.centre_of(campaign.by_id[cid])
            if pos is None:
                orphans.append(cid)  # nowhere to put it back: crate it
                continue
            was_inside = any(subxml.rect_contains(r, pos) for r in camp_hulls)
            now_inside = any(subxml.rect_contains(r, pos) for r in out_hulls)
            if was_inside and not now_inside:
                orphans.append(cid)
    return orphans


def _template(campaign: m.SubModel, new: m.SubModel) -> ET.Element:
    for model in (campaign, new):
        for eid in model.order:
            el = model.by_id[eid]
            if el.tag == "Item" and el.get("identifier") == CRATE_IDENTIFIER:
                crate = copy.deepcopy(el)
                crate.attrib.pop("linked", None)
                if "conditionpercentage" in crate.attrib:
                    crate.set("conditionpercentage", "100")
                for child in list(crate):
                    if is_state_child(child.tag) and child.tag.lower() != "itemstats":
                        crate.remove(child)
                for holdable in crate.findall("Holdable"):
                    holdable.attrib.pop("Attached", None)
                return crate
    return ET.fromstring(CRATE_TEMPLATE)


def _cargo_position(campaign: m.SubModel, out: ET.Element) -> tuple[float, float] | None:
    """Return the Cargo waypoint (output, then campaign), else the first output hull centre."""
    campaign_els = [campaign.by_id[eid] for eid in campaign.order]
    for els in (list(out), campaign_els):
        for el in els:
            if el.tag == "WayPoint" and el.get("spawn") == "Cargo":
                return subxml.centre_of(el)
    for hull in out:
        if hull.tag == "Hull":
            pos = subxml.centre_of(hull)
            if pos is not None:
                return pos
    return None


def _move_to(item: ET.Element, cx: float, cy: float, crate_size: tuple[int, int]) -> None:
    """Put an item at the crate's position, keeping its size (or the crate's when unreadable)."""
    rect = subxml.rect_of(item)
    w, h = (rect[2], rect[3]) if rect else crate_size
    item.set("rect", f"{round(cx - w / 2)},{round(cy + h / 2)},{w},{h}")
