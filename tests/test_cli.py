"""The CLI: save container, --apply, snapshots and automatic base selection."""

from __future__ import annotations

import gzip
import io
import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from subupdater import bases, cli, container, savefile, subxml
from subupdater import model as m
from subupdater.errors import MergeError, UsageError
from subupdater.report import Report
from tests import fixtures as f
from tests.test_merge import add_link, campaign, link_ws

GAMESESSION = b'\xef\xbb\xbf<?xml version="1.0"?>\r\n<Gamesession submarine="Test Sub" />'
HINT = "To ignore it, run again with --base none"


def rewired(o: int) -> ET.Element:
    """Return the design with its wire moved from the junction box's power_in to power_out."""
    root = f.sub(*f.design(o))
    pins = {p.get("name"): p for p in subxml.pins(f.one(root, "junctionbox"))}
    link = pins["power_in"].find("link")
    assert link is not None
    pins["power_in"].remove(link)
    pins["power_out"].append(link)
    return root


def write_meta(stored: Path, applied_to: ET.Element) -> None:
    """Write a stored base's `<entry>.json` naming the campaign it was applied to."""
    digest = bases.keys_hash(m.SubModel.build(applied_to))
    meta = json.dumps({"campaign_keys_sha256": digest})
    savefile.stored_meta_path(stored).write_text(meta, encoding="utf-8")


