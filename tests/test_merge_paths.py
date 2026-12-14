"""Merge branches the first tests left out: root attributes, input IDs, boxes, leftovers, wiring."""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

from subupdater import bases, subxml, units, validate
from subupdater.errors import MergeError
from subupdater.model import SubModel
from tests import fixtures as f
from tests.test_merge import add_link, campaign, link_ws, logic_box, run, wired_lamp


def crate_centre(root: ET.Element) -> tuple[float, float] | None:
    """Return the centre of the only leftover crate."""
    return subxml.centre_of(f.one(root, "metalcrate"))


class TestRootAttributes(unittest.TestCase):
    """Root attribute changes are design changes."""

    def test_root_change_reported_and_counted(self) -> None:
        camp = campaign()
        camp.set("description", "old")
        new = f.sub(*f.design(0), description="new", price="500", checkval="9", lowfuel="true")
        new.set("previewimage", "abc")  # the campaign has none: not taken, not reported
        for base in (None, f.sub(*f.design(500), description="old")):
            with self.subTest(three_way=base is not None):
                result = run(camp, new, base)
                self.assertEqual(
                    sorted(result.report.attribute_changes),
                    ["Submarine description: 'old' -> 'new'", "Submarine price: None -> '500'"],
                )
                self.assertEqual(result.report.design_change_count(), 2)
                self.assertEqual(result.root.get("price"), "500")
                self.assertIsNone(result.root.get("previewimage"))
        self.assertEqual(
            run(camp, f.sub(*f.design(0), description="old")).report.attribute_changes, []
        )

    def test_fingerprint_covers_root_attributes(self) -> None:
        def fingerprint(**attrs: str) -> object:
            return bases.design_fingerprint(SubModel.build(f.sub(*f.design(0), **attrs)))

        self.assertNotEqual(fingerprint(price="1"), fingerprint(price="2"))
        self.assertEqual(
            fingerprint(checkval="1", lowfuel="false", initialsuppliesspawned="true"),
            fingerprint(checkval="2", lowfuel="true", initialsuppliesspawned="false", name="Other"),
        )


class TestTagsCompareAsASet(unittest.TestCase):
    """`attr_value` (used by merge and the fingerprint) ignores tag order and empty tags."""

    def test_tags_and_items_order_insensitive(self) -> None:
        for name in ("Tags", "items"):
            with self.subTest(name):
                self.assertEqual(units.attr_value(name, "b,a,,c"), units.attr_value(name, "c,b,a"))
                self.assertEqual(units.attr_value(name, "b,a"), "a,b")
        self.assertEqual(units.attr_value("Msg", "b,a"), "b,a")


class TestInputIds(unittest.TestCase):
    """Inputs with duplicate, missing or zero IDs are refused before any model is built."""

    def test_bad_ids_refused(self) -> None:
        dup = f.design(0, extra=[f.item(5, "lamp", "150,90,10,10")])  # ID 5 is the junction box
        missing = campaign(extra=['<Item identifier="lamp" rect="1,1,1,1" />'])
        zero = f.sub(*f.design(500, extra=['<Hull ID="0" rect="9,9,9,9" />']))
        cases = [
            (
                "new",
                campaign(),
                f.sub(*dup),
                None,
                "ID 5 on Item junctionbox @100,90,20,20; Item lamp",
            ),
            ("campaign", missing, f.sub(*f.design(0)), None, "no ID: Item lamp @1,1,1,1"),
            ("base", campaign(), f.sub(*f.design(0)), zero, "no ID: Hull @9,9,9,9"),
        ]
        for name, camp, new, base, detail in cases:
            with self.subTest(name), self.assertRaises(MergeError) as caught:
                run(camp, new, base)
            self.assertIn(
                f"the {name} sub has duplicate or missing entity IDs", str(caught.exception)
            )
            self.assertIn(detail, str(caught.exception))


