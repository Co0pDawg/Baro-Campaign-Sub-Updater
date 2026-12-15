"""Build small synthetic sub XML for the tests (no game or campaign data)."""

from __future__ import annotations

import gzip
import struct
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence

SUB_NAME = "Test Sub"

Pin = tuple[str, str, Sequence[tuple[int, int]]]  # (input|output, name, [(wire id, end)])


def hull(i: int, rect: str = "0,100,400,100") -> str:
    """Return a Hull element."""
    return f'<Hull ID="{i}" rect="{rect}" water="0" Oxygen="1000" RoomName="room" />'


def gap(i: int, rect: str) -> str:
    """Return a Gap element."""
    return f'<Gap ID="{i}" rect="{rect}" horizontal="true" />'


def waypoint(i: int, x: int, y: int, spawn: str = "Path", links: Iterable[int] = ()) -> str:
    """Return a WayPoint element with linkedtoN attributes."""
    attrs = "".join(f' linkedto{n}="{w}"' for n, w in enumerate(links))
    return f'<WayPoint ID="{i}" x="{x}" y="{y}" spawn="{spawn}"{attrs} />'


def wall(i: int, rect: str = "0,100,10,100", inner: str = "", **attrs: str) -> str:
    """Return a Structure element."""
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return (
        f'<Structure identifier="wall" ID="{i}" rect="{rect}" MaxHealth="100"{extra}>'
        f"{inner}</Structure>"
    )


def panel(pins: Sequence[Pin]) -> str:
    """Return a ConnectionPanel with pins and links."""
    body = ""
    for tag, name, links in pins:
        inner = "".join(f'<link w="{w}" i="{e}" />' for w, e in links)
        body += f'<{tag} name="{name}">{inner}</{tag}>'
    return f'<ConnectionPanel Locked="False">{body}</ConnectionPanel>'


def contained(slots: Sequence[Sequence[int]], n_slots: int = 4, **attrs: str) -> str:
    """Return an ItemContainer holding the given slots."""
    padded = [list(s) for s in slots] + [[] for _ in range(n_slots - len(slots))]
    value = ",".join(";".join(str(x) for x in s) for s in padded)
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return f'<ItemContainer contained="{value}"{extra} />'


def item(
    i: int,
    ident: str,
    rect: str,
    inner: str = "",
    attached: bool = True,
    holdable: bool = True,
    condition: str = "100",
    **attrs: str,
) -> str:
    """Return a design Item (attached Holdable by default)."""
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    hold = ""
    if holdable:
        flag = ' Attached="True"' if attached else ""
        hold = f'<Holdable{flag} CanBePicked="True" />'
    return (
        f'<Item name="" identifier="{ident}" ID="{i}" rect="{rect}" '
        f'conditionpercentage="{condition}"{extra}>{hold}{inner}</Item>'
    )


def fixed(i: int, ident: str, rect: str, inner: str = "", **attrs: str) -> str:
    """Return a non-attachable design Item (no pickable component)."""
    condition = attrs.pop("condition", "100")
    return item(i, ident, rect, inner, True, False, condition, **attrs)


def cargo(i: int, ident: str, rect: str = "300,90,10,10", inner: str = "") -> str:
    """Return a pickable, unattached Item (cargo)."""
    return (
        f'<Item name="" identifier="{ident}" ID="{i}" rect="{rect}" conditionpercentage="100">'
        f'<Holdable CanBePicked="True" />{inner}</Item>'
    )


def wire(i: int, ident: str = "bluewire") -> str:
    """Return a wire item."""
    return (
        f'<Item name="" identifier="{ident}" ID="{i}" rect="0,0,10,10" conditionpercentage="100">'
        f'<Holdable CanBePicked="True" /><Wire CanBePicked="False" nodes="1;2;3;4" /></Item>'
    )


def sub(*entities: str, name: str = SUB_NAME, **root_attrs: str) -> ET.Element:
    """Return a `<Submarine>` root holding the entities."""
    attrs = {"name": name, "checkval": "1", "lowfuel": "false", **root_attrs}
    text = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return ET.fromstring(f"<Submarine{text}>{''.join(entities)}</Submarine>")


def design(
    o: int = 0,
    *,
    capacity: str = "100",
    cabinet: tuple[str, str] | None = ("cabinet", "300,90,40,40"),
    cabinet_slots: Sequence[Sequence[int]] = (),
    charge: str = "0",
    condition: str = "100",
    wall_inner: str = "",
    extra: Sequence[str] = (),
    wire_identifier: str = "bluewire",
) -> list[str]:
    """Return a small design: hull, 2 waypoints, wall, junction box, battery, cabinet, wire.

    Args:
        o: Added to every ID, so copies have different IDs.
        capacity: The battery's design Capacity.
        cabinet: (identifier, rect) of the cabinet, or None to leave it out.
        cabinet_slots: The cabinet's contained IDs.
        charge: The battery's Charge (state).
        condition: The battery's conditionpercentage (state).
        wall_inner: Child elements of the wall (e.g. an Upgrade).
        extra: More entity elements.
        wire_identifier: The identifier of the existing wire.

    Returns:
        Entity element strings.
    """
    ents = [
        hull(o + 1),
        waypoint(o + 2, 50, 50, "Cargo", links=[o + 3]),
        waypoint(o + 3, 150, 50, links=[o + 2]),
        wall(o + 4, inner=wall_inner),
        item(
            o + 5,
            "junctionbox",
            "100,90,20,20",
            panel([("input", "power_in", [(o + 8, 0)]), ("output", "power_out", [])]),
        ),
        item(
            o + 6,
            "battery",
            "200,90,20,20",
            f'<PowerContainer Capacity="{capacity}" Charge="{charge}" />'
            + panel([("input", "power_in", []), ("output", "power_out", [(o + 8, 1)])]),
            condition=condition,
        ),
        wire(o + 8, wire_identifier),
    ]
    if cabinet is not None:
        ents.append(item(o + 7, cabinet[0], cabinet[1], contained(cabinet_slots)))
    ents.extend(extra)
    return ents


def make_save(entries: Sequence[tuple[str, bytes]]) -> bytes:
    """Return a synthetic `.save` container holding the entries."""
    parts = []
    for name, data in entries:
        parts.append(struct.pack("<i", len(name)) + name.encode("utf-16-le"))
        parts.append(struct.pack("<i", len(data)) + data)
    return gzip.compress(b"".join(parts))


def gz_sub(root: ET.Element) -> bytes:
    """Return a sub root as gzipped XML bytes (a `.sub` file)."""
    return gzip.compress(ET.tostring(root))


def by_ident(root: ET.Element, ident: str) -> list[ET.Element]:
    """Return the root's Items with an identifier."""
    return [el for el in root if el.get("identifier") == ident]


def one(root: ET.Element, ident: str) -> ET.Element:
    """Return the only Item with an identifier."""
    found = by_ident(root, ident)
    if len(found) != 1:
        raise AssertionError(f"expected one {ident}, found {len(found)}")
    return found[0]
