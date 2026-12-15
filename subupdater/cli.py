"""Command line: `baro-sub-update list | update | merge | snapshot`."""

from __future__ import annotations

import argparse
import dataclasses
import gzip
import io
import os
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from subupdater import __version__, bases, container, savefile, subxml
from subupdater import model as m
from subupdater.errors import MergeError, SubUpdaterError, UsageError
from subupdater.merge import MergeOptions, MergeResult, merge


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        raise UsageError(message)


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser."""
    parser = _Parser(
        prog="baro-sub-update",
        description="Merge a new Barotrauma sub design into a campaign save's copy of the sub.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)

    p_list = sub.add_parser("list", help="list a save's entries")
    p_list.add_argument("save", type=Path)

    p_update = sub.add_parser("update", help="merge a new design into a save's sub")
    p_update.add_argument("save", type=Path)
    p_update.add_argument("--new", type=Path, required=True)
    p_update.add_argument("--base", help="old design .sub, or 'none' for a two-way merge")
    p_update.add_argument("--sub", help="save entry to update (needed when there are several)")
    p_update.add_argument("--apply", action="store_true", help="replace the original save")
    p_update.add_argument("--out", type=Path, help="where to write the merged save")
    p_update.add_argument("--report", type=Path, help="also write the report here")
    _add_merge_switches(p_update)
    p_update.add_argument(
        "--assume-closed",
        action="store_true",
        help="apply even when it cannot be told whether the game is running",
    )

    p_merge = sub.add_parser("merge", help="merge bare sub files")
    p_merge.add_argument("--campaign", type=Path, required=True)
    p_merge.add_argument("--new", type=Path, required=True)
    p_merge.add_argument("--base", help="old design .sub/.xml, or 'none' for a two-way merge")
    p_merge.add_argument("--out", type=Path, required=True)
    p_merge.add_argument("--report", type=Path, help="also write the report here")
    _add_merge_switches(p_merge)

    p_snap = sub.add_parser("snapshot", help="cache every installed mod sub as a future base")
    p_snap.add_argument(
        "--game-dir",
        type=Path,
        help="game install folder (adds LocalMods and the vanilla subs in Content/Submarines)",
    )
    p_snap.add_argument("--data-dir", type=Path, help="game data folder")
    return parser


def _add_merge_switches(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--drop-unmatched",
        action="store_true",
        help="drop every campaign design item and wire the new design lacks, in both modes "
        "(even ones the base shows you added); their cargo goes to crates",
    )
    parser.add_argument(
        "--keep-player-wires",
        action="store_true",
        help="two-way: keep campaign wires missing from the new design with at least one "
        "surviving end",
    )
    parser.add_argument(
        "--force", action="store_true", help="merge even when the new sub looks like another sub"
    )
    parser.add_argument("--data-dir", type=Path, help="game data folder (snapshot cache)")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return its exit code (0 ok, 1 merge failure, 2 bad usage).

    Args:
        argv: Arguments, without the program name; defaults to sys.argv.

    Returns:
        The exit code.
    """
    for stream in (sys.stdout, sys.stderr):
        # Sub and entry names may not fit the console's code page (cp1252 on Windows).
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
    try:
        args = build_parser().parse_args(argv)
        handlers = {
            "list": _cmd_list,
            "update": _cmd_update,
            "merge": _cmd_merge,
            "snapshot": _cmd_snapshot,
        }
        return handlers[args.command](args)
    except SubUpdaterError as err:
        print(f"error: {err}", file=sys.stderr)
        return err.exit_code


def _counts(root: ET.Element) -> str:
    counts = Counter(child.tag for child in root)
    return ", ".join(f"{tag} {n}" for tag, n in sorted(counts.items()))


def _cmd_list(args: argparse.Namespace) -> int:
    entries = container.read_save(_read(args.save))
    failed = 0
    for entry in entries:
        print(f"{entry.name}  {len(entry.data)} bytes")
        if entry.is_sub:
            try:
                root = subxml.parse_sub(entry.data)
            except UsageError as err:
                failed += 1
                print(f"    sub: unreadable ({err})")
                continue
            print(f"    sub {root.get('name', '')!r}: {_counts(root)}")
    if failed:
        print(f"error: {failed} sub entry(s) could not be read", file=sys.stderr)
        return 1
    return 0


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as err:
        raise UsageError(f"cannot read {path}: {err}") from err


