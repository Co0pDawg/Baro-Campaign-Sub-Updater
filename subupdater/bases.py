"""Find a base design automatically: the stored base and the snapshot cache.

`snapshot` copies every installed Workshop and local-mod `.sub` (and, with a
game folder, the vanilla subs in `Content/Submarines`) into
`<data dir>/SubUpdater/snapshots/<sha256>.sub` and records it in `index.json`,
so a player keeps every version of a sub they ever had. Without `--base`, the
updater scores each candidate against the campaign (see `score`) and uses the
best one scoring at least BASE_THRESHOLD; on equal scores the oldest snapshot
wins. The stored base (written by the last successful `--apply` of exactly that
design, with the hash of the campaign it produced) is trusted when that hash
still matches the campaign: scoring at least BASE_THRESHOLD, it wins outright. A
snapshot whose design is identical to the new one proves nothing on its own (a
snapshot taken after Steam updated the sub looks just like that), so it is used
only when a two-way merge of the campaign against the new design makes no
design changes: the campaign is then already up to date. Otherwise it is ignored.

Snapshot age: each index record has `time` (ISO 8601, seconds) and `seq` (an
increasing number), and candidates sort by (time, seq). Records written before
`time` existed have only a `date`; they sort at the start of that day, then by
digest.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import sys
import xml.etree.ElementTree as ET
import zlib
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from subupdater import model as m
from subupdater import savefile, subxml, units
from subupdater.errors import UsageError
from subupdater.state import ROOT_STATE_ATTRIBUTES

BASE_THRESHOLD = 0.98
_GAME_DATA = Path("Daedalic Entertainment GmbH") / "Barotrauma"


def default_data_dir() -> Path:
    """Return the game's per-OS data folder (where saves and Workshop mods live)."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        root = Path(local) if local else Path.home() / "AppData" / "Local"
        return root / _GAME_DATA
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / _GAME_DATA
    return Path.home() / ".local" / "share" / _GAME_DATA


def snapshot_dir(data_dir: Path) -> Path:
    """Return the snapshot cache folder under a data folder."""
    return data_dir / "SubUpdater" / "snapshots"


@dataclass(frozen=True)
class SnapshotResult:
    """What a snapshot run found and stored."""

    found: int
    added: int
    skipped: list[str]
    notes: list[str] = field(default_factory=list)  # e.g. a rebuilt index


Record = dict[str, object]


def _mod_info(mod_dir: Path) -> tuple[str, str] | str:
    """Return a mod's (name, version) from its filelist.xml, or why it can't be read."""
    filelist = mod_dir / "filelist.xml"
    try:
        root = ET.fromstring(filelist.read_bytes())
    except (OSError, ET.ParseError) as err:
        return f"{filelist}: mod name and version not recorded ({err}); retried next run"
    return root.get("name", ""), root.get("modversion", "")


def _sources(data_dir: Path, game_dir: Path | None) -> list[tuple[Path | None, Path]]:
    """Return (mod folder or None for vanilla, sub file) for every sub to snapshot."""
    roots = [data_dir / "WorkshopMods" / "Installed"]
    if game_dir is not None:
        roots.append(game_dir / "LocalMods")
    found: list[tuple[Path | None, Path]] = []
    for root in roots:
        if not root.is_dir():
            continue
        for mod_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            for sub in sorted(mod_dir.rglob("*.sub")):
                found.append((mod_dir, sub))
    if game_dir is not None:
        vanilla = game_dir / "Content" / "Submarines"
        if vanilla.is_dir():
            found.extend((None, sub) for sub in sorted(vanilla.rglob("*.sub")))
    return found


def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _next_seq(index: dict[str, Record]) -> int:
    seqs = [0]
    for record in index.values():
        seq = record.get("seq")
        if isinstance(seq, int):
            seqs.append(seq)
    return max(seqs) + 1


def _blob_ok(path: Path, digest: str) -> bool:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() == digest
    except OSError:
        return False


