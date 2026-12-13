"""The CLI: save container, --apply, snapshots and automatic base selection."""

from __future__ import annotations

import gzip
import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from subupdater import bases, cli, container, savefile, subxml
from subupdater import model as m
from subupdater.errors import MergeError, UsageError
from tests import fixtures as f
from tests.test_merge import campaign

GAMESESSION = b'\xef\xbb\xbf<?xml version="1.0"?>\r\n<Gamesession submarine="Test Sub" />'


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
        done = subprocess.CompletedProcess(["x"], 2, stdout="", stderr="error")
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
        battery = f.one(subxml.load_sub_file(out), "battery").find("PowerContainer")
        assert battery is not None
        self.assertEqual(battery.get("Capacity"), "200")

    def test_design_identical_snapshot_is_used(self) -> None:
        self._install("111", f.sub(*f.design(500, capacity="200")), "2.0")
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
        self.assertIn("three-way merge", text)
        self.assertIn("already up to date with this design", text)

    def test_score_is_symmetric(self) -> None:
        camp = m.SubModel.build(f.sub(*f.design(100)))
        newer = f.sub(*f.design(500, extra=[f.fixed(600, "pump", "300,90,20,20")]))
        # Attachable items are left out on both sides: 4 map keys vs 4 map keys + the pump.
        self.assertAlmostEqual(bases.score(camp, m.SubModel.build(newer)), 0.8)
        self.assertAlmostEqual(bases.score(m.SubModel.build(newer), camp), 0.8)
        cand = self.dir / "newer.sub"
        cand.write_bytes(f.gz_sub(newer))
        choice = bases.choose_base(camp.root, f.sub(*f.design(0)), [cand])
        self.assertIsNone(choice.root)

    def test_tie_prefers_an_older_design_over_a_copy_of_new(self) -> None:
        old = self.write_sub("old.sub", f.sub(*f.design(500)))
        new_root = f.sub(*f.design(0, capacity="200"))  # only a setting changed: equal scores
        copy_of_new = self.write_sub("copy.sub", new_root)
        choice = bases.choose_base(campaign(), new_root, [copy_of_new, old])
        self.assertIn("old.sub", choice.note)
        stored = bases.choose_base(campaign(), new_root, [copy_of_new, old], stored=copy_of_new)
        self.assertIn("copy.sub", stored.note)

    def test_below_threshold_falls_back_to_two_way(self) -> None:
        other = f.design(500)
        other[0] = f.hull(501, "0,100,300,100")  # a different hull: 1 of 7 keys missing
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