class TestBoxPaths(unittest.TestCase):
    """Circuit box edge cases."""

    def test_malformed_backingitemid_refused(self) -> None:
        for value in ("0", "a,b", "", "1,2,3"):
            box = "".join(logic_box(100, value="1", timeframe="1"))
            camp = campaign(extra=[box.replace('backingitemid="1,0"', f'backingitemid="{value}"')])
            new = f.sub(*f.design(0, extra=logic_box(0, value="0", timeframe="1")))
            with self.subTest(value), self.assertRaises(MergeError) as caught:
                run(camp, new)
            text = str(caught.exception)
            self.assertIn("circuit box Item circuitbox @140,90,16,16: component '1'", text)
            self.assertIn(f"malformed backingitemid {value!r}", text)

    def test_component_count_difference_warns(self) -> None:
        camp = campaign(
            extra=[*logic_box(100, value="1", timeframe="1"), f.cargo(143, "andcomponent")]
        )
        box = f.one(camp, "circuitbox")
        first = box.findall("ItemContainer")[0]
        first.set("contained", "141,142,143,")
        inner = box.find("CircuitBox")
        assert inner is not None
        extra = ET.Element("Component", id="2", position="9,9", backingitemid="2,0")
        extra.set("usedresource", "fpgacircuit")
        inner.insert(3, extra)  # after the two components, before the wire
        new = f.sub(*f.design(0, extra=logic_box(0, value="0", timeframe="2")))
        base = f.sub(*f.design(500, extra=logic_box(500, value="0", timeframe="1")))
        result = run(camp, new, base)  # base and new share a layout: the campaign box is kept
        self.assertEqual(result.report.boxes_replaced, [])
        self.assertIn(
            "box Item circuitbox @140,90,16,16: component count differs (campaign 3, new 2); "
            "designer component settings not applied",
            result.report.warnings,
        )
        gate = f.one(result.root, "orcomponent").find("OrComponent")
        assert gate is not None
        self.assertEqual(gate.get("TimeFrame"), "1")


class TestKeepReferenced(unittest.TestCase):
    """Two-way: a map reference doesn't keep a campaign-only item."""

    def test_waypoint_ladder_reference_does_not_keep_item(self) -> None:
        camp = campaign(extra=[f.fixed(300, "ladder", "140,100,20,100")])
        wp = next(e for e in camp if e.tag == "WayPoint" and e.get("x") == "150")
        wp.set("ladders", "300")
        result = run(camp, f.sub(*f.design(0)))
        self.assertEqual(f.by_ident(result.root, "ladder"), [])
        self.assertIn(
            "Item ladder @140,100,20,100 (not attachable, not a wire, not referenced)",
            result.report.unmatched_dropped,
        )
        out_wp = next(e for e in result.root if e.tag == "WayPoint" and e.get("x") == "150")
        self.assertIsNone(out_wp.get("ladders"))

    def test_item_reference_still_keeps_item(self) -> None:
        reactor = f.fixed(300, "reactor", "60,90,30,30", linked="301")
        core = f.fixed(301, "reactorcore", "65,85,4,4")
        camp = campaign(extra=[reactor, core])
        new = f.sub(*f.design(0, extra=[f.fixed(9, "reactor", "60,90,30,30")]))
        self.assertEqual(f.one(run(camp, new).root, "reactorcore").get("ID"), "301")