def take_snapshot(data_dir: Path, game_dir: Path | None = None) -> SnapshotResult:
    """Copy every installed mod `.sub` (and vanilla subs) into the snapshot cache.

    A blob is written to a temp file and moved into place; a cached blob whose
    content no longer matches its name is rewritten. A mod whose filelist.xml
    can't be read is listed in `skipped`, and its name is retried next run.

    Args:
        data_dir: The game's data folder.
        game_dir: The game's install folder (for LocalMods and Content/Submarines), or None.

    Returns:
        Counts of subs found and newly stored, the files skipped, and notes.
    """
    cache = snapshot_dir(data_dir)
    cache.mkdir(parents=True, exist_ok=True)
    index, notes = load_index(cache)
    added = 0
    skipped: list[str] = []
    sources = _sources(data_dir, game_dir)
    for mod_dir, sub in sources:
        try:
            data = sub.read_bytes()
            name = subxml.parse_sub(data).get("name", sub.stem)
        except (OSError, UsageError) as err:
            skipped.append(f"{sub}: {err}")
            continue
        digest = hashlib.sha256(data).hexdigest()
        target = cache / f"{digest}.sub"
        if not _blob_ok(target, digest):
            savefile.write_atomic(target, data)
            added += 1
        record = index.get(digest)
        if record is None:
            record = {
                "source": str(sub),
                "sub_name": name,
                "mod_name": "",
                "mod_version": "",
                "time": _now(),
                "seq": _next_seq(index),
            }
            index[digest] = record
        if mod_dir is not None and not record.get("mod_name"):
            info = _mod_info(mod_dir)
            if isinstance(info, str):
                skipped.append(info)
            else:
                record["mod_name"], record["mod_version"] = info
    _write_index(cache, index)
    return SnapshotResult(found=len(sources), added=added, skipped=skipped, notes=notes)


def _write_index(cache: Path, index: dict[str, Record]) -> None:
    data = json.dumps(index, indent=2, sort_keys=True).encode("utf-8")
    savefile.write_atomic(cache / "index.json", data)


def load_index(cache: Path) -> tuple[dict[str, Record], list[str]]:
    """Read a snapshot cache's index.

    A missing index is empty. An unreadable or invalid one (not JSON, or not a
    JSON object) is renamed to `index.json.bad-<time>` and rebuilt from the
    cached `.sub` files; the returned note says so. Records that are not
    objects are skipped.

    Returns:
        digest -> record, and notes for the report.
    """
    path = cache / "index.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, []
    except (OSError, ValueError) as err:
        problem = str(err)
    else:
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if isinstance(v, dict)}, []
        problem = "not a JSON object"
    index = _rebuild_index(cache)
    moved = path.with_name(f"index.json.bad-{datetime.datetime.now():%Y-%m-%d_%H%M%S}")
    try:
        os.replace(path, moved)
        _write_index(cache, index)
    except OSError as err:
        return index, [
            f"snapshot index {path} is unreadable ({problem}) and could not be replaced "
            f"({err}); used {len(index)} cached sub(s) without it"
        ]
    return index, [
        f"snapshot index {path} was unreadable ({problem}); renamed it to {moved.name} and "
        f"rebuilt it from {len(index)} cached sub(s)"
    ]


def _rebuild_index(cache: Path) -> dict[str, Record]:
    """Index every readable cached `.sub` (source "rebuilt", time from its mtime)."""
    found: list[tuple[float, str, str]] = []
    for path in cache.glob("*.sub"):
        try:
            name = subxml.parse_sub(path.read_bytes()).get("name", path.stem)
            mtime = path.stat().st_mtime
        except (OSError, UsageError):
            continue
        found.append((mtime, path.stem, name))
    index: dict[str, Record] = {}
    for seq, (mtime, digest, name) in enumerate(sorted(found), start=1):
        when = datetime.datetime.fromtimestamp(mtime).astimezone().isoformat(timespec="seconds")
        index[digest] = {
            "source": "rebuilt",
            "sub_name": name,
            "mod_name": "",
            "mod_version": "",
            "time": when,
            "seq": seq,
        }
    return index


def _age(digest: str, record: Record) -> tuple[str, int, str]:
    """Sort key, oldest first: (time, or the bare date of an old record; seq; digest)."""
    when = record.get("time") or record.get("date") or ""
    seq = record.get("seq")
    return str(when), seq if isinstance(seq, int) else -1, digest


