"""Second reviewer's findings: backups vs --out, swaps, fingerprints, wires, boxes, paths."""

from __future__ import annotations

import json
import os
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from unittest import mock

from subupdater import bases, match, savefile, subxml, units, validate
from subupdater import model as m
from subupdater.errors import MergeError
from tests import fixtures as f
from tests.test_cli import _TempDirTest, run_cli
from tests.test_merge import logic_box, run
from tests.test_safety import sub_entry


class _SaveTest(_TempDirTest):
    """A save holding one sub, a new design, and a quiet game check."""

    def setUp(self) -> None:
        super().setUp()
        self.save = self.dir / "Run.save"
        self.new = self.dir / "new.sub"
        game = mock.patch.object(savefile, "game_running", return_value=False)
        game.start()
        self.addCleanup(game.stop)

    def setup_save(self, campaign: ET.Element, design: ET.Element) -> None:
        self.save.write_bytes(f.make_save([("Test Sub.sub", f.gz_sub(campaign))]))
        self.new.write_bytes(f.gz_sub(design))
        self.original = self.save.read_bytes()

    def update(self, *args: str) -> tuple[int, str, str]:
        return run_cli(
            "update", str(self.save), "--new", str(self.new), "--data-dir", str(self.dir), *args
        )

    def backups(self) -> list[Path]:
        return sorted(self.dir.glob("Run.before-sub-update-*.save"))