def _pick_entry(entries: Sequence[container.SaveEntry], wanted: str | None) -> container.SaveEntry:
    subs = [e for e in entries if e.is_sub]
    if not subs:
        raise UsageError("the save holds no .sub entry")
    if wanted is None:
        if len(subs) > 1:
            names = ", ".join(repr(e.name) for e in subs)
            raise UsageError(f"the save holds several subs; pick one with --sub: {names}")
        return subs[0]
    for entry in subs:
        if wanted in (entry.name, f"{entry.name[:-4]}"):
            return entry
    raise UsageError(f"no sub entry named {wanted!r}")


def _check_paths(
    inputs: dict[str, Path | None],
    outputs: dict[str, Path | None],
    save: Path | None = None,
) -> None:
    """Refuse unusable output paths, before anything is read.

    An output may not be an input or another output, nor sit under a file
    instead of a folder. With `save` (`update`), an output may not be one of
    the save's backups (named like one beside it, or the same file as an
    existing one), anything in its base folder `<stem>.subupdater/`, or its
    lock file.
    """
    given_in = [(label, path) for label, path in inputs.items() if path is not None]
    given_out = [(label, path) for label, path in outputs.items() if path is not None]
    for n, (label, path) in enumerate(given_out):
        for other, other_path in given_in + given_out[:n]:
            if savefile.same_file(path, other_path):
                raise UsageError(f"{label} {path} is the same file as {other}; pick another path")
        _check_folder(label, path)
        if save is None:
            continue
        if _is_backup(path, save):
            raise UsageError(
                f"{label} {path} is a backup of the save, which must be kept; pick another path"
            )
        folder = savefile.base_folder(save)
        if _is_inside(path, folder):
            raise UsageError(
                f"{label} {path} is in the save's base folder {folder}; pick another path"
            )
        if savefile.same_file(path, savefile.lock_path(save)):
            raise UsageError(f"{label} {path} is the save's lock file; pick another path")


def _check_folder(label: str, path: Path) -> None:
    """Refuse an output whose nearest existing ancestor folder is not a folder."""
    folder = path.parent
    while not folder.exists() and folder.parent != folder:
        folder = folder.parent
    if folder.exists() and not folder.is_dir():
        raise UsageError(f"cannot write {label} {path}: {folder} is a file, not a folder")


def _is_backup(path: Path, save: Path) -> bool:
    """Return True when `path` is named like a backup of `save` beside it, or is one."""
    if savefile.same_file(path.parent, save.parent) and savefile.is_backup_name(path.name, save):
        return True
    if not path.is_file():
        return False
    try:
        olds = [p for p in save.parent.iterdir() if savefile.is_backup_name(p.name, save)]
    except OSError:
        return False
    return any(savefile.same_file(path, old) for old in olds)


def _is_inside(path: Path, folder: Path) -> bool:
    """Return True when `path` is `folder`, is under it, or is the same file as a file in it."""
    inner = os.path.normcase(path.resolve())
    outer = os.path.normcase(folder.resolve())
    if inner == outer or inner.startswith(outer.rstrip(os.sep) + os.sep):
        return True
    if not path.is_file():
        return False
    try:
        held = list(folder.iterdir())
    except OSError:
        return False
    return any(savefile.same_file(path, old) for old in held)


def _base_path(args: argparse.Namespace) -> Path | None:
    arg: str | None = args.base
    return None if arg is None or arg.lower() == "none" else Path(arg)


def _resolve_base(
    args: argparse.Namespace,
    campaign: ET.Element,
    new: ET.Element,
    stored: Path | None,
) -> bases.BaseChoice:
    arg: str | None = args.base
    if arg is not None and arg.lower() == "none":
        return bases.BaseChoice(None, "--base none: two-way merge")
    if arg is not None:
        path = Path(arg)
        return bases.BaseChoice(subxml.load_sub_file(path), f"{path} (given)")

    def two_way_changes() -> int | None:
        try:
            result = merge(campaign, new, None, _options(args))
        except MergeError:
            return None
        return result.report.design_change_count()

    if stored is not None and stored.is_file():
        print(f"stored base found: {stored}")
    else:
        stored = None
    name = campaign.get("name", "")
    data_dir = args.data_dir or bases.default_data_dir()
    candidates, index_notes = bases.snapshot_candidates(data_dir, name)
    choice = bases.choose_base(campaign, new, candidates, two_way_changes, stored)
    return dataclasses.replace(choice, notes=(*index_notes, *choice.notes))


