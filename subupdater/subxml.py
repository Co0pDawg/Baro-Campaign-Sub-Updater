"""Load, save and walk submarine XML, including every attribute that holds entity IDs.

Reference attributes, as the decompiled game's load code reads them:

- `linked` on any entity: comma list (MapEntity.ParseLinks);
- ItemContainer `contained`: slots split by `,`, stacked items in a slot by `;`;
- ConnectionPanel pin `<link w="wire id" i="end index"/>`;
- WayPoint `linkedto0`, `linkedto1`, ... (read until the first missing index),
  `ladders` and `gap`;
- LinkedSubmarine `linkedto` and `originallinkedto` (LinkedSubmarine is refused).

CircuitBox `Component id`, `backingitemid`, `From`/`To target` and `Wire id` are
box-local and not remapped by the game (CircuitBox.Load), so they are not IDs.
A grep of real sub XML for numeric attributes that resolve to entity IDs found
no other reference attribute.
"""

from __future__ import annotations

import gzip
import re
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

from subupdater.errors import UsageError

ENTITY_TAGS = frozenset({"Item", "Structure", "Hull", "Gap", "WayPoint", "LinkedSubmarine"})
MIN_ID = 1
MAX_ID = 65530
_LINKEDTO = re.compile(r"^linkedto\d+$")
_GZIP_MAGIC = b"\x1f\x8b"

# A reference rewrite callback: (old id, kind) -> new id, or None to remove it.
RefMapper = Callable[[int, str], "int | None"]


def decompress_if_gzip(data: bytes) -> bytes:
    """Return the XML bytes of a sub file that may or may not be gzipped.

    Args:
        data: The file's bytes.

    Returns:
        The plain XML bytes.

    Raises:
        OSError, EOFError, zlib.error: The data looks gzipped but is not valid gzip.
    """
    if data.startswith(_GZIP_MAGIC):
        return gzip.decompress(data)
    return data


def parse_sub(data: bytes) -> ET.Element:
    """Parse sub XML (gzipped or plain) and return its `<Submarine>` root.

    Args:
        data: The sub file's bytes.

    Returns:
        The root element.

    Raises:
        UsageError: The data is not sub XML.
    """
    try:
        root = ET.fromstring(decompress_if_gzip(data))
    except (ET.ParseError, OSError, EOFError, zlib.error) as err:
        raise UsageError(f"not a submarine file: {err}") from err
    if root.tag != "Submarine":
        raise UsageError(f"not a submarine file: root is <{root.tag}>")
    return root


def load_sub_file(path: Path) -> ET.Element:
    """Read and parse a `.sub` or plain XML file.

    Args:
        path: The file to read.

    Returns:
        The `<Submarine>` root.

    Raises:
        UsageError: The file is missing or not sub XML.
    """
    try:
        data = path.read_bytes()
    except OSError as err:
        raise UsageError(f"cannot read {path}: {err}") from err
    return parse_sub(data)


def serialize_sub(root: ET.Element) -> bytes:
    """Serialize a sub root to UTF-8 XML bytes without a declaration.

    Args:
        root: The `<Submarine>` element.

    Returns:
        The XML bytes.
    """
    return ET.tostring(root, encoding="unicode").encode("utf-8")


def entity_id(el: ET.Element) -> int:
    """Return an entity's integer ID, or 0 when it has none."""
    return to_int(el.get("ID"))


def to_int(value: str | None) -> int:
    """Parse an integer attribute value, returning 0 when it is not one."""
    if value is None:
        return 0
    try:
        return int(value.strip())
    except ValueError:
        return 0


def entities(root: ET.Element) -> list[ET.Element]:
    """Return the root's entity children in document order."""
    return [child for child in root if child.tag in ENTITY_TAGS]


def parse_id_list(value: str | None) -> list[int]:
    """Parse a comma list of IDs, skipping blanks and non-numbers."""
    if not value:
        return []
    return [n for n in (to_int(tok) for tok in value.split(",")) if n > 0]


def parse_contained(value: str | None) -> list[list[int]]:
    """Parse an ItemContainer `contained` value into slots of stacked IDs.

    Args:
        value: The attribute value, e.g. ``"12;13,,14"``.

    Returns:
        One list per slot; an empty slot is an empty list.
    """
    if value is None or value == "":
        return []
    slots: list[list[int]] = []
    for slot in value.split(","):
        slots.append([n for n in (to_int(tok) for tok in slot.split(";")) if n > 0])
    return slots


def format_contained(slots: list[list[int]]) -> str:
    """Format slots of stacked IDs back into a `contained` value."""
    return ",".join(";".join(str(n) for n in slot) for slot in slots)


def connection_panel(item: ET.Element) -> ET.Element | None:
    """Return an item's ConnectionPanel component, if it has one."""
    return item.find("ConnectionPanel")


def pins(item: ET.Element) -> list[ET.Element]:
    """Return an item's ConnectionPanel `input` and `output` pin elements."""
    panel = connection_panel(item)
    if panel is None:
        return []
    return [p for p in panel if p.tag in ("input", "output")]