class TestOutNeverOverwritesABackup(_SaveTest):
    """Item 1 (A9.1): --out and --report are never a backup, base file or lock of the save."""

    def setUp(self) -> None:
        super().setUp()
        self.setup_save(f.sub(f.hull(1), price="1"), f.sub(f.hull(1), price="2"))

    def test_out_named_like_a_backup_is_refused_up_front(self) -> None:
        out = self.dir / "Run.before-sub-update-2099-01-01_000000.save"
        code, stdout, err = self.update("--base", "none", "--apply", "--out", str(out))
        self.assertEqual(code, 2, err)
        self.assertIn("is a backup of the save, which must be kept", err)
        self.assertEqual(stdout, "")  # refused before anything was read
        self.assertEqual(self.save.read_bytes(), self.original)
        self.assertEqual(self.backups(), [])
        self.assertFalse(out.exists())

    def assert_refused(self, args: list[str], message: str) -> None:
        backups = self.backups()
        code, stdout, err = self.update("--base", "none", *args)
        self.assertEqual(code, 2, err)
        self.assertIn(message, err)
        self.assertEqual(stdout, "")  # refused before anything was read
        self.assertEqual(self.save.read_bytes(), self.original)
        self.assertEqual(self.backups(), backups)
        self.assertFalse(savefile.lock_path(self.save).exists())

    def test_backup_named_outputs_are_refused_with_or_without_apply(self) -> None:
        fresh = self.dir / "Run.before-sub-update-2099-01-01_000000.save"
        older = self.dir / "Run.before-sub-update-2026-01-01_000000.save"
        older.write_bytes(b"older backup")
        for target in (fresh, older):
            for label in ("--out", "--report"):
                for apply in ([], ["--apply"]):
                    with self.subTest(target=target.name, label=label, apply=apply):
                        self.assert_refused(
                            [*apply, label, str(target)],
                            f"{label} {target} is a backup of the save, which must be kept",
                        )
        self.assertFalse(fresh.exists())
        self.assertEqual(older.read_bytes(), b"older backup")

    def test_base_folder_and_lock_outputs_are_refused(self) -> None:
        folder = savefile.base_folder(self.save)
        stored = savefile.stored_base_path(self.save, "Test Sub.sub")
        targets = {
            "stored base": (stored, "is in the save's base folder"),
            "base meta": (savefile.stored_meta_path(stored), "is in the save's base folder"),
            "base folder": (folder, "is in the save's base folder"),
            "deeper": (folder / "x" / "y.txt", "is in the save's base folder"),
            "lock": (savefile.lock_path(self.save), "is the save's lock file"),
        }
        if os.path.normcase("A") == "a":  # a case-insensitive file system
            upper = self.dir / "RUN.SUBUPDATER" / "Test Sub.sub"
            targets["upper-case base folder"] = (upper, "is in the save's base folder")
        for name, (target, message) in targets.items():
            for label in ("--out", "--report"):
                for apply in ([], ["--apply"]):
                    with self.subTest(name, label=label, apply=apply):
                        self.assert_refused(
                            [*apply, label, str(target)], f"{label} {target} {message}"
                        )
                        self.assertFalse(target.exists())
        self.assertFalse(folder.exists())

    def test_base_folder_alias_is_refused(self) -> None:
        stored = savefile.stored_base_path(self.save, "Test Sub.sub")
        stored.parent.mkdir()
        stored.write_bytes(b"stored base")
        aliases = [self.dir / "linked.save"]
        try:
            os.link(stored, aliases[0])
        except OSError:
            aliases.clear()  # no hard links here
        if os.path.normcase("A") == "a":  # a case-insensitive file system
            aliases.append(self.dir / "RUN.SUBUPDATER" / "Test Sub.sub")
        if not aliases:
            self.skipTest("neither hard links nor case-insensitive paths here")
        for alias in aliases:
            with self.subTest(alias=alias.name):
                self.assert_refused(
                    ["--out", str(alias)], f"--out {alias} is in the save's base folder"
                )
        self.assertEqual(stored.read_bytes(), b"stored base")

    def test_similar_names_elsewhere_are_allowed(self) -> None:
        notes = self.dir / "Run.before-sub-update-notes.txt"  # not a .save
        nested = self.dir / "keep" / "Run.before-sub-update-2099-01-01_000000.save"  # not beside
        code, _, err = self.update("--base", "none", "--report", str(notes), "--out", str(nested))
        self.assertEqual(code, 0, err)
        self.assertTrue(notes.exists())
        self.assertTrue(nested.exists())
        self.assertFalse(savefile.is_backup_name(notes.name, self.save))
        self.assertTrue(savefile.is_backup_name(nested.name, self.save))

    def test_apply_with_an_uncreatable_out_folder_leaves_the_save(self) -> None:
        out = self.dir / "other-folder" / "out.save"
        real_mkdir = Path.mkdir

        def mkdir(path: Path, *args: Any, **kwargs: Any) -> None:
            if path.name == "other-folder":
                raise PermissionError("denied")
            real_mkdir(path, *args, **kwargs)

        with mock.patch.object(Path, "mkdir", mkdir):
            code, _, err = self.update("--base", "none", "--apply", "--out", str(out))
        self.assertEqual(code, 2, err)
        self.assertIn(f"cannot write --out {out}: denied", err)
        self.assertNotIn("the save was updated", err)
        self.assertEqual(self.save.read_bytes(), self.original)
        self.assertEqual(self.backups(), [])
        self.assertFalse(savefile.lock_path(self.save).exists())
        self.assertFalse(savefile.base_folder(self.save).exists())

    def test_apply_writes_out_in_a_new_folder(self) -> None:
        out = self.dir / "made" / "deeper" / "out.save"
        code, _, err = self.update("--base", "none", "--apply", "--out", str(out))
        self.assertEqual(code, 0, err)
        self.assertEqual(out.read_bytes(), self.save.read_bytes())

    def test_out_hard_linked_to_an_older_backup_is_refused(self) -> None:
        older = self.dir / "Run.before-sub-update-2026-01-01_000000.save"
        older.write_bytes(b"older backup")
        alias = self.dir / "copy.save"
        try:
            os.link(older, alias)
        except OSError as link_err:
            self.skipTest(f"no hard links here: {link_err}")
        code, _, err = self.update("--base", "none", "--apply", "--out", str(alias))
        self.assertEqual(code, 2, err)
        self.assertIn(f"--out {alias} is a backup of the save, which must be kept", err)
        self.assertEqual(older.read_bytes(), b"older backup")
        self.assertEqual(self.save.read_bytes(), self.original)

    def test_out_that_is_the_new_backup_is_refused_inside_apply(self) -> None:
        # A backup name the up-front check can't foresee: only apply knows it.
        custom = self.dir / "custom.save"
        lock = savefile.lock_path(self.save)
        with mock.patch.object(savefile, "backup_path", return_value=custom):
            code, _, err = self.update("--base", "none", "--apply", "--out", str(custom))
        self.assertEqual(code, 2, err)
        self.assertIn(f"--out {custom} is the backup {custom}, which must be kept", err)
        self.assertEqual(self.save.read_bytes(), self.original)
        self.assertEqual(custom.read_bytes(), self.original)  # the backup is intact
        self.assertFalse(lock.exists())
        self.assertFalse((self.dir / "Run.subupdater").exists())


