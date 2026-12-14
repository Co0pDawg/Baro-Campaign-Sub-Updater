"""Bad input, path collisions, `--apply` file safety, the stored base and the snapshot cache."""

from __future__ import annotations

import dataclasses
import datetime
import gzip
import json
import os
import struct
import subprocess
import unittest
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from subupdater import bases, container, savefile, subxml
from subupdater import model as m
from subupdater.errors import UsageError
from tests import fixtures as f
from tests.test_cli import GAMESESSION, _TempDirTest, run_cli
from tests.test_merge import campaign

PUMP = f.fixed(9, "pump", "300,90,20,20")
LAMP = "100,140,10,10"
_GOOD = gzip.compress(b"<Submarine name='x' />" * 20)
BAD_GZIP = {
    "truncated (EOFError)": _GOOD[:-12],
    "bad deflate data (zlib.error)": _GOOD[:10] + b"\xff" * 30 + _GOOD[-8:],
    "unknown method (BadGzipFile)": b"\x1f\x8b\x09" + _GOOD[3:],
}


def raw_save(stream: bytes) -> bytes:
    """Return a save whose decompressed container is exactly `stream`."""
    return gzip.compress(stream)


def entry(name_bytes: bytes, chars: int, data: bytes, length: int | None = None) -> bytes:
    """Return one raw container entry with a hand-made header."""
    size = len(data) if length is None else length
    return struct.pack("<i", chars) + name_bytes + struct.pack("<i", size) + data


def sub_entry(save: Path, name: str = "Test Sub.sub") -> bytes:
    """Return a sub entry's data from a save file."""
    return next(e.data for e in container.read_save(save.read_bytes()) if e.name == name)


