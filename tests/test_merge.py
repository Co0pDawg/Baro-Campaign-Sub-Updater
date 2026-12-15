"""Merge rules on small synthetic subs."""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

from subupdater import subxml, validate
from subupdater.errors import MergeError
from subupdater.merge import MergeOptions, MergeResult, merge
from subupdater.model import SubModel
from tests import fixtures as f

UPGRADE = '<Upgrade identifier="increasewallhealth" level="2" />'


def campaign(**kw: object) -> ET.Element:
    """Return the campaign copy: IDs +100, damage, charge, an upgrade and 2 tanks in the cabinet."""
    extra = [f.cargo(200, "oxygentank"), f.cargo(201, "oxygentank")]
    extra += list(kw.pop("extra", []))  # type: ignore[call-overload]
    return f.sub(
        *f.design(
            100,
            cabinet_slots=[[200, 201]],
            charge="40",
            condition="55",
            wall_inner=UPGRADE,
            extra=extra,
            **kw,  # type: ignore[arg-type]
        )
    )


def canon(el: ET.Element) -> str:
    """Return an element's XML with whitespace-only text removed."""
    copy = ET.fromstring(ET.tostring(el))
    for node in copy.iter():
        if node.text is not None and not node.text.strip():
            node.text = None
        node.tail = None
    return ET.tostring(copy, encoding="unicode")


def run(
    camp: ET.Element,
    new: ET.Element,
    base: ET.Element | None = None,
    drop: bool = False,
    keep_player_wires: bool = False,
    force: bool = False,
) -> MergeResult:
    """Merge and return the result."""
    options = MergeOptions(drop_unmatched=drop, keep_player_wires=keep_player_wires, force=force)
    return merge(camp, new, base, options)


def link_ws(item: ET.Element, pin: str) -> list[int]:
    """Return the wire IDs linked on an item's pin."""
    for p in subxml.pins(item):
        if p.get("name") == pin:
            return [int(link.get("w", "0")) for link in p.findall("link")]
    raise AssertionError(f"no pin {pin}")


class TestUnchanged(unittest.TestCase):
    """An unchanged design leaves the campaign's design as it was."""

    def test_unchanged_design_equals_campaign(self) -> None:
        camp = campaign()
        result = run(camp, f.sub(*f.design(0)), f.sub(*f.design(500)))
        out = {subxml.entity_id(el): canon(el) for el in result.root}
        for el in camp:
            self.assertEqual(canon(el), out[subxml.entity_id(el)])
        self.assertEqual(len(out), len(camp))
        self.assertFalse(result.report.added or result.report.removed)