SWAP_MOUNT = '<PreviousSwapState identifier="mount"/>'


class TestResizedSwap(unittest.TestCase):
    """Item 2: a purchased swap that changed the item's size pairs with its design item."""

    def swapped(self, rect: str = "80,120,40,40") -> str:
        return f.fixed(12, "upgradedmount", rect, '<PreviousSwapState identifier="mount"/>')

    def test_pairs_in_both_modes(self) -> None:
        campaign = f.sub(f.hull(11), self.swapped())
        design = f.sub(f.hull(1), f.fixed(2, "mount", "90,110,20,20", setting="new"))
        base = f.sub(f.hull(21), f.fixed(22, "mount", "90,110,20,20", setting="old"))
        for b in (None, base):
            with self.subTest(three_way=b is not None):
                result = run(campaign, design, b)
                items = [(x.get("identifier"), x.get("ID"), x.get("rect")) for x in result.root]
                self.assertIn(("upgradedmount", "12", "80,120,40,40"), items)
                self.assertEqual(f.by_ident(result.root, "mount"), [])
                self.assertIsNone(f.one(result.root, "upgradedmount").get("setting"))
                self.assertEqual(result.report.added, [])
                self.assertEqual(result.report.removed, [])

    def test_base_side_pairs_the_campaign_swap(self) -> None:
        base = f.sub(f.hull(21), f.fixed(22, "mount", "90,110,20,20"))
        campaign = f.sub(f.hull(11), self.swapped())
        found = match.match(m.SubModel.build(base), m.SubModel.build(campaign))
        self.assertEqual(found.a_to_b.get(22), 12)

    def test_tie_or_too_far_leaves_it_unmatched(self) -> None:
        cases = {
            "tie": [f.fixed(2, "mount", "50,120,40,40"), f.fixed(3, "mount", "110,120,40,40")],
            "too far": [f.fixed(2, "mount", "800,120,40,40")],
        }
        for label, mounts in cases.items():
            with self.subTest(label):
                result = run(f.sub(f.hull(11), self.swapped()), f.sub(f.hull(1), *mounts))
                self.assertEqual(len(f.by_ident(result.root, "mount")), len(mounts))
                self.assertEqual(f.by_ident(result.root, "upgradedmount"), [])  # two-way drop

    def test_two_swapped_items_wanting_one_design_item_stay_unmatched(self) -> None:
        swap = '<PreviousSwapState identifier="mount"/>'
        campaign = f.sub(
            f.hull(11),
            f.fixed(12, "upgradedmount", "60,120,40,40", swap),
            f.fixed(13, "upgradedmount", "120,120,40,40", swap),
        )
        result = run(campaign, f.sub(f.hull(1), f.fixed(2, "mount", "90,120,40,40")))
        self.assertEqual(len(f.by_ident(result.root, "mount")), 1)
        self.assertEqual(f.by_ident(result.root, "upgradedmount"), [])


def pairs(a: ET.Element, b: ET.Element) -> match.Matching:
    """Return the matching of two subs, after checking no entity is paired twice."""
    found = match.match(m.SubModel.build(a), m.SubModel.build(b))
    assert_one_to_one(found)
    return found