class TestCorruptInput(_TempDirTest):
    """Every gzip, zlib and decode failure is a clear error, never a traceback."""

    def test_parse_sub_rejects_bad_gzip(self) -> None:
        for label, data in BAD_GZIP.items():
            with self.subTest(label), self.assertRaisesRegex(UsageError, "not a submarine file"):
                subxml.parse_sub(data)

    def test_read_save_rejects_bad_gzip(self) -> None:
        for label, data in BAD_GZIP.items():
            with self.subTest(label), self.assertRaisesRegex(UsageError, "not a Barotrauma save"):
                container.read_save(data)

    def test_bad_utf16_entry_name(self) -> None:
        for name_bytes in (b"\x00\xd8", b"\x00\xdc\x41\x00"):
            raw = raw_save(entry(name_bytes, len(name_bytes) // 2, b"x"))
            with self.subTest(name_bytes):
                with self.assertRaisesRegex(UsageError, "not a Barotrauma save: bad entry name"):
                    container.read_save(raw)

    def test_duplicate_entry_names_rejected(self) -> None:
        sub = f.gz_sub(campaign())
        raw = f.make_save(
            [("Test Sub.sub", sub), ("gamesession.xml", GAMESESSION), ("Test Sub.sub", sub)]
        )
        with self.assertRaisesRegex(UsageError, "'Test Sub.sub' appears twice"):
            container.read_save(raw)

    def test_empty_save_rejected(self) -> None:
        with self.assertRaisesRegex(UsageError, "save is empty"):
            container.read_save(raw_save(b""))
        save = self.dir / "Empty.save"
        save.write_bytes(raw_save(b""))
        code, _, err = run_cli("list", str(save))
        self.assertEqual(code, 2)
        self.assertIn("save is empty", err)

    def test_malformed_containers(self) -> None:
        name = "a.sub".encode("utf-16-le")
        cases = {
            "truncated entry header": (b"\x05\x00", "truncated entry header"),
            "zero name length": (entry(b"", 0, b"x"), "bad entry name length"),
            "name too long": (entry(name, 300, b"x"), "bad entry name length"),
            "name past the end": (struct.pack("<i", 5) + name[:4], "bad entry name length"),
            "negative length": (entry(name, 5, b"x", -1), "bad length for entry 'a.sub'"),
            "length past the end": (entry(name, 5, b"x", 99), "bad length for entry 'a.sub'"),
        }
        for label, (stream, message) in cases.items():
            with self.subTest(label), self.assertRaisesRegex(UsageError, message):
                container.read_save(raw_save(stream))

    def test_list_reports_an_unreadable_sub_and_goes_on(self) -> None:
        save = self.dir / "Run.save"
        bad = BAD_GZIP["bad deflate data (zlib.error)"]
        save.write_bytes(f.make_save([("Bad.sub", bad), ("Test Sub.sub", f.gz_sub(campaign()))]))
        code, out, err = run_cli("list", str(save))
        self.assertEqual(code, 1)
        self.assertIn("    sub: unreadable (not a submarine file: Error -3", out)
        self.assertIn("sub 'Test Sub':", out)  # the next entry is still listed
        self.assertIn("1 sub entry(s) could not be read", err)
        self.assertNotIn("Traceback", err)

    def test_corrupt_candidates_are_skipped(self) -> None:
        paths = []
        for n, data in enumerate(BAD_GZIP.values()):
            path = self.dir / f"bad{n}.sub"
            path.write_bytes(data)
            paths.append(path)
        old = self.dir / "old.sub"
        old.write_bytes(f.gz_sub(f.sub(*f.design(500))))
        new_root = f.sub(*f.design(0, capacity="200"))
        choice = bases.choose_base(campaign(), new_root, [*paths, old], lambda: 1)
        self.assertIn("old.sub", choice.note)
        self.assertEqual(
            [n.split(": ")[0] for n in choice.notes], [f"skipped candidate {p}" for p in paths]
        )
        self.assertTrue(all("not a submarine file" in n for n in choice.notes))

    def test_missing_indexed_blob_is_noted(self) -> None:
        mod = self.data_dir / "WorkshopMods" / "Installed" / "1"
        mod.mkdir(parents=True)
        (mod / "Test Sub.sub").write_bytes(f.gz_sub(f.sub(*f.design(500))))
        run_cli("snapshot", "--data-dir", str(self.data_dir))
        (blob,) = bases.snapshot_dir(self.data_dir).glob("*.sub")
        blob.unlink()
        camp = self.dir / "camp.sub"
        camp.write_bytes(f.gz_sub(campaign()))
        new = self.dir / "new.sub"
        new.write_bytes(f.gz_sub(f.sub(*f.design(0))))
        code, out, err = run_cli(
            "merge", "--campaign", str(camp), "--new", str(new), "--out", str(self.dir / "o.xml"),
            "--data-dir", str(self.data_dir),
        )  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertIn(f"skipped candidate {blob}: cannot read it", out)
        self.assertIn("no base found: two-way merge", out)


class TestPathChecks(_TempDirTest):
    """No output may be an input or another output; checked before anything is read."""

    def setUp(self) -> None:
        super().setUp()
        self.save = self.dir / "Run.save"
        self.save.write_bytes(f.make_save([("Test Sub.sub", f.gz_sub(campaign()))]))
        self.new = self.dir / "new.sub"
        self.new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="200"))))
        self.base = self.dir / "base.sub"
        self.base.write_bytes(f.gz_sub(f.sub(*f.design(500))))
        self.camp = self.dir / "camp.sub"
        self.camp.write_bytes(f.gz_sub(campaign()))
        self.before = {p: p.read_bytes() for p in (self.save, self.new, self.base, self.camp)}

    def test_collisions_refused(self) -> None:
        save, new, base, camp = (str(p) for p in (self.save, self.new, self.base, self.camp))
        report = str(self.dir / "r.txt")
        dry_out = str(self.dir / "Run.updated.save")
        cases = {
            "update --report is the save": ["update", save, "--new", new, "--report", save],
            "update --out is --new": ["update", save, "--new", new, "--out", new],
            "update --report is --base": [
                "update", save, "--new", new, "--base", base, "--report", base,
            ],
            "update --report is --out": [
                "update", save, "--new", new, "--out", report, "--report", report,
            ],
            "update --report is the default --out": [
                "update", save, "--new", new, "--report", dry_out,
            ],
            "update --apply --out is the save": [
                "update", save, "--new", new, "--apply", "--out", save,
            ],
            "merge --out is --campaign": ["merge", "--campaign", camp, "--new", new, "--out", camp],
            "merge --report is --new": [
                "merge", "--campaign", camp, "--new", new, "--out", report, "--report", new,
            ],
            "merge --report is --out": [
                "merge", "--campaign", camp, "--new", new, "--out", report, "--report", report,
            ],
        }  # fmt: skip
        for label, args in cases.items():
            with (
                self.subTest(label),
                mock.patch.object(savefile, "game_running", return_value=False),
            ):
                code, out, err = run_cli(*args)
                self.assertEqual(code, 2, err)
                self.assertIn("is the same file as", err)
                self.assertEqual(out, "")  # refused before anything was read or printed
                for path, data in self.before.items():
                    self.assertEqual(path.read_bytes(), data)
                self.assertFalse((self.dir / "r.txt").exists())
                self.assertFalse((self.dir / "Run.updated.save").exists())
                self.assertEqual(list(self.dir.glob("Run.before-sub-update-*")), [])

    def test_hard_link_is_the_same_file(self) -> None:
        alias = self.dir / "alias.save"
        try:
            os.link(self.save, alias)
        except OSError as link_err:
            self.skipTest(f"no hard links here: {link_err}")
        code, _, err = run_cli(
            "update",
            str(self.save),
            "--new",
            str(self.new),
            "--base",
            "none",
            "--report",
            str(alias),
        )
        self.assertEqual(code, 2)
        self.assertIn(f"--report {alias} is the same file as the save", err)
        self.assertEqual(self.save.read_bytes(), self.before[self.save])