def _options(args: argparse.Namespace) -> MergeOptions:
    return MergeOptions(
        drop_unmatched=args.drop_unmatched,
        keep_player_wires=args.keep_player_wires,
        force=args.force,
    )


def _run_merge(
    campaign: ET.Element, new: ET.Element, choice: bases.BaseChoice, args: argparse.Namespace
) -> MergeResult:
    result = merge(campaign, new, choice.root, _options(args))
    result.report.base_note = choice.note
    result.report.base_notes.extend(choice.notes)
    result.report.up_to_date = choice.up_to_date
    result.report.auto_base = choice.automatic
    return result


def _emit_report(result: MergeResult, path: Path | None) -> None:
    text = result.report.render()
    print(text, end="")
    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except OSError as err:
            raise UsageError(f"cannot write --report {path}: {err}") from err


def _write_out(out: Path, data: bytes, applied_backup: Path | None) -> None:
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    except OSError as err:
        if applied_backup is not None:
            raise MergeError(
                f"the save was updated (backup: {applied_backup}) but {out} could not be "
                f"written: {err}"
            ) from err
        raise UsageError(f"cannot write --out {out}: {err}") from err
    print(f"wrote {out}")


def _cmd_update(args: argparse.Namespace) -> int:
    save: Path = args.save
    out: Path | None = args.out
    if out is None and not args.apply:
        out = save.with_name(f"{save.stem}.updated.save")
    _check_paths(
        {"the save": save, "--new": args.new, "--base": _base_path(args)},
        {"--out": out, "--report": args.report},
        save,
    )
    raw = _read(save)
    original_hash = savefile.sha256_of(raw)
    entries = container.read_save(raw)
    entry = _pick_entry(entries, args.sub)
    campaign = subxml.parse_sub(entry.data)
    new_bytes = _read(args.new)
    new = subxml.parse_sub(new_bytes)
    stored = savefile.stored_base_path(save, entry.name)
    choice = _resolve_base(args, campaign, new, stored)
    result = _run_merge(campaign, new, choice, args)
    sub_data = gzip.compress(subxml.serialize_sub(result.root), mtime=0)
    new_raw = container.write_save(container.replace_entry(entries, entry.name, sub_data))
    container.assert_others_identical(entries, new_raw, entry.name)
    _emit_report(result, args.report)
    backup: Path | None = None
    if args.apply:
        if out is not None:
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
            except OSError as err:
                raise UsageError(f"cannot write --out {out}: {err}") from err
        merged = m.SubModel.build(result.root)
        keys = bases.keys_hash(merged)
        before = bases.fingerprint_hash(m.SubModel.build(campaign))
        after = bases.fingerprint_hash(merged)
        # A no-op rerun adds nothing, so fingerprints from earlier updates are kept.
        stored_base = savefile.StoredBase(
            entry.name, new_bytes, keys, before if before != after else "", after
        )
        backup = savefile.apply(
            save, original_hash, new_raw, args.assume_closed, stored_base, keep_clear=out
        )
        base_file = savefile.stored_base_path(save, entry.name)
        print(f"updated {save} (backup: {backup}); stored the new design as base: {base_file}")
    if out is not None:
        _write_out(out, new_raw, backup)
    return 0


def _cmd_merge(args: argparse.Namespace) -> int:
    _check_paths(
        {"--campaign": args.campaign, "--new": args.new, "--base": _base_path(args)},
        {"--out": args.out, "--report": args.report},
    )
    campaign = subxml.load_sub_file(args.campaign)
    new = subxml.load_sub_file(args.new)
    choice = _resolve_base(args, campaign, new, None)
    result = _run_merge(campaign, new, choice, args)
    data = subxml.serialize_sub(result.root)
    out: Path = args.out
    if out.suffix.lower() == ".sub":
        data = gzip.compress(data, mtime=0)
    _emit_report(result, args.report)
    _write_out(out, data, None)
    return 0


def _cmd_snapshot(args: argparse.Namespace) -> int:
    data_dir = args.data_dir or bases.default_data_dir()
    result = bases.take_snapshot(data_dir, args.game_dir)
    print(
        f"found {result.found} sub file(s); {result.added} new snapshot(s) in "
        f"{bases.snapshot_dir(data_dir)}"
    )
    for line in result.notes:
        print(line)
    for line in result.skipped:
        print(f"skipped {line}")
    return 0