class TestLeftovers(unittest.TestCase):
    """Where leftover crates go and what goes in them."""

    def test_crate_at_the_output_cargo_waypoint(self) -> None:
        new = f.design(0, cabinet=None)
        new[1] = f.waypoint(2, 70, 50, "Cargo", links=[3])  # the designer moved the cargo spawn
        result = run(campaign(), f.sub(*new), f.sub(*f.design(500)))
        self.assertEqual(crate_centre(result.root), (70.0, 50.0))
        self.assertEqual(result.report.warnings, [])

    def test_crate_fallbacks(self) -> None:
        no_cargo = f.design(0, cabinet=None)
        no_cargo[1] = f.waypoint(2, 50, 50, "Path", links=[3])
        result = run(campaign(), f.sub(*no_cargo), f.sub(*f.design(500)))
        self.assertEqual(crate_centre(result.root), (50.0, 50.0))  # the campaign's Cargo waypoint

        camp = campaign()
        for wp in camp:
            if wp.get("spawn") == "Cargo":
                wp.set("spawn", "Path")
        result = run(camp, f.sub(*no_cargo), f.sub(*f.design(500)))
        self.assertEqual(crate_centre(result.root), (200.0, 50.0))  # the first output hull's centre

        no_hull = [e for e in no_cargo if not e.startswith("<Hull")]
        result = run(camp, f.sub(*no_hull), f.sub(*f.design(500)), force=True)
        self.assertEqual(crate_centre(result.root), (0.0, 0.0))
        self.assertIn(
            "no cargo spawn waypoint or readable hull: leftover crates placed at (0, 0)",
            result.report.warnings,
        )

    def test_loose_cargo_left_outside_the_hulls_is_crated(self) -> None:
        inside = f.cargo(300, "crowbar", "300,90,10,10")  # inside the campaign hull only
        outside = f.cargo(301, "wrench", "1000,500,10,10")  # outside every hull already
        new = f.design(0)
        new[0] = f.hull(1, "0,100,250,100")  # the designer shrank the hull
        result = run(campaign(extra=[inside, outside]), f.sub(*new))
        self.assertEqual(result.report.leftovers, {"crowbar": 1})
        self.assertEqual(subxml.centre_of(f.one(result.root, "crowbar")), (50.0, 50.0))
        self.assertEqual(f.one(result.root, "wrench").get("rect"), "1000,500,10,10")

    def test_unreadable_rect_is_crated_with_the_crate_size(self) -> None:
        bad = f.cargo(300, "crowbar", "not,a,rect")
        result = run(campaign(extra=[bad]), f.sub(*f.design(0)))
        self.assertEqual(result.report.leftovers, {"crowbar": 1})
        # The crate template is 76x44; centred on the Cargo waypoint at (50, 50).
        self.assertEqual(f.one(result.root, "crowbar").get("rect"), "12,72,76,44")

    def test_21_stacks_fill_two_crates(self) -> None:
        ids = list(range(300, 321))
        camp = f.sub(
            *f.design(
                100,
                cabinet_slots=[[i] for i in ids],
                extra=[f.cargo(i, f"thing{i}") for i in ids],
            )
        )
        result = run(camp, f.sub(*f.design(0, cabinet=None)), f.sub(*f.design(500)))
        crates = f.by_ident(result.root, "metalcrate")
        self.assertEqual(len(crates), 2)
        filled = []
        for crate in crates:
            container = crate.find("ItemContainer")
            assert container is not None
            slots = subxml.parse_contained(container.get("contained"))
            self.assertEqual(len(slots), 20)
            filled.append(sum(1 for s in slots if s))
        self.assertEqual(filled, [20, 1])
        self.assertEqual(result.report.crates, 2)

    def test_real_metalcrate_copied_as_template(self) -> None:
        stock = (
            '<Item name="" identifier="metalcrate" ID="30" rect="0,0,80,50" '
            'conditionpercentage="40" linked="5" Tags="crate">'
            '<Holdable Attached="False" CanBePicked="True" /><ItemContainer contained="" />'
            '<Upgrade identifier="x" level="1" /></Item>'
        )
        new = f.sub(*f.design(0, cabinet=None, extra=[stock]))
        result = run(campaign(), new, f.sub(*f.design(500)))
        crate = f.one(result.root, "metalcrate")
        rect = subxml.rect_of(crate)
        assert rect is not None
        self.assertEqual(rect[2:], (80, 50))
        self.assertEqual(crate.get("conditionpercentage"), "100")
        self.assertEqual(crate.get("Tags"), "crate")
        self.assertIsNone(crate.get("linked"))
        self.assertIsNone(crate.find("Upgrade"))
        holdable = crate.find("Holdable")
        assert holdable is not None
        self.assertIsNone(holdable.get("Attached"))