class TestApplySafety(_TempDirTest):
    """Backups, the lock file and the stored base under `--apply`."""

    def setUp(self) -> None:
        super().setUp()
        self.save = self.dir / "Run.save"
        self.save.write_bytes(
            f.make_save([("gamesession.xml", GAMESESSION), ("Test Sub.sub", f.gz_sub(campaign()))])
        )
        self.original = self.save.read_bytes()
        self.new = self.dir / "new.sub"
        self.new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="200"))))
        self.base_dir = self.dir / "Run.subupdater"
        self.lock = self.dir / "Run.subupdater.lock"

    def apply(self, *extra: str, running: bool | None = False) -> tuple[int, str, str]:
        with mock.patch.object(savefile, "game_running", return_value=running):
            return run_cli(
                "update", str(self.save), "--new", str(self.new), "--base", "none", "--apply",
                "--data-dir", str(self.data_dir), *extra,
            )  # fmt: skip

    def test_apply_stores_base_and_campaign_hash_and_unlocks(self) -> None:
        code, _, err = self.apply()
        self.assertEqual(code, 0, err)
        self.assertEqual((self.base_dir / "Test Sub.sub").read_bytes(), self.new.read_bytes())
        meta = json.loads((self.base_dir / "Test Sub.sub.json").read_text(encoding="utf-8"))
        merged = m.SubModel.build(subxml.parse_sub(sub_entry(self.save)))
        self.assertEqual(meta["campaign_keys_sha256"], bases.keys_hash(merged))
        self.assertFalse(self.lock.exists())
        self.assertEqual(list(self.dir.glob(".*.tmp")) + list(self.base_dir.glob(".*.tmp")), [])

    def test_backup_never_overwritten(self) -> None:
        first = self.dir / "Run.before-sub-update-2026-01-01_000000.save"
        first.write_bytes(b"older backup")
        second = first.with_name("Run.before-sub-update-2026-01-01_000000-2.save")
        second.write_bytes(b"another")
        with mock.patch.object(savefile, "backup_path", return_value=first):
            code, out, err = self.apply()
        self.assertEqual(code, 0, err)
        third = first.with_name("Run.before-sub-update-2026-01-01_000000-3.save")
        self.assertEqual(third.read_bytes(), self.original)
        self.assertEqual(first.read_bytes(), b"older backup")
        self.assertEqual(second.read_bytes(), b"another")
        self.assertIn(f"(backup: {third})", out)

    def test_failed_backup_writes_nothing(self) -> None:
        with mock.patch.object(savefile, "backup", side_effect=OSError("disk full")):
            code, _, err = self.apply()
        self.assertEqual(code, 1)
        self.assertIn("could not back up", err)
        self.assertIn("disk full; nothing written", err)
        self.assertEqual(self.save.read_bytes(), self.original)
        self.assertFalse(self.base_dir.exists())
        self.assertFalse(self.lock.exists())

    def test_lock_refuses_a_second_update(self) -> None:
        self.lock.write_bytes(b"")
        code, _, err = self.apply()
        self.assertEqual(code, 1)
        self.assertIn(
            f"another update is running on this save (or a stale lock: delete {self.lock})", err
        )
        self.assertEqual(self.save.read_bytes(), self.original)
        self.assertEqual(list(self.dir.glob("Run.before-sub-update-*")), [])
        self.assertFalse(self.base_dir.exists())
        self.assertTrue(self.lock.exists())  # not ours to remove

    def test_lock_removed_after_a_failure(self) -> None:
        real_backup = savefile.backup

        def backup_then_touch(save: Path) -> Path:
            target = real_backup(save)
            save.write_bytes(save.read_bytes() + b"changed")
            return target

        with mock.patch.object(savefile, "backup", side_effect=backup_then_touch):
            code, _, err = self.apply()
        self.assertEqual(code, 1)
        self.assertIn("changed since it was read", err)
        self.assertFalse(self.lock.exists())

    def test_refused_when_another_entry_would_change(self) -> None:
        real = container.replace_entry

        def also_alter_gamesession(
            entries: list[container.SaveEntry], name: str, data: bytes
        ) -> list[container.SaveEntry]:
            return [
                dataclasses.replace(e, data=e.data + b" ") if e.name == "gamesession.xml" else e
                for e in real(entries, name, data)
            ]

        out = self.dir / "out.save"
        with mock.patch.object(container, "replace_entry", side_effect=also_alter_gamesession):
            code, _, err = self.apply("--out", str(out))
        self.assertEqual(code, 1)
        self.assertIn("entry 'gamesession.xml' would change; refusing to write", err)
        self.assertEqual(self.save.read_bytes(), self.original)
        self.assertFalse(out.exists())
        self.assertEqual(list(self.dir.glob("Run.before-sub-update-*")), [])
        self.assertFalse(self.base_dir.exists())

    def test_base_store_failure_after_the_save_is_replaced(self) -> None:
        real_replace = os.replace

        def replace(src: object, dst: object) -> None:
            if Path(str(dst)).parent == self.base_dir:
                raise PermissionError("base folder is read-only")
            real_replace(src, dst)  # type: ignore[arg-type]

        with mock.patch("subupdater.savefile.os.replace", side_effect=replace):
            code, _, err = self.apply()
        self.assertEqual(code, 1)
        (backup,) = self.dir.glob("Run.before-sub-update-*.save")
        self.assertIn(
            f"the save was updated (backup: {backup}) but the base could not be stored: "
            "base folder is read-only",
            err,
        )
        self.assertNotEqual(self.save.read_bytes(), self.original)
        self.assertEqual(backup.read_bytes(), self.original)
        self.assertEqual(list(self.base_dir.iterdir()) if self.base_dir.exists() else [], [])
        self.assertFalse(self.lock.exists())

    def test_post_write_hash_mismatch(self) -> None:
        def bad_write(path: Path, data: bytes) -> None:
            path.write_bytes(data + b"garbled")

        with mock.patch.object(savefile, "write_atomic", side_effect=bad_write):
            code, _, err = self.apply()
        self.assertEqual(code, 1)
        (backup,) = self.dir.glob("Run.before-sub-update-*.save")
        self.assertIn(f"the written save does not match; restore it from {backup}", err)
        self.assertFalse(self.base_dir.exists())  # the base is not stored, its temps removed
        self.assertFalse(self.lock.exists())

    def test_out_write_failure_after_apply_says_the_save_was_updated(self) -> None:
        # A folder under a file is refused up front now, so fail the write itself.
        copy = self.dir / "copy.save"
        with mock.patch.object(Path, "write_bytes", side_effect=PermissionError("held")):
            code, _, err = self.apply("--out", str(copy))
        self.assertEqual(code, 1)
        (backup,) = self.dir.glob("Run.before-sub-update-*.save")
        self.assertIn(f"the save was updated (backup: {backup}) but {copy} could not be", err)
        self.assertNotEqual(self.save.read_bytes(), self.original)
        self.assertNotIn("Traceback", err)

    def test_report_written_before_apply(self) -> None:
        report = self.dir / "report.txt"
        code, _, err = self.apply("--report", str(report), running=True)
        self.assertEqual(code, 1)
        self.assertIn("running", err)
        self.assertIn("Sub update report", report.read_text(encoding="utf-8"))
        self.assertEqual(self.save.read_bytes(), self.original)


