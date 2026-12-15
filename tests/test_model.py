"""Classification, keys and reference parsing."""

from __future__ import annotations

import unittest

from subupdater import model as m
from subupdater import subxml
from tests import fixtures as f


class TestClassification(unittest.TestCase):
    """Design versus cargo."""

    def test_kinds(self) -> None:
        turret = (
            '<Item identifier="turret" ID="20" rect="0,0,4,4">'
            '<RepairTool CanBePicked="False" /><Turret /></Item>'
        )
        hatch = (
            '<Item identifier="hatch" ID="21" rect="0,0,4,4">'
            '<DockingPort /><Wire CanBePicked="False" /></Item>'
        )
        root = f.sub(
            *f.design(0, cabinet_slots=[[30]]),
            f.cargo(30, "tank"),
            f.cargo(31, "crowbar"),
            f.wire(32, "loosewire"),
            turret,
            hatch,
        )
        model = m.SubModel.build(root)
        self.assertEqual(model.kind[5], m.DESIGN)  # attached
        self.assertEqual(model.kind[8], m.WIRE)
        self.assertEqual(model.kind[30], m.CONTAINED)
        self.assertEqual(model.kind[31], m.LOOSE)
        self.assertEqual(model.kind[32], m.LOOSE)  # unlinked wire
        self.assertEqual(model.kind[20], m.DESIGN)  # CanBePicked="False"
        self.assertEqual(model.kind[21], m.DESIGN)  # Wire component, not pickable
        self.assertEqual(model.kind[1], m.DESIGN)
        self.assertEqual(model.cargo_identifiers(), {"tank": 1, "crowbar": 1, "loosewire": 1})

    def test_keys(self) -> None:
        root = f.sub(*f.design(0))
        model = m.SubModel.build(root)
        self.assertEqual(m.entity_key(model.by_id[1]), ("Hull", "0,100,400,100"))
        self.assertEqual(m.entity_key(model.by_id[2]), ("WayPoint", "50", "50", "Cargo"))
        self.assertEqual(m.entity_key(model.by_id[4]), ("Structure", "wall", "0,100,10,100"))


class TestRefs(unittest.TestCase):
    """Reference attribute parsing and rewriting."""

    def test_contained_round_trip(self) -> None:
        value = "56;57;58,,12,"
        self.assertEqual(subxml.parse_contained(value), [[56, 57, 58], [], [12], []])
        self.assertEqual(subxml.format_contained(subxml.parse_contained(value)), value)

    def test_map_refs_renumbers_waypoint_links(self) -> None:
        root = f.sub(f.waypoint(1, 0, 0, links=[2, 3, 4]), f.waypoint(2, 1, 1), ladders="")
        wp = root[0]
        wp.set("ladders", "9")
        subxml.map_refs(wp, lambda ref, kind: None if ref in (3, 9) else ref + 100)
        self.assertEqual(subxml.linkedto_ids(wp), [102, 104])
        self.assertIsNone(wp.get("linkedto2"))
        self.assertIsNone(wp.get("ladders"))

    def test_iter_refs(self) -> None:
        root = f.sub(*f.design(0, cabinet_slots=[[30, 31], [32]]))
        model = m.SubModel.build(root)
        cabinet = model.by_id[7]
        self.assertEqual(
            [r for r in subxml.iter_refs(cabinet)],
            [("contained", 30), ("contained", 31), ("contained", 32)],
        )
        self.assertEqual(list(subxml.iter_refs(model.by_id[5])), [("link", 8)])


if __name__ == "__main__":
    unittest.main()