def assert_one_to_one(found: match.Matching) -> None:
    """Fail when the two directions of a matching disagree (something paired twice)."""
    forward = set(found.a_to_b.items())
    backward = {(a, b) for b, a in found.b_to_a.items()}
    if forward != backward:
        raise AssertionError(f"paired twice: {forward ^ backward}")


class TestResizedSwapGuards(unittest.TestCase):
    """A9.3: the resized-swap pairing rules, each pinned by its own case."""

    def campaign(self, *extra: str, swaps: str = SWAP_MOUNT) -> ET.Element:
        return f.sub(f.hull(11), f.fixed(12, "upgradedmount", "80,120,40,40", swaps), *extra)

    def test_the_first_previous_swap_state_is_the_original(self) -> None:
        swaps = '<PreviousSwapState identifier="mount"/><PreviousSwapState identifier="midmount"/>'
        new = f.sub(
            f.hull(1),
            f.fixed(2, "mount", "90,110,20,20"),
            f.fixed(3, "midmount", "90,110,20,20"),
        )
        self.assertEqual(pairs(self.campaign(swaps=swaps), new).a_to_b.get(12), 2)

    def test_a_nearer_item_of_another_identifier_is_not_paired(self) -> None:
        new = f.sub(
            f.hull(1), f.fixed(2, "lamp", "90,110,20,20"), f.fixed(3, "mount", "140,110,20,20")
        )
        found = pairs(self.campaign(), new)
        self.assertEqual(found.a_to_b.get(12), 3)
        self.assertNotIn(2, found.b_to_a)

    def test_exactly_the_move_limit_pairs(self) -> None:
        # Centres (100,100) and (700,100): 600 units apart.
        new = f.sub(f.hull(1), f.fixed(2, "mount", "690,110,20,20"))
        self.assertEqual(match.MOVE_LIMIT, 600.0)
        self.assertEqual(pairs(self.campaign(), new).a_to_b.get(12), 2)

    def test_an_already_paired_design_item_is_not_taken(self) -> None:
        # Campaign mount 13 pairs by key with new mount 2, the nearest to the swap.
        campaign = self.campaign(f.fixed(13, "mount", "90,110,20,20"))
        new = f.sub(
            f.hull(1), f.fixed(2, "mount", "90,110,20,20"), f.fixed(3, "mount", "150,110,20,20")
        )
        found = pairs(campaign, new)
        self.assertEqual(found.a_to_b.get(13), 2)
        self.assertEqual(found.a_to_b.get(12), 3)

    def test_an_already_paired_swap_is_not_paired_again(self) -> None:
        # The swap pairs by key with new's upgradedmount 2; mount 3 stays free.
        new = f.sub(
            f.hull(1),
            f.fixed(2, "upgradedmount", "80,120,40,40"),
            f.fixed(3, "mount", "90,110,20,20"),
        )
        found = pairs(self.campaign(), new)
        self.assertEqual(found.a_to_b.get(12), 2)
        self.assertNotIn(3, found.b_to_a)


class TestWireRematch(unittest.TestCase):
    """A9.3: rerunning match_wires never pairs an already-paired wire again."""

    def test_second_pass_leaves_paired_wires_alone(self) -> None:
        def wired(o: int, wires: int) -> ET.Element:
            ids = [o + 4 + n for n in range(wires)]
            return f.sub(
                f.hull(o + 1),
                f.fixed(
                    o + 2,
                    "pump",
                    "20,70,10,10",
                    f.panel([("input", "power", [(w, 0) for w in ids])]),
                ),
                f.fixed(
                    o + 3,
                    "battery",
                    "70,70,10,10",
                    f.panel([("output", "power", [(w, 1) for w in ids])]),
                ),
                *(f.wire(w) for w in ids),
            )

        a, b = m.SubModel.build(wired(100, 2)), m.SubModel.build(wired(0, 1))
        found = match.match(a, b)
        self.assertEqual(found.a_to_b.get(104), 4)
        match.match_wires(a, b, found)
        assert_one_to_one(found)
        self.assertNotIn(105, found.a_to_b)
        self.assertEqual(found.b_to_a.get(4), 104)