class TestStoredBaseValidity(_TempDirTest):
    """The stored base is trusted only for the campaign it was applied to."""

    def setUp(self) -> None:
        super().setUp()
        self.save = self.dir / "Run.save"
        self.save.write_bytes(f.make_save([("Test Sub.sub", f.gz_sub(campaign()))]))
        self.original = self.save.read_bytes()
        # The pump changes the layout: the keys hash covers layout, not settings.
        self.new = self.dir / "new.sub"
        self.new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="200", extra=[PUMP]))))
        self.stored = self.dir / "Run.subupdater" / "Test Sub.sub"

    def update(self, *extra: str) -> tuple[int, str, str]:
        with mock.patch.object(savefile, "game_running", return_value=False):
            return run_cli(
                "update", str(self.save), "--new", str(self.new), "--data-dir", str(self.data_dir),
                *extra,
            )  # fmt: skip

    def test_restored_save_does_not_trust_the_stored_base(self) -> None:
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)
        self.save.write_bytes(self.original)  # the player restores the old save
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn(
            f"skipped stored base {self.stored}: the campaign no longer matches what was applied "
            "(save restored or replaced, or its layout changed)",
            out,
        )
        self.assertNotIn("already up to date", out)
        self.assertIn("no base found: two-way merge", out)
        self.assertIn("Capacity: '100' -> '200'", out)
        self.assertIn("Design changes applied: added: 1\n  Item pump", out)

    def test_restore_after_settings_only_update_is_caught(self) -> None:
        self.new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="200"))))
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)
        code, out, err = self.update()  # not restored: still trusted, up to date
        self.assertEqual(code, 0, err)
        self.assertIn("(stored base, score", out)
        self.assertIn("already up to date", out)
        self.save.write_bytes(self.original)  # the player restores the old save
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn(f"skipped stored base {self.stored}: the campaign no longer", out)
        self.assertIn("Capacity: '100' -> '200'", out)

    def meta(self) -> dict[str, object]:
        path = savefile.stored_meta_path(self.stored)
        return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]

    def campaign_print(self) -> str:
        return bases.fingerprint_hash(m.SubModel.build(subxml.parse_sub(sub_entry(self.save))))

    def edit_campaign(self, change: Callable[[ET.Element], None]) -> None:
        """Change the save's sub the way the game would (the player's play since)."""
        entries = container.read_save(self.save.read_bytes())
        root = subxml.parse_sub(sub_entry(self.save))
        change(root)
        data = gzip.compress(subxml.serialize_sub(root), mtime=0)
        self.save.write_bytes(
            container.write_save(container.replace_entry(entries, "Test Sub.sub", data))
        )

    def test_no_design_change_stores_no_pre_update_fingerprint(self) -> None:
        self.new.write_bytes(f.gz_sub(campaign()))
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)
        self.assertEqual(self.meta()["pre_update_fingerprints"], [])
        self.assertNotIn("pre_update_fingerprint_sha256", self.meta())
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn("(stored base, score", out)

    def test_restore_after_a_no_op_rerun_is_caught(self) -> None:
        self.new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="200"))))
        before = self.campaign_print()
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)
        self.assertEqual(self.meta()["pre_update_fingerprints"], [before])
        code, out, err = self.update("--apply")  # the same design again: changes nothing
        self.assertEqual(code, 0, err)
        self.assertIn("already up to date", out)
        self.assertEqual(self.meta()["pre_update_fingerprints"], [before])
        self.save.write_bytes(self.original)  # the player restores the first backup
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn(f"skipped stored base {self.stored}: the campaign no longer matches", out)
        self.assertNotIn("already up to date", out)
        self.assertIn("Capacity: '100' -> '200'", out)

    def test_fingerprints_kept_newest_20(self) -> None:
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)
        meta = self.meta()
        meta["pre_update_fingerprints"] = [f"old{n}" for n in range(20)]
        savefile.stored_meta_path(self.stored).write_text(json.dumps(meta), encoding="utf-8")
        before = self.campaign_print()
        self.new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="300", extra=[PUMP]))))
        code, _, err = self.update("--apply")
        self.assertEqual(code, 0, err)
        self.assertEqual(
            self.meta()["pre_update_fingerprints"], [f"old{n}" for n in range(1, 20)] + [before]
        )

    def test_old_single_fingerprint_is_read_and_carried_over(self) -> None:
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)
        meta_path = savefile.stored_meta_path(self.stored)
        keys = self.meta()["campaign_keys_sha256"]
        old = {"campaign_keys_sha256": keys, "pre_update_fingerprint_sha256": self.campaign_print()}
        meta_path.write_text(json.dumps(old), encoding="utf-8")
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn(f"skipped stored base {self.stored}: the campaign no longer matches", out)
        old["pre_update_fingerprint_sha256"] = "earlier"
        meta_path.write_text(json.dumps(old), encoding="utf-8")
        before = self.campaign_print()
        self.new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="300", extra=[PUMP]))))
        self.assertEqual(self.update("--apply")[0], 0)
        self.assertEqual(self.meta()["pre_update_fingerprints"], ["earlier", before])
        self.assertNotIn("pre_update_fingerprint_sha256", self.meta())

    def test_purchased_swap_keeps_the_stored_base(self) -> None:
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)

        def play(root: ET.Element) -> None:
            f.one(root, "battery").find("PowerContainer").set("Capacity", "999")  # type: ignore[union-attr]
            pump = f.one(root, "pump")
            pump.set("identifier", "bigpump")  # bought a swap, as the game saves it
            ET.SubElement(pump, "PreviousSwapState", identifier="pump")

        self.edit_campaign(play)
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn(f"{self.stored} (stored base, score 1.0000)", out)
        self.assertNotIn("skipped stored base", out)
        self.assertNotIn("Capacity: '999'", out)
        updated = subxml.parse_sub(sub_entry(self.dir / "Run.updated.save"))
        battery = f.one(updated, "battery").find("PowerContainer")
        self.assertEqual(battery.get("Capacity") if battery is not None else None, "999")
        self.assertEqual(len(f.by_ident(updated, "bigpump")), 1)

    def test_replaced_save_with_another_layout_is_skipped_by_keys(self) -> None:
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)
        other = campaign(extra=[f.fixed(300, "pump", "300,90,20,20"), f.fixed(301, "lamp", LAMP)])
        self.save.write_bytes(f.make_save([("Test Sub.sub", f.gz_sub(other))]))
        prints = self.meta()["pre_update_fingerprints"]
        self.assertIsInstance(prints, list)
        self.assertNotIn(self.campaign_print(), prints if isinstance(prints, list) else [])
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn(
            f"skipped stored base {self.stored}: the campaign no longer matches what was applied",
            out,
        )

    def test_rollback_to_an_earlier_design_keeps_the_stored_base(self) -> None:
        self.new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="200"))))
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)
        self.new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="100"))))
        self.assertEqual(self.update("--apply")[0], 0)  # the designer rolled back
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn("(stored base, score", out)
        self.assertIn("already up to date", out)

    def test_missing_or_unreadable_meta_is_no_match(self) -> None:
        self.assertEqual(self.update("--base", "none", "--apply")[0], 0)
        meta = savefile.stored_meta_path(self.stored)
        cases = (("missing", None), ("not JSON", "{oops"), ("no hash", "{}"), ("a list", "[1, 2]"))
        for label, content in cases:
            with self.subTest(label):
                if content is None:
                    meta.unlink(missing_ok=True)
                else:
                    meta.write_text(content, encoding="utf-8")
                code, out, err = self.update()
                self.assertEqual(code, 0, err)
                self.assertIn(f"skipped stored base {self.stored}: the campaign no longer", out)
        meta.write_text("[1, 2]", encoding="utf-8")
        code, _, err = self.update("--apply")  # a bad old meta never fails --apply
        self.assertEqual(code, 0, err)
        self.assertIsInstance(self.meta()["pre_update_fingerprints"], list)

    def test_unreadable_stored_base_falls_through(self) -> None:
        self.stored.parent.mkdir()
        self.stored.write_bytes(BAD_GZIP["truncated (EOFError)"])
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertIn(f"skipped stored base {self.stored}: not a submarine file", out)
        self.assertIn("no base found: two-way merge", out)
        folder = self.dir / "folder.sub"
        folder.mkdir()
        choice = bases.choose_base(campaign(), f.sub(*f.design(0)), [], lambda: 0, stored=folder)
        self.assertIsNone(choice.root)
        self.assertTrue(choice.notes[0].startswith(f"skipped stored base {folder}: cannot read it"))