def linkedto_ids(el: ET.Element) -> list[int]:
    """Return a WayPoint's `linkedto0..N` IDs, read as the game reads them."""
    out: list[int] = []
    n = 0
    while el.get(f"linkedto{n}") is not None:
        value = to_int(el.get(f"linkedto{n}"))
        if value > 0:
            out.append(value)
        n += 1
    return out


def set_linkedto_ids(el: ET.Element, ids: list[int]) -> None:
    """Replace a WayPoint's `linkedtoN` attributes with a renumbered list."""
    for name in [k for k in el.attrib if _LINKEDTO.match(k)]:
        del el.attrib[name]
    for n, value in enumerate(ids):
        el.set(f"linkedto{n}", str(value))


def is_ref_attribute(entity: ET.Element, name: str) -> bool:
    """Return True when an entity-level attribute holds entity IDs."""
    if name == "linked":
        return True
    if entity.tag == "WayPoint" and (name in ("ladders", "gap") or _LINKEDTO.match(name)):
        return True
    return entity.tag == "LinkedSubmarine" and name in ("linkedto", "originallinkedto")


def iter_refs(entity: ET.Element) -> Iterator[tuple[str, int]]:
    """Yield every (kind, referenced id) held by an entity element.

    Args:
        entity: A top-level entity element.

    Yields:
        Pairs such as ``("linked", 12)`` or ``("link", 40)``.
    """
    for n in parse_id_list(entity.get("linked")):
        yield "linked", n
    if entity.tag == "WayPoint":
        for n in linkedto_ids(entity):
            yield "linkedto", n
        for name in ("ladders", "gap"):
            n = to_int(entity.get(name))
            if n > 0:
                yield name, n
    for container in entity.findall("ItemContainer"):
        for slot in parse_contained(container.get("contained")):
            for n in slot:
                yield "contained", n
    for pin in pins(entity):
        for link in pin.findall("link"):
            n = to_int(link.get("w"))
            if n > 0:
                yield "link", n


def map_refs(entity: ET.Element, mapper: RefMapper) -> None:
    """Rewrite every reference an entity holds.

    Args:
        entity: A top-level entity element, changed in place.
        mapper: Called with (old id, kind); returns the new id, or None to
            remove the reference. Removed `linkedtoN` entries are renumbered,
            removed contained IDs leave their slot in place, and removed
            `<link>` elements are deleted.
    """
    linked = entity.get("linked")
    if linked is not None:
        kept = [m for m in (mapper(n, "linked") for n in parse_id_list(linked)) if m]
        if kept:
            entity.set("linked", ",".join(str(n) for n in kept))
        else:
            del entity.attrib["linked"]
    if entity.tag == "WayPoint":
        kept_wp = [m for m in (mapper(n, "linkedto") for n in linkedto_ids(entity)) if m]
        set_linkedto_ids(entity, kept_wp)
        for name in ("ladders", "gap"):
            n = to_int(entity.get(name))
            if n > 0:
                mapped = mapper(n, name)
                if mapped:
                    entity.set(name, str(mapped))
                else:
                    del entity.attrib[name]
    for container in entity.findall("ItemContainer"):
        value = container.get("contained")
        if value is None:
            continue
        slots = parse_contained(value)
        new_slots = [[m for m in (mapper(n, "contained") for n in slot) if m] for slot in slots]
        container.set("contained", format_contained(new_slots))
    for pin in pins(entity):
        for link in list(pin.findall("link")):
            n = to_int(link.get("w"))
            mapped = mapper(n, "link") if n > 0 else None
            if mapped:
                link.set("w", str(mapped))
            else:
                pin.remove(link)


def rect_of(el: ET.Element) -> tuple[int, int, int, int] | None:
    """Return an element's `rect` as (x, y, w, h), or None."""
    value = el.get("rect")
    if not value:
        return None
    parts = value.split(",")
    if len(parts) != 4:
        return None
    try:
        x, y, w, h = (int(float(p)) for p in parts)
    except ValueError:
        return None
    return x, y, w, h


def centre_of(el: ET.Element) -> tuple[float, float] | None:
    """Return an entity's position: rect centre, or WayPoint x/y.

    The game places an item at (x + w/2, y - h/2) of its rect (Item.Load).
    """
    if el.tag == "WayPoint":
        return float(to_int(el.get("x"))), float(to_int(el.get("y")))
    rect = rect_of(el)
    if rect is None:
        return None
    x, y, w, h = rect
    return x + w / 2, y - h / 2


def rect_contains(rect: tuple[int, int, int, int], pos: tuple[float, float]) -> bool:
    """Return True when a point is inside a rect, as Submarine.RectContains does."""
    x, y, w, h = rect
    px, py = pos
    return x < px < x + w and y - h < py < y


def set_tails(root: ET.Element) -> None:
    """Give the root's children the game's two-space indentation."""
    children = list(root)
    root.text = "\n  " if children else None
    for i, child in enumerate(children):
        child.tail = "\n  " if i < len(children) - 1 else "\n"