def snapshot_candidates(data_dir: Path, sub_name: str) -> tuple[list[Path], list[str]]:
    """Return cached snapshots whose sub name matches, oldest first, and index notes.

    A record whose blob is missing is still returned, so the base choice lists
    it as a skipped candidate.
    """
    cache = snapshot_dir(data_dir)
    index, notes = load_index(cache)
    found = sorted(
        (_age(digest, record), cache / f"{digest}.sub")
        for digest, record in index.items()
        if record.get("sub_name") == sub_name
    )
    return [path for _, path in found], notes


def _score_keys(model: m.SubModel) -> Counter[m.Key]:
    keys: Counter[m.Key] = Counter()
    for eid in model.ids_of(m.DESIGN, m.BOX):
        el = model.by_id[eid]
        if el.tag != "Item" or not m.is_attachable(el):
            keys[m.entity_key(el)] += 1
    return keys


def keys_hash(model: m.SubModel) -> str:
    """Return the sha256 of a sub's sorted score keys (see `score`).

    Stored beside the stored base after `--apply`, so a later run can tell the
    campaign is still the one that design was applied to.
    """
    keys = sorted(_score_keys(model).elements())
    return hashlib.sha256(json.dumps(keys).encode("utf-8")).hexdigest()


def fingerprint_hash(model: m.SubModel) -> str:
    """Return the sha256 of a sub's design fingerprint (layout, settings and wiring).

    Stored beside the stored base as the campaign's fingerprint before `--apply`,
    so a save restored from its backup is recognised even when the update
    changed only settings (which `keys_hash` does not cover).
    """
    lines = sorted(f"{key!r}\x00{count}" for key, count in design_fingerprint(model).items())
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def score(campaign: m.SubModel, candidate: m.SubModel) -> float:
    """Return how well a candidate base fits the campaign, from 0 to 1.

    The lower of the share of the campaign's design keys found in the candidate
    and the share of the candidate's found in the campaign, so a candidate newer
    than the campaign (holding the designer's later additions) scores below 1.
    Keys cover Structures, Hulls, Gaps, WayPoints and non-wire design Items,
    leaving out attachable Items (players add and remove those) on both sides.
    """
    camp = _score_keys(campaign)
    cand = _score_keys(candidate)
    camp_total = sum(camp.values())
    cand_total = sum(cand.values())
    if camp_total == 0 or cand_total == 0:
        return 0.0
    common = sum((camp & cand).values())
    return min(common / camp_total, common / cand_total)


def design_fingerprint(model: m.SubModel) -> Counter[object]:
    """Return a comparable summary of a sub's design (IDs and state ignored).

    Wires count by identifier plus their ends (each end item's key and pin
    name), so a rewire-only update changes the fingerprint. Root attributes
    count too, except the root state (ROOT_STATE_ATTRIBUTES, `name` included).
    """
    result: Counter[object] = Counter()
    root = tuple(
        sorted((k, v) for k, v in model.root.attrib.items() if k not in ROOT_STATE_ATTRIBUTES)
    )
    result[("root", root)] += 1
    for eid in model.ids_of(m.DESIGN, m.BOX, m.INTERNAL):
        el = model.by_id[eid]
        result[(m.entity_key(el), units.canonical(el))] += 1
    for eid in model.ids_of(m.WIRE):
        ends = sorted(
            (m.entity_key(model.by_id[item]) if item in model.by_id else ("missing",), pin)
            for item, pin in model.wire_ends.get(eid, [])
        )
        result[("wire", model.by_id[eid].get("identifier", ""), tuple(ends))] += 1
    return result


@dataclass(frozen=True)
class BaseChoice:
    """The base picked for a merge (None for two-way) and what the report says about it."""

    root: ET.Element | None
    note: str
    notes: tuple[str, ...] = ()  # candidates skipped or ignored, with the reason
    # The base's design equals new: the stored base (trusted), or a snapshot for
    # which a two-way merge of the campaign against new changed nothing.
    up_to_date: bool = False
    automatic: bool = False  # chosen without --base (stored base or snapshot)