class TestMoreMergeBranches(unittest.TestCase):
    """Children, waypoint references, pin warnings, duplicate keys and dropped wires."""

    def test_three_way_new_child_added(self) -> None:
        new = f.sub(*f.design(0))
        ET.SubElement(f.one(new, "battery"), "LightComponent", {"Range": "5"})
        result = run(campaign(), new, f.sub(*f.design(500)))
        light = f.one(result.root, "battery").find("LightComponent")
        assert light is not None
        self.assertEqual(light.get("Range"), "5")
        self.assertIn(
            "Item battery @200,90,20,20 LightComponent[0]/: added", result.report.attribute_changes
        )

    def test_waypoint_ladders_and_gap_rewired(self) -> None:
        def with_refs(o: int, gap_rect: str, ladder: bool) -> list[str]:
            ents = f.design(o)
            refs = {"gap": str(o + 20)}
            extra = [f.gap(o + 20, gap_rect)]
            if ladder:
                refs["ladders"] = str(o + 21)
                extra.append(f.fixed(o + 21, "ladder", "140,100,20,100"))
            attrs = "".join(f' {k}="{v}"' for k, v in refs.items())
            ents[2] = f.waypoint(o + 3, 150, 50, links=[o + 2]).replace(" />", f"{attrs} />")
            return ents + extra

        camp = f.sub(*with_refs(100, "10,100,10,10", ladder=False))
        new = f.sub(*with_refs(0, "390,100,10,100", ladder=True))
        for base in (None, f.sub(*with_refs(500, "10,100,10,10", ladder=False))):
            with self.subTest(three_way=base is not None):
                result = run(camp, new, base)
                wp = next(e for e in result.root if e.tag == "WayPoint" and e.get("x") == "150")
                gap = next(e for e in result.root if e.tag == "Gap")
                ladder = f.one(result.root, "ladder")
                self.assertEqual(gap.get("rect"), "390,100,10,100")
                self.assertEqual(wp.get("gap"), gap.get("ID"))
                self.assertEqual(wp.get("ladders"), ladder.get("ID"))
                changes = result.report.attribute_changes
                self.assertTrue(any(c.endswith("gap: rewired") for c in changes))
                self.assertTrue(any(c.endswith("ladders: rewired") for c in changes))
                self.assertEqual(validate.check_ids_and_refs(result.root), [])

    def test_pin_limit_warning(self) -> None:
        camp = campaign(extra=[wired_lamp(300, "20,90,10,10", 400)])
        add_link(camp, "junctionbox", "power_out", 400, 0)
        camp.append(ET.fromstring(f.wire(400, "orangewire")))  # the player's wire, kept
        new = f.sub(*f.design(0, extra=[f.wire(9, "redwire")]))
        add_link(new, "junctionbox", "power_out", 9, 0)
        add_link(new, "battery", "power_in", 9, 1)  # the designer's new wire on the same pin
        result = run(camp, new)
        self.assertEqual(len(link_ws(f.one(result.root, "junctionbox"), "power_out")), 2)
        self.assertIn(
            "Item junctionbox @100,90,20,20 pin power_out: 2 links, more than campaign (1) or "
            "new (1); check the pin's wire limit in game",
            result.report.warnings,
        )

    def test_lost_pin_warning(self) -> None:
        def with_pin(root: ET.Element) -> ET.Element:
            panel = f.one(root, "junctionbox").find("ConnectionPanel")
            assert panel is not None
            ET.SubElement(panel, "output", {"name": "signal_out"})
            return root

        camp = with_pin(campaign(extra=[wired_lamp(300, "20,90,10,10", 400)]))
        add_link(camp, "junctionbox", "signal_out", 400, 0)
        camp.append(ET.fromstring(f.wire(400, "orangewire")))  # not in base: the player's
        result = run(camp, f.sub(*f.design(0)), with_pin(f.sub(*f.design(500))))
        self.assertIn(
            "Item junctionbox @100,90,20,20 lost pin signal_out; its campaign wires are unlinked",
            result.report.warnings,
        )
        self.assertEqual(link_ws(f.one(result.root, "walllamp"), "power_in"), [400])

    def test_duplicate_key_warning(self) -> None:
        lamp = f.item(300, "lamp", "150,90,10,10")
        twins = [f.item(9, "lamp", "150,90,10,10"), f.item(10, "lamp", "150,90,10,10")]
        result = run(campaign(extra=[lamp]), f.sub(*f.design(0, extra=twins)))
        self.assertIn(
            "key Item lamp 150,90,10,10 occurs 1 time(s) vs 2 time(s) (campaign/new); "
            "paired in order",
            result.report.warnings,
        )
        self.assertEqual(len(f.by_ident(result.root, "lamp")), 2)

    def test_drop_unmatched_drops_player_wires(self) -> None:
        camp = campaign(extra=[wired_lamp(300, "20,90,10,10", 400)])
        add_link(camp, "junctionbox", "power_out", 400, 0)
        camp.append(ET.fromstring(f.wire(400, "orangewire")))
        for base in (None, f.sub(*f.design(500))):
            with self.subTest(three_way=base is not None):
                result = run(camp, f.sub(*f.design(0)), base, drop=True)
                self.assertEqual(f.by_ident(result.root, "orangewire"), [])
                self.assertEqual(f.by_ident(result.root, "walllamp"), [])
                self.assertEqual(link_ws(f.one(result.root, "junctionbox"), "power_out"), [])
                self.assertIn(
                    "Item orangewire @0,0,10,10 (--drop-unmatched)", result.report.unmatched_dropped
                )