class TestThreeWay(unittest.TestCase):
    """Three-way merges with a base."""

    def test_attribute_change_keeps_condition_and_charge(self) -> None:
        result = run(campaign(), f.sub(*f.design(0, capacity="200")), f.sub(*f.design(500)))
        battery = f.one(result.root, "battery")
        self.assertEqual(battery.get("ID"), "106")
        self.assertEqual(battery.get("conditionpercentage"), "55")
        power = battery.find("PowerContainer")
        assert power is not None
        self.assertEqual(power.get("Capacity"), "200")
        self.assertEqual(power.get("Charge"), "40")
        wall = next(el for el in result.root if el.tag == "Structure")
        self.assertIsNotNone(wall.find("Upgrade"))
        self.assertTrue(any("Capacity" in c for c in result.report.attribute_changes))

    def test_added_item_gets_fresh_id_and_translated_link(self) -> None:
        lamp = f.item(9, "lamp", "150,90,10,10", linked="5")
        result = run(campaign(), f.sub(*f.design(0, extra=[lamp])), f.sub(*f.design(500)))
        out_lamp = f.one(result.root, "lamp")
        self.assertEqual(out_lamp.get("ID"), "202")  # campaign max ID 201 + 1
        self.assertEqual(out_lamp.get("linked"), "105")  # the campaign junction box

    def test_designer_removed_container_cargo_goes_to_crate(self) -> None:
        result = run(campaign(), f.sub(*f.design(0, cabinet=None)), f.sub(*f.design(500)))
        self.assertEqual(f.by_ident(result.root, "cabinet"), [])
        crate = f.one(result.root, "metalcrate")
        self.assertEqual(result.crate_ids, frozenset({subxml.entity_id(crate)}))
        container = crate.find("ItemContainer")
        assert container is not None
        slots = subxml.parse_contained(container.get("contained"))
        self.assertEqual(len(slots), 20)
        self.assertEqual(slots[0], [200, 201])
        self.assertEqual(subxml.centre_of(crate), (50.0, 50.0))  # the Cargo waypoint
        for tank in f.by_ident(result.root, "oxygentank"):
            self.assertEqual(subxml.centre_of(tank), (50.0, 50.0))
        self.assertEqual(result.report.leftovers["oxygentank"], 2)
        self.assertEqual(
            validate.check_conservation(result.root, SubModel.build(campaign()), result.crate_ids),
            [],
        )

    def test_player_added_kept_and_player_removed_stays_removed(self) -> None:
        player_lamp = f.item(300, "walllamp", "20,90,10,10")
        camp = campaign(extra=[player_lamp])
        designer_lamp_new = f.item(9, "searchlight", "250,90,10,10")
        designer_lamp_base = f.item(509, "searchlight", "250,90,10,10")
        result = run(
            camp,
            f.sub(*f.design(0, extra=[designer_lamp_new])),
            f.sub(*f.design(500, extra=[designer_lamp_base])),
        )
        self.assertEqual(f.one(result.root, "walllamp").get("ID"), "300")
        self.assertEqual(f.by_ident(result.root, "searchlight"), [])
        self.assertEqual(len(result.report.player_removed), 1)
        self.assertEqual(len(result.report.player_kept), 1)

    def test_added_wire_links_both_panels(self) -> None:
        def with_wire(o: int) -> list[str]:
            ents = f.design(o)
            ents[4] = f.item(
                o + 5,
                "junctionbox",
                "100,90,20,20",
                f.panel(
                    [("input", "power_in", [(o + 8, 0)]), ("output", "power_out", [(o + 9, 0)])]
                ),
            )
            ents[5] = f.item(
                o + 6,
                "battery",
                "200,90,20,20",
                '<PowerContainer Capacity="100" Charge="0" />'
                + f.panel(
                    [("input", "power_in", [(o + 9, 1)]), ("output", "power_out", [(o + 8, 1)])]
                ),
            )
            return [*ents, f.wire(o + 9, "redwire")]

        result = run(campaign(), f.sub(*with_wire(0)), f.sub(*f.design(500)))
        red = f.one(result.root, "redwire")
        red_id = subxml.entity_id(red)
        self.assertGreater(red_id, 201)
        self.assertEqual(link_ws(f.one(result.root, "junctionbox"), "power_out"), [red_id])
        self.assertEqual(link_ws(f.one(result.root, "battery"), "power_in"), [red_id])
        self.assertEqual(link_ws(f.one(result.root, "junctionbox"), "power_in"), [108])

    def test_designer_removed_wire_is_unlinked(self) -> None:
        new = f.design(0, wire_identifier="bluewire")
        new = [e for e in new if 'identifier="bluewire"' not in e]
        new[4] = f.item(
            5,
            "junctionbox",
            "100,90,20,20",
            f.panel([("input", "power_in", []), ("output", "power_out", [])]),
        )
        new[5] = f.item(
            6,
            "battery",
            "200,90,20,20",
            '<PowerContainer Capacity="100" />'
            + f.panel([("input", "power_in", []), ("output", "power_out", [])]),
        )
        result = run(campaign(), f.sub(*new), f.sub(*f.design(500)))
        self.assertEqual(f.by_ident(result.root, "bluewire"), [])
        self.assertEqual(link_ws(f.one(result.root, "junctionbox"), "power_in"), [])

    def test_not_in_base_item_kept(self) -> None:
        core = f.fixed(301, "reactorcore", "65,85,4,4")
        result = run(campaign(extra=[core]), f.sub(*f.design(0)), f.sub(*f.design(500)))
        self.assertEqual(f.one(result.root, "reactorcore").get("ID"), "301")
        self.assertIn("not in base", result.report.player_kept[0])

    def test_in_base_removed_by_designer_dropped(self) -> None:
        core_c = f.fixed(301, "reactorcore", "65,85,4,4")
        core_b = f.fixed(509, "reactorcore", "65,85,4,4")
        result = run(
            campaign(extra=[core_c]), f.sub(*f.design(0)), f.sub(*f.design(500, extra=[core_b]))
        )
        self.assertEqual(f.by_ident(result.root, "reactorcore"), [])

    def test_designer_stock_is_not_imported(self) -> None:
        new = f.sub(
            *f.design(
                0,
                cabinet_slots=[[20]],
                extra=[f.cargo(20, "smg"), f.cargo(21, "crowbar", "150,90,10,10")],
            )
        )
        result = run(campaign(), new, f.sub(*f.design(500)))
        self.assertEqual(f.by_ident(result.root, "smg"), [])
        self.assertEqual(f.by_ident(result.root, "crowbar"), [])
        self.assertEqual(result.report.stock_skipped, {"smg": 1, "crowbar": 1})
        cabinet = f.one(result.root, "cabinet").find("ItemContainer")
        assert cabinet is not None
        self.assertEqual(subxml.parse_contained(cabinet.get("contained"))[0], [200, 201])