def _stored_choice(
    stored: Path, camp_model: m.SubModel, new_print: Counter[object]
) -> BaseChoice | str:
    """Return the stored base as the choice, or the reason it can't be used."""
    try:
        root = subxml.parse_sub(stored.read_bytes())
    except OSError as err:
        return f"skipped stored base {stored}: cannot read it ({err})"
    except UsageError as err:
        return f"skipped stored base {stored}: {err}"
    if not _applied_to(stored, camp_model):
        return (
            f"skipped stored base {stored}: the campaign no longer matches what was applied "
            "(save restored or replaced?)"
        )
    cand = m.SubModel.build(root)
    value = score(camp_model, cand)
    if value < BASE_THRESHOLD:
        return (
            f"skipped stored base {stored}: score {value:.4f} is under {BASE_THRESHOLD}; "
            "trying the snapshots"
        )
    return BaseChoice(
        root,
        f"{stored} (stored base, score {value:.4f})",
        up_to_date=design_fingerprint(cand) == new_print,
        automatic=True,
    )


def _applied_to(stored: Path, camp_model: m.SubModel) -> bool:
    """Return True when the stored base's `<entry>.json` names this campaign's keys hash."""
    try:
        meta = json.loads(savefile.stored_meta_path(stored).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(meta, dict) or meta.get("campaign_keys_sha256") != keys_hash(camp_model):
        return False
    before = meta.get("pre_update_fingerprint_sha256")
    # Still the design from before the update: the save was restored from its backup.
    return not (isinstance(before, str) and before and before == fingerprint_hash(camp_model))


def choose_base(
    campaign: ET.Element,
    new: ET.Element,
    candidates: Sequence[Path],
    two_way_changes: Callable[[], int | None],
    stored: Path | None = None,
) -> BaseChoice:
    """Pick the stored base when it fits, otherwise the best snapshot candidate.

    The stored base is trusted: when it reads, parses, its `<entry>.json` holds
    this campaign's keys hash and it scores at least BASE_THRESHOLD, it wins with
    no two-way check, and is up to date when its design equals new. A snapshot
    whose design is identical to new is used only when a two-way merge of the
    campaign against new makes no design changes (then it wins: the campaign is
    already up to date); otherwise it is ignored and reported.

    Args:
        campaign: The campaign sub root.
        new: The new design root.
        candidates: Snapshot files, oldest first.
        two_way_changes: Returns the number of design changes a two-way merge of
            the campaign against new makes, or None when that merge fails.
            Called at most once, and only for a snapshot identical to new.
        stored: The stored base for this save entry, if there is one.

    Returns:
        The chosen base, a note for the report and notes on skipped or ignored
        candidates.
    """
    camp_model = m.SubModel.build(campaign)
    new_print = design_fingerprint(m.SubModel.build(new))
    best: tuple[float, Path, ET.Element] | None = None
    proven: tuple[float, Path, ET.Element] | None = None
    notes: list[str] = []
    if stored is not None:
        trusted = _stored_choice(stored, camp_model, new_print)
        if isinstance(trusted, BaseChoice):
            return trusted
        notes.append(trusted)
    ignored: list[Path] = []
    changes: int | None = None
    checked = False
    seen: set[str] = set()
    for path in candidates:
        try:
            data = path.read_bytes()
        except OSError as err:
            notes.append(f"skipped candidate {path}: cannot read it ({err})")
            continue
        try:
            root = subxml.parse_sub(data)
            digest = hashlib.sha256(subxml.decompress_if_gzip(data)).hexdigest()
        except (UsageError, OSError, EOFError, zlib.error) as err:
            notes.append(f"skipped candidate {path}: {err}")
            continue
        if digest in seen:
            continue
        seen.add(digest)
        cand = m.SubModel.build(root)
        value = score(camp_model, cand)
        if value < BASE_THRESHOLD:
            continue
        if design_fingerprint(cand) == new_print:
            if not checked:
                changes = two_way_changes()
                checked = True
            if changes == 0:
                if proven is None:
                    proven = (value, path, root)
            else:
                ignored.append(path)
            continue
        if best is None or value > best[0]:
            best = (value, path, root)
    chosen = proven or best
    used = "two-way" if chosen is None else str(chosen[1])
    found = "the two-way merge failed" if changes is None else f"{changes} changes"
    notes += [
        f"ignored candidate {path}: identical to the new design, but the campaign still "
        f"differs from it ({found}); used {used}"
        for path in ignored
    ]
    if chosen is None:
        return BaseChoice(None, "no base found: two-way merge", tuple(notes))
    value, path, root = chosen
    return BaseChoice(
        root,
        f"{path} (score {value:.4f})",
        tuple(notes),
        up_to_date=proven is not None,
        automatic=True,
    )