def run_cli(*args: str) -> tuple[int, str, str]:
    """Run the CLI and return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(args))
    return code, out.getvalue(), err.getvalue()


class _TempDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.data_dir = self.dir / "data"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_sub(self, name: str, root: object) -> Path:
        path = self.dir / name
        path.write_bytes(f.gz_sub(root))  # type: ignore[arg-type]
        return path

    def write_save(self, other: bool = True) -> Path:
        entries = [("gamesession.xml", GAMESESSION), ("Test Sub.sub", f.gz_sub(campaign()))]
        if other:
            entries.append(("Other.sub", f.gz_sub(f.sub(*f.design(0), name="Other"))))
        path = self.dir / "Run.save"
        path.write_bytes(f.make_save(entries))
        return path


class TestContainer(_TempDirTest):
    """The save container."""

    def test_round_trip_and_other_entries_identical(self) -> None:
        save = self.write_save()
        new = self.write_sub("new.sub", f.sub(*f.design(0, capacity="200")))
        code, out, err = run_cli(
            "update",
            str(save),
            "--new",
            str(new),
            "--sub",
            "Test Sub.sub",
            "--base",
            "none",
            "--data-dir",
            str(self.data_dir),
        )
        self.assertEqual(code, 0, err)
        written = self.dir / "Run.updated.save"
        before = container.read_save(save.read_bytes())
        after = container.read_save(written.read_bytes())
        self.assertEqual([e.name for e in before], [e.name for e in after])
        for old, new_entry in zip(before, after, strict=True):
            if old.name == "Test Sub.sub":
                self.assertNotEqual(old.data, new_entry.data)
                root = subxml.parse_sub(new_entry.data)
                self.assertEqual(root.get("name"), "Test Sub")
            else:
                self.assertEqual((old.header, old.data), (new_entry.header, new_entry.data))
        self.assertIn("two-way merge", out)

    def test_assert_others_identical_detects_change(self) -> None:
        entries = container.read_save(self.write_save().read_bytes())
        tampered = container.replace_entry(entries, "gamesession.xml", b"<x/>")
        with self.assertRaises(MergeError):
            container.assert_others_identical(
                entries, container.write_save(tampered), "Test Sub.sub"
            )

    def test_sub_required_with_several_subs(self) -> None:
        save = self.write_save()
        new = self.write_sub("new.sub", f.sub(*f.design(0)))
        code, _, err = run_cli("update", str(save), "--new", str(new), "--base", "none")
        self.assertEqual(code, 2)
        self.assertIn("--sub", err)

    def test_single_sub_is_default(self) -> None:
        save = self.write_save(other=False)
        new = self.write_sub("new.sub", f.sub(*f.design(0)))
        code, _, err = run_cli(
            "update",
            str(save),
            "--new",
            str(new),
            "--base",
            "none",
            "--data-dir",
            str(self.data_dir),
        )
        self.assertEqual(code, 0, err)

    def test_list(self) -> None:
        code, out, _ = run_cli("list", str(self.write_save()))
        self.assertEqual(code, 0)
        self.assertIn("gamesession.xml", out)
        self.assertIn("sub 'Test Sub': Hull 1, Item 6, Structure 1, WayPoint 2", out)
        self.assertIn("sub 'Other':", out)

    def test_bad_usage_exit_2(self) -> None:
        code, _, _ = run_cli("update")
        self.assertEqual(code, 2)

    def test_unsafe_entry_names_rejected(self) -> None:
        for name in (
            "..",
            "..pwned.sub",
            "..\\..\\pwned.sub",
            "../pwned.sub",
            "Sub/x.sub",
            "C:pwned.sub",
            "a\0.sub",
            "/abs.sub",
        ):
            with self.subTest(name=name):
                raw = f.make_save([("gamesession.xml", GAMESESSION), (name, f.gz_sub(campaign()))])
                with self.assertRaisesRegex(UsageError, "unsafe entry name"):
                    container.read_save(raw)
                save = self.dir / "Evil.save"
                save.write_bytes(raw)
                code, _, err = run_cli("list", str(save))
                self.assertEqual(code, 2)
                self.assertIn("unsafe entry name", err)
        with self.assertRaisesRegex(UsageError, "unsafe entry name"):
            savefile.stored_base_path(self.dir / "Run.save", "..\\pwned.sub")

    def test_list_survives_a_cp1252_console(self) -> None:
        name = "\u041f\u043e\u0434\u043b\u043e\u0434\u043a\u0430"  # Cyrillic
        raw = f.make_save([(f"{name}.sub", f.gz_sub(f.sub(*f.design(0), name=name)))])
        save = self.dir / "Cyrillic.save"
        save.write_bytes(raw)
        buffer = io.BytesIO()
        console = io.TextIOWrapper(buffer, encoding="cp1252")
        with mock.patch.object(sys, "stdout", console), mock.patch.object(sys, "stderr", console):
            code = cli.main(["list", str(save)])
            console.flush()
        self.assertEqual(code, 0)
        self.assertIn(b"sub '????????'", buffer.getvalue())


class TestApply(_TempDirTest):
    """`update --apply`."""

    def _apply(self) -> tuple[int, str, Path, bytes]:
        save = self.write_save()
        original = save.read_bytes()
        new = self.write_sub("new.sub", f.sub(*f.design(0, capacity="200")))
        code, _, err = run_cli(
            "update",
            str(save),
            "--new",
            str(new),
            "--sub",
            "Test Sub.sub",
            "--base",
            str(self.write_sub("base.sub", f.sub(*f.design(500)))),
            "--apply",
        )
        return code, err, save, original

    def test_apply_backs_up_replaces_and_stores_base(self) -> None:
        with mock.patch.object(savefile, "game_running", return_value=False):
            code, err, save, original = self._apply()
        self.assertEqual(code, 0, err)
        backups = list(self.dir.glob("Run.before-sub-update-*.save"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        self.assertNotEqual(save.read_bytes(), original)
        stored = self.dir / "Run.subupdater" / "Test Sub.sub"
        self.assertEqual(stored.read_bytes(), (self.dir / "new.sub").read_bytes())
        self.assertFalse((self.dir / "Run.updated.save").exists())

    def test_changed_hash_aborts(self) -> None:
        real_backup = savefile.backup

        def backup_then_touch(save: Path) -> Path:
            target = real_backup(save)
            save.write_bytes(save.read_bytes() + b"changed")
            return target

        with (
            mock.patch.object(savefile, "game_running", return_value=False),
            mock.patch.object(savefile, "backup", side_effect=backup_then_touch),
        ):
            code, err, save, original = self._apply()
        self.assertEqual(code, 1)
        self.assertIn("changed since it was read", err)
        self.assertEqual(save.read_bytes(), original + b"changed")
        self.assertFalse((self.dir / "Run.subupdater").exists())

    def test_out_equal_to_the_save_with_apply_is_a_usage_error(self) -> None:
        save = self.write_save()
        original = save.read_bytes()
        new = self.write_sub("new.sub", f.sub(*f.design(0, capacity="200")))
        with mock.patch.object(savefile, "game_running", return_value=False):
            code, _, err = run_cli(
                "update",
                str(save),
                "--new",
                str(new),
                "--sub",
                "Test Sub.sub",
                "--base",
                "none",
                "--apply",
                "--out",
                str(save),
            )
        self.assertEqual(code, 2)
        self.assertIn(f"--out {save} is the same file as the save", err)
        self.assertEqual(save.read_bytes(), original)
        self.assertEqual(list(self.dir.glob("Run.before-sub-update-*.save")), [])
        self.assertFalse((self.dir / "Run.subupdater").exists())

    def test_permission_error_on_replace_names_the_backup(self) -> None:
        with (
            mock.patch.object(savefile, "game_running", return_value=False),
            mock.patch("subupdater.savefile.os.replace", side_effect=PermissionError("in use")),
        ):
            code, err, save, original = self._apply()
        self.assertEqual(code, 1)
        backups = list(self.dir.glob("Run.before-sub-update-*.save"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        self.assertIn("in use", err)
        self.assertIn(str(backups[0]), err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(save.read_bytes(), original)
        self.assertEqual(list(self.dir.glob(".Run.*.tmp")), [])
        self.assertFalse((self.dir / "Run.subupdater").exists())

    def test_refuses_while_game_runs(self) -> None:
        with mock.patch.object(savefile, "game_running", return_value=True):
            code, err, save, original = self._apply()
        self.assertEqual(code, 1)
        self.assertIn("running", err)
        self.assertEqual(save.read_bytes(), original)

    def test_rerun_after_apply_is_up_to_date(self) -> None:
        with mock.patch.object(savefile, "game_running", return_value=False):
            code, err, save, _ = self._apply()
        self.assertEqual(code, 0, err)
        # A snapshot of the old design scores as well as the stored base; the stored base wins.
        mod = self.data_dir / "WorkshopMods" / "Installed" / "1"
        mod.mkdir(parents=True)
        (mod / "Test Sub.sub").write_bytes(f.gz_sub(f.sub(*f.design(500))))
        self.assertEqual(run_cli("snapshot", "--data-dir", str(self.data_dir))[0], 0)
        report = self.dir / "again.txt"
        code, out, err = run_cli(
            "update",
            str(save),
            "--new",
            str(self.dir / "new.sub"),
            "--sub",
            "Test Sub.sub",
            "--data-dir",
            str(self.data_dir),
            "--report",
            str(report),
        )
        self.assertEqual(code, 0, err)
        text = report.read_text(encoding="utf-8")
        self.assertIn("three-way merge", text)
        self.assertIn("already up to date with this design", text)
        for section in ("added", "removed", "moved", "attribute changes", "circuit boxes replaced"):
            self.assertIn(f"Design changes applied: {section}: 0", text)
        self.assertTrue(text.rstrip().endswith(HINT))

    def test_unknown_game_state_refuses_apply_unless_assumed_closed(self) -> None:
        with mock.patch.object(savefile, "game_running", return_value=None):
            code, err, save, original = self._apply()
        self.assertEqual(code, 1)
        self.assertIn("--assume-closed", err)
        self.assertEqual(save.read_bytes(), original)
        with mock.patch.object(savefile, "game_running", return_value=None):
            code, _, err = run_cli(
                "update",
                str(save),
                "--new",
                str(self.dir / "new.sub"),
                "--sub",
                "Test Sub.sub",
                "--base",
                "none",
                "--apply",
                "--assume-closed",
            )
        self.assertEqual(code, 0, err)
        self.assertNotEqual(save.read_bytes(), original)

    def test_stored_base_used_next_time(self) -> None:
        with mock.patch.object(savefile, "game_running", return_value=False):
            self._apply()
        newer = self.write_sub("newer.sub", f.sub(*f.design(0, capacity="300")))
        code, out, err = run_cli(
            "update",
            str(self.dir / "Run.save"),
            "--new",
            str(newer),
            "--sub",
            "Test Sub.sub",
            "--data-dir",
            str(self.data_dir),
        )
        self.assertEqual(code, 0, err)
        self.assertIn("stored base found", out)
        self.assertIn("three-way merge", out)


class TestGameRunning(unittest.TestCase):
    """The game-running check says "unknown" when it cannot tell."""

    def test_unknown_when_the_check_fails(self) -> None:
        failures = (
            subprocess.TimeoutExpired(["tasklist"], 15),
            FileNotFoundError("tasklist"),
            PermissionError("denied"),
        )
        for failure in failures:
            with (
                self.subTest(failure=type(failure).__name__),
                mock.patch.object(subprocess, "run", side_effect=failure),
            ):
                self.assertIsNone(savefile.game_running())

    def test_nonzero_exit_is_unknown(self) -> None:
        done = subprocess.CompletedProcess(["x"], 2, stdout=b"", stderr=b"error")
        with mock.patch.object(subprocess, "run", return_value=done):
            self.assertIsNone(savefile.game_running())


class TestMergeCommand(_TempDirTest):
    """`merge` on bare files."""

    def test_merge_writes_gzip_or_plain(self) -> None:
        camp = self.write_sub("camp.sub", campaign())
        new = self.write_sub("new.sub", f.sub(*f.design(0)))
        for name, gz in (("out.sub", True), ("out.xml", False)):
            out = self.dir / name
            code, _, err = run_cli(
                "merge",
                "--campaign",
                str(camp),
                "--new",
                str(new),
                "--out",
                str(out),
                "--report",
                str(self.dir / "r.txt"),
                "--data-dir",
                str(self.data_dir),
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(out.read_bytes().startswith(b"\x1f\x8b"), gz)
            self.assertEqual(subxml.load_sub_file(out).get("name"), "Test Sub")
        self.assertIn("Sub update report", (self.dir / "r.txt").read_text(encoding="utf-8"))

    def test_merge_failure_exit_1_nothing_written(self) -> None:
        camp = self.write_sub("camp.sub", campaign(extra=['<LinkedSubmarine ID="400" />']))
        new = self.write_sub("new.sub", f.sub(*f.design(0)))
        out = self.dir / "out.sub"
        code, _, err = run_cli(
            "merge", "--campaign", str(camp), "--new", str(new), "--out", str(out), "--base", "none"
        )
        self.assertEqual(code, 1)
        self.assertIn("LinkedSubmarine", err)
        self.assertFalse(out.exists())


class TestSnapshotAndAutoBase(_TempDirTest):
    """`snapshot` and automatic base selection."""

    def _install(self, mod_id: str, root: object, version: str) -> None:
        mod = self.data_dir / "WorkshopMods" / "Installed" / mod_id
        (mod / "Subs").mkdir(parents=True)
        (mod / "filelist.xml").write_text(
            f'<contentpackage name="Test Mod" modversion="{version}" />', encoding="utf-8"
        )
        (mod / "Subs" / "Test Sub.sub").write_bytes(f.gz_sub(root))  # type: ignore[arg-type]

    def test_snapshot_indexes_subs(self) -> None:
        self._install("111", f.sub(*f.design(500)), "1.0")
        game = self.dir / "game"
        local = game / "LocalMods" / "Mine"
        local.mkdir(parents=True)
        (local / "Mine.sub").write_bytes(f.gz_sub(f.sub(*f.design(0), name="Mine")))
        code, out, _ = run_cli(
            "snapshot", "--data-dir", str(self.data_dir), "--game-dir", str(game)
        )
        self.assertEqual(code, 0)
        self.assertIn("found 2", out)
        cache = self.data_dir / "SubUpdater" / "snapshots"
        index = __import__("json").loads((cache / "index.json").read_text(encoding="utf-8"))
        records = sorted(index.values(), key=lambda r: r["sub_name"])
        self.assertEqual([r["sub_name"] for r in records], ["Mine", "Test Sub"])
        self.assertEqual(records[1]["mod_name"], "Test Mod")
        self.assertEqual(records[1]["mod_version"], "1.0")
        for digest in index:
            self.assertTrue((cache / f"{digest}.sub").is_file())
        code, out, _ = run_cli("snapshot", "--data-dir", str(self.data_dir))
        self.assertIn("0 new snapshot", out)

    def test_auto_base_chosen_from_snapshots(self) -> None:
        self._install("111", f.sub(*f.design(500)), "1.0")
        run_cli("snapshot", "--data-dir", str(self.data_dir))
        camp = self.write_sub("camp.sub", campaign())
        new = self.write_sub("new.sub", f.sub(*f.design(0, capacity="200")))
        out = self.dir / "out.xml"
        code, text, err = run_cli(
            "merge",
            "--campaign",
            str(camp),
            "--new",
            str(new),
            "--out",
            str(out),
            "--data-dir",
            str(self.data_dir),
        )
        self.assertEqual(code, 0, err)
        self.assertIn("three-way merge", text)
        self.assertIn("score 1.0000", text)
        self.assertIn(f"{HINT}\nwrote ", text)
        battery = f.one(subxml.load_sub_file(out), "battery").find("PowerContainer")
        assert battery is not None
        self.assertEqual(battery.get("Capacity"), "200")

    def _update(self, *extra: str) -> tuple[int, str, str]:
        with mock.patch.object(savefile, "game_running", return_value=False):
            return run_cli(
                "update",
                str(self.dir / "Run.save"),
                "--new",
                str(self.dir / "new.sub"),
                "--sub",
                "Test Sub.sub",
                "--data-dir",
                str(self.data_dir),
                *extra,
            )

    def test_snapshot_of_only_the_new_design_still_updates(self) -> None:
        """Steam already updated the sub, so the only snapshot is the new design."""
        self._install("111", f.sub(*f.design(500, capacity="200")), "2.0")
        run_cli("snapshot", "--data-dir", str(self.data_dir))
        save = self.write_save()
        self.write_sub("new.sub", f.sub(*f.design(0, capacity="200")))
        code, text, err = self._update("--apply")
        self.assertEqual(code, 0, err)
        self.assertIn("(two-way merge)", text)
        self.assertNotIn("already up to date", text)
        self.assertIn("ignored candidate", text)
        self.assertIn("identical to the new design, but the campaign still differs", text)
        self.assertIn("(1 changes); used two-way", text)
        self.assertIn("Capacity: '100' -> '200'", text)
        entry = next(e for e in container.read_save(save.read_bytes()) if e.name == "Test Sub.sub")
        battery = f.one(subxml.parse_sub(entry.data), "battery").find("PowerContainer")
        assert battery is not None
        self.assertEqual(battery.get("Capacity"), "200")
        self.assertNotIn(HINT, text)  # no base was used
        # Re-running: the stored base (and the snapshot) now match, and nothing changes.
        code, text, err = self._update("--report", str(self.dir / "again.txt"))
        self.assertEqual(code, 0, err)
        report = (self.dir / "again.txt").read_text(encoding="utf-8")
        self.assertIn("already up to date with this design", report)
        self.assertNotIn("ignored candidate", report)
        for section in ("added", "removed", "moved", "attribute changes", "circuit boxes replaced"):
            self.assertIn(f"Design changes applied: {section}: 0", report)
        self.assertTrue(report.rstrip().endswith(HINT))

    def _edit_sub(self, edit: Callable[[ET.Element], None]) -> None:
        save = self.dir / "Run.save"
        entries = container.read_save(save.read_bytes())
        entry = next(e for e in entries if e.name == "Test Sub.sub")
        root = subxml.parse_sub(entry.data)
        edit(root)
        data = gzip.compress(subxml.serialize_sub(root), mtime=0)
        save.write_bytes(container.write_save(container.replace_entry(entries, entry.name, data)))

    def test_player_changes_after_apply_survive_a_rerun(self) -> None:
        """The stored base is trusted: no two-way check that would undo the player's changes."""
        self._install("111", f.sub(*f.design(500, capacity="200")), "2.0")  # Steam's copy: new
        run_cli("snapshot", "--data-dir", str(self.data_dir))
        self.write_save()
        self.write_sub("new.sub", f.sub(*f.design(0, capacity="200")))
        code, _, err = self._update("--apply")
        self.assertEqual(code, 0, err)

        def play(root: ET.Element) -> None:
            add_link(root, "junctionbox", "power_out", 900, 0)
            add_link(root, "battery", "power_in", 900, 1)
            root.append(ET.fromstring(f.wire(900, "orangewire")))
            power = f.one(root, "battery").find("PowerContainer")
            assert power is not None
            power.set("Capacity", "250")

        self._edit_sub(play)
        code, out, err = self._update("--apply")
        self.assertEqual(code, 0, err)
        self.assertIn("(three-way merge)", out)
        self.assertIn("(stored base, score", out)
        self.assertIn("already up to date with this design", out)
        self.assertNotIn("ignored candidate", out)
        for section in ("added", "removed", "moved", "attribute changes", "circuit boxes replaced"):
            self.assertIn(f"Design changes applied: {section}: 0", out)
        entries = container.read_save((self.dir / "Run.save").read_bytes())
        root = subxml.parse_sub(next(e for e in entries if e.name == "Test Sub.sub").data)
        self.assertEqual(f.one(root, "orangewire").get("ID"), "900")
        self.assertEqual(link_ws(f.one(root, "junctionbox"), "power_out"), [900])
        self.assertEqual(link_ws(f.one(root, "battery"), "power_in"), [900])
        power = f.one(root, "battery").find("PowerContainer")
        assert power is not None
        self.assertEqual(power.get("Capacity"), "250")

    def test_stored_base_under_threshold_falls_through_to_snapshots(self) -> None:
        self._install("111", f.sub(*f.design(500)), "1.0")
        run_cli("snapshot", "--data-dir", str(self.data_dir))
        self.write_save()
        self.write_sub("new.sub", f.sub(*f.design(0, capacity="200")))
        other = f.design(700)
        other[0] = f.hull(701, "0,100,300,100")  # a different hull: under the threshold
        stored = self.dir / "Run.subupdater" / "Test Sub.sub"
        stored.parent.mkdir()
        stored.write_bytes(f.gz_sub(f.sub(*other)))
        write_meta(stored, campaign())  # applied to this campaign: only the score fails
        code, out, err = self._update()
        self.assertEqual(code, 0, err)
        self.assertIn(f"skipped stored base {stored}: score 0.7500 is under 0.98", out)
        self.assertIn("(three-way merge)", out)
        base_line = next(x for x in out.splitlines() if x.startswith("Base:"))
        self.assertIn("snapshots", base_line)
        self.assertNotIn("stored base,", base_line)

    def test_rewire_only_update_is_applied(self) -> None:
        self._install("111", f.sub(*f.design(500)), "1.0")
        run_cli("snapshot", "--data-dir", str(self.data_dir))
        self.write_save()
        self.write_sub("new.sub", rewired(0))
        report = self.dir / "r.txt"
        code, _, err = self._update("--report", str(report))
        self.assertEqual(code, 0, err)
        text = report.read_text(encoding="utf-8")
        self.assertIn("three-way merge", text)
        self.assertNotIn("already up to date", text)
        self.assertNotIn("ignored candidate", text)
        entry = next(
            e
            for e in container.read_save((self.dir / "Run.updated.save").read_bytes())
            if e.name == "Test Sub.sub"
        )
        box = f.one(subxml.parse_sub(entry.data), "junctionbox")
        self.assertEqual(link_ws(box, "power_in"), [])
        self.assertEqual(len(link_ws(box, "power_out")), 1)

    def test_fingerprint_covers_wiring(self) -> None:
        plain = bases.design_fingerprint(m.SubModel.build(f.sub(*f.design(0))))
        self.assertNotEqual(plain, bases.design_fingerprint(m.SubModel.build(rewired(0))))
        self.assertEqual(plain, bases.design_fingerprint(m.SubModel.build(f.sub(*f.design(500)))))

    def test_design_change_count_counts_every_change(self) -> None:
        report = Report(player_kept=["kept"], player_removed=["gone"], warnings=["w"])
        self.assertEqual(report.design_change_count(), 0)
        for name in (
            "added",
            "removed",
            "moved",
            "attribute_changes",
            "boxes_replaced",
            "unmatched_dropped",
        ):
            with self.subTest(name):
                self.assertEqual(Report(**{name: ["x"]}).design_change_count(), 1)  # type: ignore[arg-type]
        self.assertEqual(Report(crates=2).design_change_count(), 2)

    def test_bad_candidates_are_listed(self) -> None:
        garbage = self.dir / "garbage.sub"
        garbage.write_bytes(b"not a sub")
        folder = self.dir / "folder.sub"
        folder.mkdir()
        old = self.write_sub("old.sub", f.sub(*f.design(500)))
        new_root = f.sub(*f.design(0, capacity="200"))
        choice = bases.choose_base(campaign(), new_root, [garbage, folder, old], lambda: 1)
        self.assertIn("old.sub", choice.note)
        self.assertEqual(len(choice.notes), 2)
        self.assertTrue(choice.notes[0].startswith(f"skipped candidate {garbage}: "))
        self.assertTrue(choice.notes[1].startswith(f"skipped candidate {folder}: cannot read"))

    def test_score_is_symmetric(self) -> None:
        camp = m.SubModel.build(f.sub(*f.design(100)))
        newer = f.sub(*f.design(500, extra=[f.fixed(600, "pump", "300,90,20,20")]))
        # Attachable items are left out on both sides: 4 map keys vs 4 map keys + the pump.
        self.assertAlmostEqual(bases.score(camp, m.SubModel.build(newer)), 0.8)
        self.assertAlmostEqual(bases.score(m.SubModel.build(newer), camp), 0.8)
        cand = self.dir / "newer.sub"
        cand.write_bytes(f.gz_sub(newer))
        choice = bases.choose_base(camp.root, f.sub(*f.design(0)), [cand], lambda: 0)
        self.assertIsNone(choice.root)

    def test_copy_of_new_is_used_only_when_two_way_changes_nothing(self) -> None:
        old = self.write_sub("old.sub", f.sub(*f.design(500)))
        new_root = f.sub(*f.design(0, capacity="200"))  # only a setting changed: equal scores
        copy_of_new = self.write_sub("copy.sub", new_root)
        calls: list[int] = []

        def changes(n: int) -> int:
            calls.append(n)
            return n

        choice = bases.choose_base(campaign(), new_root, [copy_of_new, old], lambda: changes(3))
        self.assertIn("old.sub", choice.note)
        self.assertFalse(choice.up_to_date)
        self.assertEqual(
            choice.notes,
            (
                f"ignored candidate {copy_of_new}: identical to the new design, but the campaign "
                f"still differs from it (3 changes); used {old}",
            ),
        )
        proven = bases.choose_base(campaign(), new_root, [old, copy_of_new], lambda: changes(0))
        self.assertIn("copy.sub", proven.note)
        self.assertTrue(proven.up_to_date)
        self.assertEqual(proven.notes, ())
        self.assertEqual(calls, [3, 0])  # once per choice, only for the identical candidate
        failed = bases.choose_base(campaign(), new_root, [copy_of_new], lambda: None)
        self.assertIsNone(failed.root)
        self.assertIn("(the two-way merge failed); used two-way", failed.notes[0])
        none = bases.choose_base(campaign(), new_root, [old], lambda: changes(0))
        self.assertIn("old.sub", none.note)
        self.assertEqual(calls, [3, 0])
        write_meta(copy_of_new, campaign())
        trusted = bases.choose_base(
            campaign(), new_root, [old], lambda: changes(5), stored=copy_of_new
        )
        self.assertIn("copy.sub (stored base", trusted.note)
        self.assertTrue(trusted.up_to_date)
        self.assertEqual(calls, [3, 0])  # the stored base needs no two-way check

    def test_below_threshold_falls_back_to_two_way(self) -> None:
        other = f.design(500)
        other[0] = f.hull(501, "0,100,300,100")  # a different hull: 1 of 4 score keys differs
        self._install("111", f.sub(*other), "1.0")
        run_cli("snapshot", "--data-dir", str(self.data_dir))
        camp = self.write_sub("camp.sub", campaign())
        new = self.write_sub("new.sub", f.sub(*f.design(0, capacity="200")))
        code, text, _ = run_cli(
            "merge",
            "--campaign",
            str(camp),
            "--new",
            str(new),
            "--out",
            str(self.dir / "o.xml"),
            "--data-dir",
            str(self.data_dir),
        )
        self.assertEqual(code, 0)
        self.assertIn("no base found: two-way merge", text)

    def test_base_none_forces_two_way(self) -> None:
        self._install("111", f.sub(*f.design(500)), "1.0")
        run_cli("snapshot", "--data-dir", str(self.data_dir))
        camp = self.write_sub("camp.sub", campaign())
        new = self.write_sub("new.sub", f.sub(*f.design(0, capacity="200")))
        code, text, _ = run_cli(
            "merge",
            "--campaign",
            str(camp),
            "--new",
            str(new),
            "--out",
            str(self.dir / "o.xml"),
            "--data-dir",
            str(self.data_dir),
            "--base",
            "none",
        )
        self.assertEqual(code, 0)
        self.assertIn("two-way merge", text)
        self.assertNotIn("three-way", text)
        self.assertNotIn(HINT, text)


class TestGzipHelpers(unittest.TestCase):
    """Plain and gzipped sub input."""

    def test_plain_and_gzip_parse_alike(self) -> None:
        root = f.sub(*f.design(0))
        plain = subxml.serialize_sub(root)
        self.assertEqual(
            subxml.serialize_sub(subxml.parse_sub(plain)),
            subxml.serialize_sub(subxml.parse_sub(gzip.compress(plain))),
        )


if __name__ == "__main__":
    unittest.main()