class TestSnapshotCache(_TempDirTest):
    """Atomic writes, a self-repairing index and snapshot order."""

    def install(self, mod_id: str, root: object, filelist: str | None = "Test Mod") -> Path:
        mod = self.data_dir / "WorkshopMods" / "Installed" / mod_id
        mod.mkdir(parents=True, exist_ok=True)
        if filelist is not None:
            (mod / "filelist.xml").write_text(
                f'<contentpackage name="{filelist}" modversion="1.0" />', encoding="utf-8"
            )
        sub = mod / "Test Sub.sub"
        sub.write_bytes(f.gz_sub(root))  # type: ignore[arg-type]
        return sub

    def snapshot(self, *extra: str) -> str:
        code, out, err = run_cli("snapshot", "--data-dir", str(self.data_dir), *extra)
        self.assertEqual(code, 0, err)
        return out

    def index(self) -> dict[str, dict[str, object]]:
        cache = bases.snapshot_dir(self.data_dir)
        return json.loads((cache / "index.json").read_text(encoding="utf-8"))  # type: ignore[no-any-return]

    def test_records_time_and_seq(self) -> None:
        self.install("1", f.sub(*f.design(500)))
        self.install("2", f.sub(*f.design(500, capacity="200")))
        self.snapshot()
        records = sorted(self.index().values(), key=lambda r: str(r["seq"]))
        self.assertEqual([r["seq"] for r in records], [1, 2])
        for record in records:
            self.assertTrue(str(record["time"]).endswith("+00:00"), record)  # stored in UTC
            parsed = datetime.datetime.fromisoformat(str(record["time"]))
            self.assertEqual(parsed.utcoffset(), datetime.timedelta(0))
            self.assertEqual(parsed.microsecond, 0)
        self.assertEqual(list(bases.snapshot_dir(self.data_dir).glob(".*.tmp")), [])

    def test_corrupt_blob_is_rewritten(self) -> None:
        sub = self.install("1", f.sub(*f.design(500)))
        self.snapshot()
        (blob,) = bases.snapshot_dir(self.data_dir).glob("*.sub")
        blob.write_bytes(b"interrupted wri")
        self.assertIn("1 new snapshot", self.snapshot())
        self.assertEqual(blob.read_bytes(), sub.read_bytes())
        self.assertIn("0 new snapshot", self.snapshot())

    def test_invalid_index_is_renamed_and_rebuilt(self) -> None:
        self.install("1", f.sub(*f.design(500)))
        self.snapshot()
        cache = bases.snapshot_dir(self.data_dir)
        (blob,) = cache.glob("*.sub")
        for label, content in (("not JSON", "{broken"), ("not an object", "[1, 2]")):
            with self.subTest(label):
                (cache / "index.json").write_text(content, encoding="utf-8")
                out = self.snapshot()
                self.assertIn("was unreadable", out)
                self.assertIn("renamed it to index.json.bad-", out)
                self.assertIn("rebuilt it from 1 cached sub(s)", out)
                bad = sorted(cache.glob("index.json.bad-*"))
                self.assertEqual(bad[-1].read_text(encoding="utf-8"), content)
                bad[-1].unlink()
                record = self.index()[blob.stem]
                self.assertEqual((record["source"], record["sub_name"]), ("rebuilt", "Test Sub"))
                self.assertEqual(record["mod_name"], "Test Mod")  # filled in again by the run
                self.assertIn("time", record)

    def test_rebuild_skips_unparsable_cached_subs(self) -> None:
        self.install("1", f.sub(*f.design(500)))
        self.snapshot()
        cache = bases.snapshot_dir(self.data_dir)
        (blob,) = cache.glob("*.sub")
        (cache / "junk.sub").write_bytes(b"not a submarine")
        (cache / "index.json").write_text("{broken", encoding="utf-8")
        out = self.snapshot()
        self.assertIn("rebuilt it from 1 cached sub(s)", out)
        self.assertEqual(list(self.index()), [blob.stem])

    def test_rebuilt_index_follows_file_mtime(self) -> None:
        cache = bases.snapshot_dir(self.data_dir)
        cache.mkdir(parents=True)
        # Digest order (aaa, bbb) is the reverse of mtime order (bbb older).
        for name, mtime in (("aaa", 1_700_000_000), ("bbb", 1_600_000_000)):
            path = cache / f"{name}.sub"
            path.write_bytes(f.gz_sub(f.sub(*f.design(500))))
            os.utime(path, (mtime, mtime))
        (cache / "index.json").write_text("[]", encoding="utf-8")
        index, notes = bases.load_index(cache)
        self.assertIn("rebuilt it from 2 cached sub(s)", notes[0])
        self.assertEqual((index["bbb"]["seq"], index["aaa"]["seq"]), (1, 2))
        self.assertEqual(index["bbb"]["time"], "2020-09-13T12:26:40+00:00")
        paths, _ = bases.snapshot_candidates(self.data_dir, "Test Sub")
        self.assertEqual([p.stem for p in paths], ["bbb", "aaa"])

    def test_times_compare_as_instants_across_an_offset_change(self) -> None:
        cache = bases.snapshot_dir(self.data_dir)
        cache.mkdir(parents=True)
        # Old local-time records across a daylight-saving change: as text, "late" sorts first.
        index = {
            "early": {"sub_name": "Test Sub", "time": "2026-11-01T01:30:00-04:00", "seq": 2},
            "late": {"sub_name": "Test Sub", "time": "2026-11-01T01:15:00-05:00", "seq": 1},
            "utc": {"sub_name": "Test Sub", "time": "2026-11-01T06:00:00+00:00", "seq": 3},
            "bad": {"sub_name": "Test Sub", "time": "soon", "seq": 4},  # unreadable: first
        }
        (cache / "index.json").write_text(json.dumps(index), encoding="utf-8")
        paths, _ = bases.snapshot_candidates(self.data_dir, "Test Sub")
        self.assertEqual([p.stem for p in paths], ["bad", "early", "utc", "late"])

    def test_update_reports_a_rebuilt_index(self) -> None:
        self.install("1", f.sub(*f.design(500)))
        self.snapshot()
        cache = bases.snapshot_dir(self.data_dir)
        (cache / "index.json").write_text("{broken", encoding="utf-8")
        camp = self.dir / "camp.sub"
        camp.write_bytes(f.gz_sub(campaign()))
        new = self.dir / "new.sub"
        new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="200"))))
        code, out, err = run_cli(
            "merge", "--campaign", str(camp), "--new", str(new), "--out", str(self.dir / "o.xml"),
            "--data-dir", str(self.data_dir),
        )  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertIn(f"snapshot index {cache / 'index.json'} was unreadable", out)
        self.assertIn("(three-way merge)", out)  # the rebuilt index still finds the base

    def test_records_that_are_not_objects_are_skipped(self) -> None:
        cache = bases.snapshot_dir(self.data_dir)
        cache.mkdir(parents=True)
        good = {"sub_name": "Test Sub", "time": "2026-01-01T00:00:00+00:00", "seq": 1}
        (cache / "index.json").write_text(
            json.dumps({"aaa": "junk", "bbb": [1], "ccc": good}), encoding="utf-8"
        )
        index, notes = bases.load_index(cache)
        self.assertEqual((list(index), notes), (["ccc"], []))
        paths, _ = bases.snapshot_candidates(self.data_dir, "Test Sub")
        self.assertEqual(paths, [cache / "ccc.sub"])

    def test_candidates_sort_oldest_first(self) -> None:
        cache = bases.snapshot_dir(self.data_dir)
        cache.mkdir(parents=True)
        # The bare dates are local midnight, so the times are a day away in any time zone.
        same_time = "2026-01-02T10:00:00+00:00"
        index = {
            "d1": {"sub_name": "Test Sub", "time": same_time, "seq": 7},
            "d2": {"sub_name": "Test Sub", "time": same_time, "seq": 3},
            "d3": {"sub_name": "Test Sub", "date": "2026-01-01"},  # old record: start of its day
            "d0": {"sub_name": "Test Sub", "date": "2026-01-01"},
            "d4": {"sub_name": "Test Sub", "time": "2025-12-30T23:00:00+00:00", "seq": 9},
            "d5": {"sub_name": "Other", "time": "2020-01-01T00:00:00+00:00", "seq": 1},
        }
        (cache / "index.json").write_text(json.dumps(index), encoding="utf-8")
        paths, _ = bases.snapshot_candidates(self.data_dir, "Test Sub")
        self.assertEqual([p.stem for p in paths], ["d4", "d0", "d3", "d2", "d1"])

    def test_equal_scores_go_to_the_oldest_snapshot(self) -> None:
        self.install("1", f.sub(*f.design(500, capacity="150")))
        self.install("2", f.sub(*f.design(500, capacity="120")))
        self.snapshot()
        index = self.index()
        for record in index.values():
            record["time"] = "2026-01-01T10:00:00+00:00"  # same second: seq decides
        (bases.snapshot_dir(self.data_dir) / "index.json").write_text(
            json.dumps(index), encoding="utf-8"
        )
        first = min(index, key=lambda d: int(str(index[d]["seq"])))
        camp = self.dir / "camp.sub"
        camp.write_bytes(f.gz_sub(campaign()))
        new = self.dir / "new.sub"
        new.write_bytes(f.gz_sub(f.sub(*f.design(0, capacity="200"))))
        code, out, err = run_cli(
            "merge", "--campaign", str(camp), "--new", str(new), "--out", str(self.dir / "o.xml"),
            "--data-dir", str(self.data_dir),
        )  # fmt: skip
        self.assertEqual(code, 0, err)
        base_line = next(x for x in out.splitlines() if x.startswith("Base:"))
        self.assertIn(f"{first}.sub (score 1.0000)", base_line)

    def test_filelist_failure_listed_and_retried(self) -> None:
        sub = self.install("1", f.sub(*f.design(500)), filelist=None)
        filelist = sub.parent / "filelist.xml"
        filelist.write_text("<broken", encoding="utf-8")
        out = self.snapshot()
        self.assertIn(f"skipped {filelist}: mod name and version not recorded", out)
        (record,) = self.index().values()
        self.assertEqual(record["mod_name"], "")
        filelist.write_text('<contentpackage name="Fixed" modversion="2.0" />', encoding="utf-8")
        out = self.snapshot()
        self.assertNotIn("skipped", out)
        (record,) = self.index().values()
        self.assertEqual((record["mod_name"], record["mod_version"]), ("Fixed", "2.0"))

    def test_vanilla_subs_are_snapshotted(self) -> None:
        game = self.dir / "game"
        vanilla = game / "Content" / "Submarines"
        vanilla.mkdir(parents=True)
        (vanilla / "Vanilla.sub").write_bytes(f.gz_sub(f.sub(*f.design(0), name="Vanilla")))
        out = self.snapshot("--game-dir", str(game))
        self.assertIn("found 1 sub file(s); 1 new snapshot(s)", out)
        self.assertNotIn("skipped", out)  # vanilla subs have no filelist.xml to read
        (record,) = self.index().values()
        self.assertEqual(record["sub_name"], "Vanilla")