class TestComponentIds(unittest.TestCase):
    """A9.3: a Component with an empty or missing id means order pairing."""

    def test_empty_or_missing_id_gives_none(self) -> None:
        for label, value in (("empty", ""), ("missing", None)):
            with self.subTest(label):
                root = f.sub(f.hull(1), *logic_box(0, "0", "1"))
                inner = f.one(root, "circuitbox").find("CircuitBox")
                assert inner is not None
                second = inner.findall("Component")[1]
                if value is None:
                    del second.attrib["id"]
                else:
                    second.set("id", value)
                self.assertIsNone(units.component_ids(m.SubModel.build(root), 40))
        whole = m.SubModel.build(f.sub(f.hull(1), *logic_box(0, "0", "1")))
        self.assertEqual(units.component_ids(whole, 40), ["0", "1"])


def linked_design(linked: bool) -> ET.Element:
    """Return a design whose controller is linked to its pump, or not."""
    attrs = {"linked": "3"} if linked else {}
    return f.sub(
        f.hull(1),
        f.fixed(2, "controller", "20,70,10,10", **attrs),
        f.fixed(3, "pump", "70,70,10,10"),
    )


class TestFingerprintReferences(_SaveTest):
    """Item 3: the design fingerprint covers references to design entities."""

    def fingerprint(self, root: ET.Element) -> str:
        return bases.fingerprint_hash(m.SubModel.build(root))

    def test_link_only_change_changes_the_fingerprint(self) -> None:
        self.assertNotEqual(
            self.fingerprint(linked_design(False)), self.fingerprint(linked_design(True))
        )

    def test_retargeting_a_link_changes_the_fingerprint(self) -> None:
        def to(target: str) -> ET.Element:
            return f.sub(
                f.hull(1),
                f.fixed(2, "controller", "20,70,10,10", linked=target),
                f.fixed(3, "pump", "70,70,10,10"),
                f.fixed(4, "lamp", "120,70,10,10"),
            )

        self.assertNotEqual(self.fingerprint(to("3")), self.fingerprint(to("4")))

    def test_link_order_does_not_matter(self) -> None:
        def to(targets: str) -> ET.Element:
            return f.sub(
                f.hull(1),
                f.fixed(2, "controller", "20,70,10,10", linked=targets),
                f.fixed(3, "pump", "70,70,10,10"),
                f.fixed(4, "lamp", "120,70,10,10"),
            )

        self.assertEqual(self.fingerprint(to("3,4")), self.fingerprint(to("4,3")))

    def test_pin_links_count_only_through_the_wires(self) -> None:
        def wired(wire_rect: str) -> ET.Element:
            wire = f.wire(4).replace('rect="0,0,10,10"', f'rect="{wire_rect}"')
            return f.sub(
                f.hull(1),
                f.fixed(2, "pump", "20,70,10,10", f.panel([("input", "power", [(4, 0)])])),
                f.fixed(3, "battery", "70,70,10,10", f.panel([("output", "power", [(4, 1)])])),
                wire,
            )

        self.assertEqual(self.fingerprint(wired("0,0,10,10")), self.fingerprint(wired("5,5,10,10")))

    def test_cargo_references_do_not_count(self) -> None:
        def stocked(slots: list[list[int]]) -> ET.Element:
            return f.sub(
                f.hull(1),
                f.fixed(2, "cabinet", "20,70,10,10", f.contained(slots)),
                f.cargo(3, "oxygentank"),
            )

        self.assertEqual(self.fingerprint(stocked([[3]])), self.fingerprint(stocked([])))

    def test_restore_after_a_link_only_update_skips_the_stored_base(self) -> None:
        self.setup_save(linked_design(False), linked_design(True))
        self.assertEqual(self.update("--apply", "--base", "none")[0], 0)
        controller = f.one(subxml.parse_sub(sub_entry(self.save)), "controller")
        self.assertEqual(controller.get("linked"), "3")
        (backup,) = self.backups()
        self.save.write_bytes(backup.read_bytes())
        code, report, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn("skipped stored base", report)
        self.assertNotIn("already up to date", report)
        result = subxml.parse_sub(sub_entry(self.dir / "Run.updated.save"))
        self.assertEqual(f.one(result, "controller").get("linked"), "3")