def circuit_box(o: int, component: str) -> list[str]:
    """Return a circuit box (ID o+30) with one component item and one inner wire item."""
    box_inner = (
        f.contained([[o + 31]], 2)
        + f.contained([[o + 32]], 2)
        + '<CircuitBox Locked="False"><InputNode pos="0,0" />'
        '<Component id="0" position="1,1" backingitemid="0,0" usedresource="fpgacircuit" />'
        '<Wire id="0" backingitemid="0,0" prefab="redwire"><From name="signal_in0" target="" />'
        '<To name="signal_in1" target="0" /></Wire></CircuitBox>'
    )
    return [
        f.item(o + 30, "circuitbox", "120,90,16,16", box_inner),
        f.cargo(o + 31, component),
        f.wire(o + 32, "redwire"),
    ]


def logic_box(
    o: int, value: str, timeframe: str, position: str = "1,1", wire_target: str = "1"
) -> list[str]:
    """Return a circuit box (ID o+40) with a memory and an OR component, in Component order."""
    box_inner = (
        f.contained([[o + 41], [o + 42]], 4) + f.contained([], 2) + '<CircuitBox Locked="False">'
        '<InputNode pos="0,0"><ConnectionLabelOverride name="signal_in0" value="IN" /></InputNode>'
        f'<Component id="0" position="{position}" backingitemid="0,0" usedresource="fpgacircuit" />'
        '<Component id="1" position="5,5" backingitemid="1,0" usedresource="fpgacircuit" />'
        '<Wire id="0" backingitemid="" prefab="redwire"><From name="signal_out" target="0" />'
        f'<To name="signal_in1" target="{wire_target}" /></Wire></CircuitBox>'
    )
    return [
        f.item(o + 40, "circuitbox", "140,90,16,16", box_inner),
        f.cargo(
            o + 41,
            "memorycomponent",
            inner=f'<MemoryComponent Value="{value}" MaxValueLength="200" />',
        ),
        f.cargo(
            o + 42, "orcomponent", inner=f'<OrComponent TimeFrame="{timeframe}" FalseOutput="x" />'
        ),
    ]


class TestCircuitBox(unittest.TestCase):
    """Circuit boxes are merged as units."""

    def test_changed_box_replaced_as_unit_order_kept(self) -> None:
        camp = campaign(extra=circuit_box(100, "andcomponent"))
        new = f.sub(*f.design(0, extra=circuit_box(0, "orcomponent")))
        base = f.sub(*f.design(500, extra=circuit_box(500, "andcomponent")))
        result = run(camp, new, base)
        box = f.one(result.root, "circuitbox")
        self.assertEqual(box.get("ID"), "130")
        self.assertEqual(f.by_ident(result.root, "andcomponent"), [])
        comp = f.one(result.root, "orcomponent")
        first = box.findall("ItemContainer")[0]
        self.assertEqual(
            subxml.parse_contained(first.get("contained"))[0], [subxml.entity_id(comp)]
        )
        self.assertGreater(subxml.entity_id(comp), 201)
        cbox = box.find("CircuitBox")
        assert cbox is not None
        tags = [c.tag for c in cbox]
        self.assertLess(tags.index("Component"), tags.index("Wire"))
        self.assertEqual(validate.check_circuit_box_order(result.root), [])
        self.assertEqual(len(result.report.boxes_replaced), 1)
        inner_wire = f.one(result.root, "redwire")  # box wires have no pin links
        wires = subxml.parse_contained(box.findall("ItemContainer")[1].get("contained"))
        self.assertEqual(wires[0], [subxml.entity_id(inner_wire)])

    def test_unchanged_box_kept(self) -> None:
        camp = campaign(extra=circuit_box(100, "andcomponent"))
        new = f.sub(*f.design(0, extra=circuit_box(0, "andcomponent")))
        base = f.sub(*f.design(500, extra=circuit_box(500, "andcomponent")))
        result = run(camp, new, base)
        self.assertEqual(f.one(result.root, "andcomponent").get("ID"), "131")
        self.assertEqual(result.report.boxes_replaced, [])

    def test_same_layout_keeps_memory_and_applies_setting(self) -> None:
        camp = campaign(extra=logic_box(100, value="1", timeframe="1"))
        new = f.sub(*f.design(0, extra=logic_box(0, value="0", timeframe="2")))
        for base in (None, f.sub(*f.design(500, extra=logic_box(500, value="0", timeframe="1")))):
            result = run(camp, new, base)
            self.assertEqual(result.report.boxes_replaced, [])
            memory = f.one(result.root, "memorycomponent")
            self.assertEqual(memory.get("ID"), "141")
            mem = memory.find("MemoryComponent")
            assert mem is not None
            self.assertEqual(mem.get("Value"), "1")
            gate = f.one(result.root, "orcomponent").find("OrComponent")
            assert gate is not None
            self.assertEqual(gate.get("TimeFrame"), "2")

    def test_changed_layout_replaced(self) -> None:
        camp = campaign(extra=logic_box(100, value="1", timeframe="1"))
        new = f.sub(*f.design(0, extra=logic_box(0, value="0", timeframe="1", position="9,9")))
        for base in (None, f.sub(*f.design(500, extra=logic_box(500, value="0", timeframe="1")))):
            result = run(camp, new, base)
            self.assertEqual(len(result.report.boxes_replaced), 1)
            memory = f.one(result.root, "memorycomponent")
            self.assertGreater(subxml.entity_id(memory), 201)
            mem = memory.find("MemoryComponent")
            assert mem is not None
            self.assertEqual(mem.get("Value"), "0")

    def test_two_way_box_replaced_when_it_differs_from_campaign(self) -> None:
        camp = campaign(extra=circuit_box(100, "andcomponent"))
        new = f.sub(*f.design(0, extra=circuit_box(0, "orcomponent")))
        result = run(camp, new)
        self.assertEqual(f.by_ident(result.root, "andcomponent"), [])
        self.assertEqual(len(f.by_ident(result.root, "orcomponent")), 1)