class TestGameRunningPlatforms(unittest.TestCase):
    """The game-running check on each platform, with the process list mocked."""

    def check(self, platform: str, result: subprocess.CompletedProcess[bytes]) -> bool | None:
        with (
            mock.patch("subupdater.savefile.sys.platform", platform),
            mock.patch.object(subprocess, "run", return_value=result) as run,
        ):
            running = savefile.game_running()
        self.command = run.call_args.args[0]
        self.assertNotIn("text", run.call_args.kwargs)
        return running

    def test_windows(self) -> None:
        found = b"Barotrauma.exe               1234 Console    1    900.000 K\r\n"
        # German tasklist output in code page 850 ("ausgef\x81hrt"): not UTF-8.
        none = (
            b"INFORMATION: Es werden keine Aufgaben ausgef\x81hrt, die den Kriterien entsprechen."
        )
        self.assertTrue(self.check("win32", subprocess.CompletedProcess([], 0, found, b"")))
        self.assertEqual(self.command[0], "tasklist")
        self.assertIs(self.check("win32", subprocess.CompletedProcess([], 0, none, b"")), False)
        self.assertIsNone(self.check("win32", subprocess.CompletedProcess([], 1, b"", b"")))

    def test_linux_and_mac(self) -> None:
        for platform in ("linux", "darwin"):
            with self.subTest(platform):
                self.assertTrue(self.check(platform, subprocess.CompletedProcess([], 0, b"", b"")))
                self.assertEqual(self.command, ["pgrep", "-x", "Barotrauma"])
                # pgrep exit code 1 means no process matched: not running, not unknown.
                none_found = subprocess.CompletedProcess([], 1, b"", b"")
                self.assertIs(self.check(platform, none_found), False)
                self.assertIsNone(
                    self.check(platform, subprocess.CompletedProcess([], 2, b"", b""))
                )


class TestSubOption(_TempDirTest):
    """Picking the save entry with --sub."""

    def run_update(self, entries: list[tuple[str, bytes]], *extra: str) -> tuple[int, str, str]:
        save = self.dir / "Run.save"
        save.write_bytes(f.make_save(entries))
        new = self.dir / "new.sub"
        new.write_bytes(f.gz_sub(f.sub(*f.design(0))))
        return run_cli("update", str(save), "--new", str(new), "--base", "none", *extra)

    def test_sub_branches(self) -> None:
        subs = [("Test Sub.sub", f.gz_sub(campaign())), ("Other.sub", f.gz_sub(campaign()))]
        code, out, err = self.run_update(subs, "--sub", "Test Sub")  # without ".sub"
        self.assertEqual(code, 0, err)
        code, _, err = self.run_update(subs, "--sub", "Nope.sub")
        self.assertEqual(code, 2)
        self.assertIn("no sub entry named 'Nope.sub'", err)
        code, _, err = self.run_update([("gamesession.xml", GAMESESSION)])
        self.assertEqual(code, 2)
        self.assertIn("the save holds no .sub entry", err)


if __name__ == "__main__":
    unittest.main()