class TestMovedWireEnd(unittest.TestCase):
    """Item 4: a wire the player removed stays removed when the designer moved an end."""

    def design(self, o: int, rect: str, wired: bool) -> ET.Element:
        targets = [(o + 4, 0)] if wired else []
        other = [(o + 4, 1)] if wired else []
        return f.sub(
            f.hull(o + 1),
            f.fixed(o + 2, "pump", rect, f.panel([("input", "power", targets)])),
            f.fixed(o + 3, "battery", "70,70,10,10", f.panel([("output", "power", other)])),
            *([f.wire(o + 4)] if wired else []),
        )

    def test_player_removed_wire_stays_removed(self) -> None:
        base = self.design(100, "20,70,10,10", True)
        campaign = self.design(200, "20,70,10,10", False)
        new = self.design(0, "30,70,10,10", True)
        result = run(campaign, new, base)
        self.assertEqual(f.by_ident(result.root, "bluewire"), [])
        self.assertEqual(f.one(result.root, "pump").get("rect"), "30,70,10,10")
        self.assertIn("Item bluewire @0,0,10,10", result.report.player_removed)

    def test_designer_added_parallel_wire_is_imported(self) -> None:
        def design(o: int, wires: int) -> ET.Element:
            ids = [o + 4 + n for n in range(wires)]
            pump = f.panel([("input", "power", [(w, 0) for w in ids])])
            battery = f.panel([("output", "power", [(w, 1) for w in ids])])
            return f.sub(
                f.hull(o + 1),
                f.fixed(o + 2, "pump", "20,70,10,10", pump),
                f.fixed(o + 3, "battery", "70,70,10,10", battery),
                *(f.wire(w) for w in ids),
            )

        result = run(design(200, 1), design(0, 2), design(100, 1))
        self.assertEqual(len(f.by_ident(result.root, "bluewire")), 2)
        self.assertEqual(result.report.player_removed, [])

    def test_kept_wire_still_matches(self) -> None:
        base = self.design(100, "20,70,10,10", True)
        campaign = self.design(200, "20,70,10,10", True)
        new = self.design(0, "30,70,10,10", True)
        result = run(campaign, new, base)
        self.assertEqual([w.get("ID") for w in f.by_ident(result.root, "bluewire")], ["204"])
        self.assertEqual(result.report.added, [])


class TestBoxBackingInOutput(unittest.TestCase):
    """Item 5: an imported box's backingitemid is checked too."""

    def test_imported_box_with_a_bad_backingitemid_is_refused(self) -> None:
        box = "".join(logic_box(10, "1", "1")).replace('backingitemid="1,0"', 'backingitemid="x"')
        with self.assertRaisesRegex(
            MergeError,
            r"circuit box Item circuitbox @140,90,16,16: component '1' has a malformed "
            r"backingitemid 'x'",
        ):
            run(f.sub(f.hull(1)), f.sub(f.hull(1), box))