class TestTwoWay(unittest.TestCase):
    """Two-way merges (no base), the main path."""

    def test_two_way_attribute_change_applied_state_kept(self) -> None:
        lamp = f.item(9, "lamp", "150,90,10,10", linked="5")
        result = run(campaign(), f.sub(*f.design(0, capacity="200", extra=[lamp])))
        self.assertEqual(result.report.mode, "two-way")
        self.assertEqual(f.one(result.root, "lamp").get("linked"), "105")
        battery = f.one(result.root, "battery")
        power = battery.find("PowerContainer")
        assert power is not None
        self.assertEqual(power.get("Capacity"), "200")  # new wins
        self.assertEqual(power.get("Charge"), "40")  # state kept
        self.assertEqual(battery.get("conditionpercentage"), "55")
        wall = next(el for el in result.root if el.tag == "Structure")
        self.assertIsNotNone(wall.find("Upgrade"))

    def test_two_way_runtime_item_linked_from_kept_item_kept(self) -> None:
        reactor_c = f.fixed(300, "reactor", "60,90,30,30", linked="301")
        core = f.fixed(301, "reactorcore", "65,85,4,4")
        reactor_n = f.fixed(9, "reactor", "60,90,30,30")
        result = run(campaign(extra=[reactor_c, core]), f.sub(*f.design(0, extra=[reactor_n])))
        self.assertEqual(f.one(result.root, "reactorcore").get("ID"), "301")
        self.assertEqual(f.one(result.root, "reactor").get("linked"), "301")
        self.assertTrue(
            any("reactorcore" in k and "referenced by" in k for k in result.report.player_kept)
        )

    def test_two_way_linked_keeps_campaign_links_and_adds_new(self) -> None:
        camp = campaign(extra=[f.item(300, "lamp", "150,90,10,10", linked="106")])
        new = f.sub(*f.design(0, extra=[f.item(9, "lamp", "150,90,10,10", linked="5")]))
        result = run(camp, new)
        self.assertEqual(f.one(result.root, "lamp").get("linked"), "106,105")

    def test_three_way_linked_applies_designer_removal(self) -> None:
        camp = campaign(extra=[f.item(300, "lamp", "150,90,10,10", linked="106,105")])
        base = f.sub(*f.design(500, extra=[f.item(509, "lamp", "150,90,10,10", linked="506")]))
        new = f.sub(*f.design(0, extra=[f.item(9, "lamp", "150,90,10,10", linked="7")]))
        result = run(camp, new, base)
        self.assertEqual(f.one(result.root, "lamp").get("linked"), "105,107")

    def test_two_way_unlinked_non_attachable_dropped(self) -> None:
        stray = f.fixed(301, "reactorcore", "65,85,4,4")
        result = run(campaign(extra=[stray]), f.sub(*f.design(0)))
        self.assertEqual(f.by_ident(result.root, "reactorcore"), [])
        self.assertIn("not referenced", result.report.unmatched_dropped[0])

    def test_campaign_only_attachable_kept_non_attachable_dropped(self) -> None:
        extra = [
            f.item(300, "walllamp", "20,90,10,10"),
            f.fixed(301, "oldpump", "60,90,10,10", f.contained([[302]])),
            f.cargo(302, "wrench"),
        ]
        result = run(campaign(extra=extra), f.sub(*f.design(0)))
        self.assertEqual(f.one(result.root, "walllamp").get("ID"), "300")
        self.assertEqual(f.by_ident(result.root, "oldpump"), [])
        self.assertEqual(result.report.leftovers, {"wrench": 1})
        self.assertIn("walllamp", result.report.player_kept[0])
        self.assertIn("oldpump", result.report.unmatched_dropped[0])

    def test_drop_unmatched_drops_attachable(self) -> None:
        extra = [f.item(300, "walllamp", "20,90,10,10")]
        result = run(campaign(extra=extra), f.sub(*f.design(0)), drop=True)
        self.assertEqual(f.by_ident(result.root, "walllamp"), [])
        self.assertEqual(len(result.report.unmatched_dropped), 1)

    def test_campaign_only_structure_dropped(self) -> None:
        for base in (None, f.sub(*f.design(500))):
            camp = campaign(extra=[f.wall(300, "390,100,10,100")])
            result = run(camp, f.sub(*f.design(0)), base)
            self.assertEqual(len([e for e in result.root if e.tag == "Structure"]), 1)
            self.assertTrue(any("not in the new design" in r for r in result.report.removed))

    def test_new_structure_imported_and_waypoints_owned_by_new(self) -> None:
        new = f.design(0, extra=[f.wall(9, "390,100,10,100"), f.waypoint(10, 250, 50, links=[3])])
        new[2] = f.waypoint(3, 150, 50, links=[2, 10])
        result = run(campaign(), f.sub(*new))
        self.assertEqual(len([e for e in result.root if e.tag == "Structure"]), 2)
        wp = next(e for e in result.root if e.tag == "WayPoint" and e.get("x") == "150")
        added = next(e for e in result.root if e.tag == "WayPoint" and e.get("x") == "250")
        self.assertEqual(subxml.linkedto_ids(wp), [102, subxml.entity_id(added)])
        self.assertEqual(subxml.linkedto_ids(added), [103])


