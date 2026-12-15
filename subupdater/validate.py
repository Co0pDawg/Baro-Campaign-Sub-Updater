"""Check a merged sub before anything is written."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter

from subupdater import model as m
from subupdater import subxml, units
from subupdater.errors import MergeError

_ID_TAGS = frozenset({"Item", "Structure", "Hull", "Gap", "WayPoint"})


def check_input_ids(name: str, root: ET.Element) -> None:
    """Refuse an input whose entities share an ID or lack one (or have ID 0).

    Run on the raw root: `SubModel.build` keeps one element per ID.

    Args:
        name: The input's name for the message ("campaign", "new", "base").
        root: The input sub root.

    Raises:
        MergeError: Two entities share an ID, or one has none (or 0).
    """
    users: dict[int, list[ET.Element]] = {}
    for el in root:
        if el.tag in _ID_TAGS:
            users.setdefault(subxml.entity_id(el), []).append(el)
    problems = [f"no ID: {m.key_text(el)}" for el in users.get(0, [])] + [
        f"ID {eid} on " + "; ".join(m.key_text(el) for el in els)
        for eid, els in users.items()
        if eid != 0 and len(els) > 1
    ]
    if problems:
        shown = "\n  ".join(problems[:20])
        more = f"\n  ... and {len(problems) - 20} more" if len(problems) > 20 else ""
        raise MergeError(f"the {name} sub has duplicate or missing entity IDs:\n  {shown}{more}")


def check_ids_and_refs(root: ET.Element) -> list[str]:
    """Check IDs are unique and in range, and every reference resolves.

    Args:
        root: A sub root.

    Returns:
        Error messages; empty when both checks pass.
    """
    errors: list[str] = []
    seen: Counter[int] = Counter(subxml.entity_id(el) for el in subxml.entities(root))
    for eid, n in seen.items():
        if n > 1:
            errors.append(f"ID {eid} is used {n} times")
        if not subxml.MIN_ID <= eid <= subxml.MAX_ID:
            errors.append(f"ID {eid} is outside {subxml.MIN_ID}..{subxml.MAX_ID}")
    for el in subxml.entities(root):
        for kind, ref in subxml.iter_refs(el):
            if ref not in seen:
                errors.append(f"{m.key_text(el)}: {kind} -> missing ID {ref}")
    return errors


def check_containers(root: ET.Element) -> list[str]:
    """Check each item is in at most one slot list and no container holds itself."""
    errors: list[str] = []
    holders: Counter[int] = Counter()
    for el in subxml.entities(root):
        eid = subxml.entity_id(el)
        for container in el.findall("ItemContainer"):
            for slot in subxml.parse_contained(container.get("contained")):
                for item in slot:
                    holders[item] += 1
                    if item == eid:
                        errors.append(f"{m.key_text(el)} contains itself")
    errors.extend(f"item {i} is in {n} container slots" for i, n in holders.items() if n > 1)
    return errors


def check_conservation(
    root: ET.Element, campaign: m.SubModel, crate_ids: frozenset[int]
) -> list[str]:
    """Check the campaign's cargo (by identifier) all survives the merge.

    Args:
        root: The merged root.
        campaign: The campaign model.
        crate_ids: Leftover crates created by the merge (not counted).

    Returns:
        One error per identifier whose count changed.
    """
    before = campaign.cargo_identifiers()
    after = m.SubModel.build(root).cargo_identifiers(exclude=crate_ids)
    errors: list[str] = []
    for ident in sorted(set(before) | set(after)):
        if before[ident] != after[ident]:
            errors.append(f"cargo {ident}: campaign has {before[ident]}, result has {after[ident]}")
    return errors


def check_wires(root: ET.Element) -> list[str]:
    """Check each wire is named by at most 2 pin links and each link's target is a wire item.

    A wire item is an Item with a `<Wire>` child.
    """
    errors: list[str] = []
    by_id = {subxml.entity_id(el): el for el in subxml.entities(root)}
    named: Counter[int] = Counter()
    for el in subxml.entities(root):
        for pin in subxml.pins(el):
            for link in pin.findall("link"):
                wid = subxml.to_int(link.get("w"))
                named[wid] += 1
                target = by_id.get(wid)
                where = f"{m.key_text(el)} pin {pin.get('name')}"
                if target is None:
                    errors.append(f"{where}: wire {wid} missing")
                elif target.tag != "Item" or target.find("Wire") is None:
                    errors.append(
                        f"{where}: link target {wid} ({m.key_text(target)}) is not a wire"
                    )
    errors.extend(f"wire {w} is linked by {n} pins" for w, n in named.items() if n > 2)
    return errors


def check_circuit_box_backing(root: ET.Element) -> list[str]:
    """Check every CircuitBox `<Component>`'s `backingitemid` is two integers."""
    errors: list[str] = []
    for el in subxml.entities(root):
        for box in el.findall("CircuitBox"):
            for comp in box.findall("Component"):
                try:
                    units.backing_slot(el, comp)
                except MergeError as err:
                    errors.append(str(err))
    return errors


def check_circuit_box_order(root: ET.Element) -> list[str]:
    """Check no CircuitBox component element follows a wire element."""
    errors: list[str] = []
    for el in subxml.entities(root):
        for box in el.findall("CircuitBox"):
            seen_wire = False
            for child in box:
                if child.tag == "Wire":
                    seen_wire = True
                elif child.tag == "Component" and seen_wire:
                    errors.append(f"{m.key_text(el)}: CircuitBox component after a wire")
                    break
    return errors


def validate(root: ET.Element, campaign: m.SubModel, crate_ids: frozenset[int]) -> list[str]:
    """Run every validation check, including an XML round trip.

    Args:
        root: The merged root.
        campaign: The campaign model.
        crate_ids: Leftover crates created by the merge.

    Returns:
        All error messages; empty when the result is valid.
    """
    errors = check_ids_and_refs(root)
    errors += check_containers(root)
    errors += check_conservation(root, campaign, crate_ids)
    errors += check_wires(root)
    errors += check_circuit_box_backing(root)
    errors += check_circuit_box_order(root)
    reparsed = ET.fromstring(subxml.serialize_sub(root))
    errors += [f"after round trip: {e}" for e in check_ids_and_refs(reparsed)]
    return errors


def validate_or_raise(root: ET.Element, campaign: m.SubModel, crate_ids: frozenset[int]) -> None:
    """Validate and raise when anything fails.

    Args:
        root: The merged root.
        campaign: The campaign model.
        crate_ids: Leftover crates created by the merge.

    Raises:
        MergeError: Any check failed.
    """
    errors = validate(root, campaign, crate_ids)
    if errors:
        shown = "\n  ".join(errors[:50])
        more = f"\n  ... and {len(errors) - 50} more" if len(errors) > 50 else ""
        raise MergeError(f"validation failed, nothing written:\n  {shown}{more}")