class TestValidationPaths(unittest.TestCase):
    """Each validation check catches its failure."""

    def setUp(self) -> None:
        self.result = run(campaign(), f.sub(*f.design(0)))
        self.root = self.result.root

    def test_duplicate_and_out_of_range_ids(self) -> None:
        f.one(self.root, "battery").set("ID", "105")  # the junction box's ID
        f.one(self.root, "cabinet").set("ID", "65531")
        errors = validate.check_ids_and_refs(self.root)
        self.assertIn("ID 105 is used 2 times", errors)
        self.assertIn("ID 65531 is outside 1..65530", errors)

    def test_container_listed_twice_or_holding_itself(self) -> None:
        battery = f.one(self.root, "battery")
        ET.SubElement(battery, "ItemContainer", {"contained": "200,106"})
        errors = validate.check_containers(self.root)
        self.assertIn("item 200 is in 2 container slots", errors)
        self.assertIn("Item battery @200,90,20,20 contains itself", errors)

    def test_wire_with_three_links_and_missing_wire(self) -> None:
        panel = ET.SubElement(f.one(self.root, "cabinet"), "ConnectionPanel")
        pin = ET.SubElement(panel, "input", {"name": "power_in"})
        ET.SubElement(pin, "link", {"w": "108", "i": "0"})
        ET.SubElement(pin, "link", {"w": "999", "i": "0"})
        errors = validate.check_wires(self.root)
        self.assertIn("wire 108 is linked by 3 pins", errors)
        self.assertIn("Item cabinet @300,90,40,40 pin power_in: wire 999 missing", errors)

    def test_component_after_wire(self) -> None:
        box = ET.fromstring(
            '<Item identifier="circuitbox" ID="900" rect="1,1,1,1"><CircuitBox>'
            '<Wire id="0" /><Component id="0" /></CircuitBox></Item>'
        )
        self.root.append(box)
        self.assertEqual(
            validate.check_circuit_box_order(self.root),
            ["Item circuitbox @1,1,1,1: CircuitBox component after a wire"],
        )

    def test_round_trip_rechecks(self) -> None:
        f.one(self.root, "battery").set("linked", "9999")
        errors = validate.validate(self.root, SubModel.build(campaign()), self.result.crate_ids)
        self.assertIn("Item battery @200,90,20,20: linked -> missing ID 9999", errors)
        self.assertIn(
            "after round trip: Item battery @200,90,20,20: linked -> missing ID 9999", errors
        )

    def test_merge_output_passes(self) -> None:
        crates = self.result.crate_ids
        self.assertEqual(validate.validate(self.root, SubModel.build(campaign()), crates), [])


if __name__ == "__main__":
    unittest.main()