class TestMoves(unittest.TestCase):
    """A designer-moved item is paired, not duplicated."""

    def test_move_two_way(self) -> None:
        new = f.sub(*f.design(0, cabinet=("cabinet", "320,90,40,40")))
        result = run(campaign(), new)
        cabinet = f.one(result.root, "cabinet")
        self.assertEqual(cabinet.get("ID"), "107")
        self.assertEqual(cabinet.get("rect"), "320,90,40,40")
        container = cabinet.find("ItemContainer")
        assert container is not None
        self.assertEqual(subxml.parse_contained(container.get("contained"))[0], [200, 201])
        self.assertEqual(len(result.report.moved), 1)
        self.assertEqual(result.crate_ids, frozenset())

    def test_move_three_way(self) -> None:
        new = f.sub(*f.design(0, cabinet=("cabinet", "320,90,40,40")))
        result = run(campaign(), new, f.sub(*f.design(500)))
        cabinet = f.one(result.root, "cabinet")
        self.assertEqual((cabinet.get("ID"), cabinet.get("rect")), ("107", "320,90,40,40"))
        self.assertEqual(len(result.report.moved), 1)
        self.assertEqual(result.report.removed, [])

    def test_three_way_player_added_item_is_not_a_move(self) -> None:
        player_lamp = f.item(300, "lamp", "20,90,10,10")
        designer_lamp = f.item(9, "lamp", "250,90,10,10")
        result = run(
            campaign(extra=[player_lamp]),
            f.sub(*f.design(0, extra=[designer_lamp])),
            f.sub(*f.design(500)),
        )
        lamps = {el.get("rect"): el.get("ID") for el in f.by_ident(result.root, "lamp")}
        self.assertEqual(lamps, {"20,90,10,10": "300", "250,90,10,10": "301"})
        self.assertEqual(result.report.moved, [])

    def test_nearest_pairing(self) -> None:
        two_old = [f.item(300, "lamp", "10,90,4,4"), f.item(301, "lamp", "380,90,4,4")]
        two_new = [f.item(9, "lamp", "370,90,4,4"), f.item(10, "lamp", "20,90,4,4")]
        result = run(campaign(extra=two_old), f.sub(*f.design(0, extra=two_new)))
        lamps = {el.get("ID"): el.get("rect") for el in f.by_ident(result.root, "lamp")}
        self.assertEqual(lamps, {"300": "20,90,4,4", "301": "370,90,4,4"})