class TestPinTargetIsAWire(unittest.TestCase):
    """Item 6: every pin link names a wire item."""

    def test_link_to_a_hull_is_refused(self) -> None:
        campaign = f.sub(
            f.hull(1), f.fixed(2, "pump", "0,100,10,10", f.panel([("input", "power", [(1, 0)])]))
        )
        with self.assertRaisesRegex(
            MergeError, r"Item pump @0,100,10,10 pin power: link target 1 \(Hull @0,100,400,100\)"
        ):
            run(campaign, campaign)

    def test_link_to_an_item_without_a_wire_is_refused(self) -> None:
        campaign = f.sub(
            f.hull(1),
            f.fixed(2, "pump", "0,100,10,10", f.panel([("input", "power", [(3, 0)])])),
            f.fixed(3, "battery", "50,100,10,10"),
        )
        with self.assertRaisesRegex(
            MergeError, r"link target 3 \(Item battery @50,100,10,10\) is not a wire"
        ):
            run(campaign, campaign)

    def test_wire_and_docking_targets_pass(self) -> None:
        root = f.sub(
            f.hull(1),
            f.fixed(2, "pump", "0,100,10,10", f.panel([("input", "power", [(3, 0), (4, 0)])])),
            f.wire(3),
            f.fixed(4, "dockingport", "50,100,10,10", '<Wire CanBePicked="False" />'),
        )
        self.assertEqual(validate.check_wires(root), [])


class TestCandidateIds(_SaveTest):
    """Item 7: a candidate base with duplicate or missing IDs is skipped."""

    def bad(self, root: ET.Element) -> bytes:
        broken = ET.fromstring(ET.tostring(root))
        broken.append(ET.fromstring(ET.tostring(f.one(root, "pump"))))
        return f.gz_sub(broken)

    def test_bad_snapshot_is_skipped(self) -> None:
        old = f.sub(f.hull(1), f.fixed(2, "pump", "20,70,10,10", setting="old"))
        self.setup_save(old, f.sub(f.hull(1), f.fixed(2, "pump", "20,70,10,10", setting="new")))
        data = self.bad(old)
        digest = savefile.sha256_of(data)
        cache = bases.snapshot_dir(self.dir)
        cache.mkdir(parents=True)
        (cache / f"{digest}.sub").write_bytes(data)
        index = {digest: {"sub_name": "Test Sub"}}
        (cache / "index.json").write_text(json.dumps(index), encoding="utf-8")
        code, report, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn(
            f"skipped candidate {cache / (digest + '.sub')}: the candidate sub has duplicate",
            report,
        )
        self.assertIn("no base found: two-way merge", report)

    def test_bad_stored_base_is_skipped(self) -> None:
        old = f.sub(f.hull(1), f.fixed(2, "pump", "20,70,10,10", setting="old"))
        new = f.sub(f.hull(1), f.fixed(2, "pump", "20,70,10,10", setting="new"))
        stored = savefile.stored_base_path(self.save, "Test Sub.sub")
        stored.parent.mkdir(parents=True)
        stored.write_bytes(self.bad(old))
        digest = bases.keys_hash(m.SubModel.build(old))
        meta = json.dumps({"campaign_keys_sha256": digest})
        savefile.stored_meta_path(stored).write_text(meta, encoding="utf-8")
        choice = bases.choose_base(old, new, [], lambda: 1, stored)
        self.assertIsNone(choice.root)
        self.assertEqual(len(choice.notes), 1)
        self.assertIn(
            f"skipped stored base {stored}: the stored base sub has duplicate", choice.notes[0]
        )


