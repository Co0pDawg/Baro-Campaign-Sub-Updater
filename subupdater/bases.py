"""Find a base design automatically: the stored base and the snapshot cache.

`snapshot` copies every installed Workshop and local-mod `.sub` into
`<data dir>/SubUpdater/snapshots/<sha256>.sub` and records it in `index.json`,
so a player keeps every version of a sub they ever had. Without `--base`, the
updater scores each candidate against the campaign (see `score`) and uses the
best one scoring at least BASE_THRESHOLD; on equal scores the oldest snapshot
wins. The stored base (written by the last successful `--apply` of exactly that
design) is trusted: scoring at least BASE_THRESHOLD, it wins outright. A snapshot
whose design is identical to the new one proves nothing on its own (a snapshot
taken after Steam updated the sub looks just like that), so it is used only when
a two-way merge of the campaign against the new design makes no design changes:
the campaign is then already up to date. Otherwise it is ignored.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from subupdater import model as m
from subupdater import subxml, units
from subupdater.errors import UsageError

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


def _mod_info(mod_dir: Path) -> tuple[str, str]:
    filelist = mod_dir / "filelist.xml"
    try:
        root = ET.fromstring(filelist.read_bytes())
    except (OSError, ET.ParseError):
        return "", ""
    return root.get("name", ""), root.get("modversion", "")


def _sources(data_dir: Path, game_dir: Path | None) -> list[tuple[Path, Path]]:
    roots = [data_dir / "WorkshopMods" / "Installed"]
    if game_dir is not None:
        roots.append(game_dir / "LocalMods")
    found: list[tuple[Path, Path]] = []
    for root in roots:
        if not root.is_dir():
            continue
        for mod_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            for sub in sorted(mod_dir.rglob("*.sub")):
                found.append((mod_dir, sub))
    return found


def take_snapshot(data_dir: Path, game_dir: Path | None = None) -> SnapshotResult:
    """Copy every installed mod `.sub` into the snapshot cache.

    Args:
        data_dir: The game's data folder.
        game_dir: The game's install folder (for LocalMods), or None.

    Returns:
        Counts of subs found and newly stored, and the files skipped.
    """
    cache = snapshot_dir(data_dir)
    cache.mkdir(parents=True, exist_ok=True)
    index_path = cache / "index.json"
    index = load_index(cache)
    added = 0
    skipped: list[str] = []
    sources = _sources(data_dir, game_dir)
    today = datetime.date.today().isoformat()
    for mod_dir, sub in sources:
        try:
            data = sub.read_bytes()
            name = subxml.parse_sub(data).get("name", sub.stem)
        except (OSError, UsageError) as err:
            skipped.append(f"{sub}: {err}")
            continue
        digest = hashlib.sha256(data).hexdigest()
        target = cache / f"{digest}.sub"
        if not target.exists():
            target.write_bytes(data)
            added += 1
        if digest not in index:
            mod_name, mod_version = _mod_info(mod_dir)
            index[digest] = {
                "source": str(sub),
                "sub_name": name,
                "mod_name": mod_name,
                "mod_version": mod_version,
                "date": today,
            }
    index_path.write_text(json.dumps(index, indent=2, sort_keys=True), encoding="utf-8")
    return SnapshotResult(found=len(sources), added=added, skipped=skipped)


def load_index(cache: Path) -> dict[str, dict[str, str]]:
    """Read a snapshot cache's index, or return an empty one."""
    try:
        data = json.loads((cache / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def snapshot_candidates(data_dir: Path, sub_name: str) -> list[Path]:
    """Return cached snapshots whose sub name matches, oldest record first."""
    cache = snapshot_dir(data_dir)
    index = load_index(cache)
    found: list[tuple[str, Path]] = []
    for digest, record in index.items():
        path = cache / f"{digest}.sub"
        if record.get("sub_name") == sub_name and path.is_file():
            found.append((record.get("date", ""), path))
    return [p for _, p in sorted(found, key=lambda t: t[0])]


def _score_keys(model: m.SubModel) -> Counter[m.Key]:
    keys: Counter[m.Key] = Counter()
    for eid in model.ids_of(m.DESIGN, m.BOX):
        el = model.by_id[eid]
        if el.tag != "Item" or not m.is_attachable(el):
            keys[m.entity_key(el)] += 1
    return keys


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
    name), so a rewire-only update changes the fingerprint.
    """
    result: Counter[object] = Counter()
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
    up_to_date: bool = False  # the base is identical to new and the campaign already matches it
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


def choose_base(
    campaign: ET.Element,
    new: ET.Element,
    candidates: Sequence[Path],
    two_way_changes: Callable[[], int | None],
    stored: Path | None = None,
) -> BaseChoice:
    """Pick the stored base when it fits, otherwise the best snapshot candidate.

    The stored base is trusted: when it reads, parses and scores at least
    BASE_THRESHOLD it wins with no two-way check, and is up to date when its
    design equals new. A snapshot whose design is identical to new is used only
    when a two-way merge of the campaign against new makes no design changes
    (then it wins: the campaign is already up to date); otherwise it is ignored
    and reported.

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
        digest = hashlib.sha256(subxml.decompress_if_gzip(data)).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        try:
            root = subxml.parse_sub(data)
        except UsageError as err:
            notes.append(f"skipped candidate {path}: {err}")
            continue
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