class TestRefusalsAndLimits(unittest.TestCase):
    """Refusals, the ID limit and validation."""

    def test_linked_submarine_refused(self) -> None:
        camp = campaign(extra=['<LinkedSubmarine ID="400" filepath="x" />'])
        with self.assertRaisesRegex(MergeError, "LinkedSubmarine"):
            run(camp, f.sub(*f.design(0)))

    def test_id_limit(self) -> None:
        lamps = [f.item(9, "lamp", "150,90,10,10"), f.item(10, "lamp2", "160,90,10,10")]
        near = [f.cargo(65529, "crowbar", "50,50,4,4")]
        ok = run(campaign(extra=near), f.sub(*f.design(0, extra=lamps[:1])))
        self.assertEqual(f.one(ok.root, "lamp").get("ID"), "65530")
        with self.assertRaisesRegex(MergeError, "out of entity IDs"):
            run(campaign(extra=near), f.sub(*f.design(0, extra=lamps)))

    def test_validation_catches_dangling_reference(self) -> None:
        result = run(campaign(), f.sub(*f.design(0)))
        f.one(result.root, "battery").set("linked", "9999")
        errors = validate.check_ids_and_refs(result.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("9999", errors[0])
        with self.assertRaisesRegex(MergeError, "validation failed"):
            validate.validate_or_raise(result.root, SubModel.build(campaign()), result.crate_ids)

    def test_validation_catches_lost_cargo(self) -> None:
        result = run(campaign(), f.sub(*f.design(0)))
        result.root.remove(f.by_ident(result.root, "oxygentank")[0])
        errors = validate.check_conservation(result.root, SubModel.build(campaign()), frozenset())
        self.assertEqual(errors, ["cargo oxygentank: campaign has 2, result has 1"])
        everything = validate.validate(result.root, SubModel.build(campaign()), frozenset())
        self.assertIn("cargo oxygentank: campaign has 2, result has 1", everything)

    def test_root_keeps_campaign_state(self) -> None:
        new = f.sub(*f.design(0), checkval="2", lowfuel="true", price="500")
        result = run(campaign(), new)
        self.assertEqual(result.root.get("checkval"), "1")
        self.assertEqual(result.root.get("lowfuel"), "false")
        self.assertEqual(result.root.get("price"), "500")


def add_link(root: ET.Element, ident: str, pin: str, wire_id: int, end: int) -> None:
    """Link a wire to the pin of the only item with an identifier."""
    target = next(p for p in subxml.pins(f.one(root, ident)) if p.get("name") == pin)
    ET.SubElement(target, "link", {"w": str(wire_id), "i": str(end)})


def wired_lamp(i: int, rect: str, wire_id: int | None, end: int = 1) -> str:
    """Return a player-attachable lamp with a power_in pin, linked to a wire when given."""
    links = [(wire_id, end)] if wire_id is not None else []
    return f.item(i, "walllamp", rect, f.panel([("input", "power_in", links)]))


class TestWires(unittest.TestCase):
    """One wire rule in every mode (decided after items)."""

    def _stale(self) -> ET.Element:
        camp = campaign()
        add_link(camp, "junctionbox", "power_out", 400, 0)
        add_link(camp, "battery", "power_in", 400, 1)
        camp.append(ET.fromstring(f.wire(400, "orangewire")))
        return camp

    def test_two_way_wire_between_matched_design_items_dropped(self) -> None:
        result = run(self._stale(), f.sub(*f.design(0)))
        self.assertEqual(f.by_ident(result.root, "orangewire"), [])
        self.assertEqual(link_ws(f.one(result.root, "junctionbox"), "power_out"), [])
        self.assertEqual(link_ws(f.one(result.root, "battery"), "power_in"), [])
        self.assertTrue(any("wire not in new design" in r for r in result.report.removed))

    def test_keep_player_wires_keeps_it(self) -> None:
        result = run(self._stale(), f.sub(*f.design(0)), keep_player_wires=True)
        self.assertEqual(f.one(result.root, "orangewire").get("ID"), "400")
        self.assertEqual(link_ws(f.one(result.root, "junctionbox"), "power_out"), [400])

    def test_two_way_wire_to_player_placed_item_kept(self) -> None:
        camp = campaign(extra=[wired_lamp(300, "20,90,10,10", 400)])
        add_link(camp, "junctionbox", "power_out", 400, 0)
        camp.append(ET.fromstring(f.wire(400, "orangewire")))
        result = run(camp, f.sub(*f.design(0)))
        self.assertEqual(f.one(result.root, "orangewire").get("ID"), "400")
        self.assertEqual(link_ws(f.one(result.root, "walllamp"), "power_in"), [400])
        self.assertEqual(link_ws(f.one(result.root, "junctionbox"), "power_out"), [400])

    def test_wire_with_no_surviving_end_dropped_every_mode(self) -> None:
        def pumps(o: int, wire_id: int | None) -> list[str]:
            out = [(wire_id, 0)] if wire_id is not None else []
            into = [(wire_id, 1)] if wire_id is not None else []
            return [
                f.fixed(o + 300, "pump", "300,90,20,20", f.panel([("output", "signal_out", out)])),
                f.fixed(o + 301, "pump2", "340,90,20,20", f.panel([("input", "signal_in", into)])),
            ]

        camp = campaign(extra=[*pumps(0, 350), f.wire(350)])
        bases = {
            "two-way": None,
            "base has pumps and wire": f.sub(*f.design(500, extra=[*pumps(500, 850), f.wire(850)])),
            "base has pumps only": f.sub(*f.design(500, extra=pumps(500, None))),
        }
        for label, base in bases.items():
            with self.subTest(label):
                result = run(camp, f.sub(*f.design(0)), base)
                self.assertEqual([e for e in result.root if e.get("ID") == "350"], [])
                self.assertEqual(f.by_ident(result.root, "pump"), [])
                self.assertTrue(
                    any("bluewire" in r and "no surviving end" in r for r in result.report.removed)
                )

    def test_imported_wire_with_no_surviving_end_not_imported(self) -> None:
        def lamps(o: int, wire_id: int | None) -> list[str]:
            return [
                wired_lamp(o + 20, "20,90,10,10", wire_id, 0),
                wired_lamp(o + 21, "40,90,10,10", wire_id, 1),
            ]

        new = f.sub(*f.design(0, extra=[*lamps(0, 22), f.wire(22, "orangewire")]))
        base = f.sub(*f.design(500, extra=lamps(500, None)))
        result = run(campaign(), new, base)  # the player removed both lamps
        self.assertEqual(f.by_ident(result.root, "orangewire"), [])
        self.assertEqual(f.by_ident(result.root, "walllamp"), [])
        self.assertTrue(
            any("orangewire" in r and "not imported" in r for r in result.report.removed)
        )
        self.assertEqual(result.report.added, [])

    def test_wire_whose_pins_the_designer_removed_is_dropped(self) -> None:
        def with_signal_pins(root: ET.Element, wire_id: int | None) -> ET.Element:
            for ident, tag, name, end in (
                ("junctionbox", "output", "signal_out", 0),
                ("battery", "input", "signal_in", 1),
            ):
                panel = f.one(root, ident).find("ConnectionPanel")
                assert panel is not None
                pin = ET.SubElement(panel, tag, {"name": name})
                if wire_id is not None:
                    ET.SubElement(pin, "link", {"w": str(wire_id), "i": str(end)})
            return root

        camp = with_signal_pins(campaign(), 400)
        camp.append(ET.fromstring(f.wire(400, "orangewire")))  # added in the campaign
        base = with_signal_pins(f.sub(*f.design(500)), None)
        result = run(camp, f.sub(*f.design(0)), base)  # the designer removed both pins
        self.assertEqual(f.by_ident(result.root, "orangewire"), [])
        self.assertTrue(any("lost all its links" in r for r in result.report.removed))


def pump(i: int, ident: str, inner: str = "", **attrs: str) -> str:
    """Return a fixed pump item at one place."""
    return f.fixed(i, ident, "300,90,20,20", inner, **attrs)


class TestSwapsAndSoftState(unittest.TestCase):
    """Purchased swaps, soft state and tags."""

    def test_purchased_swap_kept_every_mode(self) -> None:
        swap = '<PreviousSwapState identifier="smallpump" />'
        big = swap + '<Pump MaxFlow="200" />'
        camp = campaign(extra=[pump(300, "bigpump", big, purchasednewswap="True")])
        # The designer changed the old prefab's setting; it must not reach the swapped item.
        new = f.sub(*f.design(0, extra=[pump(30, "smallpump", '<Pump MaxFlow="100" />')]))
        base = f.sub(*f.design(500, extra=[pump(530, "smallpump", '<Pump MaxFlow="80" />')]))
        for b in (None, base):
            with self.subTest(three_way=b is not None):
                result = run(camp, new, b)
                pumps = [e for e in result.root if "pump" in e.get("identifier", "")]
                self.assertEqual(
                    [(e.get("ID"), e.get("identifier")) for e in pumps], [("300", "bigpump")]
                )
                self.assertEqual(pumps[0].get("purchasednewswap"), "True")
                self.assertIsNotNone(pumps[0].find("PreviousSwapState"))
                self.assertEqual(pumps[0].find("Pump").get("MaxFlow"), "200")  # type: ignore[union-attr]

    def test_soft_state(self) -> None:
        def door(i: int, msg: str, recharge: str) -> str:
            inner = f'<Door Msg="{msg}" /><PowerContainer RechargeSpeed="{recharge}" />'
            return f.fixed(i, "door", "60,90,10,40", inner)

        camp = campaign(extra=[door(300, "player", "50")])
        cases = [
            ("two-way keeps the campaign's", None, "designer", "player", "50"),
            ("three-way, designer changed", "base", "designer", "designer", "10"),
            ("three-way, designer unchanged", "base", "base", "player", "50"),
        ]
        for label, base_msg, new_msg, want_msg, want_speed in cases:
            with self.subTest(label):
                new_speed = "10" if new_msg == "designer" else "20"
                new = f.sub(*f.design(0, extra=[door(30, new_msg, new_speed)]))
                base = None
                if base_msg is not None:
                    base = f.sub(*f.design(500, extra=[door(530, base_msg, "20")]))
                out = f.one(run(camp, new, base).root, "door")
                self.assertEqual(out.find("Door").get("Msg"), want_msg)  # type: ignore[union-attr]
                speed = out.find("PowerContainer").get("RechargeSpeed")  # type: ignore[union-attr]
                self.assertEqual(speed, want_speed)

    def test_tags_merged_as_a_set(self) -> None:
        camp = campaign(extra=[pump(300, "pump", Tags="a,b,mod:x")])
        two = run(camp, f.sub(*f.design(0, extra=[pump(30, "pump", Tags="b,a,c")])))
        self.assertEqual(f.one(two.root, "pump").get("Tags"), "a,b,mod:x,c")
        three = run(
            camp,
            f.sub(*f.design(0, extra=[pump(30, "pump", Tags="a,c")])),
            f.sub(*f.design(500, extra=[pump(530, "pump", Tags="a,b")])),
        )
        self.assertEqual(f.one(three.root, "pump").get("Tags"), "a,mod:x,c")


class TestMoveLimit(unittest.TestCase):
    """Moves pair only near items, or a lone unmatched instance on each side."""

    def test_far_player_item_not_consumed(self) -> None:
        camp = campaign(extra=[f.item(300, "lamp", "2000,90,10,10")])
        new_lamps = [f.item(9, "lamp", "100,90,10,10"), f.item(10, "lamp", "200,90,10,10")]
        result = run(camp, f.sub(*f.design(0, extra=new_lamps)))
        rects = sorted(e.get("rect", "") for e in f.by_ident(result.root, "lamp"))
        self.assertEqual(rects, ["100,90,10,10", "200,90,10,10", "2000,90,10,10"])
        self.assertEqual(f.by_ident(result.root, "lamp")[0].get("rect"), "2000,90,10,10")
        self.assertEqual(result.report.moved, [])

    def test_lone_instance_on_each_side_pairs_at_any_distance(self) -> None:
        camp = campaign(extra=[f.item(300, "lamp", "2000,90,10,10")])
        result = run(camp, f.sub(*f.design(0, extra=[f.item(9, "lamp", "100,90,10,10")])))
        self.assertEqual(
            [(e.get("ID"), e.get("rect")) for e in f.by_ident(result.root, "lamp")],
            [("300", "100,90,10,10")],
        )


class TestWrongSub(unittest.TestCase):
    """A new sub whose hull layout does not match is refused unless forced."""

    def test_wrong_sub_refused_unless_forced(self) -> None:
        other = f.sub(
            f.hull(1, "0,500,400,100"),
            f.waypoint(2, 900, 900, "Cargo"),
            f.waypoint(3, 150, 50),
            f.wall(4, "0,500,10,100"),
        )
        msg = r"doesn't look like this campaign's sub \(25% of the hull layout matches\)"
        with self.assertRaisesRegex(MergeError, msg):
            run(campaign(), other)
        self.assertEqual(run(campaign(), other, force=True).report.mode, "two-way")


class TestSurvivingMutants(unittest.TestCase):
    """Rules the refuter could remove without a test failing."""

    def test_two_way_keeps_attribute_missing_from_new(self) -> None:
        camp = campaign()
        f.one(camp, "battery").find("PowerContainer").set("MaxOutPut", "7")  # type: ignore[union-attr]
        power = f.one(run(camp, f.sub(*f.design(0))).root, "battery").find("PowerContainer")
        assert power is not None
        self.assertEqual(power.get("MaxOutPut"), "7")

    def test_two_way_keeps_child_missing_from_new(self) -> None:
        camp = campaign()
        ET.SubElement(f.one(camp, "battery"), "LightComponent", {"Range": "5"})
        battery = f.one(run(camp, f.sub(*f.design(0))).root, "battery")
        self.assertIsNotNone(battery.find("LightComponent"))

    def test_upgrade_original_attribute_kept(self) -> None:
        camp = campaign()
        battery = f.one(camp, "battery")
        battery.find("PowerContainer").set("Capacity", "150")  # type: ignore[union-attr]
        battery.append(
            ET.fromstring(
                '<Upgrade identifier="increasecapacity" level="1">'
                '<PowerContainer><Capacity value="100" /></PowerContainer></Upgrade>'
            )
        )
        out = f.one(run(camp, f.sub(*f.design(0, capacity="120"))).root, "battery")
        self.assertEqual(out.find("PowerContainer").get("Capacity"), "150")  # type: ignore[union-attr]

    def test_crate_stack_cap(self) -> None:
        tanks = list(range(300, 333))
        camp = f.sub(
            *f.design(100, cabinet_slots=[tanks], extra=[f.cargo(i, "oxygentank") for i in tanks])
        )
        result = run(camp, f.sub(*f.design(0, cabinet=None)), f.sub(*f.design(500)))
        crate = f.one(result.root, "metalcrate").find("ItemContainer")
        assert crate is not None
        slots = subxml.parse_contained(crate.get("contained"))
        self.assertEqual([len(s) for s in slots if s], [32, 1])

    def test_root_name_and_supplies_kept(self) -> None:
        camp = campaign()
        camp.set("initialsuppliesspawned", "true")
        new = f.sub(*f.design(0), name="Renamed", initialsuppliesspawned="false")
        result = run(camp, new)
        self.assertEqual(result.root.get("name"), "Test Sub")
        self.assertEqual(result.root.get("initialsuppliesspawned"), "true")

    def test_box_wire_change_replaces_box(self) -> None:
        camp = campaign(extra=logic_box(100, value="1", timeframe="1"))
        new = f.sub(*f.design(0, extra=logic_box(0, value="0", timeframe="1", wire_target="0")))
        for base in (None, f.sub(*f.design(500, extra=logic_box(500, value="0", timeframe="1")))):
            with self.subTest(three_way=base is not None):
                self.assertEqual(len(run(camp, new, base).report.boxes_replaced), 1)


if __name__ == "__main__":
    unittest.main()