class TestBoxComponentsById(unittest.TestCase):
    """Item 8: kept box components pair by their Component id."""

    def box(self, o: int, second: str, swap_components: bool = False) -> ET.Element:
        rows = logic_box(o, "0", "1")
        rows[1] = f.cargo(o + 41, "orcomponent", inner='<OrComponent TimeFrame="1"/>')
        rows[2] = f.cargo(o + 42, "orcomponent", inner=f'<OrComponent TimeFrame="{second}"/>')
        root = f.sub(f.hull(1), *rows)
        if swap_components:
            inner = f.one(root, "circuitbox").find("CircuitBox")
            assert inner is not None
            comps = inner.findall("Component")
            inner.remove(comps[1])
            inner.insert(list(inner).index(comps[0]), comps[1])
        return root

    def timeframes(self, root: ET.Element) -> dict[str | None, str | None]:
        return {
            x.get("ID"): x.find("OrComponent").get("TimeFrame")  # type: ignore[union-attr]
            for x in f.by_ident(root, "orcomponent")
        }

    def test_reordered_campaign_box_gets_the_setting_on_the_right_component(self) -> None:
        result = run(self.box(100, "1", True), self.box(0, "2"), self.box(500, "1"))
        self.assertEqual(result.report.boxes_replaced, [])
        self.assertEqual(self.timeframes(result.root), {"141": "1", "142": "2"})

    def test_different_id_sets_fall_back_to_component_order(self) -> None:
        camp = self.box(100, "1")
        inner = f.one(camp, "circuitbox").find("CircuitBox")
        assert inner is not None
        inner.findall("Component")[1].set("id", "5")  # campaign ids 0,5; new and base 0,1
        result = run(camp, self.box(0, "2"), self.box(500, "1"))
        self.assertEqual(self.timeframes(result.root), {"141": "1", "142": "2"})

    def test_duplicate_ids_fall_back_to_component_order(self) -> None:
        camp, new, base = self.box(100, "1", True), self.box(0, "2"), self.box(500, "1")
        first = next(x for x in f.by_ident(new, "orcomponent") if x.get("ID") == "41")
        first.find("OrComponent").set("TimeFrame", "3")  # type: ignore[union-attr]
        for root in (camp, new, base):
            inner = f.one(root, "circuitbox").find("CircuitBox")
            assert inner is not None
            for comp in inner.findall("Component"):
                comp.set("id", "7")
        result = run(camp, new, base)
        # Order pairing: the campaign's first Component (backing 142) takes new's first setting.
        self.assertEqual(self.timeframes(result.root), {"141": "2", "142": "3"})


class TestUnusableOutputFolder(_SaveTest):
    """Item 9: an output under a file, or that can't be created, is a usage error."""

    def setUp(self) -> None:
        super().setUp()
        self.setup_save(f.sub(f.hull(1)), f.sub(f.hull(1), price="2"))
        self.blocker = self.dir / "ordinary-file"
        self.blocker.write_text("file", encoding="utf-8")

    def test_output_under_a_file_is_refused_before_anything_is_written(self) -> None:
        camp = self.dir / "camp.sub"
        camp.write_bytes(f.gz_sub(f.sub(f.hull(1))))
        target = self.blocker / "deeper" / "x.txt"
        cases = {
            "update --report": ["--base", "none", "--report", str(target)],
            "update --out": ["--base", "none", "--out", str(target)],
            "update --apply --out": ["--base", "none", "--apply", "--out", str(target)],
        }
        for label, args in cases.items():
            with self.subTest(label):
                code, stdout, err = self.update(*args)
                self.assertEqual(code, 2, err)
                self.assertIn(f"{label.split()[-1]} {target}: {self.blocker} is a file", err)
                self.assertEqual(stdout, "")
                self.assertEqual(self.save.read_bytes(), self.original)
                self.assertEqual(self.backups(), [])
        code, _, err = run_cli(
            "merge", "--campaign", str(camp), "--new", str(self.new), "--out", str(target),
        )  # fmt: skip
        self.assertEqual(code, 2, err)
        self.assertIn(f"cannot write --out {target}", err)

    def test_folder_that_cannot_be_created_is_a_usage_error(self) -> None:
        report = self.dir / "new-folder" / "report.txt"
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError("denied")):
            code, _, err = self.update("--base", "none", "--report", str(report))
        self.assertEqual(code, 2, err)
        self.assertIn(f"cannot write --report {report}: denied", err)
        self.assertNotIn("Traceback", err)
        out = self.dir / "other-folder" / "out.save"
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError("denied")):
            code, _, err = self.update("--base", "none", "--out", str(out))
        self.assertEqual(code, 2, err)
        self.assertIn(f"cannot write --out {out}: denied", err)
        self.assertEqual(self.save.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
